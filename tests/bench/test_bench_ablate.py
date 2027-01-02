"""The ablation pairs every switch change with the baseline and reports it honestly."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from bench_fakes import fake_runtime, micro_suite

from singletree.bench.ablate import (
    BASELINE,
    RESAMPLES,
    AblationReport,
    SwitchResult,
    Variant,
    analyse,
    configurations,
    decisions,
    profile_from,
    render_markdown,
    variant_of,
    variants,
    with_variant,
)
from singletree.bench.runner import AttemptRecord, Inconclusive, run_tasks
from singletree.bench.stats import paired_difference
from singletree.bench.tasks import Task
from singletree.events import Features, SessionConfig

TASKS = 30
REPEATS = 3
TASK_IDS = [f"task-{task:02d}" for task in range(TASKS)]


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
    return analyse(records, CHANGED, model="org/tiny-4b", tasks=TASK_IDS, repeats=REPEATS)


def without_the_switches_that_help(report: AblationReport) -> AblationReport:
    kept = tuple(switch for switch in report.switches if switch.verdict != "helps")
    return report.model_copy(update={"switches": kept})


def spoil(
    records: list[AttemptRecord],
    config: str,
    which: Callable[[int], bool],
    reason: Inconclusive = "no_model_step",
) -> list[AttemptRecord]:
    """The records with some attempts of one configuration inconclusive, picked by their place
    among that configuration's records."""
    places = {
        id(record): place
        for place, record in enumerate(record for record in records if record.config == config)
    }
    return [
        record.model_copy(update={"inconclusive": reason, "passed": False})
        if record.config == config and which(places[id(record)])
        else record
        for record in records
    ]


def test_variants_change_one_switch_at_a_time_over_every_value() -> None:
    assert [variant.label for variant in variants(Features())] == [
        "protocol=native",
        "protocol=json",
        "grounding=off",
        "grounding=validate",
        "repair=false",
        "stall_guard=false",
        "final_on_stall=false",
        "repeat_guard=false",
        "stall_hint=false",
        "env_brief=false",
        "full_listing=false",
        "compaction=off",
        "compaction=elide",
        "verify_completion=false",
        "named_files=false",
        "match_context=false",
        "snapshots=false",
        "subagents=true",
    ]
    assert len(variants(Features())) == sum(
        1 if field.annotation is bool else 2
        for name, field in Features.model_fields.items()
        if name not in ("web", "memory", "mcp")  # not swept unless named
    )
    # What asks for something a server offers is measured only when it is named.
    named = variants(Features(), ["web", "memory"])
    assert [v.label for v in named] == ["web=true", "memory=true"]
    off = Features(repair=False, grounding="off")
    assert [v.label for v in variants(off, ["repair", "grounding"])] == [
        "grounding=validate",
        "grounding=constrain",
        "repair=true",
    ]
    with pytest.raises(ValueError, match="not a switch: turbo"):
        variants(Features(), ["turbo"])
    with pytest.raises(ValueError, match="mcp takes server names and cannot be swept"):
        variants(Features(), ["repair", "mcp"])


def test_a_named_variant_is_checked_against_the_switch_and_the_baseline() -> None:
    assert variant_of(Features(), "grounding", "off") == Variant(field="grounding", value="off")
    assert variant_of(Features(), "repair", "false") == Variant(field="repair", value=False)
    final = variant_of(Features(), "final_on_stall", "false")
    assert final == Variant(field="final_on_stall", value=False)
    assert not with_variant(SessionConfig(), final).features.final_on_stall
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
    assert (base.label, base.attempts, base.conclusive, base.inconclusive) == (BASELINE, 90, 90, {})
    assert base.pass_rate is not None
    assert base.pass_rate.value == pytest.approx(2 / 3)
    assert base.pass_rate.low < 2 / 3 < base.pass_rate.high
    assert (base.pass_at_k, base.pass_hat_k) == (pytest.approx(2 / 3), pytest.approx(2 / 3))
    assert (base.steps, base.tokens, base.seconds) == (8.0, 8000.0, 20.0)

    labels = [variant.label for variant in CHANGED]
    assert [switch.label for switch in report.switches] == labels
    assert [result.label for result in report.variants] == labels
    assert {switch.pairs for switch in report.switches} == {report.pairs} == {90}
    hurt, helped, _, same = report.switches

    rate = report.variants[0].pass_rate
    assert rate is not None
    assert rate.value == pytest.approx(1 / 3)
    assert hurt.difference is not None
    assert hurt.difference.value == pytest.approx(-1 / 3)
    assert hurt.difference.high < 0
    assert hurt.verdict == "hurts"
    assert hurt.steps is not None
    assert (hurt.steps.low, hurt.steps.value, hurt.steps.high) == (2.0, 2.0, 2.0)
    assert hurt.tokens is not None
    assert hurt.tokens.value == 2000.0
    assert hurt.seconds is not None
    assert hurt.seconds.value == 5.0

    assert helped.difference is not None
    assert helped.difference.value == pytest.approx(1 / 3)
    assert helped.difference.low > 0
    assert helped.verdict == "helps"

    assert same.difference is not None
    assert (same.difference.low, same.difference.value, same.difference.high) == (0.0, 0.0, 0.0)
    assert same.verdict == "no clear difference"


