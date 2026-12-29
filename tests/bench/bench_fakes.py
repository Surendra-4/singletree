"""A Runtime for bench tests: a scripted engine, directory sandboxes, and tiny tasks."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from pydantic import JsonValue

from singletree.bench.tasks import GRADING_DIR, Task, load_suite
from singletree.bus.memory import MemoryBus
from singletree.config import ServerConfig
from singletree.events import (
    ContextCompacted,
    ErrorInfo,
    EventData,
    GuardIntervened,
    MessageDelivered,
    ModelCompleted,
    ProposedCall,
    RunCompleted,
    RunStarted,
    SessionConfig,
    Timing,
    ToolCall,
    Usage,
    UserMessage,
)
from singletree.protocols import (
    DirEntry,
    DriveResult,
    EventStore,
    ExecResult,
    FileChange,
    NotFound,
    SandboxError,
    Tool,
    ToolSpec,
)
from singletree.runtime import Runtime
from singletree.store.memory import MemoryStore
from singletree.testing import ImmediateScheduler, StaticModels


def micro_suite(root: Path, count: int) -> list[Task]:
    """Tasks `t0`, `t1`, ...: task N is solved when `answer.txt` holds N. Graders are plain sh."""
    (root / "lib").mkdir(parents=True)
    for number in range(count):
        task = root / "tasks" / f"t{number}"
        (task / "workspace").mkdir(parents=True)
        (task / "grader").mkdir()
        (task / "workspace" / "question.txt").write_text(f"What is {number} + 0?\n")
        (task / "grader" / "grade.sh").write_text(
            f'[ "$(cat answer.txt 2>/dev/null)" = "{number}" ]\n'
        )
        (task / "solution.sh").write_text(f"echo {number} > answer.txt\n")
        (task / "task.toml").write_text(
            f'category = "read_answer"\n'
            f'prompt = "Answer question.txt of task {number} in answer.txt."\n\n'
            f"[budget]\nmax_steps = {10 + number}\nmax_seconds = {100 + number}\n\n"
            f'[[checks]]\nname = "answered"\ncommand = "test -s answer.txt"\n'
        )
    return load_suite(root)


class DirSandbox:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, path: str) -> Path:
        resolved = (self.root / path).resolve()
        if not resolved.is_relative_to(self.root.resolve()):
            raise SandboxError(f"{path} is outside the workspace")
        return resolved

    async def exec(
        self,
        command: str,
        *,
        timeout_s: float,
        cwd: str = ".",
        stdin: bytes | None = None,
        max_output_chars: int = 65_536,
    ) -> ExecResult:
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=self._path(cwd),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={"PATH": os.environ["PATH"]},
        )
        try:
            out, err = await asyncio.wait_for(process.communicate(stdin), timeout_s)
        except TimeoutError:
            process.kill()
            await process.wait()
            return ExecResult(exit_code=None, stdout="", stderr="", timed_out=True)
        return ExecResult(
            exit_code=process.returncode,
            stdout=out.decode()[:max_output_chars],
            stderr=err.decode()[:max_output_chars],
        )

    async def read_file(self, path: str, *, max_bytes: int = 1_000_000) -> bytes:
        return self._path(path).read_bytes()[:max_bytes]

    async def write_file(self, path: str, data: bytes) -> None:
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    async def stat(self, path: str) -> DirEntry | None:
        target = self._path(path)
        if not target.exists():
            return None
        return DirEntry(path=path, is_dir=target.is_dir(), size=target.stat().st_size)

    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        entries = [
            DirEntry(
                path=found.relative_to(self.root).as_posix(),
                is_dir=found.is_dir(),
                size=found.stat().st_size,
            )
            for found in sorted(self._path(path).rglob("*"))
        ]
        return entries[:max_entries]


class DirSandboxes:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._live: dict[str, DirSandbox] = {}
        self.destroyed: list[str] = []

    async def selftest(self) -> None:
        return None

    async def get(self, session_id: str, tenant_id: str) -> DirSandbox:
        if session_id not in self._live:
            (self._root / session_id).mkdir(parents=True)
            self._live[session_id] = DirSandbox(self._root / session_id)
        return self._live[session_id]

    async def snapshot(self, session_id: str) -> str | None:
        return None

    async def diff(self, session_id: str, older: str | None, newer: str) -> list[FileChange]:
        return []

    async def read_snapshot_file(
        self, session_id: str, snapshot_id: str, path: str, *, max_bytes: int | None = None
    ) -> bytes:
        raise NotFound(f"snapshot {snapshot_id}")

    async def clone(
        self, source_session_id: str, snapshot_id: str | None, session_id: str, tenant_id: str
    ) -> None:
        await self.get(session_id, tenant_id)

    async def destroy(self, session_id: str) -> None:
        self._live.pop(session_id, None)
        shutil.rmtree(self._root / session_id, ignore_errors=True)
        self.destroyed.append(session_id)

    async def close(self) -> None:
        return None


class NoTools:
    def get(self, name: str) -> Tool | None:
        return None

    def writes_workspace(self, name: str) -> bool:
        return True

    def specs(self, config: SessionConfig) -> list[ToolSpec]:
        return []


def always(task: Task, config: SessionConfig) -> bool:
    return True


def never(task: Task, config: SessionConfig) -> bool:
    return False


def _call(call_id: str, args: dict[str, JsonValue]) -> ToolCall:
    return ToolCall(call_id=call_id, name="run", args=args)


def run_events(message_id: str, *, finish: bool) -> list[EventData]:
    """The log of a two-step run: one repaired call, one invalid call, three guard notes and a
    compaction. `EXPECTED_COUNTS` is what the runner should read from it."""
    invalid = ErrorInfo(kind="invalid_arguments", message="command: expected a string")
    events: list[EventData] = [
        RunStarted(run_id="run_1"),
        MessageDelivered(message_id=message_id),
        ModelCompleted(
            call_id="c1",
            calls=(
                ProposedCall(call=_call("t1", {"command": "ls"}), repairs=("tool name: runn",)),
                ProposedCall(call=_call("t2", {"command": 3}), repairs=("x",), invalid=invalid),
                ProposedCall(call=_call("t3", {"command": "pwd"})),
            ),
            usage=Usage(prompt_tokens=100, completion_tokens=20, cached_tokens=60),
            timing=Timing(ttft_ms=200, total_ms=1150),
        ),
        GuardIntervened(kind="stall", note="try something else"),
        GuardIntervened(kind="check_failed", note="the check failed"),
        GuardIntervened(kind="stall", note="try something else"),
        ContextCompacted(strategy="elide", tokens_before=900, tokens_after=400),
        ModelCompleted(
            call_id="c2",
            usage=Usage(prompt_tokens=150, completion_tokens=10, cached_tokens=100),
            timing=Timing(ttft_ms=400, total_ms=850),
        ),
    ]
    if finish:
        events.append(RunCompleted(run_id="run_1", status="completed", verified=True, steps=2))
    return events


EXPECTED_COUNTS: dict[str, JsonValue] = {
    "steps": 2,
    "prompt_tokens": 250,
    "completion_tokens": 30,
    "cached_tokens": 160,
    "repaired_calls": 1,
    "invalid_calls": 1,
    "guards": {"check_failed": 1, "stall": 2},
    "compactions": 1,
    "ttft_ms": 300.0,
    "tokens_per_s": 20.0,  # 19 tokens in 950 ms and 9 in 450
}


def stuck_events(message_id: str) -> list[EventData]:
    """The log of a run whose model server never answered within the task's time."""
    clock = ErrorInfo(kind="max_seconds", message="The run used all 600 seconds.")
    return [
        RunStarted(run_id="run_1"),
        MessageDelivered(message_id=message_id),
        RunCompleted(run_id="run_1", status="budget_exhausted", error=clock),
    ]


