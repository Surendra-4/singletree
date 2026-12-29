"""A whole Singletree server for a test to talk to over real HTTP.

`serving` runs it inside the test's event loop: uvicorn on a loopback socket in front of the
real app, worker, store, bus, scripted model and sandbox. `ServerProcess` runs
`singletree serve` as a child process, for the tests where a process is killed or where two
processes share a database. Either way the test is a client and sees what a browser would.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import BaseModel

from singletree.config import EndpointConfig, Limits, SandboxConfig, ServerConfig
from singletree.events import Delta, Event, RunCompleted
from singletree.replay import replay
from singletree.runtime import Runtime, build_runtime
from singletree.server import build_server

DEADLINE_S = 120.0  # for anything the server is working on: the test box is shared and loaded
POLL_S = 0.02

FAST = "default"  # answers at once
SLOW = "slow"  # four tokens a second: time to cancel, steer, disconnect or kill mid-answer
LONG_ANSWER = "!say " + " ".join(f"word{n}" for n in range(1, 401))  # 100 s on the slow model

# A command that keeps a tool call open until the test creates the file `go` in the workspace.
WAIT_FOR_GO = "while [ ! -e go ]; do sleep 0.05; done"

_SINGLETREE = Path(sys.executable).with_name("singletree")  # the installed console script


def tool(name: str, **arguments: object) -> str:
    """A message that makes the scripted model call this tool once and report the result."""
    return f"!tool {name} {json.dumps(arguments)}"


def config_for(directory: Path, **changes: object) -> ServerConfig:
    """SQLite, the unsafe-process sandbox and two scripted models, all under `directory`, with
    no keys and a request budget no test uses up by accident."""
    base = ServerConfig(
        database_url=f"sqlite:///{directory / 'singletree.db'}",
        auth="none",
        endpoints=(_scripted(FAST, 500), _scripted(SLOW, 4)),
        sandbox=SandboxConfig(driver="unsafe-process", root=directory / "workspaces"),
        limits=Limits(requests_per_minute=100_000),
    )
    return base.model_copy(update=changes)


def _scripted(name: str, tokens_per_second: int) -> EndpointConfig:
    return EndpointConfig(
        name=name,
        base_url="http://unused",
        model=f"scripted:{tokens_per_second}tps",
        backend="scripted",
    )


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


async def eventually[T](look: Callable[[], Awaitable[T]], accept: Callable[[T], bool]) -> T:
    """Look again, in small steps, until what is seen is acceptable."""
    deadline = time.monotonic() + DEADLINE_S
    while True:
        seen = await look()
        if accept(seen):
            return seen
        assert time.monotonic() < deadline, f"still {seen!r} after {DEADLINE_S:.0f} s"
        await asyncio.sleep(POLL_S)


async def docker(*arguments: str) -> str:
    """Run a docker command the way an operator would, and return what it printed."""
    process = await asyncio.create_subprocess_exec(
        "docker", *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    output, _ = await process.communicate()
    return output.decode().strip()


async def holds(path: Path, text: str) -> None:
    """Wait until a file that a command in a sandbox writes has this content."""

    def read() -> str:
        return path.read_text() if path.exists() else ""

    await eventually(lambda: asyncio.to_thread(read), lambda found: found == text)


def of[T: BaseModel](events: list[Event], kind: type[T]) -> list[T]:
    """The payloads of one event type, in log order."""
    return [event.data for event in events if isinstance(event.data, kind)]


def seq_of(events: list[Event], data: BaseModel) -> int:
    return next(event.seq for event in events if event.data is data)


# ---------------------------------------------------------------------------- the client


@dataclass(frozen=True)
class Frame:
    id: int | None  # the SSE id: the seq of a durable event, nothing for live output
    item: Event | Delta


class EventStream:
    """One connection to a session's event stream. Keeps what it has read."""

    def __init__(self, lines: AsyncIterator[str]) -> None:
        self._lines = lines
        self.frames: list[Frame] = []

    @property
    def events(self) -> list[Event]:
        return [frame.item for frame in self.frames if isinstance(frame.item, Event)]

    @property
    def deltas(self) -> list[Delta]:
        return [frame.item for frame in self.frames if isinstance(frame.item, Delta)]

    def text(self, kind: str = "text") -> str:
        """The live output of that kind read so far, joined."""
        return "".join(delta.text for delta in self.deltas if delta.kind == kind)

    async def frame(self) -> Frame:
        """The next frame that is not a ping."""
        async with asyncio.timeout(DEADLINE_S):
            while True:
                fields = await self._block()
                if "event" in fields:
                    break
        item: Event | Delta
        if fields["event"] == "event":
            item = Event.model_validate_json(fields["data"])
        else:
            item = Delta.model_validate_json(fields["data"])
        frame = Frame(id=int(fields["id"]) if "id" in fields else None, item=item)
        self.frames.append(frame)
        return frame

    async def until[T: BaseModel](
        self, kind: type[T], where: Callable[[T], bool] = lambda _: True
    ) -> T:
        """Read on to the first event of this type that satisfies `where`."""
        while True:
            item = (await self.frame()).item
            if isinstance(item, Event) and isinstance(item.data, kind) and where(item.data):
                return item.data

    async def until_delta(self, kind: str = "text") -> Delta:
        """Read on to the next piece of live output of this kind."""
        while True:
            item = (await self.frame()).item
            if isinstance(item, Delta) and item.kind == kind:
                return item

    async def _block(self) -> dict[str, str]:
        """The fields of the next block of lines. A comment has the empty field name."""
        fields: dict[str, str] = {}
        async for line in self._lines:
            if line:
                name, _, value = line.partition(": ")
                fields[name] = value
            elif fields:
                return fields
        raise AssertionError("the server closed the stream")


