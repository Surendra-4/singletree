"""`singletree bench load`: virtual users against a running server, over real HTTP.

A user creates a session, opens its event stream, posts a message and waits for
`run.completed`, `--turns` times, then starts again with a new session. The number of users
climbs through the levels given on the command line. Each level is held for a while, and only
what happens during the hold is measured.

The client is written on asyncio streams, not on an HTTP library: with thousands of streams a
library's cost per chunk makes the generator the limit before the server is. It still has to be
checked, so every level reports the generator's own CPU use and the lag of its event loop. A
level where the generator used most of a core, or its loop lagged by more than a few
milliseconds, measured the generator.

Bounds on the generator itself: one event loop, two connections per user, at most
`_CONNECTING_AT_ONCE` connections being opened at a time, and a timeout on every request and
every turn.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import math
import os
import resource
import sys
import time
import uuid
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import ValidationError

from singletree.events import Delta, Event, Frozen, RunCompleted
from singletree.protocols import SessionRecord

logger = logging.getLogger(__name__)

Workload = Literal["chat", "tool"]

_CONNECTING_AT_ONCE = 256  # stays under the accept backlog of a server with default settings
_REQUEST_TIMEOUT_S = 30.0
_READ_BYTES = 64 * 1024
_ERROR_PAUSE_S = 1.0  # a user whose step failed waits this long, so errors cannot spin the loop
_LONGEST_PAUSE_S = 30.0  # however long a refusal's Retry-After asks a user to stay away
_RECONNECT_PAUSE_S = 0.5
_SAMPLE_EVERY_S = 1.0
_LAG_TICK_S = 0.05
_SPARE_FDS = 64  # for the interpreter, the output files and the event loop itself
_BAD_INPUT = 2


# ---------------------------------------------------------------------------- the report


class Percentiles(Frozen):
    p50: float
    p95: float
    p99: float


class ProcessUse(Frozen):
    name: str
    cpu: float  # cores used on average during the hold, all threads; 1.0 is one whole core
    rss_mb: float  # the largest resident set seen during the hold


class TenantLevel(Frozen):
    key: int  # which of the distinct keys in the keys file, from 1; secrets are not reported
    users: int
    completed: int
    first_output_ms: Percentiles | None
    completion_ms: Percentiles | None


class Level(Frozen):
    """One held level. Times are measured from just before the message is posted."""

    users: int
    hold_s: float
    completed: int  # runs that ended with status "completed" during the hold
    runs_per_s: float
    first_output_ms: Percentiles | None  # until the first delta of text or reasoning
    completion_ms: Percentiles | None  # until `run.completed`
    errors: dict[str, int]
    streams_dropped: int  # streams the server ended or cut; each was reopened
    in_flight: int  # turns posted and still unanswered when the hold ended
    generator_cpu: float  # cores this process used; near 1.0 the generator is the limit
    loop_lag_p99_ms: float  # how late the generator's event loop ran its own timer
    load_avg_1m: float  # of the machine the generator runs on
    processes: tuple[ProcessUse, ...]
    tenants: tuple[TenantLevel, ...]  # empty unless the keys file holds more than one key


class Report(Frozen):
    urls: tuple[str, ...]  # user n talks to url n modulo their number
    workload: Workload
    turns: int
    words: int
    think_s: float
    ramp_s: float
    started_at: datetime
    levels: tuple[Level, ...]


def percentiles(values: Sequence[float]) -> Percentiles | None:
    """Nearest-rank percentiles, or None when there is nothing to rank."""
    if not values:
        return None
    ranked = sorted(values)

    def at(percent: int) -> float:
        return ranked[max(1, math.ceil(percent / 100 * len(ranked))) - 1]

    return Percentiles(p50=at(50), p95=at(95), p99=at(99))


def render_table(report: Report) -> str:
    """The report as text: one row per level, then what does not fit in a row."""
    lines = [TABLE_HEADER, *(table_row(level) for level in report.levels), *table_notes(report)]
    return "\n".join(lines) + "\n"


def table_notes(report: Report) -> list[str]:
    """The errors by kind and the tenants of every level that has any."""
    notes = []
    for level in report.levels:
        if level.errors:
            kinds = ", ".join(f"{kind}={count}" for kind, count in sorted(level.errors.items()))
            notes.append(f"errors at {level.users} users: {kinds}")
        notes += [_tenant_line(level.users, tenant) for tenant in level.tenants]
    return notes


TABLE_HEADER = (
    f"{'users':>6} {'runs/s':>7} {'first output ms':>18} {'completed ms':>18} {'errors':>6} "
    f"{'dropped':>7} {'in flight':>9} {'gen cpu':>7} {'lag p99':>8} {'load':>5}  processes\n"
    f"{'':>6} {'':>7} {'p50/p95/p99':>18} {'p50/p95/p99':>18} {'':>6} "
    f"{'':>7} {'':>9} {'cores':>7} {'ms':>8} {'1m':>5}  cores, peak MB"
)


def table_row(level: Level) -> str:
    processes = "; ".join(f"{p.name} {p.cpu:.2f}, {p.rss_mb:.0f}" for p in level.processes)
    return (
        f"{level.users:>6} {level.runs_per_s:>7.1f} {_ms(level.first_output_ms):>18} "
        f"{_ms(level.completion_ms):>18} {sum(level.errors.values()):>6} "
        f"{level.streams_dropped:>7} {level.in_flight:>9} {level.generator_cpu:>7.2f} "
        f"{level.loop_lag_p99_ms:>8.1f} {level.load_avg_1m:>5.1f}  {processes}"
    )


def _tenant_line(users: int, tenant: TenantLevel) -> str:
    return (
        f"at {users} users, key {tenant.key} ({tenant.users} users): {tenant.completed} runs, "
        f"first output ms {_ms(tenant.first_output_ms)}, completed ms {_ms(tenant.completion_ms)}"
    )


def _ms(times: Percentiles | None) -> str:
    return "-" if times is None else f"{times.p50:.0f}/{times.p95:.0f}/{times.p99:.0f}"


# ---------------------------------------------------------------------------- HTTP


@dataclass(frozen=True, slots=True)
class Target:
    host: str
    port: int
    tls: bool


def parse_target(url: str) -> Target:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/"):
        raise ValueError(f"the URL must be http(s)://host[:port] with no path (got {url!r})")
    tls = parts.scheme == "https"
    return Target(host=parts.hostname, port=parts.port or (443 if tls else 80), tls=tls)


class Dechunker:
    """Decodes a chunked HTTP body from whatever pieces the socket delivers."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self.ended = False  # the last chunk has been read

    def feed(self, data: bytes) -> bytes:
        """Take the next bytes off the wire and return the body bytes they complete."""
        self._buffer += data
        body = bytearray()
        while not self.ended:
            size_end = self._buffer.find(b"\r\n")
            if size_end < 0:
                break
            size = int(bytes(self._buffer[:size_end]).split(b";")[0], 16)
            chunk_end = size_end + 2 + size + 2  # the size line, the chunk and its CRLF
            if len(self._buffer) < chunk_end:
                break
            body += self._buffer[size_end + 2 : chunk_end - 2]
            del self._buffer[:chunk_end]
            self.ended = size == 0
        return bytes(body)


