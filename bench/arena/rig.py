"""The rig: the model server, the recording proxy, the harness's container and the grader.

One attempt at a time, each on a freshly started model server:

    llama-server     on this machine, on the address of Docker's default bridge
      <- proxy       a container on that bridge and on the arena network
        <- harness   a container on the arena network only, which is internal

The harness's container reaches nothing but the proxy. The grader runs afterwards in a clean
container of the sandbox image, with no network, on a copy of the workspace the harness left.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import time
import urllib.request
from collections import Counter
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from .core import (
    GRADE_COMMAND,
    GRADING_DIR,
    HOME,
    WORK,
    Adapter,
    Attempt,
    Launch,
    Scorer,
    Task,
    compose_prompt,
    worked_in_place,
)
from .proxy import PROXY_FAULT

ARENA_DIR = Path(__file__).resolve().parent
SUITE_DIR = ARENA_DIR.parent

SANDBOX_IMAGE = "singletree-sandbox:latest"
BASE_IMAGE = "arena-base:latest"
NETWORK = "arena"
PROXY, AGENT, GRADER = "arena-proxy", "arena-agent", "arena-grader"  # container names
PROXY_PORT, SERVER_PORT = 8080, 8081
CONTEXT_WINDOW = 16384
AGENT_MEMORY, AGENT_PIDS = "4g", "1024"
SERVER_START_S = 600.0
GRADER_TIMEOUT_S = 180  # as Singletree's own bench gives the grader
# A task set's own scorer: it bounds each command it runs itself (LRAB's at 180 s at most), so
# this only ends a hang.
SCORER_TIMEOUT_S = 900
GRADER_OUTPUT_CHARS = 2000
OVERHEAD_S = 120.0  # model server start and grading, on top of an attempt's budget
# Harness exit codes that are Docker's, not the harness's: docker run failed (125), the command
# could not be run (126) or was not found (127). The grader's container is judged the same way.
DOCKER_FAILED = (125, 126, 127)
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)  # GitHub ends a job with these, in this order
# What the rig reads back from the server's /props for each attempt: its sampling defaults.
SERVER_DEFAULTS = (
    "temperature",
    "seed",
    "top_k",
    "top_p",
    "min_p",
    "typical_p",
    "repeat_penalty",
    "presence_penalty",
    "frequency_penalty",
    "max_tokens",
)
# Request fields counted per attempt even when no call carries them: the server decides those.
SAMPLING_FIELDS = (
    "temperature",
    "seed",
    "top_k",
    "top_p",
    "min_p",
    "max_tokens",
    "max_completion_tokens",
    "chat_template_kwargs",
    "reasoning_effort",
)
NOT_SENT = "(not sent)"


class RigError(Exception):
    """The rig could not make an attempt, which says nothing about the harness."""


class Stopped(BaseException):
    """A signal stopped the run: the job's time limit, or a cancel."""


@dataclass(frozen=True)
class Download:
    url: str
    sha256: str

    @property
    def name(self) -> str:
        return self.url.rsplit("/", 1)[1]


LLAMA_BUILD = "b13368"
_LLAMA_RELEASES = "https://github.com/ggml-org/llama.cpp/releases/download"
LLAMA = Download(
    f"{_LLAMA_RELEASES}/{LLAMA_BUILD}/llama-{LLAMA_BUILD}-bin-ubuntu-x64.tar.gz",
    "20bc773e5520fd593df1cd7f51d9845f4b7e565296fbda940db739727358ba83",
)


def _qwen(size: str, revision: str, sha256: str) -> Download:
    repository = f"https://huggingface.co/unsloth/Qwen3.5-{size}-GGUF"
    return Download(f"{repository}/resolve/{revision}/Qwen3.5-{size}-Q4_K_M.gguf", sha256)


MODELS = {
    "0.8B": _qwen(
        "0.8B",
        "6ab461498e2023f6e3c1baea90a8f0fe38ab64d0",
        "bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517",
    ),
    "2B": _qwen(
        "2B",
        "f6d5376be1edb4d416d56da11e5397a961aca8ae",
        "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223",
    ),
    "4B": _qwen(
        "4B",
        "e87f176479d0855a907a41277aca2f8ee7a09523",
        "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
    ),
}


# ---------------------------------------------------------------------------- small helpers


