"""Request ids, the access log, and what is said and counted when a request meets a bug."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator

import pytest
from starlette.responses import StreamingResponse
from starlette.types import Message

from singletree.logs import JsonFormatter
from singletree.protocols import Sandbox

from .harness import Harness, api_config, client_for, launch
from .sse import get_scope

Lines = Callable[[], list[dict[str, object]]]


@pytest.fixture
def log() -> Iterator[Lines]:
    """What the server has logged so far, as a log pipeline would get it."""
    written = io.StringIO()
    handler = logging.StreamHandler(written)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("singletree")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    yield lambda: [json.loads(line) for line in written.getvalue().splitlines()]
    logger.setLevel(level)
    logger.removeHandler(handler)


def access(lines: list[dict[str, object]]) -> list[dict[str, object]]:
    return [line for line in lines if line["logger"] == "singletree.access"]


def samples(text: str, name: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith((f"{name}{{", f"{name} "))]


async def break_the_sandbox(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> str:
    """Make every file request of a new session meet a bug, and return the session's id."""

    async def broken(session_id: str, tenant_id: str) -> Sandbox:
        raise RuntimeError("a secret detail")

    monkeypatch.setattr(harness.sandboxes, "get", broken)
    return await harness.session()


# ---- request ids


async def test_every_answer_carries_an_id_of_its_own(harness: Harness) -> None:
    anonymous = client_for(harness.app, None)
    answers = [
        await harness.client.get("/v1/sessions"),
        await harness.client.get("/v1/sessions/ses_missing"),
        await harness.client.get("/nowhere"),
        await harness.client.put("/v1/sessions"),
        await harness.client.post("/v1/sessions", content=b"x" * 2_000_000),
        await anonymous.get("/v1/sessions"),
        await anonymous.get("/healthz"),
    ]

    assert [answer.status_code for answer in answers] == [200, 404, 404, 405, 413, 401, 200]
    ids = [answer.headers["x-request-id"] for answer in answers]
    assert all(request_id.startswith("req_") for request_id in ids)
    assert len(set(ids)) == len(ids)


async def test_a_refused_host_and_a_preflight_get_an_id_too() -> None:
    config = api_config(allowed_hosts=("ours.example",), cors_origins=("https://app.example",))
    async with launch(config=config) as harness:
        refused = await harness.client.get("/v1/sessions")
        preflight = await harness.client.options(
            "/v1/sessions",
            headers={"Origin": "https://app.example", "Access-Control-Request-Method": "POST"},
        )

    assert (refused.status_code, preflight.status_code) == (421, 200)
    assert refused.headers["x-request-id"] != preflight.headers["x-request-id"]


async def test_a_page_of_an_allowed_origin_can_read_the_id() -> None:
    async with launch(config=api_config(cors_origins=("https://app.example",))) as harness:
        answer = await harness.client.get("/v1/sessions", headers={"Origin": "https://app.example"})

    assert "x-request-id" in answer.headers["access-control-expose-headers"].lower()


@pytest.mark.parametrize("given", ["7f3a", "0b6cbb0e-3a55-4a4e-9a51-1f5d0b6f7f11", "a.b_c-" * 20])
async def test_an_id_the_request_came_with_is_kept(harness: Harness, given: str) -> None:
    answer = await harness.client.get("/healthz", headers={"X-Request-ID": given})

    assert answer.headers["x-request-id"] == given


@pytest.mark.parametrize("given", ["", "a b", "x" * 129, "a\tb", 'say "hi"', "{}"])
async def test_an_id_that_is_too_long_or_would_need_quoting_is_replaced(
    harness: Harness, given: str
) -> None:
    answer = await harness.client.get("/healthz", headers={"X-Request-ID": given})

    assert answer.headers["x-request-id"].startswith("req_")


# ---- the access log


async def test_an_answered_request_is_one_line_that_says_nothing_private(
    harness: Harness, log: Lines
) -> None:
    session_id = await harness.session()
    harness.sandboxes.workspaces[session_id] = {"plans/merger.txt": b"x"}

    answer = await harness.client.get(
        f"/v1/sessions/{session_id}/files/content", params={"path": "plans/merger.txt"}
    )

    assert answer.status_code == 200
    (line,) = access(log())
    assert isinstance(line.pop("duration_ms"), float)
    assert line.pop("time")
    assert line == {
        "level": "info",
        "logger": "singletree.access",
        "message": "request",
        "method": "GET",
        "route": "/v1/sessions/{session_id}/files/content",
        "status": 200,
        "request_id": answer.headers["x-request-id"],
    }