def test_intervals_hold_jointly_over_all_the_comparisons(report: AblationReport) -> None:
    baseline = {f"task-{task:02d}": [float(task < 20)] * REPEATS for task in range(TASKS)}
    variant = {f"task-{task:02d}": [float(task < 26)] * REPEATS for task in range(TASKS)}
    each = 1 - 0.05 / len(CHANGED)
    expected = paired_difference(baseline, variant, confidence=each, resamples=RESAMPLES, seed=0)
    alone = paired_difference(baseline, variant, confidence=0.95, resamples=RESAMPLES, seed=0)
    found = next(s for s in report.switches if s.label == "grounding=validate").difference
    assert found is not None
    assert found == expected
    assert found.low < alone.low
    assert found.high > alone.high


def test_detectable_difference_falls_with_more_tasks_and_not_with_more_repeats_here(
    report: AblationReport,
) -> None:
    found = report.detectable
    assert found is not None
    assert 0 < found.twice_the_tasks < found.now < 1
    assert found.twice_the_repeats == found.now  # these tasks never disagree with themselves


def test_profile_keeps_only_what_helped_and_the_better_of_two_values(
    report: AblationReport,
) -> None:
    profile = profile_from(report)
    assert profile.model == "org/tiny-4b"
    assert profile.switches == {"grounding": "off"}
    assert decisions(report) == [
        "repair=false: hurts (90 of 90 pairs), left at the default",
        "grounding=off: helps (90 of 90 pairs), set",
        "grounding=validate: helps (90 of 90 pairs), not set, another value of the switch "
        "helped more",
        "env_brief=false: no clear difference (90 of 90 pairs), left at the default",
    ]
    assert profile_from(without_the_switches_that_help(report)).switches == {}


def test_report_round_trips_through_json_and_renders_as_markdown(report: AblationReport) -> None:
    assert AblationReport.model_validate_json(report.model_dump_json()) == report
    markdown = render_markdown(report)
    assert markdown.startswith("# Switch ablation for `org/tiny-4b`\n")
    assert "30 tasks, 3 repeats of each, per configuration, with seed 0." in markdown
    assert "Baseline: pass rate 66.7% (95% interval " in markdown
    assert "over 90 conclusive attempts of 90, pass@3 66.7%, pass^3 66.7%." in markdown
    assert "jointly at 95% over the 4 comparisons (each alone is a 98.75% interval)" in markdown
    assert "less than 80% of its 90 pairs gets no verdict" in markdown
    assert "still running" not in markdown
    assert "Inconclusive attempts" not in markdown
    rows = [line for line in markdown.splitlines() if line.startswith("| `")]
    configurations, switches = rows[: len(CHANGED) + 1], rows[len(CHANGED) + 1 :]
    assert configurations[1].startswith("| `repair=false` | 90 of 90 | 33.3% (")
    assert configurations[1].endswith(" | not recorded | not recorded |")
    assert len(switches) == len(CHANGED)
    assert switches[0].startswith("| `repair=false` | 90 of 90 | -33.3 (")
    costs = "| +2.0 (+2.0 to +2.0) | +2,000 (+2,000 to +2,000) | +5.0 (+5.0 to +5.0) | hurts |"
    assert switches[0].endswith(costs)
    assert switches[1].endswith("| helps |")
    assert switches[3] == (
        "| `env_brief=false` | 90 of 90 | +0.0 (+0.0 to +0.0) | +0.0 (+0.0 to +0.0) "
        "| +0 (+0 to +0) | +0.0 (+0.0 to +0.0) | no clear difference |"
    )
    assert "Profile: `grounding = off`." in markdown
    for decision in decisions(report):
        assert f"- {decision}." in markdown
    nothing = render_markdown(without_the_switches_that_help(report))
    assert "Profile: no change helped; the defaults stand." in nothing


