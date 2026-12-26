"""The `docker` driver when the docker command fails, and its limit on running containers.
No daemon is needed: the command is faked."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sandbox_support import FakeClock, eventually

from singletree.config import SandboxConfig
from singletree.logs import request_id
from singletree.protocols import SandboxBusy, SandboxUnavailable
from singletree.sandbox import docker as docker_driver
from singletree.sandbox.docker import DockerSandbox, DockerSandboxProvider
from singletree.sandbox.subproc import Completed


def ok(stdout: str = "") -> Completed:
    return Completed(returncode=0, stdout=stdout.encode(), stderr=b"", overflowed=False)


def failed(stderr: str, stdout: str = "") -> Completed:
    return Completed(returncode=1, stdout=stdout.encode(), stderr=stderr.encode(), overflowed=False)


class FakeDocker:
    """Answers each docker subcommand with a prepared result and records what was run."""

    def __init__(self, answers: dict[str, Completed]) -> None:
        self._answers = answers
        self.ran: list[tuple[str, ...]] = []

    async def __call__(self, *args: str) -> Completed:
        self.ran.append(args)
        return self._answers.get(args[0], ok())

    def subcommands(self) -> list[str]:
        return [args[0] for args in self.ran]


@pytest.fixture
async def provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[DockerSandboxProvider]:
    """Asks for `monkeypatch` so that the fake command is still in place when this closes."""
    provider = DockerSandboxProvider(SandboxConfig(root=tmp_path / "workspaces", idle_stop_s=600))
    yield provider
    await provider.close()


def use(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Completed]) -> FakeDocker:
    fake = FakeDocker(answers)
    monkeypatch.setattr(docker_driver, "_docker", fake)
    return fake


async def test_a_daemon_that_cannot_inspect_is_a_failure_not_nothing_to_stop(
    provider: DockerSandboxProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = use(
        monkeypatch,
        {"ps": ok("st-ses_1\n"), "inspect": failed("Cannot connect to the Docker daemon")},
    )

    with pytest.raises(SandboxUnavailable, match=r"inspect .*Cannot connect to the Docker daemon"):
        await provider.stop_idle()

    assert docker.subcommands() == ["ps", "inspect"]


async def test_idle_containers_are_still_stopped_when_one_was_removed_meanwhile(
    provider: DockerSandboxProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = use(
        monkeypatch,
        {
            "ps": ok("st-ses_1\nst-ses_2\n"),
            "inspect": failed("Error: No such container: st-ses_2", stdout="/st-ses_1 0\n"),
        },
    )

    await provider.stop_idle()

    assert docker.ran[-1] == ("stop", "-t", "1", "st-ses_1")


async def test_an_outdated_container_that_cannot_be_removed_fails_with_dockers_reason(
    provider: DockerSandboxProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = use(
        monkeypatch,
        {"inspect": ok("true some-other-spec\n"), "rm": failed("permission denied")},
    )
    sandbox = await provider.get("ses_1", "tenant_1")

    with pytest.raises(SandboxUnavailable, match=r"remove the outdated .*permission denied"):
        await sandbox.stat("a.txt")

    assert docker.subcommands() == ["inspect", "rm"]


async def test_the_running_count_is_the_daemons_and_a_daemon_that_is_down_is_a_failure(
    provider: DockerSandboxProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, {"ps": ok("st-ses_1\nst-ses_2\nst-!not-ours\n")})
    assert await provider.running() == 2

    use(monkeypatch, {"ps": failed("Cannot connect to the Docker daemon")})
    with pytest.raises(SandboxUnavailable, match="Cannot connect to the Docker daemon"):
        await provider.running()


async def test_the_task_that_stops_idle_containers_is_not_part_of_the_request_that_started_it(
    provider: DockerSandboxProvider,
) -> None:
    """It runs for as long as the server does, and its log lines must not name that request."""
    token = request_id.set("req_1")
    try:
        await provider.get("ses_1", "tenant_1")
    finally:
        request_id.reset(token)

    assert provider._reaper is not None
    assert provider._reaper.get_context().get(request_id) is None


# ---------------------------------------------------------------------------- running at once


class FakeDaemon:
    """A docker command that keeps its containers in a dict: as much of `inspect`, `run`,
    `start`, `ps` and `stop` as a container's life takes."""

    def __init__(self) -> None:
        self.up: dict[str, bool] = {}  # every container there is, and whether it runs
        self.specs: dict[str, str] = {}
        self.commands: Counter[str] = Counter()  # commands running in a container, as reported
        self.stopped: list[str] = []
        self.most_up = 0

    async def __call__(self, *args: str) -> Completed:
        match args:
            case ("inspect", "--format", template, name) if "State.Running" in template:
                if name not in self.up:
                    return failed(f"Error: No such object: {name}")
                return ok(f"{str(self.up[name]).lower()} {self.specs[name]}\n")
            case ("inspect", "--format", _, *names):
                return ok("".join(f"/{name} {self.commands[name]}\n" for name in names))
            case ("run", *options):
                name = options[options.index("--name") + 1]
                await asyncio.sleep(0)  # a real daemon takes its time, and others get a turn
                spec = next(o for o in options if o.startswith("singletree.spec="))
                self.specs[name] = spec.partition("=")[2]
                self._start(name)
            case ("start", name):
                self._start(name)
            case ("ps", *_):
                return ok("".join(f"{name}\n" for name, up in self.up.items() if up))
            case ("stop", "-t", _, *names):
                self.stopped += names
                self.up.update(dict.fromkeys(names, False))
        return ok()

    def running(self) -> list[str]:
        return sorted(name for name, up in self.up.items() if up)

    def _start(self, name: str) -> None:
        self.up[name] = True
        self.most_up = max(self.most_up, len(self.running()))


