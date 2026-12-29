from __future__ import annotations

import json

import pytest

from singletree.config import Limits
from singletree.events import (
    CancelRequested,
    Check,
    ErrorInfo,
    Event,
    EventData,
    MessageDelivered,
    RunCompleted,
    RunStarted,
    SessionConfig,
    SessionCreated,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    ToolsOffered,
    ToolSpec,
    ToolStarted,
    UserMessage,
    WorkspaceSnapshotted,
)
from singletree.server import history, transfer

from .harness import Harness, api_config, launch

NDJSON = {"Content-Type": "application/x-ndjson"}

# seq 2-6 is a finished run that changed the workspace; seq 7-8 opens a second run.
TWO_RUNS: list[EventData] = [
    UserMessage(message_id="m1", text="write a.txt"),
    RunStarted(run_id="r1"),
    MessageDelivered(message_id="m1"),
    WorkspaceSnapshotted(snapshot_id="snap1"),
    RunCompleted(run_id="r1", status="completed", final_text="done"),
    UserMessage(message_id="m2", text="now b.txt"),
    RunStarted(run_id="r2"),
]


# What the second run can go on with, from seq 9. Of the fake tools, only `run` is mutating.
COMMAND = ToolCall(call_id="c2", name="run", args={"command": "echo two > b.txt"})
LOOK = ToolCall(call_id="c3", name="read_file", args={"path": "a.txt"})
REFUSED = ErrorInfo(kind="denied", message="The user did not allow this call.")


def ran(call: ToolCall) -> list[EventData]:
    """A tool call from its request to its result: three events."""
    return [
        ToolRequested(call=call),
        ToolStarted(call_id=call.call_id),
        ToolCompleted(call_id=call.call_id, ok=True),
    ]


async def parent_session(harness: Harness, *later: EventData) -> str:
    """A session whose log is TWO_RUNS and then `later`. Its workspace was recorded as snap1
    with a.txt in it, and holds b.txt as well by now."""
    record = await harness.store.create_session(
        harness.tenant_id,
        SessionConfig(permission_mode="ask"),
        title="Parent",
        events=[*TWO_RUNS, *later],
    )
    harness.sandboxes.workspaces[record.id] = {"a.txt": b"one"}
    assert await harness.sandboxes.snapshot(record.id) == "snap1"
    harness.sandboxes.workspaces[record.id]["b.txt"] = b"two"
    return record.id


def export_of(events: list[Event]) -> str:
    return "".join(event.model_dump_json() + "\n" for event in events)


# ---- fork


async def test_fork_copies_the_log_and_the_workspace_as_they_were(harness: Harness) -> None:
    parent_id = await parent_session(harness)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 6})

    assert response.status_code == 201
    child = response.json()
    assert child["id"] != parent_id
    assert child["parent_id"] == parent_id
    assert child["forked_at_seq"] == 6
    assert child["head_seq"] == 6
    assert child["status"] == "idle"
    assert child["title"] == "Parent"
    assert child["config"]["permission_mode"] == "ask"
    assert await harness.log(child["id"]) == [
        SessionCreated(
            config=SessionConfig(permission_mode="ask"), parent_id=parent_id, forked_at_seq=6
        ),
        *TWO_RUNS[:5],
    ]
    assert harness.sandboxes.clones == [(parent_id, "snap1", child["id"], harness.tenant_id)]
    assert harness.sandboxes.workspaces[child["id"]] == {"a.txt": b"one"}
    assert len(await harness.log(parent_id)) == 8


async def test_fork_inside_an_open_run_asks_for_it_to_be_cancelled(harness: Harness) -> None:
    parent_id = await parent_session(harness)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 8})

    child = response.json()
    assert response.status_code == 201
    assert child["head_seq"] == 9
    assert child["status"] == "queued"
    log = await harness.log(child["id"])
    assert log[1:8] == TWO_RUNS
    assert log[8] == CancelRequested(reason="fork")
    assert await harness.a_worker_was_woken()
    assert len(await harness.log(parent_id)) == 8


