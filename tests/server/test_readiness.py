"""Readiness asks each part again after a few seconds, once for everyone who wants to know."""

from __future__ import annotations

import asyncio
import logging

import pytest

from singletree.config import EndpointConfig
from singletree.protocols import Capabilities, ModelError, SandboxUnavailable
from singletree.runtime import Runtime
from singletree.server import readiness
from singletree.server.readiness import Readiness
from singletree.testing import NullModelClient, StaticModels

from .fakes import FakeSandboxes
from .harness import make_runtime, models


class ModelServer(NullModelClient):
    """A model server that a test can take down, bring back or make hang."""

    def __init__(self) -> None:
        super().__init__(Capabilities())
        self.up = True
        self.hangs = False
        self.asked = 0

    async def check(self) -> None:
        self.asked += 1
        if self.hangs:
            await asyncio.Event().wait()
        if not self.up:
            raise ModelError("connection", "default is unreachable", retryable=True)


class Watched:
    """The readiness of a runtime with one model server, on a clock the test moves."""

    def __init__(self) -> None:
        self.now = 0.0
        self.model = ModelServer()
        self.runtime: Runtime = make_runtime(registry=models({"default": self.model}))
        self.readiness = Readiness(self.runtime, monotonic=lambda: self.now)

    async def not_ready(self) -> list[str]:
        """The parts that do not answer."""
        return [name for name, ok in (await self.readiness.checks()).items() if not ok]

    def metric(self, name: str, **labels: str) -> float | None:
        return self.runtime.metrics.registry.get_sample_value(name, labels)


async def test_a_model_server_that_dies_and_comes_back_is_noticed_both_times() -> None:
    watched = Watched()
    assert await watched.not_ready() == []
    assert watched.metric("singletree_ready", check="model:default") == 1

    watched.model.up = False
    watched.now += 5
    assert await watched.not_ready() == ["model:default"]
    assert watched.metric("singletree_ready", check="model:default") == 0
    assert watched.metric("singletree_ready", check="store") == 1

    watched.model.up = True
    watched.now += 5
    assert await watched.not_ready() == []


async def test_a_part_is_asked_once_in_five_seconds_however_many_want_to_know() -> None:
    watched = Watched()

    await asyncio.gather(*(watched.not_ready() for _ in range(10)))
    watched.now += 4.9
    await watched.not_ready()
    assert watched.model.asked == 1

    watched.now += 0.1
    await watched.not_ready()
    assert watched.model.asked == 2


async def test_a_part_that_hangs_is_given_up_on_and_asked_again_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(readiness, "_PATIENCE_S", 0.01)
    watched = Watched()
    watched.model.hangs = True
    assert await watched.not_ready() == ["model:default"]

    watched.model.hangs = False
    watched.now += 5
    assert await watched.not_ready() == []


async def test_a_docker_daemon_that_does_not_answer_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched = Watched()
    sandboxes = watched.runtime.sandboxes
    assert isinstance(sandboxes, FakeSandboxes)
    sandboxes.workspaces = {"ses_1": {}, "ses_2": {}}
    assert await watched.not_ready() == []
    assert watched.metric("singletree_sandboxes_running") == 2

    async def down() -> int:
        raise SandboxUnavailable("Cannot connect to the Docker daemon")

    monkeypatch.setattr(sandboxes, "running", down)
    watched.now += 5
    assert await watched.not_ready() == ["sandbox"]


@pytest.mark.parametrize(
    ("down", "enough"),
    [
        ((), True),
        (("large",), True),  # its runs turn to `small`
        (("large", "small"), True),  # and on to `spare`
        (("small", "spare"), False),  # `small` itself has nowhere left to turn
        (("large", "small", "spare"), False),
        (("alone",), False),
    ],
)
async def test_a_model_server_can_be_missed_while_a_fallback_of_it_answers(
    down: tuple[str, ...], enough: bool
) -> None:
    fallbacks = {"large": "small", "small": "spare", "spare": None, "alone": None}
    servers = {name: ModelServer() for name in fallbacks}
    registry = StaticModels(
        {
            name: (
                EndpointConfig(name=name, base_url="http://x", model=name, fallback=fallback),
                servers[name],
            )
            for name, fallback in fallbacks.items()
        }
    )
    readiness = Readiness(make_runtime(registry=registry))
    for name in down:
        servers[name].up = False

    found = await readiness.checks()

    assert [name for name, ok in found.items() if not ok] == [f"model:{name}" for name in down]
    assert readiness.enough(found) is enough


@pytest.mark.parametrize("part", ["store", "sandbox"])
async def test_nothing_stands_in_for_the_store_or_the_sandbox(part: str) -> None:
    watched = Watched()
    found = await watched.readiness.checks()

    assert watched.readiness.enough(found)
    assert not watched.readiness.enough({**found, part: False})


async def test_an_outage_is_logged_when_it_starts_and_when_it_ends(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="singletree.server.readiness")
    watched = Watched()
    for up in (True, False, False, False, True, True):
        watched.model.up = up
        await watched.not_ready()
        watched.now += 5

    assert [(record.levelname, record.check) for record in caplog.records] == [
        ("WARNING", "model:default"),
        ("INFO", "model:default"),
    ]
    assert "default is unreachable" in caplog.text