class Limited:
    """A provider with a limit on running containers, on a fake daemon. A guest run answers
    at once, unless the test holds the session's guests back for a while."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, max_running: int) -> None:
        self.clock = FakeClock()
        self.daemon = FakeDaemon()
        self._holds = root.parent / "holds"
        self._holds.mkdir()
        waiting = f"while [ -e {self._holds}/$0 ]; do sleep 0.01; done"
        answer = """echo '{"ok": true, "entry": null}'"""
        monkeypatch.setattr(docker_driver, "_docker", self.daemon)
        monkeypatch.setattr(
            DockerSandbox,
            "_argv",
            lambda sandbox: ("sh", "-c", f"{waiting}; {answer}", sandbox.name),
        )
        config = SandboxConfig(root=root, idle_stop_s=600, max_running=max_running)
        self.provider = DockerSandboxProvider(config, clock=self.clock)

    async def use(self, session_id: str) -> None:
        """One file operation in the session's sandbox, ten seconds after the one before."""
        self.clock.advance(10)
        await (await self.provider.get(session_id, "tenant_1")).stat("a.txt")

    async def use_for_a_while(self, session_id: str) -> asyncio.Task[None]:
        """Start a guest run in the session's sandbox that lasts until `let_go`."""
        name = f"st-{session_id}"
        (self._holds / name).touch()
        task = asyncio.create_task(self.use(session_id))
        await eventually(lambda: self.daemon.up.get(name, False))
        return task

    def let_go(self) -> None:
        for hold in self._holds.iterdir():
            hold.unlink()

    async def close(self) -> None:
        self.let_go()
        await self.provider.close()


@pytest.fixture
async def limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Limited]:
    limited = Limited(tmp_path / "workspaces", monkeypatch, max_running=2)
    yield limited
    await limited.close()


async def test_at_the_limit_the_container_unused_longest_makes_way(limited: Limited) -> None:
    await limited.use("ses_1")
    await limited.use("ses_2")
    await limited.use("ses_1")
    assert limited.daemon.stopped == []

    await limited.use("ses_3")
    assert limited.daemon.running() == ["st-ses_1", "st-ses_3"]

    await limited.use("ses_2")  # stopped, not gone: it is started again, and needs room too
    assert limited.daemon.running() == ["st-ses_2", "st-ses_3"]
    assert limited.daemon.stopped == ["st-ses_2", "st-ses_1"]
    assert limited.daemon.most_up == 2