async def test_fork_before_any_snapshot_starts_with_an_empty_workspace(harness: Harness) -> None:
    parent_id = await parent_session(harness)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 4})

    child = response.json()
    assert harness.sandboxes.clones == [(parent_id, None, child["id"], harness.tenant_id)]
    assert harness.sandboxes.workspaces[child["id"]] == {}
    assert child["status"] == "queued"  # seq 3 opened a run that seq 4 does not close


@pytest.mark.parametrize(
    ("reason", "said"),
    [("too_large", "was too large to record"), ("failed", "failed to record")],
)
async def test_fork_refuses_a_point_where_the_workspace_was_not_recorded(
    harness: Harness, reason: str, said: str
) -> None:
    parent_id = await parent_session(harness)
    not_recorded = WorkspaceSnapshotted(snapshot_id=None, call_id="c2", reason=reason)
    await harness.store.append(parent_id, [not_recorded, UserMessage(message_id="m3", text="x")])

    refused = [
        await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": at_seq})
        for at_seq in (9, 10)
    ]
    before = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 8})

    for response in refused:
        assert response.status_code == 409
        assert response.json()["error"]["kind"] == "workspace_not_recorded"
        assert f"the workspace {said}" in response.json()["error"]["message"]
    assert before.status_code == 201
    assert harness.sandboxes.clones == [
        (parent_id, "snap1", before.json()["id"], harness.tenant_id)
    ]
    listed = (await harness.client.get("/v1/sessions")).json()["sessions"]
    assert {s["id"] for s in listed} == {parent_id, before.json()["id"]}


async def test_fork_after_the_workspace_was_recorded_again_restores_that_record(
    harness: Harness,
) -> None:
    parent_id = await parent_session(harness)
    assert await harness.sandboxes.snapshot(parent_id) == "snap2"
    await harness.store.append(
        parent_id,
        [
            WorkspaceSnapshotted(snapshot_id=None, reason="failed"),
            WorkspaceSnapshotted(snapshot_id="snap2"),
        ],
    )

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 10})

    assert response.status_code == 201
    assert harness.sandboxes.workspaces[response.json()["id"]] == {"a.txt": b"one", "b.txt": b"two"}


@pytest.mark.parametrize(
    ("before_the_record", "at_seq"),
    [
        pytest.param([], 11, id="at the result"),
        pytest.param([], 12, id="at the record"),
        pytest.param([UserMessage(message_id="m3", text="and c.txt")], 12, id="after the result"),
    ],
)
async def test_fork_at_the_result_of_a_command_goes_on_to_the_record_of_what_it_left(
    harness: Harness, before_the_record: list[EventData], at_seq: int
) -> None:
    log = [
        *ran(COMMAND),
        *before_the_record,
        WorkspaceSnapshotted(snapshot_id="snap2", call_id="c2"),
        UserMessage(message_id="m4", text="thanks"),
    ]
    parent_id = await parent_session(harness, *log)
    assert await harness.sandboxes.snapshot(parent_id) == "snap2"
    record_seq = 12 + len(before_the_record)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": at_seq})

    assert response.status_code == 201
    child = response.json()
    assert child["forked_at_seq"] == record_seq
    copied = await harness.log(child["id"])
    assert copied[1:record_seq] == [*TWO_RUNS, *log[:-1]]
    assert copied[record_seq:] == [CancelRequested(reason="fork")]
    assert harness.sandboxes.clones == [(parent_id, "snap2", child["id"], harness.tenant_id)]
    assert harness.sandboxes.workspaces[child["id"]] == {"a.txt": b"one", "b.txt": b"two"}