def _docker(*args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def _checked(*args: str) -> str:
    done = _docker(*args)
    if done.returncode != 0:
        raise RigError(f"docker {' '.join(args[:2])} failed: {done.stderr.strip()[-500:]}")
    return done.stdout.strip()


def _user() -> str:
    return f"{os.getuid()}:{os.getgid()}"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - our own server
            return bool(response.status == 200)
    except OSError:
        return False


def _get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 - our own server
        return json.loads(response.read())


def image(adapter: Adapter) -> str:
    return f"arena-{adapter.name}:latest"


def model_name(model: Path) -> str:
    return model.name.removesuffix(".gguf")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def copy_tree(
    source: Path,
    target: Path,
    leave_out: Collection[str] = (),
    own_suffixes: Sequence[str] = (),
    task_files: Collection[str] = (),
) -> list[str]:
    """Copy directories, regular files and symbolic links (as links), but not the names in
    `leave_out` at the top, nor a harness's backups: `X<suffix>` for one of `own_suffixes`,
    anywhere, when X is one of `task_files` or a file beside it, and `X<suffix>` is not itself
    one of `task_files`. Anything else, such as a named pipe an agent left, is skipped: a plain
    copy would block on it. Returns the backups left out."""
    backups = []
    for directory, dirnames, filenames in os.walk(source):
        here = Path(directory)
        if here == source:
            dirnames[:] = [name for name in dirnames if name not in leave_out]
            filenames = [name for name in filenames if name not in leave_out]
        relative = here.relative_to(source)
        there = target / relative
        there.mkdir(parents=True, exist_ok=True)
        for name in [*dirnames, *filenames]:
            path, key = here / name, (relative / name).as_posix()
            if name in filenames and _backup(path, key, own_suffixes, task_files):
                backups.append(key)
            elif path.is_symlink():
                (there / name).symlink_to(os.readlink(path))
            elif path.is_file():
                shutil.copy2(path, there / name)
    return sorted(backups)


def _backup(path: Path, key: str, suffixes: Sequence[str], task_files: Collection[str]) -> bool:
    if key in task_files or path.is_symlink():
        return False
    for suffix in suffixes:
        if key.endswith(suffix) and len(key) > len(suffix):
            original = path.with_name(path.name.removesuffix(suffix))
            if key.removesuffix(suffix) in task_files or original.is_file():
                return True
    return False


def _tree_sha256(root: Path) -> str:
    """One hash over a folder: every path under it with its link target or content."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        if path.is_symlink():
            digest.update(b"link:" + os.readlink(path).encode())
        elif path.is_file():
            digest.update(_sha256(path).encode())
        digest.update(b"\n")
    return digest.hexdigest()


# ---------------------------------------------------------------------------- fetch and build


def _download(download: Download, cache: Path) -> Path:
    target = cache / download.name
    if target.is_file() and _sha256(target) == download.sha256:
        return target
    cache.mkdir(parents=True, exist_ok=True)
    partial = cache / f"{download.name}.part"
    with (
        urllib.request.urlopen(download.url, timeout=60) as response,  # noqa: S310 - pinned
        partial.open("wb") as out,
    ):
        shutil.copyfileobj(response, out, 1 << 20)
    found = _sha256(partial)
    if found != download.sha256:
        partial.unlink()
        raise RigError(f"{download.url} has sha256 {found}, not {download.sha256}")
    partial.replace(target)
    return target


def fetch(model: str, cache: Path) -> tuple[Path, Path]:
    """Download llama.cpp and the model into `cache` unless they are there, both checked by
    sha256. Returns the paths of `llama-server` and of the model file. The server's folder is
    unpacked again from the checked archive every time: a folder restored from a cache, which
    nothing checked, is never run."""
    archive = _download(LLAMA, cache)
    unpacked = cache / f"llama-{LLAMA_BUILD}"
    staging = cache / f"llama-{LLAMA_BUILD}.part"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    subprocess.run(["tar", "-xzf", str(archive), "-C", str(staging)], check=True)
    shutil.rmtree(unpacked, ignore_errors=True)
    staging.rename(unpacked)
    servers = sorted(path for path in unpacked.rglob("llama-server") if path.is_file())
    if not servers:
        raise RigError(f"{archive.name} holds no llama-server")
    return servers[0], _download(MODELS[model], cache)


def build(adapters: Sequence[Adapter], packages: Sequence[str] = ()) -> None:
    """Build arena-base on the sandbox image (which must exist), with the Debian `packages` a
    task set needs, then each harness's image on arena-base. Output goes to this process's
    stdout and stderr."""
    subprocess.run(
        [
            "docker",
            "build",
            "--tag",
            BASE_IMAGE,
            "--build-arg",
            f"SANDBOX={SANDBOX_IMAGE}",
            "--build-arg",
            f"ARENA_UID={os.getuid()}",
            "--build-arg",
            f"ARENA_GID={os.getgid()}",
            "--build-arg",
            f"PACKAGES={' '.join(packages)}",
            "--file",
            str(ARENA_DIR / "base.Dockerfile"),
            str(ARENA_DIR),
        ],
        check=True,
    )
    for adapter in adapters:
        arguments = {"BASE": BASE_IMAGE, **adapter.build_args}
        context = adapter.build_context or adapter.dockerfile.parent
        subprocess.run(
            [
                "docker",
                "build",
                "--tag",
                image(adapter),
                "--file",
                str(adapter.dockerfile),
                *(f"--build-arg={key}={value}" for key, value in arguments.items()),
                str(context),
            ],
            check=True,
        )


# ---------------------------------------------------------------------------- the model server


@dataclass
class ModelServer:
    """llama-server with the flags every attempt shares, started fresh for each attempt."""

    binary: Path
    model: Path
    host: str
    threads: int
    thinking: str = "server-default"  # one of core.THINKING
    # None ("shipped"): no --temp, so a request without a temperature gets the server's own
    # default for the model. A number ("equal"): the server's default for every such request.
    temp: float | None = None
    context: int = CONTEXT_WINDOW  # tokens per request; a task set from outside may set its own
    process: subprocess.Popen[bytes] | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{SERVER_PORT}"

    @property
    def sampling(self) -> str:
        return "shipped" if self.temp is None else "equal"

    def argv(self, seed: int | str) -> list[str]:
        """The command line; `seed` is the attempt's repeat ("REPEAT" where run.json shows it)."""
        return [
            str(self.binary),
            "-m",
            str(self.model),
            "--alias",
            model_name(self.model),
            "--host",
            self.host,
            "--port",
            str(SERVER_PORT),
            "-c",
            str(self.context),
            "--parallel",
            "1",
            "--jinja",
            "-t",
            str(self.threads),
            *([] if self.temp is None else ["--temp", f"{self.temp:g}"]),
            "--seed",
            str(seed),
            # Sets the chat template's `enable_thinking` to false for every request, as Singletree
            # does per request; a request that sends its own `enable_thinking` still overrides it.
            *(["--reasoning", "off"] if self.thinking == "off" else []),
        ]

    def defaults(self) -> dict[str, Any]:
        """The sampling defaults the running server reports."""
        try:
            props = _get_json(f"{self.url}/props")
        except (OSError, ValueError) as error:
            raise RigError(f"the model server's /props did not answer: {error}") from error
        params = props.get("default_generation_settings", {}).get("params", {})
        return {key: params.get(key) for key in SERVER_DEFAULTS}

    def version(self) -> str:
        done = subprocess.run(
            [str(self.binary), "--version"],
            capture_output=True,
            text=True,
            check=False,
            env=self._env(),
        )
        return (done.stdout + done.stderr).strip()

    def _env(self) -> dict[str, str]:
        return {**os.environ, "LD_LIBRARY_PATH": str(self.binary.parent)}

    def start(self, log: Path, seed: int) -> None:
        with log.open("wb") as out:
            self.process = subprocess.Popen(
                self.argv(seed), stdout=out, stderr=subprocess.STDOUT, env=self._env()
            )
        deadline = time.monotonic() + SERVER_START_S
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RigError(f"llama-server exited with {self.process.returncode}, see {log}")
            if _answers(f"{self.url}/health"):
                return
            time.sleep(1)
        raise RigError(f"llama-server did not become ready in {SERVER_START_S:.0f} s, see {log}")

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process = None


def bridge_address() -> str:
    """The address this machine has on Docker's default bridge: where the proxy finds the
    model server, and where nothing on the arena network can reach."""
    return _checked(
        "network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}"
    )


# ---------------------------------------------------------------------------- one attempt


def _start_proxy(directory: Path, upstream: str) -> None:
    directory.mkdir(parents=True)
    _checked(
        "run",
        "--detach",
        "--name",
        PROXY,
        "--network",
        NETWORK,
        "--user",
        _user(),
        "--volume",
        f"{ARENA_DIR / 'proxy.py'}:/proxy.py:ro",
        "--volume",
        f"{directory}:/log",
        SANDBOX_IMAGE,
        "python3",
        "-I",
        "/proxy.py",
        "--port",
        str(PROXY_PORT),
        "--upstream",
        upstream,
        "--log",
        "/log",
    )
    _checked("network", "connect", "bridge", PROXY)
    deadline = time.monotonic() + 30
    while not (directory / "ready").exists():
        if time.monotonic() > deadline:
            raise RigError(f"the proxy did not start: {_docker('logs', PROXY).stderr[-500:]}")
        time.sleep(0.2)
    if not _proxy_running():
        raise RigError(f"the proxy stopped as it started: {_docker('logs', PROXY).stderr[-500:]}")


def _proxy_running() -> bool:
    return _docker("inspect", "--format", "{{.State.Running}}", PROXY).stdout.strip() == "true"


def _stop_proxy(directory: Path) -> tuple[bool, str]:
    """Whether the proxy was still running, and its log. SIGTERM first: the proxy then records
    the calls still in flight as unfinished."""
    running = _proxy_running()
    _docker("stop", "--time", "10", PROXY)
    logs = _docker("logs", PROXY)
    (directory / "proxy.log").write_text(logs.stdout + logs.stderr)
    _docker("rm", "--force", PROXY)
    return running, logs.stdout + logs.stderr


class Ran(NamedTuple):
    code: int | None  # the container's exit code
    timed_out: bool
    seconds: float
    killed_at: float | None  # the Unix time the kill began, when time ran out
    # A task killed part way and started again: the Unix times of that kill and of the restart.
    restarted: tuple[float, float] | None = None


def _run_harness(
    adapter: Adapter, argv: Sequence[str], env: dict[str, str], directory: Path, budget_s: float
) -> Ran:
    """Run the harness's container until it exits or `budget_s` is up, then remove it, which
    ends every process in it. Its output is added to stdout.txt and stderr.txt."""
    command = [
        "docker",
        "run",
        "--name",
        AGENT,
        "--init",
        "--network",
        NETWORK,
        "--user",
        "arena",
        "--memory",
        AGENT_MEMORY,
        "--pids-limit",
        AGENT_PIDS,
        "--volume",
        f"{directory / 'work'}:{WORK}",
        "--volume",
        f"{directory / 'home'}:{HOME}",
        "--workdir",
        WORK,
        *(f"--env={key}={value}" for key, value in {"HOME": HOME, **env}.items()),
        image(adapter),
        *argv,
    ]
    killed_at = None
    try:
        with (
            (directory / "stdout.txt").open("ab") as stdout,
            (directory / "stderr.txt").open("ab") as stderr,
        ):
            started = time.monotonic()
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr
            )
            try:
                code: int | None = process.wait(timeout=budget_s)
            except subprocess.TimeoutExpired:
                killed_at = time.time()
                _docker("kill", AGENT)
                try:
                    code = process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    code = None
            seconds = time.monotonic() - started
    finally:
        _docker("rm", "--force", AGENT)
    return Ran(code, killed_at is not None, seconds, killed_at)