class SseDecoder:
    """Splits a chunked event-stream body into frames: the text between blank lines."""

    def __init__(self) -> None:
        self._chunks = Dechunker()
        self._partial = b""

    @property
    def ended(self) -> bool:
        return self._chunks.ended

    def feed(self, data: bytes) -> list[bytes]:
        *frames, self._partial = (self._partial + self._chunks.feed(data)).split(b"\n\n")
        return frames


def frame_fields(frame: bytes) -> tuple[bytes, bytes]:
    """The event name and the data of one frame. A comment, such as a ping, has neither."""
    name = data = b""
    for line in frame.split(b"\n"):
        if line.startswith(b"event:"):
            name = line[6:].strip()
        elif line.startswith(b"data:"):
            data = line[5:].strip()
    return name, data


class _Failure(Exception):
    """A step of a user's script did not work. `kind` is what the report counts it under,
    and `pause_s` how long the server asked the user to stay away."""

    def __init__(self, kind: str, pause_s: float = 0.0) -> None:
        super().__init__(kind)
        self.kind = kind
        self.pause_s = pause_s


def _expect(status: int, wanted: int, headers: dict[str, str]) -> None:
    """Fail on any status but `wanted`, keeping the Retry-After of a refusal: a client that
    comes back sooner than a 429 or a 503 asked is part of the overload."""
    if status != wanted:
        wait = headers.get("retry-after", "")
        raise _Failure(f"http_{status}", float(wait) if wait.isdigit() else 0.0)