@pytest.mark.parametrize(
    ("later", "at_seq"),
    [
        pytest.param(ran(COMMAND), 10, id="the command is still running"),
        pytest.param(ran(COMMAND), 11, id="the log ends at the result"),
        pytest.param(
            [*ran(COMMAND), RunCompleted(run_id="r2", status="completed")],
            11,
            id="the session takes no snapshots",
        ),
        pytest.param(
            [*ran(COMMAND), RunCompleted(run_id="r2", status="completed")],
            12,
            id="later than a result with no record",
        ),
        pytest.param(
            [*ran(COMMAND), WorkspaceSnapshotted(snapshot_id="snap2", call_id="c9")],
            11,
            id="the next record is of another call",
        ),
        pytest.param(
            [*ran(COMMAND), *ran(LOOK), WorkspaceSnapshotted(snapshot_id="snap2", call_id="c2")],
            11,
            id="the record is not the next event",
        ),
        pytest.param(
            [ToolRequested(call=COMMAND, origin="harness", rule="harness"), *ran(COMMAND)[1:]],
            10,
            id="a harness call",
        ),
        pytest.param(
            ran(ToolCall(call_id="c2", name="teleport", args={})), 11, id="a tool unknown here"
        ),
        pytest.param([ToolStarted(call_id="c2")], 9, id="a call nothing asked for"),
    ],
)
async def test_fork_refuses_a_point_where_a_command_left_the_workspace_unrecorded(
    harness: Harness, later: list[EventData], at_seq: int
) -> None:
    parent_id = await parent_session(harness, *later)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": at_seq})

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["kind"] == "workspace_not_recorded"
    assert "a command had changed, or was changing, the workspace at that point" in error["message"]
    assert harness.sandboxes.clones == []
    listed = (await harness.client.get("/v1/sessions")).json()["sessions"]
    assert [s["id"] for s in listed] == [parent_id]


@pytest.mark.parametrize(
    ("later", "at_seq"),
    [
        pytest.param(ran(LOOK), 11, id="a tool that only reads"),
        pytest.param(ran(COMMAND), 9, id="a command not yet started"),
        pytest.param(
            [
                ToolRequested(call=COMMAND, decision="deny"),
                ToolCompleted(call_id="c2", ok=False, error=REFUSED),
            ],
            10,
            id="a command that was denied",
        ),
        pytest.param(
            [
                ToolRequested(call=COMMAND, invalid=REFUSED),
                ToolCompleted(call_id="c2", ok=False, error=REFUSED),
            ],
            10,
            id="a command that was invalid",
        ),
    ],
)
async def test_fork_uses_the_last_record_when_nothing_since_can_have_changed_the_workspace(
    harness: Harness, later: list[EventData], at_seq: int
) -> None:
    parent_id = await parent_session(harness, *later)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": at_seq})

    assert response.status_code == 201
    child = response.json()
    assert child["forked_at_seq"] == at_seq
    assert harness.sandboxes.clones == [(parent_id, "snap1", child["id"], harness.tenant_id)]


async def test_a_call_of_a_tool_the_log_records_as_offered_does_not_hold_up_a_fork(
    harness: Harness,
) -> None:
    """Such a tool changes notes, or something on its own server, and never a file. This server
    does not have it, and goes by the log."""
    note = ToolSpec(name="remember", description="", parameters={}, mutating=True)
    remember = ToolCall(call_id="c4", name="remember", args={"text": "tabs"})
    parent_id = await parent_session(harness, ToolsOffered(tools=(note,)), *ran(remember))

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 12})

    assert response.status_code == 201, response.text
    assert harness.sandboxes.workspaces[response.json()["id"]] == {"a.txt": b"one"}


async def test_fork_is_exact_again_once_a_later_command_is_recorded(harness: Harness) -> None:
    again = ToolCall(call_id="c4", name="run", args={"command": "echo three > c.txt"})
    recorded = WorkspaceSnapshotted(snapshot_id="snap2", call_id="c4")
    parent_id = await parent_session(harness, *ran(COMMAND), *ran(again), recorded)
    assert await harness.sandboxes.snapshot(parent_id) == "snap2"

    unrecorded = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 11})
    at_result = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 14})

    assert unrecorded.status_code == 409
    assert at_result.status_code == 201
    child = at_result.json()
    assert child["forked_at_seq"] == 15
    assert harness.sandboxes.clones == [(parent_id, "snap2", child["id"], harness.tenant_id)]


