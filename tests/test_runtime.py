"""`build_runtime` hands over open parts, and closes them itself when it cannot finish."""

from __future__ import annotations

import pytest

from singletree import runtime
from singletree.config import Limits, SandboxConfig, ServerConfig
from singletree.protocols import SandboxUnavailable


class Part:
    """Stands in for the store, the bus or the sandbox provider, and records being closed."""

    def __init__(self, name: str, closed: list[str], *, isolates: bool = True) -> None:
        self._name = name
        self._closed = closed
        self._isolates = isolates

    async def migrate(self) -> None:
        return None

    async def selftest(self) -> None:
        if not self._isolates:
            raise SandboxUnavailable("this host cannot isolate commands")

    async def close(self) -> None:
        self._closed.append(self._name)


def fake_parts(
    monkeypatch: pytest.MonkeyPatch,
    *,
    isolates: bool,
    store_options: dict[str, object] | None = None,
) -> list[str]:
    """Make `build_runtime` open recording parts. Returns their names in the order closed.
    What the store was opened with besides its URL is put into `store_options`."""
    closed: list[str] = []

    async def open_store(url: str, **options: object) -> Part:
        if store_options is not None:
            store_options.update(options)
        return Part("store", closed)

    async def open_bus(url: str) -> Part:
        return Part("bus", closed)

    def open_sandbox_provider(config: SandboxConfig) -> Part:
        return Part("sandboxes", closed, isolates=isolates)

    monkeypatch.setattr(runtime, "open_store", open_store)
    monkeypatch.setattr(runtime, "open_bus", open_bus)
    monkeypatch.setattr(runtime, "open_sandbox_provider", open_sandbox_provider)
    return closed


async def test_a_failed_self_test_closes_what_was_already_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = fake_parts(monkeypatch, isolates=False)

    with pytest.raises(SandboxUnavailable):
        await runtime.build_runtime(ServerConfig())

    assert closed == ["sandboxes", "bus", "store"]


async def test_a_built_runtime_stays_open_until_it_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = fake_parts(monkeypatch, isolates=True)

    built = await runtime.build_runtime(ServerConfig())
    assert closed == []

    await built.close()
    assert closed == ["sandboxes", "bus", "store"]


async def test_the_store_is_opened_with_the_configured_cap_on_a_tenants_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store's `claim` is what holds a tenant to its cap, so the store must know it."""
    options: dict[str, object] = {}
    fake_parts(monkeypatch, isolates=True, store_options=options)

    built = await runtime.build_runtime(
        ServerConfig(limits=Limits(max_active_sessions_per_tenant=3))
    )
    await built.close()

    assert options == {"max_leased_per_tenant": 3}