class ScriptedDriver:
    """Stands in for the engine: finds the task by its prompt, applies the reference solution
    in the sandbox when `solves` says so, and appends the events of `run_events`. When `stuck`
    says so, the machine was too busy for the run: nothing is solved, and the log is that of
    `stuck_events`."""

    def __init__(
        self,
        store: EventStore,
        sandboxes: DirSandboxes,
        tasks: Sequence[Task],
        *,
        solves: Callable[[Task, SessionConfig], bool] = always,
        stuck: Callable[[Task, SessionConfig], bool] = never,
        work_s: float = 0.0,
        finish: bool = True,
        before_end: Callable[[DirSandbox], Awaitable[None]] | None = None,
    ) -> None:
        self._store = store
        self._sandboxes = sandboxes
        self._by_prompt = {task.spec.prompt: task for task in tasks}
        self._solves = solves
        self._stuck = stuck
        self._work_s = work_s
        self._finish = finish
        self._before_end = before_end
        self._active = 0
        self.peak = 0
        self.cancelled = 0
        self.seen: list[tuple[str, SessionConfig, UserMessage]] = []  # session id, config, prompt

    async def drive(self, session_id: str, *, worker_id: str) -> DriveResult:
        session = await self._store.get_session(session_id)
        assert session is not None
        events = await self._store.read(session_id)
        message = next(event.data for event in events if isinstance(event.data, UserMessage))
        task = self._by_prompt[message.text]
        self.seen.append((session_id, session.config, message))
        self._active += 1
        self.peak = max(self.peak, self._active)
        try:
            sandbox = await self._sandboxes.get(session_id, session.tenant_id)
            assert await sandbox.stat(GRADING_DIR) is None, "the grader was visible during the run"
            await asyncio.sleep(self._work_s)
            stuck = self._stuck(task, session.config)
            if not stuck and self._solves(task, session.config):
                solved = await sandbox.exec(f'sh "{task.root / "solution.sh"}"', timeout_s=30)
                assert solved.exit_code == 0, solved.stderr
            if self._before_end is not None:
                await self._before_end(sandbox)
            stored = await self._store.append(
                session_id,
                stuck_events(message.message_id)
                if stuck
                else run_events(message.message_id, finish=self._finish),
                expected_seq=len(events),
                writer=worker_id,
            )
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self._active -= 1
        return DriveResult(outcome="idle", seen_seq=stored[-1].seq)


def fake_runtime(
    root: Path,
    tasks: Sequence[Task],
    *,
    store: MemoryStore | None = None,
    lease_s: float = 30.0,
    solves: Callable[[Task, SessionConfig], bool] = always,
    stuck: Callable[[Task, SessionConfig], bool] = never,
    work_s: float = 0.0,
    finish: bool = True,
    before_end: Callable[[DirSandbox], Awaitable[None]] | None = None,
) -> tuple[Runtime, ScriptedDriver]:
    store = store or MemoryStore()
    sandboxes = DirSandboxes(root / "sandboxes")
    driver = ScriptedDriver(
        store,
        sandboxes,
        tasks,
        solves=solves,
        stuck=stuck,
        work_s=work_s,
        finish=finish,
        before_end=before_end,
    )
    runtime = Runtime(
        config=ServerConfig(lease_s=lease_s),
        store=store,
        bus=MemoryBus(),
        models=StaticModels(),
        scheduler=ImmediateScheduler(),
        sandboxes=sandboxes,
        tools=NoTools(),
        engine=driver,
    )
    return runtime, driver
