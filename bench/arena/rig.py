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
import subprocess
import time
import urllib.request
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .core import (
    GRADE_COMMAND,
    GRADING_DIR,
    HOME,
    WORK,
    Adapter,
    Attempt,
    Task,
    compose_prompt,
    worked_in_place,
)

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
GRADER_OUTPUT_CHARS = 2000
OVERHEAD_S = 120.0  # model server start and grading, on top of an attempt's budget
# The server's default sampling is what Singletree sends: temperature 0.2 and a seed per repeat
# (the repeat number). A harness that sends neither gets the same; one that sends its own keeps it.
TEMPERATURE = 0.2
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


def copy_tree(source: Path, target: Path, leave_out: Collection[str] = ()) -> None:
    """Copy directories, regular files and symbolic links (as links), but not the names in
    `leave_out` at the top. Anything else, such as a named pipe an agent left, is skipped: a
    plain copy would block on it."""
    for directory, dirnames, filenames in os.walk(source):
        here = Path(directory)
        if here == source:
            dirnames[:] = [name for name in dirnames if name not in leave_out]
            filenames = [name for name in filenames if name not in leave_out]
        there = target / here.relative_to(source)
        there.mkdir(parents=True, exist_ok=True)
        for name in [*dirnames, *filenames]:
            path = here / name
            if path.is_symlink():
                (there / name).symlink_to(os.readlink(path))
            elif path.is_file():
                shutil.copy2(path, there / name)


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
    sha256. Returns the paths of `llama-server` and of the model file."""
    archive = _download(LLAMA, cache)
    unpacked = cache / f"llama-{LLAMA_BUILD}"
    if not unpacked.is_dir():
        staging = cache / f"llama-{LLAMA_BUILD}.part"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        subprocess.run(["tar", "-xzf", str(archive), "-C", str(staging)], check=True)
        staging.rename(unpacked)
    servers = sorted(path for path in unpacked.rglob("llama-server") if path.is_file())
    if not servers:
        raise RigError(f"{archive.name} holds no llama-server")
    return servers[0], _download(MODELS[model], cache)


def build(adapters: Sequence[Adapter]) -> None:
    """Build arena-base on the sandbox image (which must exist), then each harness's image on
    arena-base. Output goes to this process's stdout and stderr."""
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
    process: subprocess.Popen[bytes] | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{SERVER_PORT}"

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
            str(CONTEXT_WINDOW),
            "--parallel",
            "1",
            "--jinja",
            "-t",
            str(self.threads),
            "--temp",
            str(TEMPERATURE),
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


def _stop_proxy(directory: Path) -> None:
    """SIGTERM first: the proxy then records the calls still in flight as unfinished."""
    _docker("stop", "--time", "10", PROXY)
    logs = _docker("logs", PROXY)
    (directory / "proxy.log").write_text(logs.stdout + logs.stderr)
    _docker("rm", "--force", PROXY)


