"""Small fakes for tests of code that sits above the model layer."""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import AsyncIterator, Callable, Sequence

from pydantic import JsonValue

from singletree.config import EndpointConfig
from singletree.events import SessionConfig
from singletree.protocols import (
    Capabilities,
    DeltaSink,
    ExistenceCheck,
    ModelClient,
    ModelRequest,
    ModelResult,
    NotFound,
    PreparedStep,
    RefTable,
    SlotLease,
    Step,
    ToolSpec,
    TranscriptItem,
)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


class ScriptedStepRunner:
    """A StepRunner that returns prepared Steps in order, so engine tests need no model."""

    def __init__(self, steps: Sequence[Step | Callable[[Sequence[TranscriptItem]], Step]]) -> None:
        self._steps = list(steps)
        self._transcript: tuple[TranscriptItem, ...] = ()
        self.transcripts: list[tuple[TranscriptItem, ...]] = []  # what each call was shown
        self.exists: ExistenceCheck | None = None  # the check the last call was given

    def prepare(
        self,
        *,
        endpoint: EndpointConfig,
        capabilities: Capabilities,
        config: SessionConfig,
        transcript: Sequence[TranscriptItem],
        tools: Sequence[ToolSpec],
        refs: RefTable,
        chars_per_token: float,
    ) -> PreparedStep:
        self._transcript = tuple(transcript)
        dumped = [item.model_dump() for item in transcript]
        chars = sum(len(json.dumps(d)) for d in dumped)
        return PreparedStep(
            request=ModelRequest(model=endpoint.model, messages=()),
            protocol="native",
            enforced=False,
            system_digest=_digest(config.system_prompt),
            tools_digest=_digest([t.name for t in tools]),
            messages_digest=_digest(dumped),
            est_prompt_tokens=int(chars / chars_per_token),
        )

    async def execute(
        self,
        prepared: PreparedStep,
        client: ModelClient,
        *,
        config: SessionConfig,
        tools: Sequence[ToolSpec],
        refs: RefTable,
        slot_id: int | None,
        new_call_id: Callable[[], str],
        on_delta: DeltaSink | None = None,
        exists: ExistenceCheck | None = None,
    ) -> Step:
        self.transcripts.append(self._transcript)
        self.exists = exists
        if not self._steps:
            raise AssertionError("the script ran out of steps")
        step = self._steps.pop(0)
        step = step(self._transcript) if callable(step) else step
        if on_delta is not None and step.text:
            await on_delta("text", step.text)
        return step


class NullModelClient:
    """A ModelClient for tests where the StepRunner never really calls the model."""

    def __init__(self, capabilities: Capabilities | None = None) -> None:
        self._capabilities = capabilities or Capabilities()

    async def capabilities(self) -> Capabilities:
        return self._capabilities

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        return ModelResult()

    async def close(self) -> None:
        return None


class StaticModels:
    """A ModelRegistry holding fixed (endpoint, client) pairs."""

    def __init__(
        self, entries: dict[str, tuple[EndpointConfig, ModelClient]] | None = None
    ) -> None:
        default = EndpointConfig(name="default", base_url="http://unused", model="test")
        self._entries = entries or {"default": (default, NullModelClient())}

    def get(self, name: str) -> tuple[EndpointConfig, ModelClient]:
        try:
            return self._entries[name]
        except KeyError:
            raise NotFound(f"endpoint {name}") from None

    def names(self) -> list[str]:
        return list(self._entries)

    async def close(self) -> None:
        for _, client in self._entries.values():
            await client.close()


class ImmediateScheduler:
    """An InferenceScheduler with no limits: every lease is granted at once on slot 0."""

    @contextlib.asynccontextmanager
    async def lease(
        self, *, endpoint: str, session_id: str, tenant_id: str
    ) -> AsyncIterator[SlotLease]:
        yield SlotLease(endpoint=endpoint, slot_id=0, queue_ms=0.0)

    def stats(self) -> dict[str, JsonValue]:
        return {}

    async def close(self) -> None:
        return None
