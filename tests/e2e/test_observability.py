"""What an operator gets from a running server: metrics that the alert rules can use, and a log
that a pipeline can read."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
import yaml
from prometheus_client.parser import text_string_to_metric_families
from prometheus_client.samples import Sample

from singletree.config import ServerConfig

from .stack import Client, ServerProcess, config_for, free_port, tool

RULES = Path(__file__).parents[2] / "deploy" / "prometheus" / "alerts.yml"
SCRAPE = RULES.with_name("prometheus.example.yml")

# The words of PromQL the rules use. Every other name in an expression has to be a metric.
_PROMQL = {"sum", "by", "rate", "increase", "histogram_quantile", "unless"}
_FROM_PROMETHEUS = {"instance", "job"}  # labels it adds to every sample
_SELECTOR = re.compile(r"([a-z_:][a-z0-9_:]*)(?:\{([^}]*)\})?")
_MATCHER = re.compile(r'(\w+)\s*(=~|!~|!=|=)\s*"([^"]*)"')


async def exported(client: Client) -> list[Sample]:
    text = (await client.http.get("/metrics")).text
    return [sample for family in text_string_to_metric_families(text) for sample in family.samples]


def rules() -> list[dict[str, str]]:
    (group,) = yaml.safe_load(RULES.read_text())["groups"]
    found: list[dict[str, str]] = group["rules"]
    return found


def problems(expr: str, samples: list[Sample]) -> list[str]:
    """What an expression asks for that the server does not export."""
    found = []
    labels: set[str] = set(_FROM_PROMETHEUS)
    grouped: set[str] = set()
    for names in re.findall(r"\bby \(([^)]*)\)", expr):
        grouped |= {name.strip() for name in names.split(",")}
    bare = re.sub(r"\bby \([^)]*\)|\[\w+\]", " ", expr)
    for name, matchers in _SELECTOR.findall(bare):
        if name in _PROMQL or name == "up":
            continue
        series = [sample.labels for sample in samples if sample.name == name]
        if not series:
            found.append(f"no metric {name}")
            continue
        labels |= set(series[0])
        for label, operator, value in _MATCHER.findall(matchers):
            if label not in series[0]:
                found.append(f"{name} has no label {label}")
            elif label in ("stat", "kind", "outcome") and not any(
                re.fullmatch(value, labelled[label]) for labelled in series
            ):
                found.append(f"{name} has no {label}{operator}{value}")
    return found + [f"no label {name}" for name in sorted(grouped - labels)]


async def test_every_alert_rule_is_about_metrics_the_server_exports(client: Client) -> None:
    session_id = await client.create_session()
    await client.ask(session_id, tool("run", command="true"))
    samples = await exported(client)

    assert len(rules()) > 10
    wrong = {rule["alert"]: problems(rule["expr"], samples) for rule in rules()}
    assert {alert: found for alert, found in wrong.items() if found} == {}


async def test_the_check_of_the_rules_would_notice_a_rule_that_drifted(client: Client) -> None:
    samples = await exported(client)

    assert problems("rate(singletree_gone_total[5m]) > 0", samples) == [
        "no metric singletree_gone_total"
    ]
    assert problems('singletree_ready{part="store"} == 0', samples) == [
        "singletree_ready has no label part"
    ]
    assert problems('singletree_worker_failures_total{kind="gone"} > 0', samples) == [
        "singletree_worker_failures_total has no kind=gone"
    ]
    assert problems("sum by (tenant) (singletree_ready) > 0", samples) == ["no label tenant"]


def test_every_alert_rule_has_a_severity_and_says_what_to_do() -> None:
    for rule in rules():
        assert rule["alert"].startswith("Singletree")
        assert rule["labels"]["severity"] in ("critical", "warning")
        assert set(rule["annotations"]) == {"summary", "description"}


def test_the_example_scrape_config_loads_the_rules_and_names_the_job_they_select() -> None:
    config = yaml.safe_load(SCRAPE.read_text())

    assert config["rule_files"] == [RULES.name]
    assert [job["job_name"] for job in config["scrape_configs"]] == ["singletree"]
    assert any('up{job="singletree"}' in rule["expr"] for rule in rules())


async def test_a_run_shows_in_the_metrics_of_the_model_the_tool_and_the_run(
    client: Client,
) -> None:
    session_id = await client.create_session()
    await client.ask(session_id, tool("run", command="exit 3"))

    seen = {
        (sample.name, *sorted(sample.labels.items())): sample.value
        for sample in await exported(client)
    }

    model = ("endpoint", "default")
    assert seen["singletree_model_calls_total", model, ("outcome", "ok")] == 2
    assert seen["singletree_model_call_seconds_count", model] == 2
    assert seen["singletree_model_first_token_seconds_count", model] == 2
    assert seen["singletree_model_tokens_total", ("direction", "in"), model] > 0
    assert seen["singletree_model_tokens_total", ("direction", "out"), model] > 0
    assert seen["singletree_tool_call_seconds_count", ("tool", "run")] == 1
    assert seen["singletree_runs_total", ("status", "completed"), ("verified", "none")] == 1
    assert seen["singletree_sandboxes_max",] == 64
    for part in ("store", "sandbox", "model:default", "model:slow"):
        assert seen["singletree_ready", ("check", part)] == 1


async def test_no_label_of_a_metric_holds_what_a_tenant_wrote_or_owns(client: Client) -> None:
    session_id = await client.create_session()
    await client.ask(session_id, tool("write_file", path="merger-plans.txt", content="x"))
    await client.ask(session_id, tool("no_such_tool", path="merger-plans.txt"))

    values = {value for sample in await exported(client) for value in sample.labels.values()}

    assert session_id not in values
    assert not any("merger" in value or "no_such_tool" in value for value in values)


async def test_the_log_of_a_server_process_is_json_and_names_the_request(
    tmp_path: Path,
    start: Callable[[ServerConfig], Awaitable[ServerProcess]],
    capfd: pytest.CaptureFixture[str],
) -> None:
    process = await start(config_for(tmp_path, port=free_port(), log_format="json"))
    async with Client(process.url) as client:
        session_id = await client.create_session()
        answer = await client.http.get(
            f"/v1/sessions/{session_id}/files/content",
            params={"path": "merger-plans.txt"},
            headers={"X-Request-ID": "ask-42"},
        )
        await client.status(session_id)  # by now the line of the request before is written
    await process.kill()

    written = capfd.readouterr().err
    lines = [json.loads(line) for line in written.splitlines()]
    (asked,) = [line for line in lines if line.get("request_id") == "ask-42"]
    assert answer.headers["x-request-id"] == "ask-42"
    assert (asked["logger"], asked["method"], asked["status"]) == (
        "singletree.access",
        "GET",
        answer.status_code,
    )
    assert "merger-plans" not in written
    assert any(line["logger"] == "uvicorn.error" for line in lines)
