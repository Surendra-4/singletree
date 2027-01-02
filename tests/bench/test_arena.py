"""The arena (bench/arena/) without Docker or a model: it reads the suite as Singletree does, tells
every harness the same prompt, hands Singletree a suite its own bench takes, and its proxy
passes responses through unchanged while it records them."""

from __future__ import annotations

import argparse
import dataclasses
import http.client
import importlib
import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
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
    told = core.compose_prompt(median, "prompt")
    check = "`python3 -m unittest -q test_statkit`"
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


@pytest.mark.parametrize("checks", ["none", "prompt"])
def test_singletree_gets_a_suite_of_one_that_its_own_bench_takes(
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
    assert named == (["python3 -m unittest -q test_statkit"] if checks == "prompt" else [])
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
def test_the_server_samples_as_singletree_asks_and_turns_thinking_off_only_when_told(
    thinking: str,
) -> None:
    model = Path("/cache/Qwen3.5-4B-Q4_K_M.gguf")
    server = rig.ModelServer(Path("/cache/llama-server"), model, "172.17.0.1", 4, thinking)
    argv = server.argv(3)

    def value(flag: str) -> str | None:
        return argv[argv.index(flag) + 1] if flag in argv else None

    assert (value("--temp"), value("--seed")) == ("0.2", "3")
    assert value("--reasoning") == ("off" if thinking == "off" else None)


def test_the_graded_copy_leaves_out_the_harness_own_folders_at_the_top_only(
    tmp_path: Path,
) -> None:
    left, copy = tmp_path / "left", tmp_path / "copy"
    for path in (".tool/state.json", "src/.tool/kept.txt", "main.py"):
        (left / path).parent.mkdir(parents=True, exist_ok=True)
        (left / path).write_text("x")
    rig.copy_tree(left, copy, {".tool"})
    copied = sorted(path.relative_to(copy).as_posix() for path in copy.rglob("*"))
    assert copied == ["main.py", "src", "src/.tool", "src/.tool/kept.txt"]


def test_no_harness_claims_a_folder_that_a_task_uses() -> None:
    tasks = core.load_tasks(BENCH, ["all"])
    adapters = [harnesses.load(name) for name in harnesses.names()]
    rig.check_own_dirs(adapters, tasks)
    median = core.load_task(BENCH, "edit-median")
    for bad in ("statkit.py", "a/b", ".."):
        claims = dataclasses.replace(adapters[0], own_dirs=(bad,))
        with pytest.raises(rig.RigError):
            rig.check_own_dirs([claims], [median])


def sse(*chunks: dict[str, Any]) -> bytes:
    """A stream as llama-server sends it: an event per chunk, then the end."""
    events = b"".join(b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks)
    return events + b"data: [DONE]\n\n"


def piece(**delta: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": delta}]}


def call_piece(**function: str) -> dict[str, Any]:
    return piece(tool_calls=[{"index": 0, "function": function}])


END = {
    "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
    "timings": {"cache_n": 100, "prompt_n": 20, "predicted_n": 9, "prompt_ms": 800.0},
}
STREAM = sse(
    piece(role="assistant", reasoning_content="Look"),
    piece(reasoning_content=" first."),
    call_piece(name="bash", arguments='{"com'),
    call_piece(arguments='mand": "ls"}'),
    END,
)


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
    assert kind('{"thought": "t", "tool": "bash"}', structured=True) == "structured"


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


class Upstream(BaseHTTPRequestHandler):
    """Answers a stream without a length, as llama-server does, and JSON with one."""

    def do_GET(self) -> None:
        self._send(b'{"status": "ok"}', length=True)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        streaming = self.path == "/v1/chat/completions"
        self._send(STREAM if streaming else b'{"tokens": [1, 2]}', length=not streaming)

    def _send(self, body: bytes, *, length: bool) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json" if length else "text/event-stream")
        if length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Quiet."""


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    """A proxy in front of a fake model server. Gives the proxy's port and its log folder."""
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)

    class Handler(proxy.Handler):
        pass

    Handler.upstream = ("127.0.0.1", upstream.server_address[1])
    Handler.log = proxy.CallLog(tmp_path)
    front = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    for server in (upstream, front):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield front.server_address[1], tmp_path
    for server in (front, upstream):
        server.shutdown()
        server.server_close()


def test_the_proxy_passes_responses_through_unchanged_and_records_each_call(
    served: tuple[int, Path],
) -> None:
    port, log = served
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    messages = [{"role": "user", "content": "x"}]
    first = json.dumps({"model": "m", "stream": True, "messages": messages})
    answers = []
    for method, path, body in (
        ("GET", "/props", None),
        ("POST", "/v1/chat/completions", first),
        ("POST", "/tokenize", '{"content": "x"}'),
        ("POST", "/slots/0?action=erase", "{}"),
    ):
        connection.request(method, path, body=body, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        answers.append((response.status, response.read()))
    connection.close()

    assert answers == [
        (200, b'{"status": "ok"}'),
        (200, STREAM),
        (200, b'{"tokens": [1, 2]}'),
        (403, b"the arena's proxy does not forward this path\n"),
    ]
    assert (log / "first_request.json").read_text() == first
    calls = rig.read_calls(log / "calls.jsonl")
    assert [(call["path"], call.get("blocked", False)) for call in calls] == [
        ("/props", False),
        ("/v1/chat/completions", False),
        ("/tokenize", False),
        ("/slots/0?action=erase", True),
    ]
    model = calls[1]
    assert (model["kind"], model["prompt_tokens"], model["stream"]) == ("tool_call", 120, True)
    assert model["response_bytes"] == len(STREAM)


def test_an_attempts_numbers_come_from_the_call_log_alone() -> None:
    first = {
        "model_call": True,
        "prompt_tokens": 1000,
        "cached_tokens": 0,
        "generated_tokens": 50,
        "seconds": 40.0,
        "tools": 4,
        "params": {"temperature": "0.2", "seed": "1", "response_format": '{"type": "json"}'},
        "kind": "structured",
        "finish_reason": "stop",
        "reasoning_chars": 0,
        "tokens_from": "timings",
        "prompt_ms": 38000.0,
        "predicted_ms": 5000.0,
    }
    second = {
        "model_call": True,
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
    calls = [
        {"model_call": False, "path": "/props"},
        first,
        second,
        {"model_call": True, "unfinished": True, "seconds": 3.0},
        {"model_call": False, "blocked": True},
    ]
    found = rig.account(calls)
    assert found["model_calls"] == 3
    tokens = (found["prompt_tokens"], found["cached_tokens"], found["generated_tokens"])
    assert tokens == (2200, 1000, 80)
    assert found["call_seconds"] == [40.0, 10.0, 3.0]
    assert (found["first_request_tokens"], found["first_request_tools"]) == (1000, 4)
    fields = found["request_fields"]
    assert fields["temperature"] == {"0.2": 1, rig.NOT_SENT: 2}
    assert fields["top_p"] == {rig.NOT_SENT: 3}
    assert "response_format" not in fields
    assert found["responses"] == {"structured": 1, "text": 1, "cut": 1}
    counts = (found["reasoning_calls"], found["unfinished_calls"], found["blocked_calls"])
    assert counts == (1, 1, 1)
    assert found["prompt_per_s"] == round(1000 * 1200 / 45600, 2)
    assert found["generated_per_s"] == 10.0


def record(harness: str, **fields: Any) -> dict[str, Any]:
    base = {
        "harness": harness,
        "model": "Qwen3.5-4B-Q4_K_M.gguf",
        "checks": "none",
        "budget_s": 900,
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
        "thinking": "server-default",
    }
    return {**base, **fields}


def test_the_summary_counts_per_harness_and_refuses_mixed_conditions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = [
        {**record("pi", seconds=50.0), "pass": True},
        record("pi", timed_out=True, seconds=900.0, responses={"text": 2}),
        record("singletree", responses={"structured": 5}),
    ]
    rows = {row["harness"]: row for row in summarise.rows(lines)}
    assert (rows["pi"]["attempts"], rows["pi"]["passes"], rows["pi"]["timeouts"]) == (2, 1, 1)
    assert rows["pi"]["median_s"] == 475.0
    assert (rows["pi"]["no_tool_call"], rows["singletree"]["no_tool_call"]) == (1, 0)

    same = tmp_path / "same.jsonl"
    same.write_text("".join(json.dumps(line) + "\n" for line in lines))
    assert summarise.main([str(same)]) == 0
    assert "singletree" in capsys.readouterr().out
    for other in (record("pi", budget_s=60), record("pi", thinking="off")):
        mixed = tmp_path / "mixed.jsonl"
        mixed.write_text(json.dumps(other) + "\n")
        assert summarise.main([str(same), str(mixed)]) == 2