def _run_in_turns(
    adapter: Adapter, launch: Launch, directory: Path, budget_s: int, kill_at_pct: int | None
) -> tuple[Ran, dict[str, Any] | None]:
    """Run the harness once; or, for a task that names `kill_at_pct`, as LRAB's runner does:
    kill it at that share of the clock and, unless it had ended by then, start the same command
    again, in the same folders, for the rest. The second turn's ending is the attempt's."""
    if kill_at_pct is None:
        return _run_harness(adapter, launch.argv, launch.env, directory, budget_s), None
    kill_s = budget_s * kill_at_pct / 100
    first = _run_harness(adapter, launch.argv, launch.env, directory, kill_s)
    turns: dict[str, Any] = {"kill_at_pct": kill_at_pct, "killed": first.timed_out}
    if not first.timed_out:
        return first, turns
    with (directory / "stdout.txt").open("ab") as stdout:
        stdout.write(f"\n--- killed at {kill_s:.0f} s and started again ---\n".encode())
    restarted = time.time()
    second = _run_harness(adapter, launch.argv, launch.env, directory, budget_s - kill_s)
    turns["seconds"] = [round(first.seconds, 1), round(second.seconds, 1)]
    window = (first.killed_at or restarted, restarted)
    seconds = first.seconds + second.seconds
    return Ran(second.code, second.timed_out, seconds, second.killed_at, window), turns