async def test_the_log_of_a_request_holds_no_key_no_address_and_no_unknown_path(
    harness: Harness, log: Lines
) -> None:
    await client_for(harness.app, "st_not_a_key").get("/v1/sessions?token=hunter2")
    await harness.client.get("/typed/by/mistake")

    text = json.dumps(log())
    assert [line["route"] for line in access(log())] == ["/v1/sessions", "unmatched"]
    for private in ("st_not_a_key", harness.secret, "hunter2", "mistake", "127.0.0.1"):
        assert private not in text


async def test_what_monitors_ask_for_is_logged_at_info_only_when_it_went_wrong(
    harness: Harness, log: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    await harness.client.get("/healthz")
    await harness.client.get("/metrics")

    async def down(tenant_id: str) -> None:
        raise ConnectionError("database is down")

    async with launch() as failing:
        monkeypatch.setattr(failing.store, "get_tenant", down)
        await failing.client.get("/readyz")

    levels = {line["route"]: line["level"] for line in access(log())}
    assert levels == {"/healthz": "debug", "/metrics": "debug", "/readyz": "info"}


# ---- bugs


async def test_a_bug_is_answered_with_the_id_to_ask_about_and_with_every_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with launch(config=api_config(cors_origins=("https://app.example",))) as harness:
        session_id = await break_the_sandbox(harness, monkeypatch)
        answer = await harness.client.get(
            f"/v1/sessions/{session_id}/files", headers={"Origin": "https://app.example"}
        )

    request_id = answer.headers["x-request-id"]
    assert answer.status_code == 500
    assert answer.json() == {
        "error": {
            "kind": "internal",
            "message": f"the server failed to handle this request (id {request_id})",
        }
    }
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["access-control-allow-origin"] == "https://app.example"


async def test_a_bug_is_logged_once_with_its_traceback_and_the_id_and_is_counted(
    harness: Harness, log: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = await break_the_sandbox(harness, monkeypatch)

    answer = await harness.client.get(f"/v1/sessions/{session_id}/files")

    (line,) = [line for line in log() if "exception" in line]
    assert line["level"] == "error"
    assert line["message"] == "unhandled error"
    assert line["route"] == "/v1/sessions/{session_id}/files"
    assert line["request_id"] == answer.headers["x-request-id"]
    assert "RuntimeError: a secret detail" in str(line["exception"])
    text = (await harness.client.get("/metrics")).text
    assert samples(text, "singletree_unhandled_errors_total") == [
        "singletree_unhandled_errors_total 1.0"
    ]


async def test_an_answer_that_fails_half_way_is_cut_off_logged_and_counted(
    harness: Harness, log: Lines
) -> None:
    async def half() -> AsyncIterator[bytes]:
        yield b"half"
        raise RuntimeError("lost the rest")

    async def broken() -> StreamingResponse:
        return StreamingResponse(half())

    harness.app.add_api_route("/half", broken)
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    async def receive() -> Message:
        await asyncio.Event().wait()  # the client stays connected
        raise AssertionError("unreachable")

    await harness.app(get_scope("/half", secret=None), receive, send)

    # No second answer inside the first, and no end that would make it look whole.
    assert [message["type"] for message in sent] == ["http.response.start", "http.response.body"]
    assert sent[-1]["more_body"] is True
    assert [line["message"] for line in log()] == ["unhandled error", "request"]
    metrics = (await harness.client.get("/metrics")).text
    assert "singletree_unhandled_errors_total 1.0" in metrics.splitlines()


async def test_a_client_that_leaves_in_the_middle_of_an_upload_is_not_a_bug(
    harness: Harness, log: Lines
) -> None:
    arriving: list[Message] = [
        {"type": "http.request", "body": b'{"seq": 1', "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def receive() -> Message:
        return arriving.pop(0)

    async def send(message: Message) -> None:
        return None

    scope = get_scope(
        "/v1/sessions/import",
        secret=harness.secret,
        headers={"Content-Type": "application/x-ndjson"},
    )
    await harness.app({**scope, "method": "POST"}, receive, send)

    (line,) = log()
    assert (line["message"], line["status"]) == ("request", 400)


# ---- latency


async def test_latency_is_measured_by_route_template_and_status_class(harness: Harness) -> None:
    session_id = await harness.session()
    await harness.client.get(f"/v1/sessions/{session_id}")
    await harness.client.get("/v1/sessions/ses_missing")

    text = (await harness.client.get("/metrics")).text

    route = 'route="/v1/sessions/{session_id}"'
    assert samples(text, "singletree_http_request_seconds_count") == [
        f'singletree_http_request_seconds_count{{method="GET",{route},status_class="2xx"}} 1.0',
        f'singletree_http_request_seconds_count{{method="GET",{route},status_class="4xx"}} 1.0',
    ]
