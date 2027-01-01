from __future__ import annotations

from pathlib import Path

import pytest

from singletree import __version__
from singletree.bench.profiles import Profile, write_profile
from singletree.config import Limits
from singletree.events import (
    Appended,
    ApprovalRequested,
    ApprovalResolved,
    CancelRequested,
    Check,
    ErrorInfo,
    EventData,
    Features,
    MessageDelivered,
    ModelCompleted,
    ProposedCall,
    RunCompleted,
    RunStarted,
    SessionConfig,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    UserMessage,
)
from singletree.protocols import Capabilities, ModelRequest, ModelResult
from singletree.server import history
from singletree.testing import NullModelClient

from .harness import CountingStore, Harness, RacingStore, api_config, launch, models

DEFAULT_FEATURES = Features().model_dump(mode="json")
LS = ToolCall(call_id="c1", name="run", args={"command": "ls"})
WAITING_FOR_APPROVAL: list[EventData] = [
    UserMessage(message_id="m1", text="list the files"),
    RunStarted(run_id="r1"),
    MessageDelivered(message_id="m1"),
    ModelCompleted(call_id="mc1", calls=(ProposedCall(call=LS),)),
    ToolRequested(call=LS, decision="ask"),
    ApprovalRequested(call_id="c1", summary="run: ls"),
]


class BrokenModelClient:
    async def capabilities(self) -> Capabilities:
        raise ConnectionError("connection refused")

    async def check(self) -> None:
        raise ConnectionError("connection refused")

    async def complete(self, request: ModelRequest, *, on_delta: object = None) -> ModelResult:
        raise AssertionError("the server never calls the model")

    async def close(self) -> None:
        return None


# ---- meta


async def test_meta_describes_the_deployment(harness: Harness) -> None:
    response = await harness.client.get("/v1/meta")

    assert response.status_code == 200
    assert response.json() == {
        "version": __version__,
        "models": [
            {
                "name": "default",
                "model": "default-id",
                "backend": "unknown",
                "context_window": 4096,
                "slots": 2,
            }
        ],
        "auth": "api_key",
        "default_config": SessionConfig().model_dump(mode="json"),
        "limits": {**harness.runtime.config.limits.model_dump(), "max_note_chars": 400},
        "web": {"fetch": False, "search": False},
        "memory": False,
        "mcp": [],
    }


async def test_meta_defaults_to_the_first_model_and_survives_one_that_is_down() -> None:
    registry = models({"coder": BrokenModelClient(), "small": NullModelClient()})
    async with launch(registry=registry) as harness:
        body = (await harness.client.get("/v1/meta")).json()

    assert body["default_config"]["model"] == "coder"
    assert [m["name"] for m in body["models"]] == ["coder", "small"]
    assert body["models"][0]["context_window"] is None
    assert body["models"][0]["slots"] is None
    assert body["models"][1]["context_window"] == 8192


# ---- create, list, read, rename, delete


async def test_create_session_with_defaults(harness: Harness) -> None:
    response = await harness.client.post("/v1/sessions")

    assert response.status_code == 201
    record = response.json()
    assert record["id"].startswith("ses_")
    assert record["tenant_id"] == harness.tenant_id
    assert record["title"] == ""
    assert record["status"] == "idle"
    assert record["head_seq"] == 1
    assert record["parent_id"] is None
    assert record["config"] == SessionConfig().model_dump(mode="json")


async def test_create_session_lays_a_partial_config_over_the_defaults(harness: Harness) -> None:
    response = await harness.client.post(
        "/v1/sessions",
        json={
            "title": "Fix the build",
            "config": {
                "permission_mode": "ask",
                "tools": ["read_file"],
                "features": {"repair": False},
                "budgets": {"max_steps": 5},
            },
        },
    )

    assert response.status_code == 201
    record = response.json()
    assert record["title"] == "Fix the build"
    expected = SessionConfig().model_dump(mode="json")
    expected["permission_mode"] = "ask"
    expected["tools"] = ["read_file"]
    expected["features"]["repair"] = False
    expected["budgets"]["max_steps"] = 5
    assert record["config"] == expected
    created = (await harness.log(record["id"]))[0]
    assert created.model_dump(mode="json")["config"] == expected


