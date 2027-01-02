"""The arena (bench/arena/) without Docker or a model: it reads the suite as Singletree does, tells
every harness the same prompt, hands Singletree a suite its own bench takes, grades a harness's
backups as its own, tells the rig's faults from a harness's fails, records every planned attempt,
and its proxy passes responses through unchanged while it records them. LRAB, a task set from
outside, is read, run and scored as its authors' runner does it, on a made-up tree."""

from __future__ import annotations

import argparse
import dataclasses
import http.client
import importlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from singletree.bench import cli as bench_cli
from singletree.bench.tasks import GRADE_COMMAND, GRADING_DIR, load_suite
from singletree.protocols import HARNESS_DIR
from singletree.settings import load_config

BENCH = Path(__file__).resolve().parents[2] / "bench"


def _import(name: str) -> ModuleType:
    if str(BENCH) not in sys.path:
        sys.path.append(str(BENCH))
    return importlib.import_module(name)


core = _import("arena.core")
harnesses = _import("arena.harnesses")
lrab = _import("arena.lrab")
arena_main = _import("arena.__main__")
proxy = _import("arena.proxy")
rig = _import("arena.rig")
summarise = _import("arena.summarise")


def attempt_of(task_id: str, checks: str, home: Path) -> Any:
    task = core.load_task(BENCH, task_id)
    return core.Attempt(
        task=task,
        repeat=2,
        checks=checks,
        prompt=core.compose_prompt(task, checks),
        budget_s=900,
        model="Qwen3.5-4B-Q4_K_M",
        base_url="http://arena-proxy:8080/v1",
        context_window=16384,
        home=home,
    )