async def test_a_container_no_process_ever_marked_as_used_is_the_first_to_go(
    limited: Limited,
) -> None:
    """One left running by a server that crashed before it could say when it used it."""
    limited.daemon.up["st-ses_left"] = True
    await limited.use("ses_1")

    await limited.use("ses_2")

    assert limited.daemon.stopped == ["st-ses_left"]


async def test_a_container_in_which_a_command_runs_is_not_stopped_for_room(
    limited: Limited,
) -> None:
    await limited.use("ses_1")
    await limited.use("ses_2")
    limited.daemon.commands["st-ses_1"] = 1  # as the daemon reports another process's command

    await limited.use("ses_3")

    assert limited.daemon.stopped == ["st-ses_2"]


async def test_when_every_container_is_in_use_another_session_is_told_to_come_back(
    limited: Limited,
) -> None:
    ours = await limited.use_for_a_while("ses_1")
    await limited.use("ses_2")
    limited.daemon.commands["st-ses_2"] = 1
    waiting = await limited.provider.get("ses_3", "tenant_1")

    with pytest.raises(SandboxBusy, match="in use"):
        await waiting.stat("a.txt")

    assert limited.daemon.stopped == []
    assert limited.daemon.running() == ["st-ses_1", "st-ses_2"]

    limited.daemon.commands["st-ses_2"] = 0
    await waiting.stat("a.txt")
    assert limited.daemon.stopped == ["st-ses_2"]
    limited.let_go()
    await ours


async def test_containers_started_in_the_same_moment_do_not_share_the_last_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limited = Limited(tmp_path / "workspaces", monkeypatch, max_running=1)

    outcomes = await asyncio.gather(
        limited.use("ses_1"), limited.use("ses_2"), return_exceptions=True
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == ["NoneType", "SandboxBusy"]
    assert limited.daemon.most_up == 1
    await limited.close()


async def test_the_self_test_container_is_started_whatever_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limited = Limited(tmp_path / "workspaces", monkeypatch, max_running=1)
    await limited.use("ses_1")
    probe = DockerSandbox(SandboxConfig(root=tmp_path), "st-selftest-1", tmp_path, (), lambda: None)

    await probe.stat("a.txt")

    assert limited.daemon.running() == ["st-selftest-1", "st-ses_1"]
    assert limited.daemon.stopped == []
    await limited.close()


async def test_a_container_that_another_process_is_removing_counts_as_removed_once_it_is_gone(
    provider: DockerSandboxProvider, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two processes delete one session. Docker refuses the second while the first is at it."""
    answers = [
        failed("Error response from daemon: removal of container st-ses_1 is already in progress"),
        failed("Error response from daemon: No such container: st-ses_1"),
    ]

    async def docker(*args: str) -> Completed:
        return answers.pop(0) if args[0] == "rm" else ok()

    monkeypatch.setattr(docker_driver, "_docker", docker)
    await provider.get("ses_1", "tenant_1")

    await provider.destroy("ses_1")

    assert answers == []
    assert not (tmp_path / "workspaces" / "ses_1").exists()


async def test_a_container_that_is_just_being_created_is_removed_too_and_not_made_again(
    provider: DockerSandboxProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daemon goes on creating it when the call that asked for it is cancelled."""
    asked: list[str] = []
    creating = asyncio.Event()

    async def docker(*args: str) -> Completed:
        asked.append(args[0])
        if args[0] == "inspect":
            return failed("Error: No such object: st-ses_1")
        if args[0] == "run":
            await creating.wait()
            asked.append("created")
        return ok()

    monkeypatch.setattr(docker_driver, "_docker", docker)
    sandbox = await provider.get("ses_1", "tenant_1")
    look = asyncio.create_task(sandbox.stat("a.txt"))
    await eventually(lambda: "run" in asked)
    look.cancel()
    with pytest.raises(asyncio.CancelledError):
        await look

    removal = asyncio.create_task(provider.destroy("ses_1"))
    await asyncio.sleep(0.01)
    assert "rm" not in asked
    creating.set()
    await removal

    assert asked[-2:] == ["created", "rm"]
    with pytest.raises(SandboxUnavailable, match="has been removed"):
        await sandbox.stat("a.txt")
    assert asked[-1] == "rm"