PROFILE = 'model = "default-id"\n\n[features]\ngrounding = "validate"\nrepair = false\n'


async def created_features(profiles_dir: Path, config: dict[str, object]) -> dict[str, object]:
    """The features of a session created on a server that keeps profiles in `profiles_dir`."""
    async with launch(config=api_config(profiles_dir=profiles_dir)) as harness:
        response = await harness.client.post("/v1/sessions", json={"config": config})
        assert response.status_code == 201
        features: dict[str, object] = response.json()["config"]["features"]
        created = (await harness.log(response.json()["id"]))[0]
        assert created.model_dump(mode="json")["config"]["features"] == features
        return features


async def test_a_profile_for_the_model_fills_in_what_the_request_left_out(tmp_path: Path) -> None:
    (tmp_path / "default-id.toml").write_text(PROFILE)

    features = await created_features(tmp_path, {"permission_mode": "ask"})

    assert features == {**DEFAULT_FEATURES, "grounding": "validate", "repair": False}


async def test_a_profile_with_the_notes_the_bench_writes_is_applied_like_any_other(
    tmp_path: Path,
) -> None:
    measured = Profile(model="default-id", features=Features(repair=False))
    notes = [
        "Measured on 30 tasks x 2 repeats per configuration, seed 0. Against the defaults:",
        "repair=false: helps (58 of 60 pairs), set",
        "grounding=off: not enough conclusive pairs (31 of 60 pairs), left at the default",
    ]
    write_profile(tmp_path, measured, notes)

    assert await created_features(tmp_path, {}) == {**DEFAULT_FEATURES, "repair": False}


async def test_what_the_request_sets_wins_over_the_profile_even_at_the_default(
    tmp_path: Path,
) -> None:
    (tmp_path / "default-id.toml").write_text(PROFILE)

    features = await created_features(tmp_path, {"features": {"repair": True}})

    assert features == {**DEFAULT_FEATURES, "grounding": "validate", "repair": True}


async def test_fields_neither_the_request_nor_the_profile_names_keep_the_defaults(
    tmp_path: Path,
) -> None:
    (tmp_path / "default-id.toml").write_text('model = "default-id"\n\n[features]\n')

    features = await created_features(tmp_path, {"features": {"stall_guard": False}})

    assert features == {**DEFAULT_FEATURES, "stall_guard": False}


async def test_without_a_profile_for_the_model_the_defaults_apply(tmp_path: Path) -> None:
    (tmp_path / "another-model.toml").write_text(PROFILE.replace("default-id", "another-model"))

    assert await created_features(tmp_path, {}) == DEFAULT_FEATURES
    assert await created_features(tmp_path / "missing", {}) == DEFAULT_FEATURES


