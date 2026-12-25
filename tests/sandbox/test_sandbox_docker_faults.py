"""The `docker` driver when the docker command fails. No daemon is needed: the command is faked."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree.config import SandboxConfig
from singletree.protocols import SandboxUnavailable
from singletree.sandbox import docker as docker_driver
from singletree.sandbox.docker import DockerSandboxProvider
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