async def test_fork_at_the_result_of_a_command_that_could_not_be_recorded_is_refused(
    harness: Harness,
) -> None:
    too_large = WorkspaceSnapshotted(snapshot_id=None, call_id="c2", reason="too_large")
    parent_id = await parent_session(harness, *ran(COMMAND), too_large)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 11})

    assert response.status_code == 409
    assert response.json()["error"]["kind"] == "workspace_not_recorded"
    assert "the workspace was too large to record" in response.json()["error"]["message"]
    assert harness.sandboxes.clones == []


@pytest.mark.parametrize("at_seq", [0, -3, 9, "x"])
async def test_fork_refuses_a_position_outside_the_log(harness: Harness, at_seq: int | str) -> None:
    parent_id = await parent_session(harness)

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": at_seq})

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"
    assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 1


async def test_a_fork_whose_workspace_cannot_be_cloned_leaves_no_session(harness: Harness) -> None:
    parent_id = await parent_session(harness)
    harness.sandboxes.fail_clone = True

    response = await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 6})

    assert response.status_code == 400
    assert response.json() == {"error": {"kind": "sandbox_error", "message": "the disk is full"}}
    listed = (await harness.client.get("/v1/sessions")).json()["sessions"]
    assert [s["id"] for s in listed] == [parent_id]


# ---- export and import


async def test_export_is_the_log_as_json_lines(harness: Harness) -> None:
    session_id = await parent_session(harness)

    response = await harness.client.get(f"/v1/sessions/{session_id}/export")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    assert session_id in response.headers["content-disposition"]
    assert response.text == export_of(await harness.store.read(session_id))
    assert response.text.count("\n") == 8


async def test_export_reads_past_one_page(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "_PAGE", 3)
    session_id = await parent_session(harness)

    response = await harness.client.get(f"/v1/sessions/{session_id}/export")

    assert [json.loads(line)["seq"] for line in response.text.splitlines()] == list(range(1, 9))


async def test_an_export_imports_as_a_new_session_of_the_caller(harness: Harness) -> None:
    session_id = await parent_session(harness)
    await harness.store.append(session_id, [RunCompleted(run_id="r2", status="completed")])
    exported = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text
    stranger = await harness.other_tenant()

    response = await stranger.post("/v1/sessions/import", content=exported, headers=NDJSON)

    assert response.status_code == 201
    imported = response.json()
    assert imported["id"] != session_id
    assert imported["tenant_id"] != harness.tenant_id
    assert imported["head_seq"] == 9
    assert imported["status"] == "idle"
    assert imported["config"]["permission_mode"] == "ask"
    again = (await stranger.get(f"/v1/sessions/{imported['id']}/export")).text
    assert [json.loads(line)["data"] for line in again.splitlines()] == [
        json.loads(line)["data"] for line in exported.splitlines()
    ]
    assert (await harness.client.get(f"/v1/sessions/{imported['id']}")).status_code == 404


async def test_importing_a_forks_export_makes_a_root_session(harness: Harness) -> None:
    parent_id = await parent_session(harness)
    fork = (await harness.client.post(f"/v1/sessions/{parent_id}/fork", json={"at_seq": 6})).json()
    exported = (await harness.client.get(f"/v1/sessions/{fork['id']}/export")).text

    imported = (
        await harness.client.post("/v1/sessions/import", content=exported, headers=NDJSON)
    ).json()

    assert imported["parent_id"] is None
    assert imported["forked_at_seq"] is None
    assert (await harness.log(imported["id"]))[0] == SessionCreated(
        config=SessionConfig(permission_mode="ask")
    )


async def test_importing_a_log_that_stops_inside_a_run_asks_for_a_cancel_and_wakes_nobody(
    harness: Harness,
) -> None:
    session_id = await parent_session(harness)
    exported = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text
    await harness.a_worker_was_woken()  # forget what happened before the import

    imported = (
        await harness.client.post("/v1/sessions/import", content=exported, headers=NDJSON)
    ).json()

    assert imported["head_seq"] == 9
    assert imported["status"] == "idle"
    assert (await harness.log(imported["id"]))[-1] == CancelRequested(reason="import")
    assert not await harness.a_worker_was_woken()
    assert await harness.store.claim("w1", lease_s=30, limit=10) == []