def wait_for(condition: Callable[[], bool], seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_the_arena_reads_every_task_and_its_grader_as_singletree_does() -> None:
    assert (core.HARNESS_DIR, core.GRADING_DIR) == (HARNESS_DIR, GRADING_DIR)
    assert core.GRADE_COMMAND == GRADE_COMMAND
    expected = load_suite(BENCH)
    assert core.task_ids(BENCH) == [task.id for task in expected]
    for task in expected:
        read = core.load_task(BENCH, task.id)
        assert read.prompt == task.spec.prompt
        assert read.workspace == task.workspace
        assert read.grading == task.grading
        assert read.budget == task.spec.budget.model_dump()
        assert [c.command for c in read.checks] == [c.command for c in task.spec.checks]


def test_the_checks_are_named_in_the_prompt_only_when_asked() -> None:
    median = core.load_task(BENCH, "edit-median")
    assert core.compose_prompt(median, "none") == median.prompt
    check = "`python3 -m unittest -q test_statkit`"
    for checks in ("prompt", "native"):
        told = core.compose_prompt(median, checks)
        assert told == f"{median.prompt.rstrip()}\n\nYou can check your work with: {check}\n"
    no_checks = core.load_task(BENCH, "read-env-default")
    assert core.compose_prompt(no_checks, "prompt") == no_checks.prompt


def test_every_harness_has_an_adapter_and_a_dockerfile_that_installs_its_version() -> None:
    assert harnesses.names() == [
        "goose",
        "little-coder",
        "mingbird",
        "mini-swe-agent",
        "opencode",
        "pi",
        "singletree",
    ]
    for name in harnesses.names():
        adapter = harnesses.load(name)
        assert adapter.dockerfile.is_file()
        assert adapter.version
        if name != "singletree":  # which is this checkout
            pinned = adapter.dockerfile.read_text() + json.dumps(adapter.build_args)
            assert adapter.version in pinned
    with pytest.raises(ValueError, match="no such harness"):
        harnesses.load("nope")


OTHERS = [name for name in harnesses.names() if name != "singletree"]


@pytest.mark.parametrize("name", OTHERS)
def test_a_harness_gets_the_prompt_whole_the_proxy_and_the_window(
    name: str, tmp_path: Path
) -> None:
    attempt = attempt_of("edit-median", "prompt", tmp_path)
    launch = harnesses.load(name).launch(attempt)
    files = [path.read_text() for path in tmp_path.rglob("*") if path.is_file()]
    assert attempt.prompt in [launch.argv[-1], *files]
    told = json.dumps([launch.argv, launch.env, files])
    assert "http://arena-proxy:8080" in told
    assert "16384" in json.dumps(launch.settings)


def test_pi_is_told_the_window_and_compacts_before_it_is_full(tmp_path: Path) -> None:
    harnesses.load("pi").launch(attempt_of("edit-median", "none", tmp_path))
    models = json.loads((tmp_path / ".pi" / "agent" / "models.json").read_text())
    [model] = models["providers"]["arena"]["models"]
    assert model == {"id": "Qwen3.5-4B-Q4_K_M", "contextWindow": 16384}
    settings = json.loads((tmp_path / ".pi" / "agent" / "settings.json").read_text())
    assert 0 < settings["compaction"]["reserveTokens"] < model["contextWindow"]


def test_opencode_reads_a_provider_on_its_bundled_package_and_keeps_less_than_the_window(
    tmp_path: Path,
) -> None:
    launch = harnesses.load("opencode").launch(attempt_of("edit-median", "none", tmp_path))
    config = json.loads((tmp_path / ".config" / "opencode" / "opencode.json").read_text())
    provider = config["providers"]["arena"]
    assert provider["package"] == "@opencode/ai/providers/openai-compatible"
    assert provider["settings"]["baseURL"] == "http://arena-proxy:8080/v1"
    assert provider["models"] == {"Qwen3.5-4B-Q4_K_M": {"limit": {"context": 16384}}}
    assert config["compaction"]["keep"]["tokens"] < 16384
    assert launch.argv[launch.argv.index("--model") + 1] == "arena/Qwen3.5-4B-Q4_K_M"
    assert "--auto" in launch.argv


@pytest.mark.parametrize("checks", ["none", "prompt", "native"])
def test_singletree_gets_a_suite_of_one_that_its_own_bench_takes_and_runs_checks_only_natively(
    checks: str, tmp_path: Path
) -> None:
    attempt = attempt_of("edit-median", checks, tmp_path)
    launch = harnesses.load("singletree").launch(attempt)

    [task] = load_suite(tmp_path / "suite")
    original = core.load_task(BENCH, "edit-median")
    assert task.spec.prompt == attempt.prompt
    assert task.workspace == original.workspace
    assert task.spec.budget.model_dump() == original.budget
    named = [check.command for check in task.spec.checks]
    assert named == (["python3 -m unittest -q test_statkit"] if checks == "native" else [])
    assert launch.settings["native_checks"] is (checks == "native")
    stub = tmp_path / "suite" / "tasks" / "edit-median" / "grader" / "grade.sh"
    assert stub.read_text().startswith("exit 1")

    config = load_config(tmp_path / "singletree.toml")
    assert config.sandbox.driver == "unsafe-process"
    assert str(config.sandbox.root) == "/home/arena/workspaces"
    [endpoint] = config.endpoints
    assert endpoint.base_url == "http://arena-proxy:8080/v1"
    assert (endpoint.model, endpoint.context_window) == ("Qwen3.5-4B-Q4_K_M", 16384)

    parser = argparse.ArgumentParser()
    bench_cli.add_bench_commands(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(launch.argv[1:])
    assert (args.retries, args.repeats, args.seed, args.leave_workspaces) == (0, 1, 2, True)
    budget = dict(args.budget)
    assert set(budget) == {"max_steps", "max_seconds", "max_tokens"}
    assert min(int(value) for value in budget.values()) >= 1_000_000


def test_singletree_workspace_is_the_one_session_directory_it_left(tmp_path: Path) -> None:
    adapter = harnesses.load("singletree")
    assert adapter.workspace(tmp_path, tmp_path / "work") is None
    (tmp_path / "workspaces" / ".snapshots" / "ses_1").mkdir(parents=True)
    (tmp_path / "workspaces" / "ses_1").mkdir()
    assert adapter.workspace(tmp_path, tmp_path / "work") == tmp_path / "workspaces" / "ses_1"


@pytest.mark.parametrize("thinking", ["server-default", "off"])
@pytest.mark.parametrize("temp", [None, 0.6])
def test_the_server_sets_a_temperature_only_for_equal_sampling_and_always_the_repeat_as_seed(
    thinking: str, temp: float | None
) -> None:
    model = Path("/cache/Qwen3.5-4B-Q4_K_M.gguf")
    server = rig.ModelServer(Path("/cache/llama-server"), model, "172.17.0.1", 4, thinking, temp)
    argv = server.argv(3)

    def value(flag: str) -> str | None:
        return argv[argv.index(flag) + 1] if flag in argv else None

    assert (value("--temp"), value("--seed")) == (None if temp is None else "0.6", "3")
    assert server.sampling == ("shipped" if temp is None else "equal")
    assert value("--reasoning") == ("off" if thinking == "off" else None)


def test_the_temperature_of_each_call_is_its_own_or_else_the_server_default() -> None:
    fields = {"temperature": {"0.3": 4, rig.NOT_SENT: 2}}
    told = rig.temperatures(fields, 0.800000011920929)  # as /props reports a float32
    assert told == {
        "server_default": "0.8",
        "sent": fields["temperature"],
        "used": {"0.3": 4, "0.8": 2},
    }


def test_the_graded_copy_leaves_out_the_harness_own_folders_at_the_top_only(
    tmp_path: Path,
) -> None:
    left, copy = tmp_path / "left", tmp_path / "copy"
    for path in (".tool/state.json", "src/.tool/kept.txt", "main.py"):
        (left / path).parent.mkdir(parents=True, exist_ok=True)
        (left / path).write_text("x")
    assert rig.copy_tree(left, copy, {".tool"}) == []
    copied = sorted(path.relative_to(copy).as_posix() for path in copy.rglob("*"))
    assert copied == ["main.py", "src", "src/.tool", "src/.tool/kept.txt"]


def _unchanged(task: Any, graded: Path, *allowed: str) -> subprocess.CompletedProcess[str]:
    """The suite's unchanged.py on `graded`, laid out as the grader finds it."""
    for key, data in task.grading.items():
        (graded / key).parent.mkdir(parents=True, exist_ok=True)
        (graded / key).write_bytes(data)
    script = f"{GRADING_DIR}/lib/unchanged.py"
    return subprocess.run(
        [sys.executable, "-I", script, *allowed], cwd=graded, capture_output=True, text=True
    )


def test_mingbird_backup_of_an_edited_file_does_not_fail_an_edit_task_grader(
    tmp_path: Path,
) -> None:
    mingbird = harnesses.load("mingbird")
    median = core.load_task(BENCH, "edit-median")
    assert b'/unchanged.py" statkit.py' in median.grading[f"{GRADING_DIR}/grader/grade.sh"]
    left = tmp_path / "left"
    for path, data in median.workspace.items():
        (left / path).parent.mkdir(parents=True, exist_ok=True)
        (left / path).write_bytes(data)
    (left / "statkit.py").write_bytes(median.workspace["statkit.py"] + b"\n# fixed\n")
    (left / "statkit.py.bak").write_bytes(median.workspace["statkit.py"])

    plain = tmp_path / "plain"
    rig.copy_tree(left, plain)
    assert "added: statkit.py.bak" in _unchanged(median, plain, "statkit.py").stderr

    graded = tmp_path / "graded"
    copy = (mingbird.own_dirs, mingbird.own_suffixes, median.workspace)
    assert rig.copy_tree(left, graded, *copy) == ["statkit.py.bak"]
    done = _unchanged(median, graded, "statkit.py")
    assert (done.returncode, done.stderr) == (0, "")

    # A backup of a file that is not there, and not a task's, is not the harness's bookkeeping.
    (left / "notes.txt.bak").write_text("x")
    kept = tmp_path / "kept"
    assert rig.copy_tree(left, kept, *copy) == ["statkit.py.bak"]
    assert (kept / "notes.txt.bak").is_file()


def test_a_bak_file_the_task_itself_has_is_never_left_out(tmp_path: Path) -> None:
    mingbird = harnesses.load("mingbird")
    task = core.load_task(BENCH, "ground-config-env")
    assert "config/app.prod.yaml.bak" in task.workspace
    left = tmp_path / "left"
    for path, data in task.workspace.items():
        (left / path).parent.mkdir(parents=True, exist_ok=True)
        (left / path).write_bytes(data)
    graded = tmp_path / "graded"
    copy = (mingbird.own_dirs, mingbird.own_suffixes, task.workspace)
    assert rig.copy_tree(left, graded, *copy) == []
    assert _unchanged(task, graded, "config/app.prod.yaml").returncode == 0


def test_no_harness_claims_a_folder_that_a_task_uses_and_suffixes_are_suffixes() -> None:
    tasks = core.load_tasks(BENCH, ["all"])
    adapters = [harnesses.load(name) for name in harnesses.names()]
    rig.check_own_dirs(adapters, tasks)
    median = core.load_task(BENCH, "edit-median")
    for bad in ("statkit.py", "a/b", ".."):
        claims = dataclasses.replace(adapters[0], own_dirs=(bad,))
        with pytest.raises(rig.RigError):
            rig.check_own_dirs([claims], [median])
    for bad in ("bak", ".", "./x", ""):
        claims = dataclasses.replace(adapters[0], own_suffixes=(bad,))
        with pytest.raises(rig.RigError):
            rig.check_own_dirs([claims], [median])


# ---------------------------------------------------------------------------- the proxy


def sse(*chunks: dict[str, Any]) -> list[bytes]:
    """A stream as llama-server sends it: an event per chunk, then the end."""
    events = [b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks]
    return [*events, b"data: [DONE]\n\n"]


def piece(**delta: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": delta}]}


def call_piece(**function: str) -> dict[str, Any]:
    return piece(tool_calls=[{"index": 0, "function": function}])


END = {
    "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
    "timings": {"cache_n": 100, "prompt_n": 20, "predicted_n": 9, "prompt_ms": 800.0},
}
EVENTS = sse(
    piece(role="assistant", reasoning_content="Look"),
    piece(reasoning_content=" first."),
    call_piece(name="bash", arguments='{"com'),
    call_piece(arguments='mand": "ls"}'),
    END,
)
STREAM = b"".join(EVENTS)


def test_a_streamed_tool_call_is_put_together_whatever_the_pieces() -> None:
    reading = proxy.Reading("text/event-stream", "")
    for index in range(len(STREAM)):
        reading.feed(STREAM[index : index + 1])
    reading.finish()
    found = reading.summary(structured=False)
    assert found["kind"] == "tool_call"
    assert found["tool_calls"] == [{"name": "bash", "arguments": '{"command": "ls"}'}]
    assert found["finish_reason"] == "tool_calls"
    assert found["reasoning_chars"] == len("Look first.")
    tokens = (found["prompt_tokens"], found["cached_tokens"], found["generated_tokens"])
    assert tokens == (120, 100, 9)
    assert found["tokens_from"] == "timings"


def test_an_answer_cut_before_the_server_counted_it_is_counted_by_its_pieces() -> None:
    reading = proxy.Reading("text/event-stream", "")
    reading.feed(b"".join(EVENTS[:3]))
    reading.finish()
    found = reading.summary(structured=False)
    assert (found["generated_tokens"], found["tokens_from"], found["prompt_tokens"]) == (
        3,
        "pieces",
        0,
    )


def test_a_tool_call_printed_as_text_is_told_apart_from_text_and_from_a_schema_answer() -> None:
    def kind(content: str, *, structured: bool = False) -> str:
        body = {
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 5},
        }
        reading = proxy.Reading("application/json", "")
        reading.feed(json.dumps(body).encode())
        reading.finish()
        found = reading.summary(structured=structured)
        assert (found["prompt_tokens"], found["tokens_from"]) == (50, "usage")
        return str(found["kind"])

    printed = '<tool_call>\n{"name": "bash", "arguments": {"command": "ls"}}\n</tool_call>'
    fenced = '```json\n{"name": "read", "arguments": {"path": "a.py"}}\n```'
    assert kind(printed) == "text_tool_call"
    assert kind(fenced) == "text_tool_call"
    assert kind("The answer is 45.") == "text"
    assert kind("") == "empty"
    action = '{"thought": "t", "tool": "bash", "args": {"command": "ls"}}'
    assert kind(action, structured=True) == "structured_tool_call"
    assert kind('{"thought": "t", "final": "45"}', structured=True) == "structured"


def test_a_request_is_described_without_its_messages() -> None:
    body = {
        "model": "m",
        "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "do it"}],
        "tools": [{"type": "function", "function": {"name": "bash"}}],
        "temperature": 0.2,
        "seed": 3,
        "response_format": {"type": "json_schema", "json_schema": {"schema": {}}},
    }
    found = proxy.describe_request(json.dumps(body).encode())
    assert (found["messages"], found["roles"], found["tools"]) == (2, ["system", "user"], 1)
    assert found["tool_names"] == ["bash"]
    assert set(found["params"]) == {"model", "temperature", "seed", "response_format"}
    assert found["structured"] is True
    assert found["last_message"] == {"role": "user", "content": "do it", "tool_calls": 0}


class LlamaLike(BaseHTTPRequestHandler):
    """Answers as llama-server does: HTTP/1.1 with keep-alive, a stream in chunks as the events
    come, JSON with a length. A chat request's body decides the rest: "hold" "before" waits for
    `release` before it answers, "between" after the first event; "cut" drops the connection
    after the first event. A wait ends early when the proxy closes the request: `closed`."""

    protocol_version = "HTTP/1.1"
    release: threading.Event
    closed: threading.Event

    def do_GET(self) -> None:
        self._json(b'{"status": "ok"}')

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/v1/chat/completions":
            self._json(b'{"tokens": [1, 2]}')
            return
        if request.get("hold") == "before" and not self._wait():
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self._chunk(EVENTS[0])
        if request.get("cut"):
            self.connection.shutdown(socket.SHUT_RDWR)
            self.close_connection = True
            return
        if request.get("hold") == "between" and not self._wait():
            return
        for event in EVENTS[1:]:
            self._chunk(event)
        self.wfile.write(b"0\r\n\r\n")

    def _wait(self) -> bool:
        """True once released; False if the proxy closed the request first."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not self.release.is_set():
            if proxy._gone(self.connection):
                self.closed.set()
                self.close_connection = True
                return False
            time.sleep(0.02)
        return True

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")

    def _json(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Quiet."""


@pytest.fixture
def served(tmp_path: Path) -> Iterator[SimpleNamespace]:
    """A proxy in front of a fake llama-server: its port, its log folder and call log, and the
    fake's `release` and `closed`. `dead_port` is a port nothing listens on."""
    release, closed = threading.Event(), threading.Event()

    class Upstream(LlamaLike):
        pass

    Upstream.release, Upstream.closed = release, closed
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    upstream.daemon_threads = True

    class Handler(proxy.Handler):
        pass

    Handler.upstream = ("127.0.0.1", upstream.server_address[1])
    Handler.log = proxy.CallLog(tmp_path)
    front = proxy.Server(("127.0.0.1", 0), Handler)
    for server in (upstream, front):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(
        port=front.server_address[1],
        log=tmp_path,
        handler=Handler,
        release=release,
        closed=closed,
    )
    release.set()
    for server in (front, upstream):
        server.shutdown()
        server.server_close()


def calls_of(log: Path) -> list[dict[str, Any]]:
    calls, unreadable = rig.read_calls(log / "calls.jsonl")
    assert unreadable == 0
    return calls


def logged(log: Path, count: int = 1) -> bool:
    """Whether the proxy has written `count` lines: it writes a line after its answer is out."""
    return len(rig.read_calls(log / "calls.jsonl")[0]) >= count


def chat(**extra: Any) -> str:
    return json.dumps(
        {"model": "m", "stream": True, "messages": [{"role": "user", "content": "x"}], **extra}
    )


def test_the_proxy_passes_responses_through_unchanged_and_records_each_call(
    served: SimpleNamespace,
) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
    answers = []
    for method, path, body in (
        ("GET", "/props", None),
        ("POST", "/v1/chat/completions", chat()),
        ("POST", "/tokenize", '{"content": "x"}'),
        ("POST", "/slots/0?action=erase", "{}"),
        ("HEAD", "/props", None),
        ("OPTIONS", "/v1/chat/completions", None),
    ):
        connection.request(method, path, body=body, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        answers.append((response.status, response.getheader("Content-Type"), response.read()))
    connection.close()
    assert wait_for(lambda: logged(served.log, 6))

    refused = b"the arena's proxy does not forward this path\n"
    assert answers == [
        (200, "application/json", b'{"status": "ok"}'),
        (200, "text/event-stream", STREAM),
        (200, "application/json", b'{"tokens": [1, 2]}'),
        (403, "text/plain", refused),
        (403, "text/plain", b""),
        (403, "text/plain", refused),
    ]
    assert (served.log / "first_request.json").read_text() == chat()
    calls = calls_of(served.log)
    assert [(call["method"], call.get("blocked", False)) for call in calls] == [
        ("GET", False),
        ("POST", False),
        ("POST", False),
        ("POST", True),
        ("HEAD", True),
        ("OPTIONS", True),
    ]
    model = calls[1]
    assert (model["kind"], model["prompt_tokens"], model["stream"]) == ("tool_call", 120, True)
    assert model["response_bytes"] == len(STREAM)
    assert not any(call.get("client_gone") or call.get("upstream_error") for call in calls)


def test_the_proxy_passes_each_piece_on_as_the_server_sends_it(served: SimpleNamespace) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", served.port, timeout=15)
    connection.request("POST", "/v1/chat/completions", body=chat(hold="between"))
    response = connection.getresponse()
    # The server sends the rest only when released: a proxy that held the first piece back
    # would give it only with the rest, ten seconds on.
    assert response.read1(65536) == EVENTS[0]
    served.release.set()
    assert response.read() == b"".join(EVENTS[1:])
    connection.close()


def test_a_client_that_leaves_while_the_server_works_has_its_request_closed_at_once(
    served: SimpleNamespace,
) -> None:
    client = socket.create_connection(("127.0.0.1", served.port))
    body = chat(hold="before").encode()
    head = f"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n\r\n"
    client.sendall(head.encode() + body)
    assert wait_for(lambda: bool(served.handler.log.open))
    client.close()
    assert served.closed.wait(3), "the proxy kept the server working for a client that had gone"
    assert wait_for(lambda: logged(served.log))
    [call] = calls_of(served.log)
    assert call["client_gone"] is True
    assert "upstream_error" not in call
    assert "upstream_reset" not in call


def test_a_client_that_leaves_mid_stream_is_recorded_with_what_it_was_sent(
    served: SimpleNamespace,
) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
    connection.request("POST", "/v1/chat/completions", body=chat(hold="between"))
    response = connection.getresponse()
    assert response.read1(65536) == EVENTS[0]
    response.close()
    connection.close()
    assert served.closed.wait(3)
    assert wait_for(lambda: logged(served.log))
    [call] = calls_of(served.log)
    assert call["client_gone"] is True
    assert (call["generated_tokens"], call["tokens_from"]) == (1, "pieces")


def test_a_server_that_drops_the_connection_is_an_upstream_reset_not_a_client_gone(
    served: SimpleNamespace,
) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
    connection.request("POST", "/v1/chat/completions", body=chat(cut=True))
    response = connection.getresponse()
    with pytest.raises(http.client.IncompleteRead):
        response.read()
    connection.close()
    assert wait_for(lambda: logged(served.log))
    [call] = calls_of(served.log)
    assert call["upstream_reset"]
    assert "client_gone" not in call


def test_a_server_that_does_not_answer_gives_a_502_that_is_recorded(
    served: SimpleNamespace,
) -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        dead = free.getsockname()[1]
    served.handler.upstream = ("127.0.0.1", dead)
    connection = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
    connection.request("POST", "/v1/chat/completions", body=chat())
    response = connection.getresponse()
    assert (response.status, response.read()) == (502, b"the model server did not answer\n")
    connection.close()
    assert wait_for(lambda: logged(served.log))
    [call] = calls_of(served.log)
    assert "ConnectionRefusedError" in call["upstream_error"]
    assert rig.account([call])["upstream_errors"] == 1


def test_a_call_in_flight_at_shutdown_is_recorded_once_as_unfinished(
    served: SimpleNamespace,
) -> None:
    answered: list[int] = []

    def ask() -> None:
        connection = http.client.HTTPConnection("127.0.0.1", served.port, timeout=15)
        connection.request("POST", "/v1/chat/completions", body=chat(hold="before"))
        answered.append(connection.getresponse().status)
        connection.close()

    asking = threading.Thread(target=ask)
    asking.start()
    assert wait_for(lambda: bool(served.handler.log.open))
    served.handler.log.finish_all()
    [call] = calls_of(served.log)
    assert call["unfinished"] is True
    served.release.set()
    asking.join(10)
    assert answered == [200]
    assert not wait_for(lambda: logged(served.log, 2), 1.0), "the call was recorded twice"


# ---------------------------------------------------------------------------- an attempt's numbers


def test_an_attempts_numbers_come_from_the_call_log_and_tell_cut_from_aborted_calls() -> None:
    first = {
        "model_call": True,
        "t": 10.0,
        "prompt_tokens": 1000,
        "cached_tokens": 0,
        "generated_tokens": 50,
        "seconds": 40.0,
        "tools": 4,
        "params": {"temperature": "0.2", "seed": "1", "response_format": '{"type": "json"}'},
        "kind": "structured_tool_call",
        "finish_reason": "stop",
        "reasoning_chars": 0,
        "tokens_from": "timings",
        "prompt_ms": 38000.0,
        "predicted_ms": 5000.0,
    }
    second = {
        "model_call": True,
        "t": 50.0,
        "prompt_tokens": 1200,
        "cached_tokens": 1000,
        "generated_tokens": 30,
        "seconds": 10.0,
        "kind": "text",
        "finish_reason": "stop",
        "reasoning_chars": 700,
        "tokens_from": "timings",
        "prompt_ms": 7600.0,
        "predicted_ms": 3000.0,
    }
    # The harness dropped this one itself (a client timeout), long before the kill at 200.
    aborted = {"model_call": True, "t": 60.0, "seconds": 5.0, "client_gone": True}
    aborted |= {"generated_tokens": 7, "tokens_from": "pieces", "kind": "text"}
    # These two the end of the attempt cut: one still running, one whose client the kill ended.
    killed = {"model_call": True, "t": 190.0, "seconds": 10.5, "client_gone": True}
    killed |= {"generated_tokens": 3, "tokens_from": "pieces", "kind": "text"}
    calls = [
        {"model_call": False, "path": "/props"},
        first,
        second,
        aborted,
        killed,
        {"model_call": True, "unfinished": True, "seconds": 3.0},
        {"model_call": False, "blocked": True},
    ]
    found = rig.account(calls, killed_at=200.0)
    assert (found["model_calls"], found["completed_calls"]) == (5, 2)
    tokens = (found["prompt_tokens"], found["cached_tokens"], found["generated_tokens"])
    assert tokens == (2200, 1000, 80)
    assert (found["aborted_calls"], found["aborted_generated_tokens"]) == (1, 7)
    assert found["call_seconds"] == [40.0, 10.0, 5.0, 10.5, 3.0]
    assert (found["first_request_tokens"], found["first_request_tools"]) == (1000, 4)
    fields = found["request_fields"]
    assert fields["temperature"] == {"0.2": 1, rig.NOT_SENT: 4}
    assert fields["top_p"] == {rig.NOT_SENT: 5}
    assert "response_format" not in fields
    responses = {"structured_tool_call": 1, "text": 1, "aborted": 1, "cut": 2}
    assert found["responses"] == responses
    counts = (found["reasoning_calls"], found["unfinished_calls"], found["blocked_calls"])
    assert counts == (1, 2, 1)
    assert found["upstream_errors"] == 0
    assert found["prompt_per_s"] == round(1000 * 1200 / 45600, 2)
    assert found["generated_per_s"] == 10.0
    # Without a kill, a client that went is the harness's own doing.
    assert rig.account(calls)["aborted_calls"] == 2


def test_a_call_log_line_cut_short_is_counted_and_not_fatal(tmp_path: Path) -> None:
    log = tmp_path / "calls.jsonl"
    log.write_text('{"model_call": true, "n": 1}\n[1]\n{"model_call": tr')
    assert rig.read_calls(log) == ([{"model_call": True, "n": 1}], 2)
    assert rig.read_calls(tmp_path / "none.jsonl") == ([], 0)


# ---------------------------------------------------------------------------- an attempt and a run


@dataclasses.dataclass
class FakeServer:
    """What Run asks of the model server, without one."""

    dies: bool = False
    model: Path = Path("/cache/Qwen3.5-4B-Q4_K_M.gguf")
    thinking: str = "off"
    temp: float | None = None
    sampling: str = "shipped"
    url: str = "http://172.17.0.1:8081"
    context: int = 16384

    def start(self, log: Path, seed: int) -> None:
        log.write_text("")

    def defaults(self) -> dict[str, Any]:
        return {"temperature": 0.8}

    def alive(self) -> bool:
        return not self.dies

    def stop(self) -> None:
        pass


ONE_CALL = [
    {
        "model_call": True,
        "t": 1.0,
        "seconds": 2.0,
        "kind": "tool_call",
        "prompt_tokens": 900,
        "tokens_from": "timings",
    }
]
CUT_BY_THE_KILL = [{**ONE_CALL[0], "t": 1000.0, "seconds": 5.0, "client_gone": True}]


@dataclasses.dataclass
class Scene:
    """What the rig meets in one attempt: each field is one thing that can go wrong."""

    calls: list[dict[str, Any]] = dataclasses.field(default_factory=lambda: ONE_CALL)
    exit_code: int | None = 0
    timed_out: bool = False
    server_dies: bool = False
    proxy_running: bool = True
    proxy_log: str = ""
    grader_code: int = 1
    grader_out: str = "grader said so"


SCENES = {
    "a wrong answer": (Scene(), "fail"),
    "a right answer": (Scene(grader_code=0), "pass"),
    "out of time": (Scene(CUT_BY_THE_KILL, 137, timed_out=True, grader_code=0), "fail"),
    "docker run failed": (Scene(exit_code=125), "rig_error"),
    "no such command": (Scene(exit_code=127), "rig_error"),
    "the server died": (Scene(server_dies=True), "rig_error"),
    "the proxy died": (Scene(proxy_running=False), "rig_error"),
    "the proxy failed": (Scene(proxy_log=f"{proxy.PROXY_FAULT} while handling"), "rig_error"),
    "the server went away": (Scene([{**ONE_CALL[0], "upstream_reset": "x"}]), "rig_error"),
    "no model call": (Scene(calls=[], exit_code=1), "rig_error"),
    "the grader's docker failed": (Scene(grader_code=125), "rig_error"),
}


def run_in(tmp_path: Path, scene: Scene, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A Run whose Docker, proxy and harness container are fakes that act out `scene`."""

    def docker(*args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        answers = {
            "inspect": (0, "true" if scene.proxy_running else "false"),
            "logs": (0, scene.proxy_log),
            "run": (scene.grader_code, scene.grader_out),
        }
        code, out = answers.get(args[0], (0, ""))
        return subprocess.CompletedProcess(["docker", *args], code, out, "")

    def start_proxy(directory: Path, upstream: str) -> None:
        directory.mkdir(parents=True)
        lines = "".join(json.dumps(call) + "\n" for call in scene.calls)
        (directory / "calls.jsonl").write_text(lines)

    def run_harness(*args: Any) -> Any:
        return rig.Ran(scene.exit_code, scene.timed_out, 30.0, 1000.0 if scene.timed_out else None)

    monkeypatch.setattr(rig, "_docker", docker)
    monkeypatch.setattr(rig, "_start_proxy", start_proxy)
    monkeypatch.setattr(rig, "_run_harness", run_harness)
    run = rig.Run(tmp_path / "out", FakeServer(dies=scene.server_dies), "none", 900)
    run.out.mkdir(parents=True)
    run.conditions = {"machine": {"cpu": "test"}}
    return run


@pytest.mark.parametrize("name", SCENES)
def test_an_attempt_tells_the_rig_faults_from_the_harness_fails(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, expected = SCENES[name]
    run = run_in(tmp_path, scene, monkeypatch)
    median = core.load_task(BENCH, "edit-median")
    record = run.attempt(harnesses.load("pi"), median, 1)
    assert record["status"] == expected
    assert record["pass"] is (expected == "pass")
    assert (record["rig_error"] is not None) is (expected == "rig_error")
    assert record["temperature"]["server_default"] == "0.8"
    [line] = (run.out / "attempts.jsonl").read_text().splitlines()
    assert json.loads(line)["status"] == expected


def test_an_unreadable_harness_log_is_noted_and_the_run_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = run_in(tmp_path, Scene(), monkeypatch)

    def half_written(home: Path) -> dict[str, object]:
        return {"steps": json.loads('{"steps": 3')}

    pi = dataclasses.replace(harnesses.load("pi"), extras=half_written)
    record = run.attempt(pi, core.load_task(BENCH, "edit-median"), 1)
    assert record["extras"]["unreadable"].startswith("JSONDecodeError")
    assert record["status"] == "fail"
    empty = tmp_path / "home" / "bench-out"
    empty.mkdir(parents=True)
    (empty / "attempts.jsonl").write_text("")
    assert "unreadable" in rig._extras(harnesses.load("singletree"), tmp_path / "home")


def test_every_planned_attempt_is_recorded_when_the_deadline_or_a_stop_leaves_it_unmade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapters = [harnesses.load("pi"), harnesses.load("goose")]
    tasks = core.load_tasks(BENCH, ["edit-median", "read-env-default"])

    past = run_in(tmp_path / "past", Scene(), monkeypatch)
    past.run_all(adapters, tasks, 1, deadline=time.time())
    lines = [json.loads(line) for line in (past.out / "attempts.jsonl").read_text().splitlines()]
    assert [line["status"] for line in lines] == ["skipped"] * 4
    assert "deadline" in lines[0]["reason"]
    planned = json.loads((past.out / "run.json").read_text())["planned"]
    assert planned == [
        ["edit-median", 1, "pi"],
        ["edit-median", 1, "goose"],
        ["read-env-default", 1, "goose"],  # the harnesses take turns at going first
        ["read-env-default", 1, "pi"],
    ]

    stopped = run_in(tmp_path / "stopped", Scene(), monkeypatch)
    made: list[str] = []

    def attempt(adapter: Any, task: Any, repeat: int) -> None:
        made.append(adapter.name)
        if len(made) == 2:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)  # the stop comes here
        stopped._record({**stopped._identity(adapter, task, repeat), "status": "fail"})

    monkeypatch.setattr(stopped, "attempt", attempt)
    handler = signal.getsignal(signal.SIGTERM)
    with pytest.raises(rig.Stopped):
        stopped.run_all(adapters, tasks, 1, deadline=None)
    assert signal.getsignal(signal.SIGTERM) == handler
    lines = [json.loads(line) for line in (stopped.out / "attempts.jsonl").read_text().splitlines()]
    assert [line["status"] for line in lines] == ["fail", "skipped", "skipped", "skipped"]
    assert "SIGTERM during this attempt" in lines[1]["reason"]
    assert "before this attempt" in lines[2]["reason"]


def test_a_run_refuses_a_harness_or_task_named_twice_and_an_out_with_attempts(
    tmp_path: Path,
) -> None:
    run = rig.Run(tmp_path, FakeServer(), "none", 900)
    pi, median = harnesses.load("pi"), core.load_task(BENCH, "edit-median")
    with pytest.raises(rig.RigError, match="harness named twice: pi"):
        run.prepare([pi, pi], [median])
    with pytest.raises(rig.RigError, match="task named twice: edit-median"):
        run.prepare([pi], [median, median])
    (tmp_path / "attempts").mkdir()
    with pytest.raises(rig.RigError, match="already holds results"):
        run.prepare([pi], [median])


# ---------------------------------------------------------------------------- the summary


def record(
    harness: str, task: str = "edit-median", repeat: int = 1, **fields: Any
) -> dict[str, Any]:
    base = {
        "harness": harness,
        "harness_version": "1",
        "suite": "bench",
        "task": task,
        "repeat": repeat,
        "model": "Qwen3.5-4B-Q4_K_M.gguf",
        "checks": "none",
        "budget_s": 900,
        "thinking": "off",
        "sampling": "shipped",
        "temp": None,
        "status": "fail",
        "pass": False,
        "timed_out": False,
        "rig_error": None,
        "seconds": 100.0,
        "model_calls": 4,
        "first_request_tokens": 1000,
        "prompt_tokens": 5000,
        "cached_tokens": 3000,
        "generated_tokens": 200,
        "responses": {"tool_call": 3, "text": 1},
    }
    return {**base, **fields}


PASS = {"status": "pass", "pass": True}
LINES = [
    record("pi", "a", seconds=50.0, **PASS),
    record("pi", "b", timed_out=True, seconds=900.0, responses={"text": 2}),
    record("pi", "c", status="rig_error", rig_error="the model server stopped"),
    record("singletree", "a", responses={"structured": 5}),
    record("singletree", "b", responses={"structured_tool_call": 4, "structured": 1}, **PASS),
    record("singletree", "c", **PASS),
    record("singletree", "d", status="skipped", reason="not started"),
]


def test_the_summary_rates_each_harness_over_its_conclusive_attempts_only() -> None:
    rows = {row["harness"]: row for row in summarise.rows(LINES)}
    pi, singletree = rows["pi"], rows["singletree"]
    assert (pi["planned"], pi["conclusive"], pi["passes"], pi["pass_rate"]) == (3, 2, 1, 0.5)
    assert (pi["timeouts"], pi["rig_errors"], pi["skipped"], pi["median_s"]) == (1, 1, 0, 475.0)
    assert (singletree["planned"], singletree["conclusive"], singletree["passes"]) == (4, 3, 2)
    assert (pi["no_tool_call"], singletree["no_tool_call"]) == (1, 1)


def test_the_summary_compares_over_the_pairs_conclusive_for_every_harness() -> None:
    found, kept, pairs = summarise.paired(LINES)
    assert (kept, pairs) == (2, 4)  # a and b; c lost a rig error, d was never made
    assert {row["harness"]: row["passes"] for row in found} == {"pi": 1, "singletree": 1}


def write(path: Path, *lines: dict[str, Any]) -> str:
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return str(path)


def test_the_summary_lists_what_it_did_not_count_and_marks_the_native_checks_arm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert summarise.main([write(tmp_path / "a.jsonl", *LINES)]) == 0
    out = capsys.readouterr().out
    assert "Over the 2 (task, repeat) pairs conclusive for every harness (2 of 4 left out)" in out
    assert "c.1 pi: rig_error: the model server stopped" in out
    assert "d.1 singletree: skipped: not started" in out
    native = [record("pi", checks="native"), record("singletree", checks="native")]
    assert summarise.main([write(tmp_path / "b.jsonl", *native)]) == 0
    assert "checks native (Singletree's check loop on)" in capsys.readouterr().out


def test_the_summary_adds_attempts_a_run_planned_and_never_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    conditions = {key: record("pi")[key] for key in summarise.ARM}
    planned = [["edit-median", 1, "pi"], ["edit-median", 1, "singletree"]]
    conditions |= {"harnesses": {"pi": "1", "singletree": "1"}, "planned": planned}
    (tmp_path / "run.json").write_text(json.dumps(conditions))
    assert summarise.main([write(tmp_path / "attempts.jsonl", record("pi"))]) == 0
    assert "edit-median.1 singletree: skipped: no line" in capsys.readouterr().out


@pytest.mark.parametrize(
    "other",
    [
        {"budget_s": 60},
        {"thinking": "server-default"},
        {"checks": "prompt"},
        {"sampling": "equal", "temp": 0.6},
        {"model": "Qwen3.5-2B-Q4_K_M.gguf"},
        {"harness_version": "0.2.1+abc1234"},
    ],
)
def test_the_summary_refuses_mixed_conditions_unless_told_to_keep_them_apart(
    other: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = write(tmp_path / "a.jsonl", record("singletree", **PASS), record("pi"))
    second = write(tmp_path / "b.jsonl", record("singletree", task="b", **other))
    assert summarise.main([first, second]) == 2
    assert "different conditions" in capsys.readouterr().err
    assert summarise.main(["--arms", first, second]) == 0
    out = capsys.readouterr().out
    if "harness_version" in other:
        assert "singletree 0.2.1+abc1234" in out
        assert "singletree 1" in out
    else:
        assert out.count("Each harness over its conclusive attempts") == 2


def test_the_summary_refuses_the_same_attempt_twice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = write(tmp_path / "a.jsonl", record("pi"))
    again = write(tmp_path / "b.jsonl", record("pi", **PASS))
    assert summarise.main([first, again]) == 2
    assert "edit-median.1 pi" in capsys.readouterr().err


# ---------------------------------------------------------------------------- LRAB, from outside

FAKE_PROMPT = "You are an autonomous agent. Fix inventory.py so that its tests pass.\n"
SCORE = {"task_id": "WF-04", "milestone_score": 1.0, "final_score": 0.5, "total": 0.786}


def fake_lrab(root: Path) -> Path:
    """A made-up tree in LRAB's layout, not their data: two tasks and a held-out one."""
    tree = root / "bench" / "lrab"
    files = {
        "fixtures/buggy_project/inventory.py": "def total(items):\n    return 0\n",
        "fixtures/buggy_project/test_inventory.py": "from inventory import total\n",
        "fixtures/pkg/m01.py": "X = 1\n",
        "fixtures/pkg/sub/m02.py": "Y = 2\n",
        "scoring/score_task.py": "raise SystemExit('never run here')\n",
    }
    wf = [f"fixtures/buggy_project/{name}" for name in ("inventory.py", "test_inventory.py")]
    specs = {
        "tasks/tier2_synthesis/WF-04": {
            "fixtures": [*wf, "fixtures/gone.csv"],
            "prompt": FAKE_PROMPT,
        },
        "tasks/tier4_longhorizon/LH-03": {"fixtures": ["fixtures/pkg"], "kill_at_pct": 50},
        "tasks_heldout/tier1_retrieval/HWF-01": {"fixtures": []},
    }
    for path, text in files.items():
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text(text)
    for path, spec in specs.items():
        task_id = path.rsplit("/", 1)[1]
        whole = {"id": task_id, "prompt": f"Do {task_id}.", "max_wall_minutes": 60, **spec}
        whole["milestones"] = [{"artifact": "fix_summary.md", "check": "exists"}]
        (tree / f"{path}.json").parent.mkdir(parents=True, exist_ok=True)
        (tree / f"{path}.json").write_text(json.dumps(whole))
    return tree


def scored_task(root: Path) -> Any:
    [task] = lrab.load_tasks(fake_lrab(root / "theirs"), "lrab", ["WF-04"])
    return task


def lrab_attempt(task: Any, home: Path) -> Any:
    home.mkdir(parents=True, exist_ok=True)
    return core.Attempt(
        task=task,
        repeat=1,
        checks="none",
        prompt=core.compose_prompt(task, "none"),
        budget_s=task.clock_s,
        model="Qwen3.5-4B-Q4_K_M",
        base_url="http://arena-proxy:8080/v1",
        context_window=lrab.CONTEXT_WINDOW,
        home=home,
    )


def test_an_lrab_task_is_their_prompt_their_fixtures_at_the_top_and_their_clock(
    tmp_path: Path,
) -> None:
    root = fake_lrab(tmp_path)
    lh, wf = lrab.load_tasks(root, "lrab", ["all"])
    assert (lh.id, wf.id) == ("LH-03", "WF-04")
    assert core.compose_prompt(wf, "none") == core.compose_prompt(wf, "prompt") == FAKE_PROMPT
    assert wf.workspace == {
        "inventory.py": b"def total(items):\n    return 0\n",
        "test_inventory.py": b"from inventory import total\n",
        "task_input.txt": FAKE_PROMPT.encode(),
    }
    assert set(lh.workspace) == {"pkg/m01.py", "pkg/sub/m02.py", "task_input.txt"}
    assert (wf.grading, wf.checks, wf.suite) == ({}, (), "lrab")
    assert (wf.clock_s, wf.kill_at_pct, lh.clock_s, lh.kill_at_pct) == (5400, None, 10800, 50)
    assert wf.scorer.root == root
    assert wf.scorer.argv == (
        "python3",
        "/lrab/scoring/score_task.py",
        "--task",
        "/lrab/tasks/tier2_synthesis/WF-04.json",
        "--workdir",
        "/workspace",
        "--no-judge",
    )
    rig.check_own_dirs([harnesses.load(name) for name in harnesses.names()], [wf, lh])
    [held] = lrab.load_tasks(root, "lrab-heldout", ["HWF-01"])
    assert held.suite == "lrab-heldout"
    assert held.scorer.argv[3] == "/lrab/tasks_heldout/tier1_retrieval/HWF-01.json"
    with pytest.raises(ValueError, match="no such task in lrab: HWF-01"):
        lrab.load_tasks(root, "lrab", ["HWF-01"])


def test_lrab_is_cloned_anew_at_the_tag_mingbird_is_built_from_and_refused_at_another_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mingbird = _import("arena.harnesses.mingbird")
    assert f"v{mingbird.VERSION}" == lrab.TAG
    assert mingbird.COMMIT == lrab.COMMIT
    heads = [lrab.COMMIT, "0" * 40]
    commands: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(argv)
        if argv[1] == "clone":
            Path(argv[-1]).mkdir(parents=True)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, heads.pop(0) + "\n", "")

    monkeypatch.setattr(lrab.subprocess, "run", run)
    clone = tmp_path / f"mingbird-{lrab.COMMIT}"
    (clone / "left-from-before").mkdir(parents=True)
    assert lrab.fetch(tmp_path) == clone / "bench" / "lrab"
    assert not (clone / "left-from-before").exists()
    assert commands[0][:7] == ["git", "clone", "--quiet", "--depth", "1", "--branch", lrab.TAG]
    with pytest.raises(ValueError, match=f"not {lrab.COMMIT}"):
        lrab.fetch(tmp_path)


@pytest.mark.parametrize(
    ("code", "printed", "score", "fault"),
    [
        (0, json.dumps(SCORE), 0.786, None),
        (0, json.dumps({**SCORE, "total": 1.0}), 1.0, None),
        (1, "Traceback (most recent call last):", None, "the scorer failed (exit 1)"),
        (124, "", None, "the scorer failed (exit 124)"),
        (0, "[]", None, "the scorer gave no score"),
    ],
)
def test_their_scorer_runs_unmodified_with_no_network_and_their_files_read_only(
    code: int,
    printed: str,
    score: float | None,
    fault: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = scored_task(tmp_path)
    left = tmp_path / "left"
    left.mkdir()
    (left / "inventory.py").write_text("def total(items):\n    return sum(items)\n")
    (left / "todo.json").write_text("[]")  # Mingbird's own
    seen: list[tuple[str, ...]] = []

    def docker(*args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        return subprocess.CompletedProcess(["docker", *args], code, printed, "")

    monkeypatch.setattr(rig, "_docker", docker)
    graded = rig.grade(task, left, tmp_path / "attempt", harnesses.load("mingbird"))
    [args] = seen
    assert args[args.index("--network") + 1] == "none"
    volumes = [args[index + 1] for index, part in enumerate(args) if part == "--volume"]
    assert volumes == [
        f"{tmp_path / 'attempt' / 'graded'}:/workspace",
        f"{task.scorer.root}:/lrab:ro",
    ]
    assert args[args.index(rig.BASE_IMAGE) + 1 :] == ("timeout", "900", *task.scorer.argv)
    assert (graded.score, graded.passes) == (score, score == 1.0)
    assert (graded.fault or "")[: len(fault or "")] == (fault or "")
    assert (graded.fault is None) is (fault is None)
    assert (tmp_path / "attempt" / "score.json").read_text() == printed
    assert [path.name for path in (tmp_path / "attempt" / "graded").iterdir()] == ["inventory.py"]
    nothing = rig.grade(task, None, tmp_path / "attempt", harnesses.load("mingbird"))
    assert (nothing.score, nothing.passes, nothing.fault) == (0.0, False, None)


def test_the_harness_container_mounts_its_workspace_and_home_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    class Process:
        def __init__(self, command: list[str], **kwargs: Any) -> None:
            started.append(command)

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(rig.subprocess, "Popen", Process)
    monkeypatch.setattr(rig, "_docker", lambda *args, **kwargs: None)
    ran = rig._run_harness(harnesses.load("mingbird"), ["true"], {}, tmp_path, 60)
    [command] = started
    volumes = [command[index + 1] for index, part in enumerate(command) if part == "--volume"]
    assert volumes == [f"{tmp_path / 'work'}:/workspace", f"{tmp_path / 'home'}:/home/arena"]
    assert command[command.index("--network") + 1] == "arena"
    assert (ran.code, ran.timed_out) == (0, False)


def test_a_task_that_names_kill_at_pct_is_killed_there_and_started_again_for_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budgets: list[float] = []
    endings: list[Any] = []

    def run_harness(*args: Any) -> Any:
        budgets.append(args[-1])
        return endings.pop(0)

    monkeypatch.setattr(rig, "_run_harness", run_harness)
    launch, pi = core.Launch(argv=["go"]), harnesses.load("pi")

    endings[:] = [rig.Ran(None, True, 5401.0, 1000.0), rig.Ran(0, False, 600.0, None)]
    ran, turns = rig._run_in_turns(pi, launch, tmp_path, 10800, 50)
    assert budgets == [5400, 5400]
    assert (ran.code, ran.timed_out, ran.seconds, ran.killed_at) == (0, False, 6001.0, None)
    assert ran.restarted is not None
    assert ran.restarted[0] == 1000.0 < ran.restarted[1]
    assert turns == {"kill_at_pct": 50, "killed": True, "seconds": [5401.0, 600.0]}
    assert "started again" in (tmp_path / "stdout.txt").read_text()

    budgets.clear()
    endings[:] = [rig.Ran(0, False, 300.0, None)]  # done before the kill: not started again
    ran, turns = rig._run_in_turns(pi, launch, tmp_path, 10800, 50)
    assert (budgets, ran.restarted, turns) == ([5400], None, {"kill_at_pct": 50, "killed": False})

    budgets.clear()
    endings[:] = [rig.Ran(0, False, 300.0, None)]
    ran, turns = rig._run_in_turns(pi, launch, tmp_path, 5400, None)  # a task without it: once
    assert (budgets, ran.seconds, turns) == ([5400], 300.0, None)


def test_a_call_whose_client_went_at_the_kill_before_a_restart_is_cut_not_aborted() -> None:
    gone = {"model_call": True, "client_gone": True, "seconds": 2.0}
    window = (1000.0, 1030.0)
    assert rig.ending({**gone, "t": 999.0}, None, window) == "cut"
    assert rig.ending({**gone, "t": 1100.0}, None, window) == "aborted"  # the harness's doing
    assert rig.ending({**gone, "t": 1100.0}, 1101.0, window) == "cut"  # the final kill's


@pytest.mark.parametrize(
    ("scene", "status", "score"),
    [
        (Scene(grader_code=0, grader_out=json.dumps(SCORE)), "fail", 0.786),
        (Scene(grader_code=0, grader_out=json.dumps({**SCORE, "total": 1.0})), "pass", 1.0),
        (
            Scene(CUT_BY_THE_KILL, 137, True, grader_code=0, grader_out=json.dumps(SCORE)),
            "fail",
            0.0,
        ),
        (Scene(grader_code=1, grader_out="Traceback"), "rig_error", None),
        (Scene(server_dies=True, grader_code=0, grader_out=json.dumps(SCORE)), "rig_error", None),
    ],
)
def test_an_lrab_attempt_records_their_score_zero_out_of_time_and_none_on_a_rig_error(
    scene: Scene, status: str, score: float | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = run_in(tmp_path, scene, monkeypatch)
    record = run.attempt(harnesses.load("mingbird"), scored_task(tmp_path), 1)
    assert (record["status"], record["score"]) == (status, score)
    assert (record["suite"], record["budget_s"]) == ("lrab", 5400)
    work = run.out / "attempts" / "WF-04.1.mingbird" / "work"
    names = sorted(path.name for path in work.iterdir())
    assert names == ["inventory.py", "task_input.txt", "test_inventory.py"]
    assert (work / "task_input.txt").read_text() == FAKE_PROMPT
    if scene.grader_code == 0:
        assert record["scorer"]["total"] == json.loads(scene.grader_out)["total"]


def test_mingbird_on_lrab_is_started_as_their_runner_starts_it(tmp_path: Path) -> None:
    home = tmp_path / "home"
    launch = harnesses.load("mingbird").launch(lrab_attempt(scored_task(tmp_path), home))
    assert launch.argv[-2:] == ["/workspace/task_input.txt", "/workspace"]
    assert "--new" not in launch.argv
    assert (launch.env["AGENT_SLIM_OUTPUT"], launch.env["AGENT_CTX"]) == ("0", "32768")
    assert not (home / "task.md").exists()


def test_singletree_gets_an_lrab_task_that_its_own_bench_takes(tmp_path: Path) -> None:
    task, home = scored_task(tmp_path), tmp_path / "home"
    launch = harnesses.load("singletree").launch(lrab_attempt(task, home))
    [loaded] = load_suite(home / "suite")
    assert loaded.id == launch.argv[launch.argv.index("--task") + 1] == "wf-04"
    assert loaded.spec.prompt == FAKE_PROMPT
    assert loaded.workspace == task.workspace
    assert loaded.spec.budget.max_seconds == 5400


def test_singletree_started_again_is_graded_on_the_session_it_made_last(tmp_path: Path) -> None:
    first, second = tmp_path / "workspaces" / "ses_b", tmp_path / "workspaces" / "ses_a"
    first.mkdir(parents=True)
    second.mkdir()
    os.utime(first, (1000, 1000))
    os.utime(second, (2000, 2000))
    assert harnesses.load("singletree").workspace(tmp_path, tmp_path / "work") == second


def test_a_run_refuses_images_built_for_another_task_set(monkeypatch: pytest.MonkeyPatch) -> None:
    labels = {"arena-base:latest": {"arena.packages": "python3-numpy python3-pil"}, "old": None}

    def docker(*args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, json.dumps(labels[args[-1]]), "")

    monkeypatch.setattr(rig, "_docker", docker)
    rig._check_packages(["arena-base:latest"], lrab.PACKAGES)
    rig._check_packages(["old"], ())  # built before the label: the project's own tasks
    with pytest.raises(rig.RigError, match="old was not built with the packages"):
        rig._check_packages(["arena-base:latest", "old"], lrab.PACKAGES)
    with pytest.raises(rig.RigError, match=r"arena-base:latest .* \(none\)"):
        rig._check_packages(["arena-base:latest"], ())


@pytest.mark.parametrize("extra", [["--budget", "600"], ["--checks", "prompt"]])
def test_lrab_keeps_its_own_clock_and_names_no_checks(extra: list[str], tmp_path: Path) -> None:
    command = ["run", "--suite", "lrab", "--harness", "pi", "--task", "WF-04", "--model", "4B"]
    paths = ["--cache", str(tmp_path), "--out", str(tmp_path / "out")]
    with pytest.raises(SystemExit) as stopped:
        arena_main.main([*command, *paths, *extra])
    assert stopped.value.code == 2


def test_the_summary_of_lrab_gives_the_mean_score_over_tasks_of_either_clock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    theirs = {"suite": "lrab"}
    lines = [
        record("pi", "WF-04", budget_s=5400, score=1.0, **theirs, **PASS),
        record("pi", "LH-03", budget_s=10800, score=0.5, **theirs),
        record("singletree", "WF-04", budget_s=5400, score=0.25, **theirs),
        record("singletree", "LH-03", budget_s=10800, status="rig_error", score=None, **theirs),
    ]
    rows = {row["harness"]: row for row in summarise.rows(lines)}
    assert (rows["pi"]["mean_score"], rows["singletree"]["mean_score"]) == (0.75, 0.25)
    found, kept, pairs = summarise.paired(lines)
    assert (kept, pairs) == (1, 2)
    assert {row["harness"]: row["mean_score"] for row in found} == {"pi": 1.0, "singletree": 0.25}
    ours = write(tmp_path / "a.jsonl", *lines)
    assert summarise.main([ours]) == 0
    out = capsys.readouterr().out
    assert "task set lrab, model" in out
    assert "its own clock per task" in out
    assert out.count("mean_score") == 2
    assert summarise.main([ours, write(tmp_path / "b.jsonl", record("pi"))]) == 2