@contextlib.asynccontextmanager
async def _exchange() -> AsyncIterator[None]:
    """Bound one request and its response in time, and name what can go wrong with them."""
    try:
        async with asyncio.timeout(_REQUEST_TIMEOUT_S):
            yield
    except TimeoutError:
        raise _Failure("timeout") from None
    except (OSError, asyncio.IncompleteReadError, ValueError) as error:
        raise _Failure("connection") from error


class _Connection:
    """One HTTP/1.1 connection to the target, opened when first used and kept alive."""

    def __init__(self, target: Target, key: str | None, connecting: asyncio.Semaphore) -> None:
        self._target = target
        self._connecting = connecting
        authorization = f"Authorization: Bearer {key}\r\n" if key else ""
        self._common = f"Host: {target.host}:{target.port}\r\n{authorization}"
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def request(self, method: str, path: str, body: bytes, *, expect: int) -> bytes:
        """Send a request and return the body of its response, whose status must be
        `expect`."""
        async with _exchange():
            status, headers = await self.send(method, path, body=body)
            assert self._reader is not None
            if headers.get("transfer-encoding", "").lower() == "chunked":
                answer = await _read_chunked(self._reader)
            else:
                length = int(headers.get("content-length", "0"))
                answer = await self._reader.readexactly(length)
        _expect(status, expect, headers)
        return answer

    async def send(
        self, method: str, path: str, *, headers: str = "", body: bytes | None = None
    ) -> tuple[int, dict[str, str]]:
        """Send a request and return the status and headers of its response. `headers` is
        whole header lines, each ending in CRLF."""
        if body is not None:
            headers += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        head = f"{method} {path} HTTP/1.1\r\n{self._common}{headers}\r\n"
        payload = head.encode("ascii") + (body or b"")
        reused = self._writer is not None
        try:
            return await self._round_trip(payload)
        except (ConnectionError, asyncio.IncompleteReadError):
            if not reused:
                raise
            # A server closes a connection it has seen idle for a while, which the client
            # only finds out by using it. That is not a failed request: use a new one.
            self.close()
            return await self._round_trip(payload)

    async def read(self) -> bytes:
        """The next bytes of a response body that has no end, or nothing once it is cut."""
        assert self._reader is not None
        try:
            return await self._reader.read(_READ_BYTES)
        except OSError:
            return b""

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
        self._reader = self._writer = None

    async def _round_trip(self, payload: bytes) -> tuple[int, dict[str, str]]:
        if self._writer is None or self._reader is None or self._reader.at_eof():
            self.close()
            await self._open()
        assert self._reader is not None
        assert self._writer is not None
        self._writer.write(payload)
        await self._writer.drain()
        block = await self._reader.readuntil(b"\r\n\r\n")
        status_line, *lines = block[:-4].decode("latin-1").split("\r\n")
        named = (line.partition(":") for line in lines)
        headers = {name.strip().lower(): value.strip() for name, _, value in named}
        return int(status_line.split(" ", 2)[1]), headers

    async def _open(self) -> None:
        async with self._connecting:
            try:
                self._reader, self._writer = await asyncio.open_connection(
                    self._target.host, self._target.port, ssl=self._target.tls or None
                )
            except OSError as error:
                raise _Failure("connect") from error


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    chunks, body = Dechunker(), b""
    while not chunks.ended:
        data = await reader.read(_READ_BYTES)
        if not data:
            raise asyncio.IncompleteReadError(body, None)
        body += chunks.feed(data)
    return body


