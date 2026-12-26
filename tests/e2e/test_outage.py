"""The model server goes away during a run: it comes back, a fallback takes over, or it does not."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from singletree.config import EndpointConfig
from singletree.events import (
    Delta,
    Event,
    ModelCompleted,
    ModelFailed,
    ModelRequested,
    RunCompleted,
    ToolStarted,
)
from singletree.model import ScriptedClient
from singletree.protocols import ChatMessage, ModelRequest

from .stack import (
    DEADLINE_S,
    FAST,
    WAIT_FOR_GO,
    Client,
    config_for,
    eventually,
    free_port,
    of,
    serving,
    tool,
)

SCRIPTED = EndpointConfig(name="scripted", base_url="", model="scripted", backend="scripted")


class ModelServer:
    """The scripted model behind the API of llama.cpp, on a port of its own, so that it can be
    stopped and started again while Singletree is running."""

    def __init__(self) -> None:
        self.port = free_port()
        self._model = ScriptedClient(SCRIPTED)
        self._app = FastAPI()
        self._app.get("/props")(self._props)
        self._app.post("/v1/chat/completions")(self._complete)

    async def __aenter__(self) -> ModelServer:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    def endpoint(self, **fields: object) -> EndpointConfig:
        url = f"http://127.0.0.1:{self.port}/v1"
        return EndpointConfig(name=FAST, base_url=url, model="m", backend="llamacpp", **fields)

    async def start(self) -> None:
        config = uvicorn.Config(self._app, port=self.port, log_config=None, lifespan="off")
        self._server = uvicorn.Server(config)
        self._serving = asyncio.create_task(self._server.serve())
        await eventually(self._listening, bool)

    async def stop(self) -> None:
        self._server.should_exit = True
        await asyncio.wait_for(self._serving, DEADLINE_S)

    async def _listening(self) -> bool:
        return self._server.started

    async def _props(self) -> dict[str, object]:
        return {"default_generation_settings": {"n_ctx": 8192}, "total_slots": 2}

    async def _complete(self, request: Request) -> StreamingResponse:
        body = await request.json()
        messages = tuple(
            ChatMessage(role=message["role"], content=message["content"])
            for message in body["messages"]
        )
        result = await self._model.complete(
            ModelRequest(model="m", messages=messages, response_schema=body["response_format"])
        )

        async def chunks() -> AsyncIterator[str]:
            choice = {"delta": {"content": result.text}, "finish_reason": "stop"}
            yield f"data: {json.dumps({'choices': [choice]})}\n\ndata: [DONE]\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")


def refused_endpoint(**fields: object) -> EndpointConfig:
    """An endpoint on a port where nothing listens."""
    url = f"http://127.0.0.1:{free_port()}/v1"
    return EndpointConfig(name=FAST, base_url=url, model="m", backend="llamacpp", **fields)


def answered(events: list[Event]) -> list[str]:
    """The endpoint that answered, for every model call that completed."""
    asked = {request.call_id: request.endpoint for request in of(events, ModelRequested)}
    return [asked[completed.call_id] for completed in of(events, ModelCompleted)]


async def test_a_run_waits_out_a_restart_of_the_model_server(tmp_path: Path) -> None:
    async with ModelServer() as model:
        config = config_for(tmp_path, endpoints=(model.endpoint(),))
        async with serving(config) as server, Client(server.url) as client:
            session_id = await client.create_session()
            await client.say(session_id, tool("run", command=f"{WAIT_FOR_GO}; echo gone and back"))
            async with client.stream(session_id) as stream:
                await stream.until(ModelCompleted)
                await stream.until(ToolStarted)
                await model.stop()
                await asyncio.to_thread((server.workspace(session_id) / "go").touch)

                lost = await stream.until(ModelFailed)
                assert (lost.error.kind, lost.error.retryable) == ("connection", True)
                retrying = await stream.until_delta("status")
                while retrying.text != "retrying":
                    retrying = await stream.until_delta("status")
                await stream.until(ModelFailed)  # it is still away
                await model.start()

                completed = await stream.until(RunCompleted)

            assert completed.status == "completed"
            assert completed.final_text == "Done. The tool returned: exit code 0"
            # The wait was announced under the id that the call then got.
            requested = {request.call_id for request in of(stream.events, ModelRequested)}
            assert retrying == Delta(kind="status", call_id=retrying.call_id, text="retrying")
            assert retrying.call_id in requested
            await client.replays(session_id)


async def test_a_fallback_takes_over_from_a_server_that_stays_away(tmp_path: Path) -> None:
    backup = SCRIPTED.model_copy(update={"name": "backup"})
    primary = refused_endpoint(retry_window_s=0, fallback="backup")
    async with (
        serving(config_for(tmp_path, endpoints=(primary, backup))) as server,
        Client(server.url) as client,
    ):
        session_id = await client.create_session()
        assert await client.ask(session_id, tool("run", command="echo hello"))
        events = await client.ask(session_id, "!say still here")

        assert answered(events) == ["backup"] * 3
        assert [done.status for done in of(events, RunCompleted)] == ["completed"] * 2
        assert len(of(events, ModelFailed)) == 4 + 1  # the second run asked its own server once
        await client.replays(session_id)


async def test_a_fallback_takes_over_from_a_server_that_takes_calls_and_never_answers(
    tmp_path: Path,
) -> None:
    taken = 0

    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal taken
        taken += (await reader.readline()).startswith(b"POST")
        await reader.read()  # until the caller hangs up
        writer.close()

    async with await asyncio.start_server(silent, "127.0.0.1", 0) as hung:
        primary = EndpointConfig(
            name=FAST,
            base_url=f"http://127.0.0.1:{hung.sockets[0].getsockname()[1]}/v1",
            model="m",
            backend="openai",  # not asked for its /props
            slots=1,
            first_token_timeout_s=1,
            retry_window_s=0,
            fallback="backup",
        )
        backup = SCRIPTED.model_copy(update={"name": "backup"})
        async with (
            serving(config_for(tmp_path, endpoints=(primary, backup))) as server,
            Client(server.url) as client,
        ):
            sessions = [await client.create_session() for _ in range(3)]
            logs = await asyncio.gather(*(client.ask(s, "!say hello") for s in sessions))

            assert [answered(events) for events in logs] == [["backup"]] * 3
            faults = [failed.error.kind for events in logs for failed in of(events, ModelFailed)]
            assert set(faults) == {"timeout"}
            # The runs that waited for the one slot did not each have to find out by themselves.
            assert taken < len(faults)
            for session_id in sessions:
                await client.replays(session_id)


async def test_without_a_fallback_the_run_fails_and_says_which_server_is_away(
    tmp_path: Path,
) -> None:
    config = config_for(tmp_path, endpoints=(refused_endpoint(retry_window_s=1),))
    async with serving(config) as server, Client(server.url) as client:
        session_id = await client.create_session()
        events = await client.ask(session_id, "!say hello")

        (completed,) = of(events, RunCompleted)
        assert completed.status == "failed"
        assert completed.error is not None
        assert completed.error.kind == "connection"
        assert completed.error.message.startswith("The model server default is unreachable: ")
        assert not completed.error.message.endswith(": ")
        await client.replays(session_id)
        # An older build, which a rollback brings back, refuses a field it does not know.
        exported = (await client.http.get(f"/v1/sessions/{session_id}/export")).text
        stored = [json.loads(line)["data"] for line in exported.splitlines()]
        failures = [data for data in stored if data["type"] == "model.failed"]
        assert {tuple(data) for data in failures} == {("type", "call_id", "error")}