async def test_an_import_never_starts_the_work_its_log_holds(harness: Harness) -> None:
    """A message that no run picked up, with a completion check: importing it must not run
    anything. The session is idle, and counts as idle, until its owner posts a message. Then
    the engine finds both messages in the log."""
    left_behind = UserMessage(
        message_id="m1", text="do it", checks=(Check(name="proof", command="make proof"),)
    )
    session_id = await harness.session([left_behind])
    exported = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text
    stranger = await harness.other_tenant()
    await harness.a_worker_was_woken()  # forget what happened before the import

    imported = (await stranger.post("/v1/sessions/import", content=exported, headers=NDJSON)).json()

    assert imported["status"] == "idle"
    assert (await stranger.get(f"/v1/sessions/{imported['id']}")).json()["status"] == "idle"
    assert await harness.store.count_active(imported["tenant_id"]) == 0
    assert not await harness.a_worker_was_woken()
    assert await harness.store.claim("w1", lease_s=30, limit=10) == []

    posted = await stranger.post(
        f"/v1/sessions/{imported['id']}/messages", json={"text": "go on", "message_id": "m2"}
    )

    assert posted.status_code == 202
    assert (await stranger.get(f"/v1/sessions/{imported['id']}")).json()["status"] == "queued"
    assert await harness.a_worker_was_woken()
    assert await harness.store.claim("w1", lease_s=30, limit=10) == [imported["id"]]
    assert await harness.log(imported["id"]) == [
        SessionCreated(config=SessionConfig()),
        left_behind,
        UserMessage(message_id="m2", text="go on"),
    ]


async def test_a_cancel_does_not_start_what_an_imported_log_left_undelivered(
    harness: Harness,
) -> None:
    session_id = await harness.session([UserMessage(message_id="m1", text="do it")])
    exported = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text
    imported = (
        await harness.client.post("/v1/sessions/import", content=exported, headers=NDJSON)
    ).json()

    response = await harness.client.post(f"/v1/sessions/{imported['id']}/cancel")

    assert response.json() == {"seq": 3}
    assert (await harness.log(imported["id"]))[-1] == CancelRequested()
    assert (await harness.client.get(f"/v1/sessions/{imported['id']}")).json()["status"] == "idle"
    assert not await harness.a_worker_was_woken()


async def test_import_tolerates_blank_lines_and_unusual_characters(harness: Harness) -> None:
    session_id = await harness.session([UserMessage(message_id="m1", text="a\u2028b \U0001f333")])
    exported = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text

    response = await harness.client.post(
        "/v1/sessions/import",
        content="\n" + exported.replace("\n", "\r\n\r\n"),
        headers=NDJSON,
    )

    assert response.status_code == 201
    assert (await harness.log(response.json()["id"]))[1] == UserMessage(
        message_id="m1", text="a\u2028b \U0001f333"
    )


async def bad_exports(harness: Harness) -> dict[str, tuple[str, str]]:
    """Broken variants of a real export: name -> (body, what the error must mention)."""
    session_id = await harness.session([UserMessage(message_id="m1", text="hi")])
    created, message = await harness.store.read(session_id)
    renumbered = message.model_copy(update={"seq": 3})
    return {
        "empty": ("", "no events"),
        "blank": ("\n\n", "no events"),
        "not json": (export_of([created]) + "{oops\n", "line 2"),
        "not an event": (export_of([created]) + '{"seq": 2}\n', "line 2"),
        "gap": (export_of([created, renumbered]), "expected seq 2, found 3"),
        "no session.created": (export_of([message.model_copy(update={"seq": 1})]), "line 1"),
        "two session.created": (
            export_of([created, created.model_copy(update={"seq": 2})]),
            "line 2",
        ),
        "not utf-8": ("\udcff", "line 1"),
        "infinite number": (
            export_of([created])
            + message.model_dump_json().replace(
                '"checks":[]', '"checks":[{"name":"t","command":"true","timeout_s":1e999}]'
            )
            + "\n",
            "line 2",
        ),
    }


