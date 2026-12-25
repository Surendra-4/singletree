from __future__ import annotations

from singletree.events import (
    CheckCompleted,
    GuardIntervened,
    ModelCompleted,
    RunCompleted,
    SessionCreated,
)

from .stack import Client, of, tool


async def test_a_failing_check_sends_the_model_back_until_the_rounds_are_used_up(
    client: Client,
) -> None:
    session_id = await client.create_session()
    check = {"name": "report", "command": "echo 'report.txt is missing' >&2; test -f report.txt"}

    events = await client.ask(session_id, "!say all done", checks=[check])

    (created,) = of(events, SessionCreated)
    rounds = created.config.budgets.max_check_rounds
    guards = of(events, GuardIntervened)
    assert [guard.kind for guard in guards] == ["check_failed"] * rounds
    assert all("report.txt is missing" in guard.note for guard in guards)
    outcomes = of(events, CheckCompleted)
    assert [(c.name, c.ok, c.exit_code) for c in outcomes] == [("report", False, 1)] * (rounds + 1)
    assert len(of(events, ModelCompleted)) == rounds + 1
    (completed,) = of(events, RunCompleted)
    assert (completed.status, completed.verified) == ("completed", False)
    assert completed.final_text == "all done"
    await client.replays(session_id)


async def test_a_passing_check_marks_the_run_verified(client: Client) -> None:
    session_id = await client.create_session()
    check = {"name": "report", "command": "test -f report.txt"}

    events = await client.ask(
        session_id, tool("write_file", path="report.txt", content="done\n"), checks=[check]
    )

    assert [(c.name, c.ok, c.exit_code) for c in of(events, CheckCompleted)] == [
        ("report", True, 0)
    ]
    assert not of(events, GuardIntervened)
    (completed,) = of(events, RunCompleted)
    assert (completed.status, completed.verified) == ("completed", True)
    await client.replays(session_id)