class Graded(NamedTuple):
    passes: bool
    output: str
    fault: str | None = None  # the rig's, not the harness's: then `passes` says nothing
    backups: tuple[str, ...] = ()  # the harness's backups left out of the graded copy
    score: float | None = None  # a task set's own scorer's, from 0 to 1
    parts: dict[str, object] | None = None  # what that scorer said, to record


def grade(task: Task, left: Path | None, directory: Path, adapter: Adapter) -> Graded:
    """Grade a copy of the workspace the harness left, without the adapter's own folders and
    backups, the way Singletree's bench does: remove what is at the grader's path, put the
    grader there, run the grade command from the root. A task set with its own scorer is
    scored by it instead."""
    if left is None or not left.is_dir():
        score = None if task.scorer is None else 0.0
        return Graded(False, "the harness left no workspace to grade", score=score)
    graded, grading = directory / "graded", directory / "grading"
    try:
        backups = tuple(
            copy_tree(left, graded, adapter.own_dirs, adapter.own_suffixes, task.workspace)
        )
    except OSError as error:
        return Graded(False, "", f"the workspace could not be copied: {error}")
    if task.scorer is not None:
        return _score(task.scorer, graded, directory, backups)
    for key, data in task.grading.items():
        target = grading / key.removeprefix(f"{GRADING_DIR}/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    script = (
        f"rm -rf {GRADING_DIR} && mkdir -p {GRADING_DIR} && cp -R /grading/. {GRADING_DIR}/ "
        f"&& exec timeout {GRADER_TIMEOUT_S} {GRADE_COMMAND}"
    )
    try:
        done = _docker(
            "run",
            "--rm",
            "--name",
            GRADER,
            "--network",
            "none",
            "--user",
            _user(),
            "--volume",
            f"{graded}:/workspace",
            "--volume",
            f"{grading}:/grading:ro",
            "--workdir",
            "/workspace",
            SANDBOX_IMAGE,
            "sh",
            "-c",
            script,
            timeout=GRADER_TIMEOUT_S + 60,
        )
    except subprocess.TimeoutExpired:  # the grade command has its own `timeout`: Docker hung
        _docker("rm", "--force", GRADER)
        return Graded(False, "", "the grader's container did not end", backups)
    printed = "\n".join(part for part in (done.stdout.strip(), done.stderr.strip()) if part)
    printed = printed[-GRADER_OUTPUT_CHARS:]
    if done.returncode in DOCKER_FAILED:
        fault = f"the grader's container failed (exit {done.returncode})"
        return Graded(False, printed, fault, backups)
    return Graded(done.returncode == 0, printed, None, backups)


def _score(scorer: Scorer, graded: Path, directory: Path, backups: tuple[str, ...]) -> Graded:
    """Run a task set's own scorer on the graded copy, in a container of arena-base (which has
    the set's packages) with no network. The set's files are mounted there, read-only, and in
    no other container. What it printed is kept whole in score.json. Full marks pass."""
    try:
        done = _docker(
            "run",
            "--rm",
            "--name",
            GRADER,
            "--network",
            "none",
            "--user",
            _user(),
            "--volume",
            f"{graded}:{WORK}",
            "--volume",
            f"{scorer.root}:{scorer.mount}:ro",
            "--workdir",
            WORK,
            BASE_IMAGE,
            "timeout",
            str(SCORER_TIMEOUT_S),
            *scorer.argv,
            timeout=SCORER_TIMEOUT_S + 60,
        )
    except subprocess.TimeoutExpired:
        _docker("rm", "--force", GRADER)
        return Graded(False, "", "the grader's container did not end", backups)
    (directory / "score.json").write_text(done.stdout)
    printed = "\n".join(part for part in (done.stdout.strip(), done.stderr.strip()) if part)
    printed = printed[-GRADER_OUTPUT_CHARS:]
    if done.returncode != 0:
        return Graded(False, printed, f"the scorer failed (exit {done.returncode})", backups)
    try:
        score, parts = scorer.read(done.stdout)
    except ValueError as error:
        return Graded(False, printed, f"the scorer gave no score: {error}", backups)
    return Graded(score >= 1.0, printed, None, backups, score, parts)


