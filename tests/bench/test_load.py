"""`singletree bench load`: its wire decoding, its report, and whole runs against a real server
and against a scripted one that misbehaves."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import resource
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from singletree.bench import cli, load
from singletree.config import EndpointConfig, Limits, SandboxConfig, ServerConfig
from singletree.events import Event, RunCompleted, RunStarted, SessionConfig
from singletree.protocols import SessionRecord
from singletree.runtime import build_runtime
from singletree.server import build_server

HAS_PROC = Path("/proc/self/stat").exists()
needs_proc = pytest.mark.skipif(not HAS_PROC, reason="needs /proc")


# ---------------------------------------------------------------------------- decoding

frame_text = st.text(st.characters(codec="utf-8", exclude_characters="\n\r"), min_size=1)


def chunked(body: bytes, sizes: list[int]) -> bytes:
    """`body` as a chunked HTTP body cut into chunks of `sizes`, then whatever is left."""
    wire, start = b"", 0
    for size in [*sizes, len(body)]:
        chunk = body[start : start + size]
        start += size
        if chunk:
            wire += f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n"
    return wire + b"0\r\n\r\n"


@given(
    frames=st.lists(frame_text, max_size=6),
    chunk_sizes=st.lists(st.integers(1, 40), max_size=8),
    read_sizes=st.lists(st.integers(1, 40), max_size=12),
)
def test_frames_survive_any_chunking_and_any_split_of_the_socket_reads(
    frames: list[str], chunk_sizes: list[int], read_sizes: list[int]
) -> None:
    sent = [f"event: delta\ndata: {frame}".encode() for frame in frames]
    wire = chunked(b"".join(frame + b"\n\n" for frame in sent), chunk_sizes)
    decoder, received, start = load.SseDecoder(), [], 0
    for size in [*read_sizes, len(wire)]:
        received += decoder.feed(wire[start : start + size])
        start += size

    assert received == sent
    assert decoder.ended


def test_a_stream_that_is_still_open_has_not_ended() -> None:
    decoder = load.SseDecoder()

    assert decoder.feed(b"8\r\n: ping\n\n\r\n3\r\nid:") == [b": ping"]
    assert not decoder.ended


def test_a_frame_gives_its_event_name_and_data_and_a_comment_gives_neither() -> None:
    assert load.frame_fields(b'id: 7\nevent: event\ndata: {"seq":7}') == (b"event", b'{"seq":7}')
    assert load.frame_fields(b": ping") == (b"", b"")


def test_percentiles_are_nearest_rank() -> None:
    ranked = load.percentiles([float(n) for n in range(100, 0, -1)])

    assert ranked == load.Percentiles(p50=50, p95=95, p99=99)
    assert load.percentiles([3.0]) == load.Percentiles(p50=3, p95=3, p99=3)
    assert load.percentiles([]) is None


def test_the_url_names_a_host_and_port_and_nothing_else() -> None:
    assert load.parse_target("http://127.0.0.1:8642") == load.Target("127.0.0.1", 8642, False)
    assert load.parse_target("https://chat.example/") == load.Target("chat.example", 443, True)
    for url in ("ftp://host", "127.0.0.1:8642", "http://host/v1"):
        with pytest.raises(ValueError, match="URL"):
            load.parse_target(url)


def test_messages_are_directives_for_the_scripted_model_on_one_line() -> None:
    assert load.message_text("chat", 3, turn=0) == "!say word0 word1 word2"
    directive, name, arguments = load.message_text("tool", 2, turn=4).split(" ", 2)

    assert (directive, name) == ("!tool", "write_file")
    assert json.loads(arguments) == {"path": "load/turn-4.txt", "content": "word0 word1"}


# ---------------------------------------------------------------------------- the report


def level(users: int, **changes: object) -> load.Level:
    times = load.Percentiles(p50=40, p95=90.4, p99=120)
    base = load.Level(
        users=users,
        hold_s=30,
        completed=600,
        runs_per_s=20,
        first_output_ms=times,
        completion_ms=load.Percentiles(p50=1500, p95=1800, p99=2100),
        errors={},
        streams_dropped=0,
        in_flight=3,
        generator_cpu=0.25,
        loop_lag_p99_ms=1.5,
        load_avg_1m=2.0,
        processes=(load.ProcessUse(name="api", cpu=0.9, rss_mb=210.4),),
        tenants=(),
    )
    return base.model_copy(update=changes)


def report(*levels: load.Level) -> load.Report:
    return load.Report(
        urls=("http://127.0.0.1:8642",),
        workload="chat",
        turns=1,
        words=40,
        think_s=0,
        ramp_s=10,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        levels=levels,
    )


def test_the_table_has_a_row_per_level_and_notes_for_errors_and_tenants() -> None:
    tenant = load.TenantLevel(
        key=2, users=25, completed=80, first_output_ms=None, completion_ms=None
    )
    busy = level(300, errors={"timeout": 2, "http_429": 5}, completion_ms=None, tenants=(tenant,))

    header, units, first, second, *notes = load.render_table(report(level(100), busy)).splitlines()

    assert header.split()[:2] == ["users", "runs/s"]
    assert "p50/p95/p99" in units
    assert first.split() == [
        *("100", "20.0", "40/90/120", "1500/1800/2100", "0", "0", "3", "0.25", "1.5", "2.0"),
        *("api", "0.90,", "210"),
    ]
    assert second.split()[:5] == ["300", "20.0", "40/90/120", "-", "7"]
    assert notes == [
        "errors at 300 users: http_429=5, timeout=2",
        "at 300 users, key 2 (25 users): 80 runs, first output ms -, completed ms -",
    ]


@needs_proc
def test_a_process_is_read_from_proc() -> None:
    before = load.read_process(os.getpid())
    sum(n * n for n in range(200_000))
    after = load.read_process(os.getpid())

    assert after.cpu_s >= before.cpu_s >= 0
    assert after.rss_bytes > 1_000_000


def test_the_soft_fd_limit_is_raised_when_the_hard_limit_allows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limits = [(1024, 4096)]
    monkeypatch.setattr(resource, "getrlimit", lambda _which: limits[-1])
    monkeypatch.setattr(resource, "setrlimit", lambda _which, limit: limits.append(limit))

    load.raise_fd_limit(512)
    assert limits == [(1024, 4096)]

    load.raise_fd_limit(3000)
    assert limits[-1] == (3000, 4096)

    with pytest.raises(ValueError, match="may open only 4096"):
        load.raise_fd_limit(5000)


# ---------------------------------------------------------------------------- the command


def parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="singletree")
    cli.add_bench_commands(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(argv)


def test_bad_input_ends_in_a_message_and_exit_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "keys"
    empty.write_text("\n")
    common = ("bench", "load", "--out", str(tmp_path / "out"))
    for arguments, message in (
        (("--url", "http://127.0.0.1:1", "--users", "300", "100"), "ascending"),
        (("--url", "127.0.0.1:1", "--users", "1"), "URL"),
        (("--url", "http://127.0.0.1:1", "--users", "1", "--keys", str(empty)), "holds no key"),
    ):
        args = parse(*common, *arguments)

        assert args.func(args) == 2
        assert message in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


# ---------------------------------------------------------------------------- whole runs


@contextlib.asynccontextmanager
async def real_server(root: Path) -> AsyncIterator[tuple[load.Target, tuple[str, str]]]:
    """The real server on a loopback port with the scripted model, and a key for each of
    two tenants."""
    config = ServerConfig(
        database_url="memory://",
        endpoints=(
            EndpointConfig(name="default", base_url="", model="scripted", backend="scripted"),
        ),
        sandbox=SandboxConfig(driver="unsafe-process", root=root),
        limits=Limits(requests_per_minute=1_000_000),
    )
    runtime = await build_runtime(config)
    secrets = []
    for name in ("first", "second"):
        tenant = await runtime.store.create_tenant(name)
        secrets.append((await runtime.store.create_api_key(tenant.id))[1])
    listener = socket.create_server(("127.0.0.1", 0))
    server = build_server(runtime)
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        yield load.Target("127.0.0.1", listener.getsockname()[1], False), (secrets[0], secrets[1])
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, 10)


@pytest.mark.parametrize("workload", ["chat", "tool"])
async def test_users_complete_runs_against_the_real_server(
    workload: load.Workload, tmp_path: Path
) -> None:
    seen: list[int] = []
    async with real_server(tmp_path) as (target, (first, second)):
        options = load.Options(
            targets=(target,),
            users=(2, 4),
            keys=(first, first, second),
            workload=workload,
            turns=2,
            words=3,
            ramp_s=0.02,
            hold_s=1.0,
            turn_timeout_s=20,
            watch=(("self", os.getpid()),) if HAS_PROC else (),
        )
        result = await load.run_load(options, lambda so_far: seen.append(len(so_far.levels)))

    assert seen == [1, 2]
    assert [held.users for held in result.levels] == [2, 4]
    for held in result.levels:
        assert held.completed > 0
        assert held.errors == {}
        assert held.streams_dropped == 0
        assert held.runs_per_s == pytest.approx(held.completed / held.hold_s)
        assert held.first_output_ms is not None
        assert held.completion_ms is not None
        assert held.first_output_ms.p50 <= held.completion_ms.p99
        assert [process.name for process in held.processes] == [n for n, _ in options.watch]
    # User n takes key n modulo 3, and the first two of those are the same tenant.
    assert [(t.key, t.users) for t in result.levels[1].tenants] == [(1, 3), (2, 1)]
    assert sum(t.completed for t in result.levels[1].tenants) == result.levels[1].completed


class FlakyServer:
    """Speaks just enough of the API to be driven, and does what real servers do on a bad
    day: closes idle connections, refuses a request and says when to come back, and ends a
    stream half way through a run.
    """

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str | None]] = []  # method, path, Last-Event-ID
        self._posts = 0
        self._streams = 0

    async def __call__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            request_line, *lines = head.strip().split("\r\n")
            headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines)}
            await reader.readexactly(int(headers.get("content-length", "0")))
            method, path, _ = request_line.split(" ")
            self.requests.append((method, path, headers.get("last-event-id")))
            if path.endswith("/stream"):
                await self._stream(writer)
            elif path.endswith("/messages"):
                self._posts += 1
                refused = self._posts == 2
                self._answer(writer, 429 if refused else 202, b"{}")
            else:
                self._answer(writer, 201, self._session().model_dump_json().encode())
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            return  # the client went away, as it does at the end of a test
        finally:
            writer.close()  # after one response, without saying so: an idle keep-alive timeout

    def _answer(self, writer: asyncio.StreamWriter, status: int, body: bytes) -> None:
        wait = "Retry-After: 1\r\n" if status == 429 else ""
        writer.write(
            f"HTTP/1.1 {status} X\r\n{wait}Content-Length: {len(body)}\r\n\r\n".encode() + body
        )

    async def _stream(self, writer: asyncio.StreamWriter) -> None:
        """The first stream of a session ends after `run.started`; the next one has the rest."""
        self._streams += 1
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
        started = Event(session_id="ses_1", seq=2, ts=_NOW, data=RunStarted(run_id="run_1"))
        ended = Event(
            session_id="ses_1",
            seq=3,
            ts=_NOW,
            data=RunCompleted(run_id="run_1", status="completed"),
        )
        delta = b'event: delta\ndata: {"type":"delta","kind":"text","call_id":"m","text":"hi"}\n\n'
        frames = [_frame(started)] if self._streams % 2 else [delta, _frame(ended)]
        for frame in frames:
            writer.write(f"{len(frame):x}\r\n".encode() + frame + b"\r\n")
        writer.write(b"0\r\n\r\n")

    def _session(self) -> SessionRecord:
        return SessionRecord(
            id="ses_1",
            tenant_id="ten_1",
            title="",
            status="idle",
            config=SessionConfig(),
            head_seq=1,
            created_at=_NOW,
            updated_at=_NOW,
        )


_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _frame(event: Event) -> bytes:
    return f"id: {event.seq}\nevent: event\ndata: {event.model_dump_json()}\n\n".encode()


async def test_a_refusal_is_counted_and_a_dropped_stream_is_reopened_after_the_last_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(load, "_ERROR_PAUSE_S", 0.02)
    monkeypatch.setattr(load, "_RECONNECT_PAUSE_S", 0.02)
    flaky = FlakyServer()
    server = await asyncio.start_server(flaky, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        options = load.Options(
            targets=(load.Target("127.0.0.1", port, False),), users=(1,), ramp_s=0, hold_s=0.4
        )
        result = await load.run_load(options, lambda _report: None)

    (held,) = result.levels
    assert held.errors == {"http_429": 1}
    assert held.completed >= 1
    assert held.streams_dropped >= held.completed
    assert held.first_output_ms is not None
    streams = [last_id for _, path, last_id in flaky.requests if path.endswith("/stream")]
    # A new session's stream starts from 0; the one reopened mid-run resumes after seq 2.
    assert streams[:3] == ["0", "2", "0"]
    # The refusal asked for a second, which is longer than the rest of the hold: the user
    # made the session of the first turn and the one that was refused, and stayed away.
    assert sum(1 for _, path, _ in flaky.requests if path == "/v1/sessions") == 2


async def test_users_are_dealt_out_to_the_urls_in_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(load, "_RECONNECT_PAUSE_S", 0.02)
    first, second = FlakyServer(), FlakyServer()
    async with (
        await asyncio.start_server(first, "127.0.0.1", 0) as one,
        await asyncio.start_server(second, "127.0.0.1", 0) as other,
    ):
        ports = [server.sockets[0].getsockname()[1] for server in (one, other)]
        options = load.Options(
            targets=tuple(load.Target("127.0.0.1", port, False) for port in ports),
            users=(3,),
            ramp_s=0,
            hold_s=0.2,
        )
        result = await load.run_load(options, lambda _report: None)

    def sessions(server: FlakyServer) -> int:
        return sum(1 for _, path, _ in server.requests if path == "/v1/sessions")

    assert result.urls == tuple(f"http://127.0.0.1:{port}" for port in ports)
    # Users 0 and 2 belong to the first URL and user 1 to the second, each for all its sessions.
    assert sessions(first) >= 2
    assert sessions(second) >= 1
