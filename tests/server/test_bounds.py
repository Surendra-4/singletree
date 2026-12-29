"""The deployment's upper bounds on a session's budgets, on the timeout of a check and on the
number of checks a message brings."""

from __future__ import annotations

import pytest

from singletree.config import Limits
from singletree.events import Budgets, Check, SessionConfig, UserMessage

from .harness import Harness, api_config, launch

NDJSON = {"Content-Type": "application/x-ndjson"}
TIGHT = Limits(
    requests_per_minute=10_000,
    max_steps=10,
    max_tokens=50_000,
    max_run_seconds=60,
    max_tool_timeout_s=5,
    max_tool_output_chars=1_000,
    max_check_timeout_s=5,
)


def test_the_default_bounds_are_about_ten_times_the_default_budgets() -> None:
    limits, budgets = Limits(), Budgets()

    assert limits.max_steps == 10 * budgets.max_steps
    assert limits.max_tokens == 10 * budgets.max_tokens
    assert limits.max_run_seconds == 10 * budgets.max_seconds
    assert limits.max_tool_timeout_s == 10 * budgets.tool_timeout_s
    assert limits.max_tool_output_chars == 10 * budgets.max_tool_output_chars
    assert limits.max_check_timeout_s == 10 * Check(name="c", command="true").timeout_s
    assert limits.max_subagent_steps == 10 * budgets.max_subagent_steps


@pytest.mark.parametrize(
    ("field", "bound"),
    [
        ("max_steps", 400),
        ("max_tokens", 4_000_000),
        ("max_seconds", 18_000),
        ("tool_timeout_s", 1200),
        ("max_tool_output_chars", 120_000),
        ("max_subagent_steps", 150),
    ],
)
async def test_a_budget_over_its_bound_is_refused_by_name(
    harness: Harness, field: str, bound: int
) -> None:
    at_the_bound = await harness.client.post(
        "/v1/sessions", json={"config": {"budgets": {field: bound}}}
    )
    over = await harness.client.post(
        "/v1/sessions", json={"config": {"budgets": {field: bound + 1}}}
    )

    assert at_the_bound.status_code == 201
    assert at_the_bound.json()["config"]["budgets"][field] == bound
    assert over.status_code == 422
    assert over.json()["error"] == {
        "kind": "invalid_request",
        "message": f"config.budgets.{field}: {bound + 1} is over this server's limit of {bound}",
    }
    assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 1


async def test_every_budget_over_its_bound_is_named_at_once(harness: Harness) -> None:
    response = await harness.client.post(
        "/v1/sessions",
        json={"config": {"budgets": {"max_steps": 10**30, "tool_timeout_s": 5000.5}}},
    )

    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert f"config.budgets.max_steps: {10**30} is over this server's limit of 400" in message
    assert "config.budgets.tool_timeout_s: 5000.5 is over this server's limit of 1200" in message


async def test_check_rounds_are_bounded_by_the_steps_alone(harness: Harness) -> None:
    response = await harness.client.post(
        "/v1/sessions", json={"config": {"budgets": {"max_check_rounds": 10**6}}}
    )

    assert response.status_code == 201


async def test_a_bound_below_a_default_lowers_the_default_and_refuses_what_was_asked() -> None:
    async with launch(config=api_config(limits=TIGHT)) as harness:
        plain = await harness.client.post("/v1/sessions")
        partial = await harness.client.post(
            "/v1/sessions", json={"config": {"budgets": {"max_steps": 3}}}
        )
        asked = await harness.client.post(
            "/v1/sessions", json={"config": {"budgets": {"max_steps": 40}}}
        )
        meta = (await harness.client.get("/v1/meta")).json()

    lowered = {
        **Budgets().model_dump(),
        "max_steps": 10,
        "max_tokens": 50_000,
        "max_seconds": 60,
        "tool_timeout_s": 5.0,
        "max_tool_output_chars": 1_000,
    }
    assert plain.status_code == 201
    assert plain.json()["config"]["budgets"] == lowered
    assert partial.json()["config"]["budgets"] == {**lowered, "max_steps": 3}
    assert asked.status_code == 422
    assert "config.budgets.max_steps: 40 is over this server's limit of 10" in asked.text
    assert meta["default_config"]["budgets"] == lowered
    assert meta["limits"]["max_steps"] == 10


async def test_a_check_with_a_timeout_over_the_bound_is_refused_by_name(
    harness: Harness,
) -> None:
    session_id = await harness.session()
    quick = {"name": "quick", "command": "true", "timeout_s": 1200}
    slow = {"name": "slow", "command": "sleep 1d", "timeout_s": 86_400}

    accepted = await harness.client.post(
        f"/v1/sessions/{session_id}/messages", json={"text": "go", "checks": [quick]}
    )
    refused = await harness.client.post(
        f"/v1/sessions/{session_id}/messages", json={"text": "go", "checks": [quick, slow]}
    )

    assert accepted.status_code == 202
    assert refused.status_code == 422
    assert refused.json()["error"] == {
        "kind": "invalid_request",
        "message": "body.checks.1.timeout_s: 86400 is over this server's limit of 1200",
    }
    assert len(await harness.log(session_id)) == 2