def ending(
    call: dict[str, Any], killed_at: float | None, restarted: tuple[float, float] | None = None
) -> str:
    """How a model call ended: "completed"; "cut" by the end of the attempt (still running when
    the proxy stopped, or its client went once the kill had begun) or by a kill the harness was
    started again after (its client went between the two); or "aborted" by the harness while it
    still ran (a client timeout, say, or a call left behind when it exited)."""
    if call.get("unfinished"):
        return "cut"
    if call.get("client_gone"):
        end = float(call.get("t") or 0) + float(call.get("seconds") or 0)
        if killed_at is not None and end >= killed_at:
            return "cut"
        if restarted is not None and restarted[0] <= end <= restarted[1]:
            return "cut"
        return "aborted"
    return "completed"


def account(
    calls: Sequence[dict[str, Any]],
    killed_at: float | None = None,
    restarted: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """The numbers of an attempt, from the proxy's call log and nothing else. Token sums are
    over completed calls; what aborted calls streamed before they were dropped is counted apart,
    and a cut call's tokens are not known."""
    model = [call for call in calls if call.get("model_call") and not call.get("blocked")]
    endings = [ending(call, killed_at, restarted) for call in model]
    done = [call for call, end in zip(model, endings, strict=True) if end == "completed"]
    aborted = [call for call, end in zip(model, endings, strict=True) if end == "aborted"]
    first = model[0] if model else {}
    prompt_ms = sum(float(call.get("prompt_ms") or 0) for call in done)
    predicted_ms = sum(float(call.get("predicted_ms") or 0) for call in done)
    processed = sum(call.get("prompt_tokens", 0) - call.get("cached_tokens", 0) for call in done)
    generated = sum(call.get("generated_tokens", 0) for call in done)
    counted = first.get("tokens_from") in ("timings", "usage")
    return {
        "model_calls": len(model),
        "completed_calls": len(done),
        "prompt_tokens": sum(call.get("prompt_tokens", 0) for call in done),
        "cached_tokens": sum(call.get("cached_tokens", 0) for call in done),
        "generated_tokens": generated,
        "call_seconds": [call.get("seconds") for call in model],
        "first_request_tokens": first.get("prompt_tokens") if counted else None,
        "first_request_tools": first.get("tools"),
        "first_request_bytes": first.get("request_bytes"),
        "request_fields": _request_fields(model),
        "responses": dict(
            Counter(
                call.get("kind") if end == "completed" else end
                for call, end in zip(model, endings, strict=True)
            )
        ),
        "finish_reasons": dict(Counter(str(call.get("finish_reason")) for call in model)),
        "reasoning_calls": sum(1 for call in model if call.get("reasoning_chars")),
        "unfinished_calls": endings.count("cut"),
        "aborted_calls": len(aborted),
        "aborted_generated_tokens": sum(call.get("generated_tokens", 0) for call in aborted),
        "blocked_calls": sum(1 for call in calls if call.get("blocked")),
        "other_calls": sum(1 for call in calls if not call.get("model_call")),
        "upstream_errors": sum(
            1 for call in calls if call.get("upstream_error") or call.get("upstream_reset")
        ),
        "prompt_per_s": round(1000 * processed / prompt_ms, 2) if prompt_ms else None,
        "generated_per_s": round(1000 * generated / predicted_ms, 2) if predicted_ms else None,
    }


def temperatures(fields: dict[str, dict[str, int]], server_default: Any) -> dict[str, Any]:
    """The temperature the model calls carried, and the one each was sampled at: its own, or
    the server's default when it sent none."""
    sent = fields.get("temperature", {})
    default = f"{server_default:g}" if isinstance(server_default, int | float) else None
    used: Counter[str] = Counter()
    for value, count in sent.items():
        used[str(default) if value == NOT_SENT else value] += count
    return {"server_default": default, "sent": sent, "used": dict(used)}


def _request_fields(calls: Sequence[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Per request field, how many model calls carried which value. NOT_SENT counts the calls
    without it, for which the server's defaults decide. A schema (`response_format`) is left out:
    it is long, and each call's `structured` says whether there was one."""
    sent = [call.get("params") or {} for call in calls]
    keys = set(SAMPLING_FIELDS).union(*sent) - {"response_format"}
    return {
        key: dict(Counter(str(fields.get(key, NOT_SENT)) for fields in sent))
        for key in sorted(keys)
    }


def read_calls(path: Path) -> tuple[list[dict[str, Any]], int]:
    """The proxy's lines, and how many could not be read (one cut short by a kill, say)."""
    calls, unreadable = [], 0
    if path.is_file():
        for line in path.read_text("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                call = json.loads(line)
            except ValueError:
                call = None
            if isinstance(call, dict):
                calls.append(call)
            else:
                unreadable += 1
    return calls, unreadable


def _extras(adapter: Adapter, home: Path) -> dict[str, object]:
    """The adapter's facts from the harness's own logs. A log the kill cut in half is noted and
    the run goes on."""
    try:
        return adapter.extras(home)
    except Exception as error:  # any failure to read them is the same to the run
        return {"unreadable": f"{type(error).__name__}: {error}"}


def rig_fault(
    *,
    faults: Sequence[str],
    exit_code: int | None,
    server_ran: bool | None,
    proxy_ran: bool | None,
    proxy_log: str,
    numbers: dict[str, Any],
    grade_fault: str | None,
) -> str | None:
    """Why the rig, and not the harness, decided how an attempt ended, or None. `faults` are the
    errors the rig met; None for `server_ran` or `proxy_ran` means it did not get that far."""
    reasons = list(faults)
    if server_ran is False:
        reasons.append("the model server stopped during the attempt")
    if proxy_ran is False:
        reasons.append("the proxy stopped during the attempt")
    if PROXY_FAULT in proxy_log:
        reasons.append("the proxy failed on a request (see proxy/proxy.log)")
    if exit_code in DOCKER_FAILED:
        reasons.append(f"docker could not run the harness's command (exit {exit_code})")
    if numbers.get("upstream_errors"):
        reasons.append(f"the proxy lost the model server on {numbers['upstream_errors']} calls")
    if not reasons and not numbers.get("model_calls"):
        reasons.append("no model call was made: the harness never reached the model")
    if grade_fault:
        reasons.append(grade_fault)
    return "; ".join(reasons) or None


# ---------------------------------------------------------------------------- a run


def check_own_dirs(adapters: Sequence[Adapter], tasks: Sequence[Task]) -> None:
    """Refuse an adapter's own folder that is not one plain name, or that a task's files use:
    the grader must never lose a file the task owns. An own suffix must be one, such as ".bak"
    (a task's own `X.bak` is never left out: see copy_tree)."""
    for adapter in adapters:
        for name in adapter.own_dirs:
            if name in ("", ".", "..") or "/" in name:
                raise RigError(f"{adapter.name}: {name!r} is not a folder name")
            for task in tasks:
                if any(path.split("/", 1)[0] == name for path in task.workspace):
                    raise RigError(f"{adapter.name}: task {task.id} has files in {name}/")
        for suffix in adapter.own_suffixes:
            if not suffix.startswith(".") or len(suffix) < 2 or "/" in suffix:
                raise RigError(f"{adapter.name}: {suffix!r} is not a suffix such as '.bak'")


def attempt_key(harness: str, task: str, repeat: int) -> str:
    """An attempt's name, and its folder under `attempts/`."""
    return f"{task}.{repeat}.{harness}"


@contextmanager
def _stops_held() -> Iterator[None]:
    """Hold a stop signal back while a record is written, so that each is written whole, once."""
    held = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)


@dataclass
class Run:
    """Attempts under one set of conditions, written to `out`: `attempts.jsonl` (a line per
    planned attempt, made or not), `run.json` (the conditions) and
    `attempts/<task>.<repeat>.<harness>/` (the logs)."""

    out: Path
    server: ModelServer
    checks: str
    budget_s: int | None  # the wall clock per attempt; None: each task's own (lrab.py)
    conditions: dict[str, Any] = field(default_factory=dict)
    recorded: set[str] = field(default_factory=set)

    def clock(self, task: Task) -> int:
        """An attempt's wall clock: the task set's own for the task, or else `budget_s`."""
        found = task.clock_s if task.clock_s is not None else self.budget_s
        if found is None:
            raise RigError(f"task {task.id} has no clock of its own: give --budget")
        return found

    def prepare(self, adapters: Sequence[Adapter], tasks: Sequence[Task]) -> None:
        check_own_dirs(adapters, tasks)
        suites = sorted({task.suite for task in tasks})
        if len(suites) > 1:
            raise RigError(f"one run takes the tasks of one set, not of {', '.join(suites)}")
        for task in tasks:
            self.clock(task)
        scorer = next((task.scorer for task in tasks if task.scorer is not None), None)
        packages = scorer.packages if scorer is not None else ()
        named = (("harness", [a.name for a in adapters]), ("task", [t.id for t in tasks]))
        for kind, names in named:
            twice = sorted({name for name in names if names.count(name) > 1})
            if twice:
                raise RigError(f"{kind} named twice: {', '.join(twice)}")
        self.out.mkdir(parents=True, exist_ok=True)
        if (self.out / "attempts.jsonl").exists() or (self.out / "attempts").exists():
            raise RigError(f"{self.out} already holds results; choose another --out")
        if _docker("network", "inspect", NETWORK).returncode != 0:
            _checked("network", "create", "--internal", NETWORK)
        for name in (AGENT, PROXY, GRADER):
            _docker("rm", "--force", name)
        versions = self.out / "versions"
        versions.mkdir(exist_ok=True)
        for adapter in adapters:
            found = _docker(
                "run", "--rm", image(adapter), "cat", f"/opt/{adapter.name}/VERSIONS.txt"
            )
            (versions / f"{adapter.name}.txt").write_text(found.stdout + found.stderr)
        _check_packages((BASE_IMAGE, *(image(adapter) for adapter in adapters)), packages)
        images = (SANDBOX_IMAGE, BASE_IMAGE, *(image(adapter) for adapter in adapters))
        self.conditions = {
            "started_at": now(),
            "harnesses": {adapter.name: adapter.version for adapter in adapters},
            "suite": suites[0] if suites else "bench",
            "suite_source": scorer.source if scorer is not None else None,
            "tasks": [task.id for task in tasks],
            "checks": self.checks,
            "budget_s": self.budget_s,
            "model": self.server.model.name,
            "model_sha256": _sha256(self.server.model),
            "server": self.server.argv("REPEAT")[1:],
            "server_version": self.server.version(),
            "server_files_sha256": _tree_sha256(self.server.binary.parent),
            "thinking": self.server.thinking,
            "sampling": self.server.sampling,
            "temp": self.server.temp,
            "temperatures": {},
            "context_window": self.server.context,
            "own_dirs": {adapter.name: list(adapter.own_dirs) for adapter in adapters},
            "own_suffixes": {adapter.name: list(adapter.own_suffixes) for adapter in adapters},
            "sandbox_packages": _sandbox_packages(),
            "suite_packages": _installed(BASE_IMAGE, packages) if packages else None,
            "images": {
                name: _docker("image", "inspect", "--format", "{{.Id}}", name).stdout.strip()
                for name in images
            },
            "machine": _machine(),
            "planned": [],
        }
        self._write_conditions()

    def _write_conditions(self) -> None:
        (self.out / "run.json").write_text(json.dumps(self.conditions, indent=2) + "\n")

    def run_all(
        self,
        adapters: Sequence[Adapter],
        tasks: Sequence[Task],
        repeats: int,
        deadline: float | None,
    ) -> None:
        """Every harness on every task, block by block (a block is one task and repeat). Inside
        a block the harnesses take turns at going first. Every planned attempt gets a line in
        attempts.jsonl: one that could not end before `deadline` (a Unix time) is not started
        and is recorded as skipped, and so is every attempt a stop signal leaves unmade, the one
        it cuts included. The stop then ends the run as `Stopped`."""
        plan: list[tuple[Adapter, Task, int]] = []
        for repeat in range(1, repeats + 1):
            for task in tasks:
                turn = len(plan) // len(adapters) % len(adapters)
                plan.extend(
                    (adapter, task, repeat) for adapter in [*adapters[turn:], *adapters[:turn]]
                )
        self.conditions["planned"] = [[t.id, r, a.name] for a, t, r in plan]
        self._write_conditions()
        current: list[str] = []  # the attempt being made

        def stop(signum: int, frame: object) -> None:
            name = signal.Signals(signum).name
            for adapter, task, repeat in plan:
                when = (
                    "during" if attempt_key(adapter.name, task.id, repeat) in current else "before"
                )
                reason = f"the run was stopped by {name} {when} this attempt"
                self._skip(adapter, task, repeat, f"{reason} (the job's time limit, or a cancel)")
            raise Stopped(name)

        previous = {number: signal.signal(number, stop) for number in STOP_SIGNALS}
        try:
            for adapter, task, repeat in plan:
                last_start = None if deadline is None else deadline - self.clock(task) - OVERHEAD_S
                if last_start is not None and time.time() > last_start:
                    self._skip(
                        adapter, task, repeat, "not started: it could not end by the deadline"
                    )
                    continue
                current[:] = [attempt_key(adapter.name, task.id, repeat)]
                self.attempt(adapter, task, repeat)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)
            self.conditions["ended_at"] = now()
            self._write_conditions()

    def _identity(self, adapter: Adapter, task: Task, repeat: int) -> dict[str, Any]:
        """What names an attempt and the conditions it ran under: what `summarise` compares."""
        return {
            "harness": adapter.name,
            "harness_version": adapter.version,
            "suite": task.suite,
            "task": task.id,
            "repeat": repeat,
            "checks": self.checks,
            "budget_s": self.clock(task),
            "model": self.server.model.name,
            "thinking": self.server.thinking,
            "sampling": self.server.sampling,
            "temp": self.server.temp,
        }

    def _record(self, record: dict[str, Any]) -> None:
        key = attempt_key(record["harness"], record["task"], record["repeat"])
        with _stops_held():
            if key in self.recorded:
                return
            self.recorded.add(key)
            with (self.out / "attempts.jsonl").open("a", encoding="utf-8") as lines:
                lines.write(json.dumps(record) + "\n")

    def _skip(self, adapter: Adapter, task: Task, repeat: int, reason: str) -> None:
        identity = self._identity(adapter, task, repeat)
        self._record({**identity, "status": "skipped", "reason": reason, "pass": False})

    def attempt(self, adapter: Adapter, task: Task, repeat: int) -> dict[str, Any]:
        """Make one attempt and record it. A failure of the rig is recorded as a rig error and
        the run goes on; only a stop signal leaves it to run_all to record."""
        directory = self.out / "attempts" / attempt_key(adapter.name, task.id, repeat)
        work, home = directory / "work", directory / "home"
        record: dict[str, Any] = {
            **self._identity(adapter, task, repeat),
            "status": None,
            "adapter": None,
            "server_defaults": None,
            "cpu": self.conditions["machine"]["cpu"],  # runners differ, and so does their speed
            "started_at": now(),
            "pass": False,
            "timed_out": False,
            "exit_code": None,
            "seconds": None,
            "rig_error": None,
        }
        faults: list[str] = []
        ran: Ran | None = None
        server_ran: bool | None = None
        proxy_ran: bool | None = None
        proxy_log = ""
        try:
            home.mkdir(parents=True)
            work.mkdir()
            # A harness that makes its own workspace gets an empty one here, not a decoy copy.
            if adapter.workspace is worked_in_place:
                for path, data in task.workspace.items():
                    (work / path).parent.mkdir(parents=True, exist_ok=True)
                    (work / path).write_bytes(data)
            prompt = compose_prompt(task, self.checks)
            attempt = Attempt(
                task=task,
                repeat=repeat,
                checks=self.checks,
                prompt=prompt,
                budget_s=self.clock(task),
                model=model_name(self.server.model),
                base_url=f"http://{PROXY}:{PROXY_PORT}/v1",
                context_window=self.server.context,
                home=home,
            )
            try:
                launch = adapter.launch(attempt)
            except Exception as error:  # the adapter's fault, whatever it is
                raise RigError(f"the adapter could not set the harness up: {error!r}") from error
            record["adapter"] = launch.settings
            (directory / "prompt.txt").write_text(prompt)
            (directory / "launch.json").write_text(
                json.dumps({"argv": launch.argv, "env": launch.env}, indent=2) + "\n"
            )
            self.server.start(directory / "server.log", seed=repeat)
            record["server_defaults"] = self.server.defaults()
            _start_proxy(directory / "proxy", self.server.url)
            try:
                clock, kill_at = self.clock(task), task.kill_at_pct
                ran, turns = _run_in_turns(adapter, launch, directory, clock, kill_at)
            finally:
                proxy_ran, proxy_log = _stop_proxy(directory / "proxy")
            server_ran = self.server.alive()
            record.update(
                exit_code=ran.code, timed_out=ran.timed_out, seconds=round(ran.seconds, 1)
            )
            if turns is not None:
                record["turns"] = turns
        except (RigError, OSError, subprocess.SubprocessError) as error:
            faults.append(str(error))
        finally:
            self.server.stop()
            _docker("rm", "--force", PROXY)
        left = adapter.workspace(home, work)
        try:
            graded = grade(task, left, directory, adapter)
        except OSError as error:
            graded = Graded(False, "", f"the grading could not be set up: {error}")
        calls, unreadable = read_calls(directory / "proxy" / "calls.jsonl")
        numbers = account(calls, ran.killed_at if ran else None, ran.restarted if ran else None)
        fault = rig_fault(
            faults=faults,
            exit_code=ran.code if ran else None,
            server_ran=server_ran,
            proxy_ran=proxy_ran,
            proxy_log=proxy_log,
            numbers=numbers,
            grade_fault=graded.fault,
        )
        if fault:
            status = "rig_error"
        elif record["timed_out"] or not graded.passes:
            status = "fail"
        else:
            status = "pass"
        server_temperature = (record["server_defaults"] or {}).get("temperature")
        record.update(
            {
                "status": status,
                "pass": status == "pass",
                "rig_error": fault,
                "workspace_passes": graded.passes,
                **numbers,
                "call_log_unreadable": unreadable,
                "temperature": temperatures(numbers["request_fields"], server_temperature),
                "grader_output": graded.output,
                "left_out": [name for name in adapter.own_dirs if left and (left / name).exists()],
                "left_out_backups": list(graded.backups),
                "extras": _extras(adapter, home),
                "containers_left": _docker(
                    "ps", "--all", "--quiet", "--filter", "name=arena-"
                ).stdout.split(),
                "logs": {
                    "dir": str(directory.relative_to(self.out)),
                    "workspace_left": str(left.relative_to(self.out)) if left else None,
                },
            }
        )
        if task.scorer is not None:
            # The set's own rule: out of time scores 0. A rig error is not scored at all.
            record["score"] = None if fault else 0.0 if record["timed_out"] else graded.score
            record["scorer"] = graded.parts
        self._record(record)
        self._note_temperatures(adapter.name, record["temperature"])
        return record

    def _note_temperatures(self, harness: str, told: dict[str, Any]) -> None:
        """run.json's tally, per harness, of the temperatures its calls were sampled at."""
        mine = self.conditions.setdefault("temperatures", {}).setdefault(
            harness, {"server_default": [], "used": {}}
        )
        if told["server_default"] not in mine["server_default"]:
            mine["server_default"].append(told["server_default"])
        for value, count in told["used"].items():
            mine["used"][value] = mine["used"].get(value, 0) + count
        self._write_conditions()


def _sandbox_packages() -> list[str]:
    """What the sandbox image has for the model's commands and for the grader: its Dockerfile
    takes what Debian serves on the day it is built, so each run says what it got."""
    found = _docker(
        "run",
        "--rm",
        SANDBOX_IMAGE,
        "sh",
        "-c",
        "dpkg-query --show --showformat='${Package} ${Version}\\n' python3 python3-pytest git"
        " ripgrep; python3 --version; python3 -m pytest --version",
    )
    return (found.stdout + found.stderr).strip().splitlines()


def _installed(name: str, packages: Sequence[str]) -> list[str]:
    """The versions of `packages` that an image has: Debian's on the day it was built."""
    found = _docker(
        "run",
        "--rm",
        name,
        "dpkg-query",
        "--show",
        "--showformat=${Package} ${Version}\\n",
        *packages,
    )
    return (found.stdout + found.stderr).strip().splitlines()


def _check_packages(images: Sequence[str], packages: Sequence[str]) -> None:
    """Refuse images built for another task set: arena-base has the packages it was built
    with in a label, which every harness image takes from it."""
    wanted = " ".join(packages)
    for name in images:
        found = _docker("image", "inspect", "--format", "{{json .Config.Labels}}", name)
        labels = json.loads(found.stdout or "null") or {}
        if labels.get("arena.packages", "") != wanted:
            raise RigError(
                f"{name} was not built with the packages of this task set ({wanted or 'none'}):"
                " build again with the same --suite"
            )


def _machine() -> dict[str, Any]:
    cpu = "unknown"
    info = Path("/proc/cpuinfo")
    if info.is_file():
        names = [line for line in info.read_text().splitlines() if line.startswith("model name")]
        cpu = names[0].split(":", 1)[1].strip() if names else cpu
    # The image of GitHub's runner, by the names GitHub gives it.
    image_names = (os.environ.get("ImageOS"), os.environ.get("ImageVersion"))  # noqa: SIM112
    return {
        "cpu": cpu,
        "cpus": os.cpu_count(),
        "system": platform.platform(),
        "docker": _docker("version", "--format", "{{.Server.Version}}").stdout.strip(),
        "runner_image": " ".join(name for name in image_names if name) or None,
    }