@pytest.mark.parametrize(
    "case",
    [
        "empty",
        "blank",
        "not json",
        "not an event",
        "gap",
        "no session.created",
        "two session.created",
        "not utf-8",
        "infinite number",
    ],
)
async def test_import_refuses_a_log_it_cannot_trust(harness: Harness, case: str) -> None:
    body, mentions = (await bad_exports(harness))[case]

    response = await harness.client.post(
        "/v1/sessions/import", content=body.encode("utf-8", "surrogateescape"), headers=NDJSON
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["kind"] == "invalid_request"
    assert mentions in error["message"]
    assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 1


@pytest.mark.parametrize("content_type", [None, "text/plain", "multipart/form-data; boundary=x"])
async def test_import_refuses_a_body_a_page_of_another_site_could_post(
    harness: Harness, content_type: str | None
) -> None:
    """A browser sends these without a preflight, so on a server without keys any web page
    could import a log."""
    session_id = await parent_session(harness)
    exported = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text
    headers = {} if content_type is None else {"Content-Type": content_type}

    response = await harness.client.post("/v1/sessions/import", content=exported, headers=headers)

    assert response.status_code == 415
    assert response.json()["error"]["kind"] == "unsupported_media_type"
    assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 1
    assert not await harness.a_worker_was_woken()


async def test_an_import_over_the_size_limit_is_413(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", 2_000)
    async with launch() as harness:
        session_id = await harness.session([UserMessage(message_id="m1", text="x" * 3_000)])
        exported = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text

        response = await harness.client.post(
            "/v1/sessions/import", content=exported, headers=NDJSON
        )

        assert response.status_code == 413
        assert response.json()["error"]["kind"] == "body_too_large"
        assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 1


async def test_an_import_with_more_events_than_a_session_may_hold_is_413() -> None:
    limits = Limits(max_session_events=9, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await parent_session(harness, RunCompleted(run_id="r2", status="completed"))
        fits = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text
        await harness.store.append(session_id, [UserMessage(message_id="m3", text="one more")])
        too_long = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text

        accepted = await harness.client.post("/v1/sessions/import", content=fits, headers=NDJSON)
        refused = await harness.client.post("/v1/sessions/import", content=too_long, headers=NDJSON)
        # Counted, not read: a log that is too long is not looked into at all.
        unread = await harness.client.post(
            "/v1/sessions/import", content="{oops\n" * 10, headers=NDJSON
        )

        assert accepted.status_code == 201
        assert accepted.json()["head_seq"] == 9
        for response in (refused, unread):
            assert response.status_code == 413
            error = response.json()["error"]
            assert error["kind"] == "too_many_events"
            assert error["message"] == "the log has 10 events; a session holds at most 9"
        assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 2


async def test_a_copy_is_refused_for_what_is_wrong_with_it_before_the_tenants_session_limit() -> (
    None
):
    """An import: its length (413), then its form (422), then the limit on sessions (429). A
    fork: `at_seq` (422), then that limit."""
    limits = Limits(max_session_events=9, max_sessions_per_tenant=1, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await parent_session(harness, RunCompleted(run_id="r2", status="completed"))
        fits = (await harness.client.get(f"/v1/sessions/{session_id}/export")).text

        async def imported(body: str) -> tuple[int, str]:
            answer = await harness.client.post("/v1/sessions/import", content=body, headers=NDJSON)
            return answer.status_code, answer.json()["error"]["kind"]

        async def forked(at_seq: int) -> tuple[int, str]:
            answer = await harness.client.post(
                f"/v1/sessions/{session_id}/fork", json={"at_seq": at_seq}
            )
            return answer.status_code, answer.json()["error"]["kind"]

        assert await imported(fits + fits) == (413, "too_many_events")
        assert await imported(fits + "{oops\n") == (413, "too_many_events")
        assert await imported("{oops\n") == (422, "invalid_request")
        assert await imported(fits) == (429, "too_many_sessions")
        assert await forked(99) == (422, "invalid_request")
        assert await forked(6) == (429, "too_many_sessions")
        assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 1