class _Stream:
    """A session's event stream. When the server ends it or it is cut, it is opened again
    after the last event seen, as a browser's EventSource would."""

    def __init__(
        self, connection: _Connection, session_id: str, dropped: Callable[[], None]
    ) -> None:
        self._connection = connection
        self._path = f"/v1/sessions/{session_id}/stream"
        self._dropped = dropped
        self._cursor = 0
        self._decoder: SseDecoder | None = None  # None while there is no open stream
        self._frames: deque[bytes] = deque()

    async def open(self) -> None:
        async with _exchange():
            status, headers = await self._connection.send(
                "GET",
                self._path,
                headers=f"Accept: text/event-stream\r\nLast-Event-ID: {self._cursor}\r\n",
            )
        _expect(status, 200, headers)
        if headers.get("transfer-encoding", "").lower() != "chunked":
            raise _Failure("stream_not_chunked")
        self._decoder = SseDecoder()

    async def run_end(self) -> tuple[float | None, RunCompleted]:
        """Read until a run ends. Returns the time its first output arrived, None if it
        streamed none, and the event that ended it."""
        first_output: float | None = None
        while True:
            while self._frames:
                name, data = frame_fields(self._frames.popleft())
                try:
                    if name == b"delta":
                        if first_output is None and _is_output(data):
                            first_output = time.monotonic()
                    elif name == b"event":
                        event = Event.model_validate_json(data)
                        self._cursor = event.seq
                        if isinstance(event.data, RunCompleted):
                            return first_output, event.data
                except ValidationError as error:
                    raise _Failure("bad_frame") from error
            await self._fill()

    async def _fill(self) -> None:
        """Read more frames. A stream that has ended is counted and opened again."""
        if self._decoder is None:
            await asyncio.sleep(_RECONNECT_PAUSE_S)
            await self.open()
        assert self._decoder is not None
        data = await self._connection.read()
        try:
            self._frames.extend(self._decoder.feed(data))
        except ValueError as error:
            raise _Failure("bad_frame") from error
        if not data or self._decoder.ended:
            self._dropped()
            self._connection.close()
            self._decoder = None


def _is_output(delta: bytes) -> bool:
    """Whether a delta carries text or reasoning, not the note that a model call is over."""
    return Delta.model_validate_json(delta).kind != "status"


# ---------------------------------------------------------------------------- the run


@dataclass(frozen=True, slots=True)
class Options:
    targets: tuple[Target, ...]  # user n talks to target n modulo their number, all its life
    users: tuple[int, ...]  # the levels, ascending
    keys: tuple[str, ...] = ()  # user n sends key n modulo their number; none for auth "none"
    workload: Workload = "chat"
    turns: int = 1
    words: int = 40
    think_s: float = 0.0
    ramp_s: float = 10.0
    hold_s: float = 30.0
    turn_timeout_s: float = 120.0
    watch: tuple[tuple[str, int], ...] = ()  # (name, pid) of processes on this machine


def message_text(workload: Workload, words: int, turn: int) -> str:
    """What a user posts: a directive the scripted model follows, sized by `words`."""
    said = " ".join(f"word{n}" for n in range(words))
    if workload == "chat":
        return f"!say {said}"
    arguments = json.dumps({"path": f"load/turn-{turn}.txt", "content": said})
    return f"!tool write_file {arguments}"


@dataclass(slots=True)
class _Window:
    """What happened while one level was held. The lists have one entry per distinct key."""

    first_output_s: list[list[float]]
    completion_s: list[list[float]]
    errors: Counter[str] = field(default_factory=Counter)
    dropped: int = 0
    lag_s: list[float] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _ProcessSample:
    cpu_s: float
    rss_bytes: int


def read_process(pid: int) -> _ProcessSample:
    """CPU time used so far (user and system, every thread) and resident memory, from /proc."""
    stat = Path(f"/proc/{pid}/stat").read_text("ascii")
    # The command name is in parentheses and may hold spaces; the fields after it do not.
    fields = stat.rpartition(")")[2].split()
    ticks = int(fields[11]) + int(fields[12])  # utime and stime, fields 14 and 15
    pages = int(fields[21])  # rss, field 24
    return _ProcessSample(
        cpu_s=ticks / os.sysconf("SC_CLK_TCK"), rss_bytes=pages * os.sysconf("SC_PAGE_SIZE")
    )