HELPFUL = [Variant(field="grounding", value="off")]


def ablation_of(records: list[AttemptRecord], min_pairs: float = 0.8) -> AblationReport:
    return analyse(
        records, HELPFUL, model="m", tasks=TASK_IDS, repeats=REPEATS, min_pairs=min_pairs
    )


def only_switch(report: AblationReport) -> SwitchResult:
    (switch,) = report.switches
    return switch


def test_a_pair_with_an_inconclusive_side_is_in_no_statistic() -> None:
    records = [*records_for(BASELINE, 20), *records_for("grounding=off", 30)]
    # Repeat 0 of the first five tasks is lost on one side, repeat 1 of the first two on the
    # other: seven pairs in all.
    spoiled = spoil(records, BASELINE, lambda place: place < 15 and place % 3 == 0)
    spoiled = spoil(spoiled, "grounding=off", lambda place: place in (1, 4), "wall_clock")

    report = ablation_of(spoiled)

    switch = only_switch(report)
    assert (switch.pairs, report.pairs) == (83, 90)
    assert (report.baseline.conclusive, report.variants[0].conclusive) == (85, 88)
    assert report.baseline.inconclusive == {
        "no_model_step": tuple(f"task-{task:02d}.0" for task in range(5))
    }
    assert report.variants[0].inconclusive == {"wall_clock": ("task-00.1", "task-01.1")}
    # Every configuration is as consistent as before, so losing pairs moves no rate.
    whole = ablation_of(records)
    assert switch.difference == only_switch(whole).difference
    assert report.baseline.pass_rate is not None
    assert report.baseline.pass_rate.value == pytest.approx(2 / 3)
    # pass@k goes by the 25 tasks that kept all three repeats, 15 of them solved.
    assert report.baseline.pass_at_k == pytest.approx(15 / 25)

    markdown = render_markdown(report)
    assert (
        "over 85 conclusive attempts of 90, pass@3 60.0%, pass^3 60.0% (over the tasks with "
        "every repeat conclusive)."
    ) in markdown
    assert "| `baseline` | 85 of 90 |" in markdown
    assert "| `grounding=off` | 83 of 90 | +33.3 (" in markdown
    assert "Inconclusive attempts, which `--resume` makes again:" in markdown
    assert (
        "- `baseline`: no model step completed (5): task-00.0, task-01.0, task-02.0, "
        "task-03.0, task-04.0"
    ) in markdown
    assert "- `grounding=off`: stopped by the wall clock (2): task-00.1, task-01.1" in markdown


@pytest.mark.parametrize(("lost", "verdict"), [(18, "helps"), (19, "not enough conclusive pairs")])
def test_a_comparison_needs_its_share_of_pairs_for_a_verdict_and_a_place_in_the_profile(
    lost: int, verdict: str
) -> None:
    records = [*records_for(BASELINE, 20), *records_for("grounding=off", 30)]

    report = ablation_of(spoil(records, "grounding=off", lambda place: place < lost))

    switch = only_switch(report)
    assert (switch.pairs, switch.verdict) == (90 - lost, verdict)
    assert switch.difference is not None
    assert switch.difference.low > 0  # the interval alone would have said that it helps
    enough = verdict == "helps"
    assert profile_from(report).switches == ({"grounding": "off"} if enough else {})
    assert (report.detectable is not None) is enough
    markdown = render_markdown(report)
    assert markdown.count("A true difference under") == int(enough)
    assert f"| {verdict} |" in markdown
    if not enough:
        assert decisions(report) == [
            "grounding=off: not enough conclusive pairs (71 of 90 pairs), left at the default"
        ]
        assert f"- {decisions(report)[0]}." in markdown
        assert "Profile: no change helped; the defaults stand." in markdown