class Client:
    """One caller of the API: no key on a server without auth, else that key's tenant."""

    def __init__(self, url: str, secret: str | None = None) -> None:
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        self.http = httpx.AsyncClient(base_url=url, headers=headers, timeout=DEADLINE_S)

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.http.aclose()

    async def create_session(self, **config: object) -> str:
        response = await self.http.post("/v1/sessions", json={"config": config})
        assert response.status_code == 201, response.text
        session_id: str = response.json()["id"]
        return session_id

    async def say(self, session_id: str, text: str, **fields: object) -> str:
        """Post a user message and return its id."""
        response = await self.http.post(
            f"/v1/sessions/{session_id}/messages", json={"text": text, **fields}
        )
        assert response.status_code == 202, response.text
        message_id: str = response.json()["message_id"]
        return message_id

    async def status(self, session_id: str) -> str:
        response = await self.http.get(f"/v1/sessions/{session_id}")
        assert response.status_code == 200, response.text
        status: str = response.json()["status"]
        return status

    async def log(self, session_id: str) -> list[Event]:
        """The session's whole log, through the export endpoint."""
        response = await self.http.get(f"/v1/sessions/{session_id}/export")
        assert response.status_code == 200, response.text
        return [Event.model_validate_json(line) for line in response.text.splitlines()]

    async def file(self, session_id: str, path: str, **query: str) -> httpx.Response:
        return await self.http.get(
            f"/v1/sessions/{session_id}/files/content", params={"path": path, **query}
        )

    @contextlib.asynccontextmanager
    async def stream(
        self, session_id: str, *, last_event_id: int | None = None
    ) -> AsyncIterator[EventStream]:
        """Follow the session from its first event, or from after `last_event_id` the way a
        browser reconnects."""
        headers = {} if last_event_id is None else {"Last-Event-ID": str(last_event_id)}
        # The stream may stay silent for as long as it likes; `EventStream` bounds each wait.
        request = self.http.build_request(
            "GET", f"/v1/sessions/{session_id}/stream", headers=headers, timeout=None
        )
        async with asyncio.timeout(DEADLINE_S):
            response = await self.http.send(request, stream=True)
        try:
            assert response.status_code == 200, await response.aread()
            assert response.headers["content-type"].startswith("text/event-stream")
            yield EventStream(response.aiter_lines())
        finally:
            await response.aclose()

    async def finished(self, session_id: str, *, runs: int = 1) -> list[Event]:
        """Wait until the session has completed this many runs and return its log so far."""
        async with self.stream(session_id) as stream:
            for _ in range(runs):
                await stream.until(RunCompleted)
            return stream.events

    async def ask(self, session_id: str, text: str, **fields: object) -> list[Event]:
        """Post a message to a session that is not working and return the log once the run
        it starts has ended."""
        runs = len(of(await self.log(session_id), RunCompleted))
        await self.say(session_id, text, **fields)
        return await self.finished(session_id, runs=runs + 1)

    async def replays(self, session_id: str) -> list[Event]:
        """Check that the engine reproduces the session's log from its recorded steps, and
        return the log."""
        events = await self.log(session_id)
        report = await replay(events)
        assert report.identical, report.describe()
        return events