class _Load:
    def __init__(self, options: Options) -> None:
        self._options = options
        distinct = list(dict.fromkeys(options.keys))
        self._tenant_of = [distinct.index(key) for key in options.keys] or [0]
        self._tenants = max(1, len(distinct))
        self._connecting = asyncio.Semaphore(_CONNECTING_AT_ONCE)
        self._users: list[asyncio.Task[None]] = []
        self._window: _Window | None = None  # set while a level is held
        self._in_flight = 0

    async def run(self, on_level: Callable[[Report], None]) -> Report:
        """Climb through the levels. `on_level` gets the report so far after each one, in a
        thread, so a run that is cut short still leaves the levels it finished."""
        options = self._options
        report = Report(
            urls=tuple(
                f"{'https' if target.tls else 'http'}://{target.host}:{target.port}"
                for target in options.targets
            ),
            workload=options.workload,
            turns=options.turns,
            words=options.words,
            think_s=options.think_s,
            ramp_s=options.ramp_s,
            started_at=datetime.now(UTC),
            levels=(),
        )
        lag = asyncio.create_task(self._watch_lag())
        try:
            for users in options.users:
                await self._ramp(users)
                level = await self._hold(users)
                report = report.model_copy(update={"levels": (*report.levels, level)})
                await asyncio.to_thread(on_level, report)
        finally:
            lag.cancel()
            for user in self._users:
                user.cancel()
            await asyncio.gather(lag, *self._users, return_exceptions=True)
        return report

    async def _ramp(self, users: int) -> None:
        new = users - len(self._users)
        for _ in range(new):
            index = len(self._users)
            self._users.append(asyncio.create_task(self._user(index), name=f"user:{index}"))
            await asyncio.sleep(self._options.ramp_s / new)

    async def _hold(self, users: int) -> Level:
        window = _Window(
            first_output_s=[[] for _ in range(self._tenants)],
            completion_s=[[] for _ in range(self._tenants)],
        )
        before = after = await asyncio.to_thread(self._sample)
        peak_rss = [sample.rss_bytes for sample in before]
        cpu_before, started = time.process_time(), time.monotonic()
        self._window = window
        try:
            while (left := started + self._options.hold_s - time.monotonic()) > 0:
                await asyncio.sleep(min(_SAMPLE_EVERY_S, left))
                after = await asyncio.to_thread(self._sample)
                peak_rss = [
                    max(peak, sample.rss_bytes)
                    for peak, sample in zip(peak_rss, after, strict=True)
                ]
        finally:
            self._window = None
        held_s = time.monotonic() - started
        generator_cpu = (time.process_time() - cpu_before) / held_s
        for user in self._users:
            if user.done():
                user.result()  # a user never returns: this raises what ended it
        completion = [seconds for tenant in window.completion_s for seconds in tenant]
        first_output = [seconds for tenant in window.first_output_s for seconds in tenant]
        lag = percentiles(window.lag_s)
        return Level(
            users=users,
            hold_s=held_s,
            completed=len(completion),
            runs_per_s=len(completion) / held_s,
            first_output_ms=_milliseconds(first_output),
            completion_ms=_milliseconds(completion),
            errors=dict(window.errors),
            streams_dropped=window.dropped,
            in_flight=self._in_flight,
            generator_cpu=generator_cpu,
            loop_lag_p99_ms=lag.p99 * 1000 if lag else 0.0,
            load_avg_1m=os.getloadavg()[0],
            processes=tuple(
                ProcessUse(
                    name=name,
                    cpu=(last.cpu_s - first.cpu_s) / held_s,
                    rss_mb=peak / (1024 * 1024),
                )
                for (name, _), first, last, peak in zip(
                    self._options.watch, before, after, peak_rss, strict=True
                )
            ),
            tenants=self._tenant_levels(users, window) if self._tenants > 1 else (),
        )

    def _tenant_levels(self, users: int, window: _Window) -> tuple[TenantLevel, ...]:
        of_user = [self._tenant_of[index % len(self._tenant_of)] for index in range(users)]
        return tuple(
            TenantLevel(
                key=tenant + 1,
                users=of_user.count(tenant),
                completed=len(window.completion_s[tenant]),
                first_output_ms=_milliseconds(window.first_output_s[tenant]),
                completion_ms=_milliseconds(window.completion_s[tenant]),
            )
            for tenant in range(self._tenants)
        )

    def _sample(self) -> list[_ProcessSample]:
        return [read_process(pid) for _, pid in self._options.watch]

    async def _watch_lag(self) -> None:
        while True:
            before = time.monotonic()
            await asyncio.sleep(_LAG_TICK_S)
            if self._window is not None:
                self._window.lag_s.append(time.monotonic() - before - _LAG_TICK_S)

    # ---- one user

    async def _user(self, index: int) -> None:
        keys = self._options.keys
        key = keys[index % len(keys)] if keys else None
        tenant = self._tenant_of[index % len(self._tenant_of)]
        target = self._options.targets[index % len(self._options.targets)]
        while True:
            try:
                await self._session(target, key, tenant)
            except _Failure as failure:
                if self._window is not None:
                    self._window.errors[failure.kind] += 1
                await asyncio.sleep(min(max(failure.pause_s, _ERROR_PAUSE_S), _LONGEST_PAUSE_S))

    async def _session(self, target: Target, key: str | None, tenant: int) -> None:
        options = self._options
        rest = _Connection(target, key, self._connecting)
        events = _Connection(target, key, self._connecting)
        try:
            body = await rest.request("POST", "/v1/sessions", b"{}", expect=201)
            try:
                session_id = SessionRecord.model_validate_json(body).id
            except ValidationError as error:
                raise _Failure("bad_response") from error
            stream = _Stream(events, session_id, self._stream_dropped)
            await stream.open()
            for turn in range(options.turns):
                await self._turn(rest, stream, session_id, turn, tenant)
                await asyncio.sleep(options.think_s)
        finally:
            rest.close()
            events.close()

    async def _turn(
        self, rest: _Connection, stream: _Stream, session_id: str, turn: int, tenant: int
    ) -> None:
        options = self._options
        message = {
            "text": message_text(options.workload, options.words, turn),
            "message_id": f"load-{uuid.uuid4().hex}",  # makes a repeated POST harmless
        }
        self._in_flight += 1
        posted = time.monotonic()
        try:
            async with asyncio.timeout(options.turn_timeout_s):
                await rest.request(
                    "POST",
                    f"/v1/sessions/{session_id}/messages",
                    json.dumps(message).encode(),
                    expect=202,
                )
                first_output, run = await stream.run_end()
        except TimeoutError:
            raise _Failure("timeout") from None
        finally:
            self._in_flight -= 1
        ended = time.monotonic()
        if run.status != "completed":
            raise _Failure(f"run_{run.status}")
        if self._window is not None:
            self._window.completion_s[tenant].append(ended - posted)
            if first_output is not None:
                self._window.first_output_s[tenant].append(first_output - posted)

    def _stream_dropped(self) -> None:
        if self._window is not None:
            self._window.dropped += 1