def test_the_share_of_pairs_can_be_set() -> None:
    records = [*records_for(BASELINE, 20), *records_for("grounding=off", 30)]
    half = spoil(records, "grounding=off", lambda place: place % 2 == 0)
    assert only_switch(ablation_of(half)).verdict == "not enough conclusive pairs"
    assert only_switch(ablation_of(half, min_pairs=0.5)).verdict == "helps"
    for share in (0.0, 1.1):
        with pytest.raises(ValueError, match="min_pairs"):
            ablation_of(half, min_pairs=share)


def test_a_comparison_without_any_pair_is_reported_and_not_an_error() -> None:
    records = [*records_for(BASELINE, 20), *records_for("grounding=off", 30)]

    report = ablation_of(spoil(records, "grounding=off", lambda place: True))

    switch = only_switch(report)
    assert (switch.pairs, switch.difference, switch.steps) == (0, None, None)
    assert switch.verdict == "not enough conclusive pairs"
    assert report.variants[0].pass_rate is None
    assert AblationReport.model_validate_json(report.model_dump_json()) == report
    markdown = render_markdown(report)
    assert "| `grounding=off` | 0 of 90 | - | not recorded | not recorded |" in markdown
    assert "| `grounding=off` | 0 of 90 | - | - | - | - | not enough conclusive pairs |" in markdown


def test_the_last_try_of_an_attempt_counts() -> None:
    records = [*records_for(BASELINE, 20), *records_for("grounding=off", 30)]
    first_tries = [
        record.model_copy(update={"inconclusive": "wall_clock", "passed": False})
        for record in records
    ]
    assert ablation_of([*first_tries, *records]) == ablation_of(records)


def test_a_report_written_part_way_says_so_and_gives_no_early_verdict(
    report: AblationReport,
) -> None:
    records = [*records_for(BASELINE, 20), *records_for("grounding=off", 30)]
    so_far = [record for record in records if record.task < "task-15"]

    partial = analyse(so_far, HELPFUL, model="m", tasks=TASK_IDS, repeats=REPEATS)

    assert partial.missing == 90
    assert only_switch(partial).pairs == 45
    assert only_switch(partial).verdict == "not enough conclusive pairs"
    markdown = render_markdown(partial)
    assert "still running when this was written: 90 of 180 attempts are recorded." in markdown
    assert "Profile: written when the ablation ends." in markdown
    assert "| `baseline` | 45 of 45 |" in markdown

    first_block = analyse(so_far[:1], HELPFUL, model="m", tasks=TASK_IDS, repeats=REPEATS)
    assert only_switch(first_block).pairs == 0
    render_markdown(first_block)


def test_records_outside_the_planned_tasks_and_repeats_are_ignored() -> None:
    records = [*records_for(BASELINE, 20), *records_for("grounding=off", 30)]
    others = [record("repair=false", 0, 0, True), record(BASELINE, 0, REPEATS, True)]
    assert ablation_of([*others, *records]) == ablation_of(records)
    with pytest.raises(ValueError, match="at least one variant"):
        analyse(records, [], model="m", tasks=TASK_IDS, repeats=REPEATS)


async def test_an_ablation_runs_every_variant_on_the_baselines_tasks_and_repeats(
    tmp_path: Path,
) -> None:
    tasks = micro_suite(tmp_path / "suite", 4)

    def solves(task: Task, config: SessionConfig) -> bool:
        return not config.features.stall_guard

    runtime, driver = fake_runtime(tmp_path, tasks, solves=solves)
    changed = variants(Features(), ["stall_guard", "repair"])
    configs = configurations(SessionConfig(seed=11), changed)
    labels = [BASELINE, "repair=false", "stall_guard=false"]
    assert list(configs) == labels

    records = await run_tasks(runtime, tasks, configs, repeats=2, concurrency=3)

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

    report = analyse(records, changed, model="tiny", tasks=[t.id for t in tasks], repeats=2)
    verdicts = {switch.label: switch.verdict for switch in report.switches}
    assert verdicts == {"repair=false": "no clear difference", "stall_guard=false": "helps"}
    assert profile_from(report).switches == {"stall_guard": False}
