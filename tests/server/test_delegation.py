"""What the API does with a session that has a sub-agent at work: its approvals are answered
like any other, and a fork starts before its work or after it, not in the middle."""

from __future__ import annotations

import pytest

from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    CancelRequested,
    EventData,
    MessageDelivered,
    ModelCompleted,
    ModelRequested,
    ProposedCall,
    RunCompleted,
    RunStarted,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    UserMessage,
)

from .harness import Harness

READ = ToolCall(call_id="s1", name="read_file", args={"path": "a.py"})
DELEGATE = ToolCall(call_id="d1", name="delegate", args={"task": "read a.py"})


def requested(call_id: str, delegation: str | None = None) -> ModelRequested:
    return ModelRequested(
        call_id=call_id,
        run_id="run_1",
        step=1,
        endpoint="default",
        model="test",
        protocol="native",
        enforced=False,
        system_digest="",
        tools_digest="",
        messages_digest="",
        est_prompt_tokens=1,
        delegation=delegation,
    )


# Seqs 2 to 7: the agent delegates. The delegation is open from seq 7, its `tool.started`.
BEFORE: list[EventData] = [
    UserMessage(message_id="m1", text="go"),
    RunStarted(run_id="run_1"),
    MessageDelivered(message_id="m1"),
    requested("mc1"),
    ModelCompleted(call_id="mc1", calls=(ProposedCall(call=DELEGATE),)),
    ToolRequested(call=DELEGATE, model_call_id="mc1"),
]
# Seqs 8 to 12: the sub-agent asks to read, and waits to be allowed.
WAITING: list[EventData] = [
    ToolStarted(call_id="d1"),
    requested("mc2", "d1"),
    ModelCompleted(call_id="mc2", calls=(ProposedCall(call=READ),), delegation="d1"),
    ToolRequested(call=READ, model_call_id="mc2", decision="ask", delegation="d1"),
    ApprovalRequested(call_id="s1", summary="read_file a.py", delegation="d1"),
]
FINISHED: list[EventData] = [
    ApprovalResolved(call_id="s1", decision="allow"),
    ToolStarted(call_id="s1", delegation="d1"),
    ToolCompleted(call_id="s1", ok=True, output="x", delegation="d1"),
    ToolCompleted(call_id="d1", ok=True, output="It holds x."),
    requested("mc3"),
    ModelCompleted(call_id="mc3", text="Done."),
    RunCompleted(run_id="run_1", status="completed"),
]


async def test_a_sub_agents_call_is_approved_like_any_other(harness: Harness) -> None:
    session_id = await harness.session([*BEFORE, *WAITING])

    response = await harness.client.post(
        f"/v1/sessions/{session_id}/approvals", json={"call_id": "s1", "decision": "allow"}
    )

    assert response.status_code == 202
    assert (await harness.log(session_id))[-1] == ApprovalResolved(call_id="s1", decision="allow")


@pytest.mark.parametrize("at_seq", [8, 10, 12, 15])
async def test_a_fork_from_the_middle_of_a_sub_agents_work_is_refused(
    harness: Harness, at_seq: int
) -> None:
    session_id = await harness.session([*BEFORE, *WAITING, *FINISHED])

    response = await harness.client.post(f"/v1/sessions/{session_id}/fork", json={"at_seq": at_seq})

    assert response.status_code == 409
    assert response.json()["error"]["kind"] == "inside_delegation"
    listed = (await harness.client.get("/v1/sessions")).json()["sessions"]
    assert len(listed) == 1


async def test_a_fork_at_the_end_of_a_delegation_holds_all_of_it(harness: Harness) -> None:
    events = [*BEFORE, *WAITING, *FINISHED]
    session_id = await harness.session(events)
    finished = 2 + events.index(FINISHED[3])  # seq 1 is session.created

    response = await harness.client.post(
        f"/v1/sessions/{session_id}/fork", json={"at_seq": finished}
    )

    assert response.status_code == 201
    log = await harness.log(response.json()["id"])
    assert log[1:finished] == events[: finished - 1]
    assert log[finished] == CancelRequested(reason="fork")  # the run was still open


async def test_a_fork_from_before_the_delegation_started_is_given(harness: Harness) -> None:
    session_id = await harness.session([*BEFORE, *WAITING])

    response = await harness.client.post(f"/v1/sessions/{session_id}/fork", json={"at_seq": 7})

    assert response.status_code == 201