def _milliseconds(seconds: Sequence[float]) -> Percentiles | None:
    return percentiles([value * 1000 for value in seconds])


async def run_load(options: Options, on_level: Callable[[Report], None]) -> Report:
    """Run every level against the targets and return the report."""
    return await _Load(options).run(on_level)


# ---------------------------------------------------------------------------- the command


def raise_fd_limit(needed: int) -> None:
    """Make sure this process may hold `needed` file descriptors, raising its soft limit as
    far as the hard limit allows."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY or soft >= needed:
        return
    if hard != resource.RLIM_INFINITY and hard < needed:
        raise ValueError(
            f"{needed} file descriptors are needed and this process may open only {hard}; "
            "raise the limit (ulimit -n) or lower --users"
        )
    resource.setrlimit(resource.RLIMIT_NOFILE, (needed, hard))


def _new_event_loop() -> asyncio.AbstractEventLoop:
    """uvloop where it is installed: it spends less on each socket read than asyncio does."""
    try:
        import uvloop
    except ImportError:
        return asyncio.new_event_loop()
    return uvloop.new_event_loop()


def _options(args: argparse.Namespace) -> Options:
    users: list[int] = args.users
    if users != sorted(set(users)):
        raise ValueError("--users must be ascending, for example --users 100 300 1000")
    keys: tuple[str, ...] = ()
    if args.keys is not None:
        lines = args.keys.read_text("utf-8").splitlines()
        keys = tuple(line.strip() for line in lines if line.strip())
        if not keys:
            raise ValueError(f"{args.keys} holds no key")
    return Options(
        targets=tuple(parse_target(url) for url in args.url),
        users=tuple(users),
        keys=keys,
        workload=args.workload,
        turns=args.turns,
        words=args.words,
        think_s=args.think_s,
        ramp_s=args.ramp_s,
        hold_s=args.hold_s,
        turn_timeout_s=args.turn_timeout_s,
        watch=tuple(args.watch or ()),
    )


def _load(args: argparse.Namespace) -> int:
    try:
        options = _options(args)
        for _, pid in options.watch:
            read_process(pid)
        raise_fd_limit(2 * options.users[-1] + _SPARE_FDS)
        out: Path = args.out
        out.mkdir(parents=True, exist_ok=True)
        sys.stdout.write(TABLE_HEADER + "\n")

        def write(report: Report) -> None:
            (out / "load.json").write_text(report.model_dump_json(indent=2) + "\n", "utf-8")
            (out / "load.txt").write_text(render_table(report), "utf-8")
            sys.stdout.write(table_row(report.levels[-1]) + "\n")
            sys.stdout.flush()

        report = asyncio.run(run_load(options, write), loop_factory=_new_event_loop)
    except (ValueError, OSError) as error:
        sys.stderr.write(f"singletree bench load: {error}\n")
        return _BAD_INPUT
    notes = "".join(f"{note}\n" for note in table_notes(report))
    sys.stdout.write(f"{notes}results: {out / 'load.json'}\n")
    return 0


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _seconds(text: str) -> float:
    value = float(text)
    if not value >= 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def _watched(text: str) -> tuple[str, int]:
    name, _, pid = text.partition("=")
    if not name or not pid.isdigit():
        raise argparse.ArgumentTypeError("expected NAME=PID, for example api=4242")
    return name, int(pid)


def add_load_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `bench load`. Its handler is `args.func(args)`, which returns the exit code."""
    load = commands.add_parser(
        "load",
        help="measure a running server under many concurrent users",
        description=(
            "Drive a running server with virtual users and report throughput and latency per "
            "level. The server's model must be the scripted backend: the users post its "
            "directives. Raise the server's limits first (limits.requests_per_minute, "
            "limits.max_active_sessions_per_tenant, and limits.max_sessions_per_tenant and "
            "limits.max_streams_per_tenant to the users of one key), or they are what gets "
            "measured."
        ),
    )
    load.add_argument(
        "--url",
        action="append",
        required=True,
        help="the server, for example http://127.0.0.1:8642; repeat it for several api "
        "processes, and the users are dealt out to them in turn",
    )
    load.add_argument(
        "--users",
        type=_positive_int,
        nargs="+",
        required=True,
        metavar="N",
        help="user counts to hold, ascending, for example 100 300 1000",
    )
    load.add_argument(
        "--keys",
        type=Path,
        metavar="FILE",
        help="API keys, one per line; users take them in turn, so repeating a key gives its "
        "tenant more users (leave out for a server with auth = none)",
    )
    load.add_argument(
        "--workload",
        choices=("chat", "tool"),
        default="chat",
        help="chat: the model only answers; tool: it writes a file first (default: chat)",
    )
    load.add_argument("--turns", type=_positive_int, default=1, help="messages per session")
    load.add_argument(
        "--words", type=_positive_int, default=40, help="words the model is told to produce"
    )
    load.add_argument(
        "--think-s", type=_seconds, default=0.0, help="pause after each turn (default: 0)"
    )
    load.add_argument(
        "--ramp-s", type=_seconds, default=10.0, help="time over which a level's users start"
    )
    load.add_argument("--hold-s", type=_seconds, default=30.0, help="time each level is measured")
    load.add_argument(
        "--turn-timeout-s",
        type=_seconds,
        default=120.0,
        help="a turn with no run.completed after this long counts as an error",
    )
    load.add_argument(
        "--watch",
        type=_watched,
        action="append",
        metavar="NAME=PID",
        help="report the CPU and memory of this local server process (Linux; repeatable)",
    )
    load.add_argument("--out", type=Path, default=Path("load-results"), help="results folder")
    load.set_defaults(func=_load)