def test_a_message_may_bring_eight_checks_unless_configured() -> None:
    assert Limits().max_checks_per_message == 8
    with pytest.raises(ValueError, match="max_checks_per_message"):
        Limits(max_checks_per_message=0)


async def test_a_message_with_more_checks_than_the_bound_is_refused_by_name(
    harness: Harness,
) -> None:
    session_id = await harness.session()
    checks = [{"name": f"check {n}", "command": "true"} for n in range(9)]

    accepted = await harness.client.post(
        f"/v1/sessions/{session_id}/messages", json={"text": "go", "checks": checks[:8]}
    )
    refused = await harness.client.post(
        f"/v1/sessions/{session_id}/messages", json={"text": "go", "checks": checks}
    )
    meta = (await harness.client.get("/v1/meta")).json()

    assert accepted.status_code == 202
    assert refused.status_code == 422
    assert refused.json()["error"] == {
        "kind": "invalid_request",
        "message": "body.checks: 9 checks are over this server's limit of 8",
    }
    assert len(await harness.log(session_id)) == 2
    assert meta["limits"]["max_checks_per_message"] == 8


async def test_too_many_checks_are_refused_before_any_of_them_is_looked_at() -> None:
    limits = Limits(requests_per_minute=10_000, max_checks_per_message=2)
    slow = {"name": "slow", "command": "sleep 1d", "timeout_s": 86_400}
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session()

        response = await harness.client.post(
            f"/v1/sessions/{session_id}/messages", json={"text": "go", "checks": [slow] * 3}
        )

    assert response.status_code == 422
    assert response.json()["error"]["message"] == (
        "body.checks: 3 checks are over this server's limit of 2"
    )


async def test_a_check_that_names_no_timeout_gets_no_more_than_the_bound() -> None:
    async with launch(config=api_config(limits=TIGHT)) as harness:
        session_id = await harness.session()

        response = await harness.client.post(
            f"/v1/sessions/{session_id}/messages",
            json={
                "text": "go",
                "checks": [
                    {"name": "default", "command": "true"},
                    {"name": "short", "command": "true", "timeout_s": 2},
                ],
            },
        )

        assert response.status_code == 202
        message = (await harness.log(session_id))[-1]
        assert isinstance(message, UserMessage)
        assert [check.timeout_s for check in message.checks] == [5, 2]


async def test_an_import_cannot_bring_in_budgets_or_checks_over_the_bounds(
    harness: Harness,
) -> None:
    """An import takes the file's settings as written, so the bounds are its only check."""
    greedy = await harness.store.create_session(
        harness.tenant_id, SessionConfig(budgets=Budgets(max_steps=100_000))
    )
    patient = await harness.store.create_session(
        harness.tenant_id,
        SessionConfig(),
        events=[
            UserMessage(
                message_id="m1",
                text="go",
                checks=(Check(name="slow", command="sleep 1d", timeout_s=86_400),),
            )
        ],
    )

    responses = []
    for session in (greedy, patient):
        exported = (await harness.client.get(f"/v1/sessions/{session.id}/export")).text
        responses.append(
            await harness.client.post("/v1/sessions/import", content=exported, headers=NDJSON)
        )

    assert [response.status_code for response in responses] == [422, 422]
    over_budget, slow_check = (response.json()["error"]["message"] for response in responses)
    assert over_budget == "config.budgets.max_steps: 100000 is over this server's limit of 400"
    assert slow_check == "event 2.checks.0.timeout_s: 86400 is over this server's limit of 1200"
    assert len((await harness.client.get("/v1/sessions")).json()["sessions"]) == 2


async def test_an_import_cannot_bring_in_a_message_with_too_many_checks(harness: Harness) -> None:
    checks = tuple(Check(name=f"check {n}", command="sleep 1d", timeout_s=86_400) for n in range(9))
    crowded = await harness.store.create_session(
        harness.tenant_id,
        SessionConfig(),
        events=[UserMessage(message_id="m1", text="go", checks=checks)],
    )
    exported = (await harness.client.get(f"/v1/sessions/{crowded.id}/export")).text

    response = await harness.client.post("/v1/sessions/import", content=exported, headers=NDJSON)

    assert response.status_code == 422
    assert response.json()["error"]["message"] == (
        "event 2.checks: 9 checks are over this server's limit of 8"
    )