def _run_harness(
    adapter: Adapter, argv: Sequence[str], env: dict[str, str], directory: Path, budget_s: int
) -> tuple[int | None, bool, float]:
    """Run the harness's container until it exits or `budget_s` is up, then remove it, which
    ends every process in it. Returns the exit code, whether time ran out, and the seconds."""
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
    with (
        (directory / "stdout.txt").open("wb") as stdout,
        (directory / "stderr.txt").open("wb") as stderr,
    ):
        started = time.monotonic()
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
        timed_out = False
        try:
            code: int | None = process.wait(timeout=budget_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _docker("kill", AGENT)
            try:
                code = process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                code = None
        seconds = time.monotonic() - started
    _docker("rm", "--force", AGENT)
    return code, timed_out, seconds


def grade(
    task: Task, left: Path | None, directory: Path, leave_out: Collection[str] = ()
) -> tuple[bool, str]:
    """Grade a copy of the workspace the harness left, without the harness's own folders
    (`leave_out`), the way Singletree's bench does: remove what is at the grader's path, put the
    grader there, run the grade command from the root."""
    if left is None or not left.is_dir():
        return False, "the harness left no workspace to grade"
    graded, grading = directory / "graded", directory / "grading"
    try:
        copy_tree(left, graded, leave_out)
    except OSError as error:
        return False, f"the workspace could not be copied: {error}"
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
    except subprocess.TimeoutExpired:
        _docker("rm", "--force", GRADER)
        return False, "the grader did not end"
    printed = "\n".join(part for part in (done.stdout.strip(), done.stderr.strip()) if part)
    return done.returncode == 0, printed[-GRADER_OUTPUT_CHARS:]


def account(calls: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The numbers of an attempt, from the proxy's call log and nothing else."""
    model = [call for call in calls if call.get("model_call") and not call.get("blocked")]
    first = model[0] if model else {}
    prompt_ms = sum(float(call.get("prompt_ms") or 0) for call in model)
    predicted_ms = sum(float(call.get("predicted_ms") or 0) for call in model)
    processed = sum(call.get("prompt_tokens", 0) - call.get("cached_tokens", 0) for call in model)
    generated = sum(call.get("generated_tokens", 0) for call in model)
    return {
        "model_calls": len(model),
        "prompt_tokens": sum(call.get("prompt_tokens", 0) for call in model),
        "cached_tokens": sum(call.get("cached_tokens", 0) for call in model),
        "generated_tokens": generated,
        "call_seconds": [call.get("seconds") for call in model],
        "first_request_tokens": first.get("prompt_tokens") if first.get("tokens_from") else None,
        "first_request_tools": first.get("tools"),
        "first_request_bytes": first.get("request_bytes"),
        "request_fields": _request_fields(model),
        "responses": dict(Counter("cut" if _cut(call) else call.get("kind") for call in model)),
        "finish_reasons": dict(Counter(str(call.get("finish_reason")) for call in model)),
        "reasoning_calls": sum(1 for call in model if call.get("reasoning_chars")),
        "unfinished_calls": sum(1 for call in model if _cut(call)),
        "blocked_calls": sum(1 for call in calls if call.get("blocked")),
        "other_calls": sum(1 for call in calls if not call.get("model_call")),
        "prompt_per_s": round(1000 * processed / prompt_ms, 2) if prompt_ms else None,
        "generated_per_s": round(1000 * generated / predicted_ms, 2) if predicted_ms else None,
    }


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


def _cut(call: dict[str, Any]) -> bool:
    """Cut off by the end of the attempt: still running when the proxy stopped, or left by a
    harness that was killed while its answer streamed."""
    return bool(call.get("unfinished") or call.get("client_gone"))


def read_calls(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------- a run


def check_own_dirs(adapters: Sequence[Adapter], tasks: Sequence[Task]) -> None:
    """Refuse an adapter's own folder that is not one plain name, or that a task's files use:
    the grader must never lose a file the task owns."""
    for adapter in adapters:
        for name in adapter.own_dirs:
            if name in ("", ".", "..") or "/" in name:
                raise RigError(f"{adapter.name}: {name!r} is not a folder name")
            for task in tasks:
                if any(path.split("/", 1)[0] == name for path in task.workspace):
                    raise RigError(f"{adapter.name}: task {task.id} has files in {name}/")


@dataclass
class Run:
    """Attempts under one set of conditions, written to `out`: `attempts.jsonl` (a line per
    attempt), `run.json` (the conditions) and `attempts/<task>.<repeat>.<harness>/` (the logs)."""

    out: Path
    server: ModelServer
    checks: str
    budget_s: int
    conditions: dict[str, Any] = field(default_factory=dict)

    def prepare(self, adapters: Sequence[Adapter], tasks: Sequence[Task]) -> None:
        check_own_dirs(adapters, tasks)
        self.out.mkdir(parents=True, exist_ok=True)
        if (self.out / "attempts.jsonl").exists():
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
        self.conditions = {
            "started_at": now(),
            "harnesses": {adapter.name: adapter.version for adapter in adapters},
            "tasks": [task.id for task in tasks],
            "checks": self.checks,
            "budget_s": self.budget_s,
            "model": self.server.model.name,
            "model_sha256": _sha256(self.server.model),
            "server": self.server.argv("REPEAT")[1:],
            "server_version": self.server.version(),
            "thinking": self.server.thinking,
            "context_window": CONTEXT_WINDOW,
            "own_dirs": {adapter.name: list(adapter.own_dirs) for adapter in adapters},
            "machine": _machine(),
            "not_run": [],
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
        a block the harnesses take turns at going first. An attempt that could not end before
        `deadline` (a Unix time) is not started; run.json lists it."""
        last_start = None if deadline is None else deadline - self.budget_s - OVERHEAD_S
        block = 0
        for repeat in range(1, repeats + 1):
            for task in tasks:
                turn = block % len(adapters)
                block += 1
                for adapter in [*adapters[turn:], *adapters[:turn]]:
                    if last_start is not None and time.time() > last_start:
                        self.conditions["not_run"].append(f"{task.id}.{repeat}.{adapter.name}")
                        continue
                    self.attempt(adapter, task, repeat)
        self.conditions["ended_at"] = now()
        self._write_conditions()

    def attempt(self, adapter: Adapter, task: Task, repeat: int) -> dict[str, Any]:
        directory = self.out / "attempts" / f"{task.id}.{repeat}.{adapter.name}"
        work, home = directory / "work", directory / "home"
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
            budget_s=self.budget_s,
            model=model_name(self.server.model),
            base_url=f"http://{PROXY}:{PROXY_PORT}/v1",
            context_window=CONTEXT_WINDOW,
            home=home,
        )
        launch = adapter.launch(attempt)
        (directory / "prompt.txt").write_text(prompt)
        (directory / "launch.json").write_text(
            json.dumps({"argv": launch.argv, "env": launch.env}, indent=2) + "\n"
        )
        record: dict[str, Any] = {
            "harness": adapter.name,
            "harness_version": adapter.version,
            "adapter": launch.settings,
            "task": task.id,
            "repeat": repeat,
            "checks": self.checks,
            "budget_s": self.budget_s,
            "model": self.server.model.name,
            "thinking": self.server.thinking,
            "server_defaults": None,
            "cpu": self.conditions["machine"]["cpu"],  # runners differ, and so does their speed
            "started_at": now(),
            "pass": False,
            "timed_out": False,
            "exit_code": None,
            "seconds": None,
            "rig_error": None,
        }
        try:
            self.server.start(directory / "server.log", seed=repeat)
            record["server_defaults"] = self.server.defaults()
            _start_proxy(directory / "proxy", self.server.url)
            try:
                code, timed_out, seconds = _run_harness(
                    adapter, launch.argv, launch.env, directory, self.budget_s
                )
            finally:
                _stop_proxy(directory / "proxy")
            record.update(exit_code=code, timed_out=timed_out, seconds=round(seconds, 1))
            if not self.server.alive():
                record["rig_error"] = "the model server stopped during the attempt"
            elif code == 125:
                record["rig_error"] = "docker could not start the harness's container"
        except RigError as error:
            record["rig_error"] = str(error)
        finally:
            self.server.stop()
            _docker("rm", "--force", PROXY)
        left = adapter.workspace(home, work)
        passes, output = grade(task, left, directory, adapter.own_dirs)
        left_behind = _docker("ps", "--all", "--quiet", "--filter", "name=arena-").stdout.split()
        record.update(
            {
                "pass": passes and not record["timed_out"] and record["rig_error"] is None,
                "workspace_passes": passes,
                **account(read_calls(directory / "proxy" / "calls.jsonl")),
                "grader_output": output,
                "left_out": [name for name in adapter.own_dirs if left and (left / name).exists()],
                "extras": adapter.extras(home),
                "containers_left": left_behind,
                "logs": {
                    "dir": str(directory.relative_to(self.out)),
                    "workspace_left": str(left.relative_to(self.out)) if left else None,
                },
            }
        )
        with (self.out / "attempts.jsonl").open("a", encoding="utf-8") as lines:
            lines.write(json.dumps(record) + "\n")
        return record


def _machine() -> dict[str, Any]:
    cpu = "unknown"
    info = Path("/proc/cpuinfo")
    if info.is_file():
        names = [line for line in info.read_text().splitlines() if line.startswith("model name")]
        cpu = names[0].split(":", 1)[1].strip() if names else cpu
    return {"cpu": cpu, "cpus": os.cpu_count(), "system": platform.platform()}