@pytest.mark.parametrize(
    "content",
    [b"model = ", b'model = "default-id"\n\n[features]\ngrounding = "always"\n', b"\xff\xfe"],
    ids=["not-toml", "not-a-profile", "not-text"],
)
async def test_a_profile_that_cannot_be_read_is_logged_and_ignored(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    (tmp_path / "default-id.toml").write_bytes(content)

    assert await created_features(tmp_path, {}) == DEFAULT_FEATURES
    (warning,) = [r for r in caplog.records if r.message == "profile ignored"]
    assert (warning.levelname, warning.model) == ("WARNING", "default-id")


@pytest.mark.parametrize(
    ("body", "names"),
    [
        ({"config": {"permision_mode": "ask"}}, "config.permision_mode"),
        ({"config": {"features": {"grounding": "always"}}}, "config.features.grounding"),
        ({"config": {"model": "gpt"}}, "config.model"),
        ({"config": {"tools": ["read_file", "teleport"]}}, "teleport"),
        ({"title": "x" * 201}, "body.title"),
        ({"name": "x"}, "body.name"),
    ],
)
async def test_create_session_refuses_bad_input(
    harness: Harness, body: dict[str, object], names: str
) -> None:
    response = await harness.client.post("/v1/sessions", json=body)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["kind"] == "invalid_request"
    assert names in error["message"]
    assert (await harness.client.get("/v1/sessions")).json()["sessions"] == []


@pytest.mark.parametrize(
    ("features", "tool", "reason"),
    [
        ({"web": True}, "web_fetch", "config.features.web: this server has no web tools"),
        ({"memory": True}, "remember", "config.features.memory: memory is off on this server"),
        ({"mcp": ["demo"]}, "demo_echo", "config.features.mcp: no MCP server is named 'demo'"),
    ],
)
async def test_a_tool_of_a_feature_the_server_lacks_is_refused_for_the_feature(
    harness: Harness, features: dict[str, object], tool: str, reason: str
) -> None:
    """The session asks for the feature and names the tool: what is missing is the feature."""
    config = {"features": features, "tools": [tool]}

    response = await harness.client.post("/v1/sessions", json={"config": config})

    assert response.status_code == 422
    assert response.json()["error"]["message"].startswith(reason)


async def test_list_sessions_pages_newest_first(harness: Harness) -> None:
    ids = sorted([await harness.session() for _ in range(3)], reverse=True)

    first = (await harness.client.get("/v1/sessions", params={"limit": 2})).json()
    assert [s["id"] for s in first["sessions"]] == ids[:2]
    assert first["next_before"] == ids[1]

    rest = await harness.client.get("/v1/sessions", params={"limit": 2, "before": ids[1]})
    assert [s["id"] for s in rest.json()["sessions"]] == ids[2:]
    assert rest.json()["next_before"] is None


@pytest.mark.parametrize(
    ("body", "names"),
    [
        ('{"config": {"budgets": {"tool_timeout_s": 1e999}}}', "tool_timeout_s"),
        ('{"config": {"temperature": NaN}}', "temperature"),
    ],
)
async def test_create_session_refuses_a_number_json_cannot_hold(
    harness: Harness, body: str, names: str
) -> None:
    """Stored, such a number reads back as null, and a session whose config cannot be read
    breaks every listing of its tenant."""
    response = await harness.client.post(
        "/v1/sessions", content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert names in message
    assert "finite number" in message
    assert (await harness.client.get("/v1/sessions")).json()["sessions"] == []


async def test_post_message_refuses_a_check_with_an_infinite_timeout(harness: Harness) -> None:
    session_id = await harness.session()

    response = await harness.client.post(
        f"/v1/sessions/{session_id}/messages",
        content='{"text": "hi", "checks": [{"name": "t", "command": "true", "timeout_s": 1e999}]}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert len(await harness.log(session_id)) == 1


async def test_list_sessions_refuses_a_limit_out_of_range(harness: Harness) -> None:
    response = await harness.client.get("/v1/sessions", params={"limit": 0})

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"


async def test_get_session(harness: Harness) -> None:
    session_id = await harness.session()

    response = await harness.client.get(f"/v1/sessions/{session_id}")

    assert response.status_code == 200
    assert response.json()["id"] == session_id


async def test_unknown_session_is_404(harness: Harness) -> None:
    response = await harness.client.get("/v1/sessions/ses_missing")

    assert response.status_code == 404
    assert response.json() == {"error": {"kind": "not_found", "message": "no session ses_missing"}}


async def test_rename_session(harness: Harness) -> None:
    session_id = await harness.session()

    response = await harness.client.patch(f"/v1/sessions/{session_id}", json={"title": "New"})

    assert response.status_code == 200
    assert response.json()["title"] == "New"
    assert (await harness.client.get(f"/v1/sessions/{session_id}")).json()["title"] == "New"


async def test_rename_needs_a_title(harness: Harness) -> None:
    session_id = await harness.session()

    response = await harness.client.patch(f"/v1/sessions/{session_id}", json={})

    assert response.status_code == 422


async def test_delete_session_destroys_its_sandbox(harness: Harness) -> None:
    session_id = await harness.session()

    response = await harness.client.delete(f"/v1/sessions/{session_id}")

    assert response.status_code == 204
    assert response.content == b""
    assert harness.sandboxes.destroyed == [session_id]
    assert (await harness.client.get(f"/v1/sessions/{session_id}")).status_code == 404


# ---- messages


async def test_post_message_appends_wakes_and_announces(harness: Harness) -> None:
    session_id = await harness.session()

    async with harness.bus.subscribe(session_id) as items:
        response = await harness.client.post(
            f"/v1/sessions/{session_id}/messages", json={"text": "hello"}
        )
        announced = await anext(items)

    assert response.status_code == 202
    body = response.json()
    assert body["seq"] == 2
    assert body["message_id"].startswith("msg_")
    assert await harness.log(session_id) == [
        (await harness.log(session_id))[0],
        UserMessage(message_id=body["message_id"], text="hello"),
    ]
    assert announced == Appended(seq=2)
    assert await harness.a_worker_was_woken()
    assert (await harness.client.get(f"/v1/sessions/{session_id}")).json()["status"] == "queued"


async def test_post_message_keeps_delivery_and_checks(harness: Harness) -> None:
    session_id = await harness.session()

    response = await harness.client.post(
        f"/v1/sessions/{session_id}/messages",
        json={
            "text": "make the tests pass",
            "message_id": "m-1",
            "delivery": "interrupt",
            "checks": [{"name": "tests", "command": "pytest -q", "timeout_s": 30}],
        },
    )

    assert response.json() == {"message_id": "m-1", "seq": 2}
    assert (await harness.log(session_id))[1] == UserMessage(
        message_id="m-1",
        text="make the tests pass",
        delivery="interrupt",
        checks=(Check(name="tests", command="pytest -q", timeout_s=30),),
    )


async def test_posting_the_same_message_id_again_stores_nothing_new(harness: Harness) -> None:
    session_id = await harness.session()
    url = f"/v1/sessions/{session_id}/messages"

    first = await harness.client.post(url, json={"text": "hello", "message_id": "m-1"})
    retry = await harness.client.post(url, json={"text": "hello", "message_id": "m-1"})
    other = await harness.client.post(url, json={"text": "again", "message_id": "m-2"})

    assert first.status_code == retry.status_code == 202
    assert retry.json() == first.json() == {"message_id": "m-1", "seq": 2}
    assert other.json()["seq"] == 3
    assert len(await harness.log(session_id)) == 3


@pytest.mark.parametrize(
    "body",
    [{}, {"text": ""}, {"text": "hi", "delivery": "soon"}, {"text": "hi", "message_id": ""}],
)
async def test_post_message_refuses_bad_input(harness: Harness, body: dict[str, object]) -> None:
    session_id = await harness.session()

    response = await harness.client.post(f"/v1/sessions/{session_id}/messages", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"
    assert len(await harness.log(session_id)) == 1


async def test_a_message_over_the_character_limit_is_413() -> None:
    limits = Limits(max_message_chars=10, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session()
        url = f"/v1/sessions/{session_id}/messages"

        fits = await harness.client.post(url, json={"text": "é" * 10})
        too_long = await harness.client.post(url, json={"text": "é" * 11})

        assert fits.status_code == 202
        assert too_long.status_code == 413
        assert too_long.json()["error"]["kind"] == "message_too_large"
        assert len(await harness.log(session_id)) == 2


# ---- events


async def test_read_events_after_a_cursor(harness: Harness) -> None:
    session_id = await harness.session(
        [UserMessage(message_id=f"m{i}", text=str(i)) for i in range(4)]
    )

    page = (
        await harness.client.get(
            f"/v1/sessions/{session_id}/events", params={"after": 1, "limit": 2}
        )
    ).json()

    assert [e["seq"] for e in page["events"]] == [2, 3]
    assert page["head_seq"] == 5
    stored = await harness.store.read(session_id, after_seq=1, limit=2)
    assert page["events"] == [e.model_dump(mode="json") for e in stored]


async def test_read_events_defaults_to_the_whole_log(harness: Harness) -> None:
    session_id = await harness.session([UserMessage(message_id="m1", text="hi")])

    page = (await harness.client.get(f"/v1/sessions/{session_id}/events")).json()

    assert [e["data"]["type"] for e in page["events"]] == ["session.created", "user.message"]
    assert page["head_seq"] == 2


async def test_read_events_refuses_a_negative_cursor(harness: Harness) -> None:
    session_id = await harness.session()

    response = await harness.client.get(f"/v1/sessions/{session_id}/events?after=-1")

    assert response.status_code == 422


# ---- approvals


async def test_resolving_a_pending_approval_appends_and_wakes(harness: Harness) -> None:
    session_id = await harness.session(WAITING_FOR_APPROVAL)

    async with harness.bus.subscribe(session_id) as items:
        response = await harness.client.post(
            f"/v1/sessions/{session_id}/approvals",
            json={"call_id": "c1", "decision": "allow", "scope": "session", "note": "fine"},
        )
        announced = await anext(items)

    assert response.status_code == 202
    assert response.json() == {"seq": 8}
    assert (await harness.log(session_id))[-1] == ApprovalResolved(
        call_id="c1", decision="allow", scope="session", note="fine"
    )
    assert announced == Appended(seq=8)
    assert await harness.a_worker_was_woken()
    assert (await harness.client.get(f"/v1/sessions/{session_id}")).json()["status"] == "queued"


async def test_an_approval_that_is_not_pending_is_409(harness: Harness) -> None:
    session_id = await harness.session(WAITING_FOR_APPROVAL)
    url = f"/v1/sessions/{session_id}/approvals"

    unknown = await harness.client.post(url, json={"call_id": "c9", "decision": "allow"})
    first = await harness.client.post(url, json={"call_id": "c1", "decision": "deny"})
    second = await harness.client.post(url, json={"call_id": "c1", "decision": "allow"})

    assert first.status_code == 202
    for response in (unknown, second):
        assert response.status_code == 409
        assert response.json()["error"]["kind"] == "not_pending"
    assert len(await harness.log(session_id)) == 8


@pytest.mark.parametrize(
    "ending",
    [
        [
            CancelRequested(),
            ToolCompleted(
                call_id="c1", ok=False, error=ErrorInfo(kind="cancelled", message="cancelled")
            ),
            RunCompleted(run_id="r1", status="cancelled"),
        ],
        [RunCompleted(run_id="r1", status="failed")],
    ],
    ids=["cancelled", "ended"],
)
async def test_an_approval_for_a_call_whose_run_is_over_is_409(
    harness: Harness, ending: list[EventData]
) -> None:
    session_id = await harness.session([*WAITING_FOR_APPROVAL, *ending])

    response = await harness.client.post(
        f"/v1/sessions/{session_id}/approvals", json={"call_id": "c1", "decision": "allow"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["kind"] == "not_pending"
    assert len(await harness.log(session_id)) == 7 + len(ending)
    assert not await harness.a_worker_was_woken()


async def test_an_approval_needs_a_valid_decision(harness: Harness) -> None:
    session_id = await harness.session(WAITING_FOR_APPROVAL)

    response = await harness.client.post(
        f"/v1/sessions/{session_id}/approvals", json={"call_id": "c1", "decision": "maybe"}
    )

    assert response.status_code == 422


async def test_an_approval_that_loses_a_race_is_409() -> None:
    store = RacingStore()
    async with launch(store=store) as harness:
        session_id = await harness.session(WAITING_FOR_APPROVAL)

        async def someone_else_answers() -> None:
            await store.append(session_id, [ApprovalResolved(call_id="c1", decision="deny")])

        store.after_read = someone_else_answers
        response = await harness.client.post(
            f"/v1/sessions/{session_id}/approvals", json={"call_id": "c1", "decision": "allow"}
        )

        assert response.status_code == 409
        resolved = [e for e in await harness.log(session_id) if isinstance(e, ApprovalResolved)]
        assert resolved == [ApprovalResolved(call_id="c1", decision="deny")]


# ---- cancel


async def test_cancel_an_open_run(harness: Harness) -> None:
    session_id = await harness.session(WAITING_FOR_APPROVAL)

    async with harness.bus.subscribe(session_id) as items:
        response = await harness.client.post(f"/v1/sessions/{session_id}/cancel")
        announced = await anext(items)

    assert response.status_code == 202
    assert response.json() == {"seq": 8}
    assert (await harness.log(session_id))[-1] == CancelRequested()
    assert announced == Appended(seq=8)
    assert await harness.a_worker_was_woken()


async def test_cancel_a_message_that_no_run_has_picked_up(harness: Harness) -> None:
    session_id = await harness.session([UserMessage(message_id="m1", text="hi")])

    response = await harness.client.post(f"/v1/sessions/{session_id}/cancel")

    assert response.json() == {"seq": 3}
    assert (await harness.log(session_id))[-1] == CancelRequested()
    # Nothing for a worker in it: a cancel with no run to stop must not be what starts one.
    assert not await harness.a_worker_was_woken()
    assert (await harness.client.get(f"/v1/sessions/{session_id}")).json()["status"] == "idle"


async def test_cancel_with_nothing_in_progress_appends_nothing(harness: Harness) -> None:
    finished: list[EventData] = [
        UserMessage(message_id="m1", text="hi"),
        RunStarted(run_id="r1"),
        MessageDelivered(message_id="m1"),
        RunCompleted(run_id="r1", status="completed"),
    ]
    session_id = await harness.session(finished)

    response = await harness.client.post(f"/v1/sessions/{session_id}/cancel")

    assert response.status_code == 202
    assert response.json() == {"seq": 5}
    assert len(await harness.log(session_id)) == 5
    assert not await harness.a_worker_was_woken()


async def test_cancel_decides_again_when_the_log_moves_under_it() -> None:
    store = RacingStore()
    async with launch(store=store) as harness:
        session_id = await harness.session(WAITING_FOR_APPROVAL)

        async def the_run_ends() -> None:
            await store.append(session_id, [RunCompleted(run_id="r1", status="completed")])

        store.after_read = the_run_ends
        response = await harness.client.post(f"/v1/sessions/{session_id}/cancel")

        assert response.json() == {"seq": 8}
        assert CancelRequested() not in await harness.log(session_id)


# ---- a long log


def long_history(runs: int) -> list[EventData]:
    """Finished runs of four events each."""
    return [
        event
        for n in range(runs)
        for event in (
            UserMessage(message_id=f"old{n}", text="hi"),
            RunStarted(run_id=f"old{n}"),
            MessageDelivered(message_id=f"old{n}"),
            RunCompleted(run_id=f"old{n}", status="completed"),
        )
    ]


@pytest.mark.parametrize(
    ("path", "body"),
    [("approvals", {"call_id": "c1", "decision": "allow"}), ("cancel", None)],
)
async def test_input_for_an_open_run_reads_that_run_and_not_the_log_before_it(
    path: str, body: dict[str, str] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "_PAGE", 4)
    store = CountingStore()
    async with launch(store=store) as harness:
        session_id = await harness.session([*long_history(25), *WAITING_FOR_APPROVAL])

        response = await harness.client.post(f"/v1/sessions/{session_id}/{path}", json=body)

        assert response.status_code == 202
        assert response.json() == {"seq": 108}
        assert store.events_read == 8  # two pages, back to the run's `run.started`


async def test_an_approval_with_no_run_open_is_409_without_reading_the_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(history, "_PAGE", 4)
    store = CountingStore()
    async with launch(store=store) as harness:
        session_id = await harness.session(long_history(25))

        response = await harness.client.post(
            f"/v1/sessions/{session_id}/approvals", json={"call_id": "c1", "decision": "allow"}
        )

        assert response.status_code == 409
        assert store.events_read == 4


async def test_cancel_finds_a_message_no_run_picked_up_anywhere_in_a_long_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(history, "_PAGE", 4)
    async with launch() as harness:
        left_behind = UserMessage(message_id="m0", text="never delivered")
        session_id = await harness.session([left_behind, *long_history(25)])

        response = await harness.client.post(f"/v1/sessions/{session_id}/cancel")

        assert response.json() == {"seq": 103}
        assert (await harness.log(session_id))[-1] == CancelRequested()