# ---------------------------------------------------------------------------- the server


@dataclass(frozen=True)
class Server:
    url: str
    config: ServerConfig
    runtime: Runtime

    def workspace(self, session_id: str) -> Path:
        return self.config.sandbox.root / session_id

    async def key(self, tenant: str) -> str:
        """A new tenant and the secret of a key for it."""
        created = await self.runtime.store.create_tenant(tenant)
        _, secret = await self.runtime.store.create_api_key(created.id)
        return secret


@contextlib.asynccontextmanager
async def serving(config: ServerConfig) -> AsyncIterator[Server]:
    """Run the server in this event loop on a free loopback port until the block ends."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    runtime = await build_runtime(config)
    server = build_server(runtime)
    serve = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        await eventually(_yield_once, lambda _: server.started or serve.done())
        assert server.started, "the server did not start"
        yield Server(f"http://127.0.0.1:{listener.getsockname()[1]}", config, runtime)
    finally:
        server.should_exit = True
        await asyncio.wait_for(serve, DEADLINE_S)


async def _yield_once() -> None:
    await asyncio.sleep(0)


class ServerProcess:
    """`singletree serve` as a child process, configured through a TOML file."""

    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self.url = f"http://{config.host}:{config.port}"
        self._process: asyncio.subprocess.Process | None = None

    def workspace(self, session_id: str) -> Path:
        return self.config.sandbox.root / session_id

    async def start(self) -> None:
        """Start the process and wait until it answers. Starting again after `kill` is the
        restart of a crashed server: same configuration, same data."""
        self._process = await _command(self.config, "serve")
        async with httpx.AsyncClient(base_url=self.url) as http:
            await eventually(lambda: self._answers(http), bool)

    async def kill(self) -> None:
        """SIGKILL: the process gets no chance to release a lease or finish a call."""
        process = self._process
        if process is not None and process.returncode is None:
            process.send_signal(signal.SIGKILL)
            await process.wait()

    async def _answers(self, http: httpx.AsyncClient) -> bool:
        assert self._process is not None
        assert self._process.returncode is None, "the server process exited"
        try:
            return (await http.get("/healthz")).status_code == 200
        except httpx.TransportError:
            return False


async def run_command(config: ServerConfig, *arguments: str) -> str:
    """Run a `singletree` command to its end, as an operator would, and return its output."""
    process = await _command(config, *arguments, stdout=asyncio.subprocess.PIPE)
    output, _ = await asyncio.wait_for(process.communicate(), DEADLINE_S)
    assert process.returncode == 0
    return output.decode()


async def _command(
    config: ServerConfig, *arguments: str, stdout: int | None = None
) -> asyncio.subprocess.Process:
    file = config.sandbox.root.parent / f"singletree-{config.port}.toml"
    await asyncio.to_thread(file.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(file.write_text, _toml(config))
    settings = {k: v for k, v in os.environ.items() if not k.startswith("SINGLETREE_")}
    return await asyncio.create_subprocess_exec(
        str(_SINGLETREE), *arguments, "--config", str(file), env=settings, stdout=stdout
    )


def _toml(config: ServerConfig) -> str:
    """The configuration as the file an operator would write."""
    options = config.model_dump(mode="json", exclude_none=True)
    endpoints = options.pop("endpoints")
    tables = {name: value for name, value in options.items() if isinstance(value, dict)}
    lines = _assignments({name: value for name, value in options.items() if name not in tables})
    for name, table in tables.items():
        lines += [f"[{name}]", *_assignments(table)]
    for endpoint in endpoints:
        lines += ["[[endpoints]]", *_assignments(endpoint)]
    return "\n".join(lines) + "\n"


def _assignments(options: dict[str, object]) -> list[str]:
    # A JSON string, number, boolean or flat array is written the same way in TOML.
    return [f"{name} = {json.dumps(value)}" for name, value in options.items()]
