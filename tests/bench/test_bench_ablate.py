"""The ablation pairs every switch change with the baseline and reports it honestly."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from bench_fakes import fake_runtime, micro_suite

from singletree.bench.ablate import (
    BASELINE,
    RESAMPLES,
    AblationReport,
    Variant,
    analyse,
    profile_from,
    render_markdown,
    run_ablation,
    variant_of,
    variants,
    with_variant,
)
from singletree.bench.runner import AttemptRecord
from singletree.bench.stats import paired_difference
from singletree.bench.tasks import Task
from singletree.events import Features, SessionConfig

TASKS = 30
REPEATS = 3


def record(config: str, task: int, repeat: int, passed: bool, *, steps: int = 8) -> AttemptRecord:
    return AttemptRecord(
        task=f"task-{task:02d}",
        repeat=repeat,
        config=config,
        passed=passed,
        run_status="completed",
        verified=None,
        steps=steps,
        prompt_tokens=900 * steps,
        completion_tokens=100 * steps,
        cached_tokens=0,
        seconds=2.5 * steps,
        repaired_calls=0,
        invalid_calls=0,
        guards={},
        compactions=0,
    )


def records_for(config: str, solved_tasks: int, *, steps: int = 8) -> list[AttemptRecord]:
    """A configuration that always solves the first `solved_tasks` tasks and no others."""
    return [
        record(config, task, repeat, task < solved_tasks, steps=steps)
        for task in range(TASKS)
        for repeat in range(REPEATS)
    ]


CHANGED = [
    Variant(field="repair", value=False),
    Variant(field="grounding", value="off"),
    Variant(field="grounding", value="validate"),
    Variant(field="env_brief", value=False),
]


@pytest.fixture(scope="module")
def report() -> AblationReport:
    records = [
        *records_for(BASELINE, 20),
        *records_for("repair=false", 10, steps=10),
        *records_for("grounding=off", 30),
        *records_for("grounding=validate", 26),
        *records_for("env_brief=false", 20),
    ]
    return analyse(records, CHANGED, model="org/tiny-4b")


def test_variants_change_one_switch_at_a_time_over_every_value() -> None:
    assert [variant.label for variant in variants(Features())] == [
        "protocol=native",
        "protocol=json",
        "grounding=off",
        "grounding=validate",
        "repair=false",
        "stall_guard=false",
        "final_on_stall=false",
        "env_brief=false",
        "compaction=off",
        "compaction=elide",
        "verify_completion=false",
        "snapshots=false",
    ]
    assert len(variants(Features())) == sum(
        1 if field.annotation is bool else 2 for field in Features.model_fields.values()
    )
    off = Features(repair=False, grounding="off")
    assert [v.label for v in variants(off, ["repair", "grounding"])] == [
        "grounding=validate",
        "grounding=constrain",
        "repair=true",
    ]
    with pytest.raises(ValueError, match="not a switch: turbo"):
        variants(Features(), ["turbo"])


def test_a_named_variant_is_checked_against_the_switch_and_the_baseline() -> None:
    assert variant_of(Features(), "grounding", "off") == Variant(field="grounding", value="off")
    assert variant_of(Features(), "repair", "false") == Variant(field="repair", value=False)
    with pytest.raises(ValueError, match="not a switch: turbo"):
        variant_of(Features(), "turbo", "on")
    with pytest.raises(ValueError, match="grounding"):
        variant_of(Features(), "grounding", "sometimes")
    with pytest.raises(ValueError, match="repair=true is the baseline"):
        variant_of(Features(), "repair", "true")


def test_with_variant_changes_only_that_switch() -> None:
    config = SessionConfig(model="m", seed=3, features=Features(stall_guard=False))
    changed = with_variant(config, Variant(field="grounding", value="off"))
    assert changed.features.model_dump(exclude_defaults=True) == {
        "stall_guard": False,
        "grounding": "off",
    }
    assert changed.model_copy(update={"features": config.features}) == config


def test_report_gives_rates_differences_and_costs_per_switch(report: AblationReport) -> None:
    assert (report.model, report.tasks, report.repeats) == ("org/tiny-4b", TASKS, REPEATS)
    base = report.baseline
    assert base.pass_rate.value == pytest.approx(2 / 3)
    assert base.pass_rate.low < 2 / 3 < base.pass_rate.high
    assert (base.pass_at_k, base.pass_hat_k) == (pytest.approx(2 / 3), pytest.approx(2 / 3))
    assert (base.steps, base.tokens, base.seconds) == (8.0, 8000.0, 20.0)

    by_label = {switch.label: switch for switch in report.switches}
    assert list(by_label) == [variant.label for variant in CHANGED]

    hurt = by_label["repair=false"]
    assert hurt.pass_rate.value == pytest.approx(1 / 3)
    assert hurt.difference.value == pytest.approx(-1 / 3)
    assert hurt.difference.high < 0
    assert not hurt.helps
    assert (hurt.steps.low, hurt.steps.value, hurt.steps.high) == (2.0, 2.0, 2.0)
    assert hurt.tokens.value == 2000.0
    assert hurt.seconds.value == 5.0

    helped = by_label["grounding=off"]
    assert helped.difference.value == pytest.approx(1 / 3)
    assert helped.difference.low > 0
    assert helped.helps

    same = by_label["env_brief=false"]
    assert (same.difference.low, same.difference.value, same.difference.high) == (0.0, 0.0, 0.0)
    assert not same.helps


def test_intervals_hold_jointly_over_all_the_comparisons(report: AblationReport) -> None:
    baseline = {f"task-{task:02d}": [float(task < 20)] * REPEATS for task in range(TASKS)}
    variant = {f"task-{task:02d}": [float(task < 26)] * REPEATS for task in range(TASKS)}
    each = 1 - 0.05 / len(CHANGED)
    expected = paired_difference(baseline, variant, confidence=each, resamples=RESAMPLES, seed=0)
    alone = paired_difference(baseline, variant, confidence=0.95, resamples=RESAMPLES, seed=0)
    found = next(s for s in report.switches if s.label == "grounding=validate").difference
    assert found == expected
    assert found.low < alone.low
    assert found.high > alone.high


def test_detectable_difference_falls_with_more_tasks_and_not_with_more_repeats_here(
    report: AblationReport,
) -> None:
    found = report.detectable
    assert 0 < found.twice_the_tasks < found.now < 1
    assert found.twice_the_repeats == found.now  # these tasks never disagree with themselves


def test_profile_keeps_only_what_helped_and_the_better_of_two_values(
    report: AblationReport,
) -> None:
    profile = profile_from(report)
    assert profile.model == "org/tiny-4b"
    assert profile.switches == {"grounding": "off"}
    nothing = report.model_copy(
        update={"switches": tuple(s for s in report.switches if not s.helps)}
    )
    assert profile_from(nothing).switches == {}


def test_report_round_trips_through_json_and_renders_as_markdown(report: AblationReport) -> None:
    assert AblationReport.model_validate_json(report.model_dump_json()) == report
    markdown = render_markdown(report)
    assert markdown.startswith("# Switch ablation for `org/tiny-4b`\n")
    assert "30 tasks, 3 repeats of each" in markdown
    assert "pass rate 66.7%" in markdown
    assert "pass@3 66.7%, pass^3 66.7%" in markdown
    assert "jointly at 95% over the 4 comparisons (each alone is a 98.75% interval)" in markdown
    rows = [line for line in markdown.splitlines() if line.startswith("| `")]
    assert len(rows) == len(CHANGED)
    assert rows[0].startswith("| `repair=false` | 33.3% | -33.3 (")
    costs = "| +2.0 (+2.0 to +2.0) | +2,000 (+2,000 to +2,000) | +5.0 (+5.0 to +5.0) | hurts |"
    assert rows[0].endswith(costs)
    assert rows[1].endswith("| helps |")
    assert rows[3] == (
        "| `env_brief=false` | 66.7% | +0.0 (+0.0 to +0.0) | +0.0 (+0.0 to +0.0) "
        "| +0 (+0 to +0) | +0.0 (+0.0 to +0.0) | no clear difference |"
    )
    assert "Profile: `grounding = off`." in markdown
    nothing = report.model_copy(
        update={"switches": tuple(s for s in report.switches if not s.helps)}
    )
    assert "Profile: no change helped; the defaults stand." in render_markdown(nothing)


def test_a_report_written_part_way_names_what_is_pending_and_keeps_the_final_intervals(
    report: AblationReport,
) -> None:
    records = [*records_for(BASELINE, 20), *records_for("repair=false", 10, steps=10)]

    partial = analyse(records, CHANGED[:1], model="org/tiny-4b", pending=CHANGED[1:])

    assert partial.pending == ("grounding=off", "grounding=validate", "env_brief=false")
    assert partial.switches == report.switches[:1]
    markdown = render_markdown(partial)
    assert "jointly at 95% over the 4 comparisons (each alone is a 98.75% interval)" in markdown
    assert (
        "The ablation was still running when this was written. Not run yet: `grounding=off`, "
        "`grounding=validate`, `env_brief=false`."
    ) in markdown
    assert "Not run yet" not in render_markdown(report)


def test_analyse_refuses_records_that_are_not_paired() -> None:
    baseline = records_for(BASELINE, 20)
    variant = records_for("repair=false", 10)
    changed = [Variant(field="repair", value=False)]
    with pytest.raises(ValueError, match="no records for: repair=false"):
        analyse(baseline, changed, model="m")
    with pytest.raises(ValueError, match=r"not the same tasks and repeats.*repair=false"):
        analyse([*baseline, *variant[1:]], changed, model="m")
    with pytest.raises(ValueError, match="two records for the same task and repeat"):
        analyse([*baseline, baseline[0], *variant], changed, model="m")
    with pytest.raises(ValueError, match="at least one variant"):
        analyse(baseline, [], model="m")


async def test_run_ablation_runs_every_variant_on_the_baselines_tasks_and_repeats(
    tmp_path: Path,
) -> None:
    tasks = micro_suite(tmp_path / "suite", 4)

    def solves(task: Task, config: SessionConfig) -> bool:
        return not config.features.stall_guard

    runtime, driver = fake_runtime(tmp_path, tasks, solves=solves)
    changed = variants(Features(), ["stall_guard", "repair"])
    finished: list[tuple[int, list[str]]] = []

    async def on_variant(so_far: Sequence[AttemptRecord], done: Sequence[Variant]) -> None:
        finished.append((len(so_far), [variant.label for variant in done]))

    records = await run_ablation(
        runtime,
        tasks,
        SessionConfig(seed=11),
        changed,
        repeats=2,
        concurrency=3,
        on_variant=on_variant,
    )

    assert finished == [(16, ["repair=false"]), (24, ["repair=false", "stall_guard=false"])]

    labels = [BASELINE, "repair=false", "stall_guard=false"]
    assert sorted({record.config for record in records}) == labels
    design = {
        label: sorted((r.task, r.repeat) for r in records if r.config == label) for label in labels
    }
    assert design[BASELINE] == [(task.id, repeat) for task in tasks for repeat in range(2)]
    assert design["repair=false"] == design["stall_guard=false"] == design[BASELINE]
    seeds_by_change: dict[str, set[int | None]] = {}
    for _, config, _ in driver.seen:
        change = config.features.model_dump_json(exclude_defaults=True)
        seeds_by_change.setdefault(change, set()).add(config.seed)
    assert seeds_by_change == {
        "{}": {11, 12},
        '{"repair":false}': {11, 12},
        '{"stall_guard":false}': {11, 12},
    }

    report = analyse(records, changed, model="tiny")
    verdicts = {switch.label: (switch.difference.value, switch.helps) for switch in report.switches}
    assert verdicts == {"repair=false": (0.0, False), "stall_guard=false": (1.0, True)}
    assert profile_from(report).switches == {"stall_guard": False}
