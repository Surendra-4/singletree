"""Measure each harness switch: a baseline against one changed `Features` field at a time.

Every variant runs the same tasks and repeats as the baseline, so each comparison is paired. A
pair counts when both of its attempts are conclusive. The report says, per changed switch, what
happened to the pass rate and to the cost, and the profile keeps the changes that helped beyond
what chance explains, provided enough pairs were left to say so.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from statistics import fmean
from typing import Literal, get_args, get_origin

from singletree.bench.profiles import Profile
from singletree.bench.results import (
    ConfigurationResult,
    Metric,
    configuration_result,
    describe,
    left_out,
    passed,
    per_task,
    seconds,
    speed,
    steps,
    tokens,
)
from singletree.bench.runner import AttemptRecord
from singletree.bench.stats import (
    Estimate,
    minimum_detectable_difference,
    paired_difference,
    variance_components,
)
from singletree.events import Features, Frozen, SessionConfig

BASELINE = "baseline"
RESAMPLES = 20_000  # enough for the far tails that a joint interval over a dozen switches needs
POWER = 0.8
MIN_PAIRS = 0.8  # the share of its planned pairs a comparison needs for a verdict

Verdict = Literal["helps", "hurts", "no clear difference", "not enough conclusive pairs"]


class Variant(Frozen):
    """The baseline with one switch set to another value."""

    field: str
    value: bool | str

    @property
    def label(self) -> str:
        return f"{self.field}={str(self.value).lower()}"


def _choices(annotation: object) -> tuple[bool | str, ...]:
    if annotation is bool:
        return (True, False)
    if get_origin(annotation) is Literal:
        return tuple(value for value in get_args(annotation) if isinstance(value, bool | str))
    raise TypeError(f"cannot enumerate the values of a switch of type {annotation!r}")


# Switches that ask for something a server offers, which is a choice of a session's user and not a
# harness behaviour to tune. Where the server does not offer it they change nothing, so a sweep
# over all switches leaves them out; they are measured only when named.
_ASKED_FOR = frozenset({"web", "memory", "mcp"})


def variants(baseline: Features, fields: Sequence[str] = ()) -> list[Variant]:
    """Every one-switch change from the baseline: over the switches named, or over all but
    those in `_ASKED_FOR`."""
    unknown = sorted(set(fields) - set(Features.model_fields))
    if unknown:
        raise ValueError(f"not a switch: {', '.join(unknown)}")
    if "mcp" in fields:
        raise ValueError("mcp takes server names and cannot be swept")
    return [
        Variant(field=name, value=value)
        for name, info in Features.model_fields.items()
        if (name in fields if fields else name not in _ASKED_FOR)
        for value in _choices(info.annotation)
        if value != getattr(baseline, name)
    ]


def variant_of(baseline: Features, field: str, value: str) -> Variant:
    """One named change, e.g. `grounding` and `off`, checked against the switch's values."""
    if field not in Features.model_fields:
        raise ValueError(f"not a switch: {field}")
    changed = getattr(Features.model_validate({field: value}), field)
    if changed == getattr(baseline, field):
        raise ValueError(f"{field}={value} is the baseline, not a change from it")
    return Variant(field=field, value=changed)


def with_variant(config: SessionConfig, variant: Variant) -> SessionConfig:
    changed = {**config.features.model_dump(), variant.field: variant.value}
    return config.model_copy(update={"features": Features.model_validate(changed)})


def configurations(baseline: SessionConfig, changed: Sequence[Variant]) -> dict[str, SessionConfig]:
    """What an ablation runs, by label: the baseline first, then each variant."""
    return {
        BASELINE: baseline,
        **{variant.label: with_variant(baseline, variant) for variant in changed},
    }


class SwitchResult(Variant):
    pairs: int  # tasks and repeats that were conclusive under both configurations
    # Paired changes per attempt, the variant's minus the baseline's. None when the pairs come
    # from fewer than two tasks, which gives no spread to take an interval from.
    difference: Estimate | None  # in pass rate
    steps: Estimate | None
    tokens: Estimate | None
    seconds: Estimate | None
    verdict: Verdict


class Detectable(Frozen):
    """The smallest true pass-rate difference a comparison would find with 80% power."""

    now: float
    twice_the_repeats: float
    twice_the_tasks: float


class AblationReport(Frozen):
    model: str
    tasks: int
    repeats: int
    seed: int
    confidence: float  # of the pass-rate intervals, and jointly of all difference intervals
    min_pairs: float  # the share of its planned pairs a comparison needs for a verdict
    baseline: ConfigurationResult
    variants: tuple[ConfigurationResult, ...]  # in the order of `switches`
    switches: tuple[SwitchResult, ...]
    detectable: Detectable | None  # None when no comparison had enough pairs to learn from

    @property
    def pairs(self) -> int:
        """How many pairs each comparison was planned to have."""
        return self.tasks * self.repeats

    @property
    def missing(self) -> int:
        """Attempts that were not recorded yet when this was written."""
        results = (self.baseline, *self.variants)
        return sum(self.pairs - result.attempts for result in results)


_Recorded = Mapping[tuple[str, int], AttemptRecord]  # (task, repeat) -> the attempt


def _pairs(
    baseline: _Recorded, variant: _Recorded
) -> tuple[list[AttemptRecord], list[AttemptRecord]]:
    """The attempts of both configurations on the tasks and repeats where both are conclusive.
    This is the one place that pairs: whatever is not returned here is in no statistic."""
    shared = sorted(
        key
        for key in baseline.keys() & variant.keys()
        if baseline[key].inconclusive is None and variant[key].inconclusive is None
    )
    return [baseline[key] for key in shared], [variant[key] for key in shared]


def _verdict(difference: Estimate | None, share: float, min_pairs: float) -> Verdict:
    if difference is None or share < min_pairs:
        return "not enough conclusive pairs"
    if difference.low > 0:
        return "helps"
    return "hurts" if difference.high < 0 else "no clear difference"


def analyse(
    records: Sequence[AttemptRecord],
    changed: Sequence[Variant],
    *,
    model: str,
    tasks: Sequence[str],
    repeats: int,
    confidence: float = 0.95,
    min_pairs: float = MIN_PAIRS,
    seed: int = 0,
) -> AblationReport:
    """Compare each variant with the baseline on the planned `tasks` and `repeats`.

    Of several records for one attempt the last counts. Pairs that are missing a side, or have
    an inconclusive one, are left out, and a comparison that keeps less than `min_pairs` of its
    planned pairs gets no verdict. So a report can be written at any point of a run.

    `confidence` holds for all the difference intervals together: with m variants each interval
    is computed at 1 - (1 - confidence) / m (Bonferroni), so that looking at a dozen switches
    does not turn up a "helpful" one by chance more often than 1 - confidence says.
    """
    if not changed:
        raise ValueError("an ablation needs at least one variant")
    if not 0 < min_pairs <= 1:
        raise ValueError("min_pairs must be above 0 and at most 1")
    planned = [(task, repeat) for task in sorted(tasks) for repeat in range(repeats)]
    latest = {(record.config, record.task, record.repeat): record for record in records}

    def attempts(label: str) -> dict[tuple[str, int], AttemptRecord]:
        return {key: latest[label, *key] for key in planned if (label, *key) in latest}

    def result(label: str, made: _Recorded) -> ConfigurationResult:
        return configuration_result(
            label, list(made.values()), repeats=repeats, confidence=confidence
        )

    each = 1 - (1 - confidence) / len(changed)
    baseline = attempts(BASELINE)
    results: list[ConfigurationResult] = []
    switches: list[SwitchResult] = []
    components: list[tuple[float, float]] = []
    for variant in changed:
        made = attempts(variant.label)
        results.append(result(variant.label, made))
        before, after = _pairs(baseline, made)
        switch = _compare(
            variant,
            before,
            after,
            share=len(before) / len(planned),
            min_pairs=min_pairs,
            confidence=each,
            seed=seed,
        )
        switches.append(switch)
        if switch.verdict != "not enough conclusive pairs":
            components.append(
                variance_components(per_task(before, passed), per_task(after, passed))
            )
    return AblationReport(
        model=model,
        tasks=len(tasks),
        repeats=repeats,
        seed=seed,
        confidence=confidence,
        min_pairs=min_pairs,
        baseline=result(BASELINE, baseline),
        variants=tuple(results),
        switches=tuple(switches),
        detectable=_detectable(components, len(tasks), repeats, each) if components else None,
    )


def _compare(
    variant: Variant,
    before: Sequence[AttemptRecord],
    after: Sequence[AttemptRecord],
    *,
    share: float,
    min_pairs: float,
    confidence: float,
    seed: int,
) -> SwitchResult:
    def change(metric: Metric) -> Estimate | None:
        baseline = per_task(before, metric)
        if len(baseline) < 2:
            return None
        return paired_difference(
            baseline,
            per_task(after, metric),
            confidence=confidence,
            resamples=RESAMPLES,
            seed=seed,
        )

    difference = change(passed)
    return SwitchResult(
        field=variant.field,
        value=variant.value,
        pairs=len(before),
        difference=difference,
        steps=change(steps),
        tokens=change(tokens),
        seconds=change(seconds),
        verdict=_verdict(difference, share, min_pairs),
    )


def _detectable(
    components: Sequence[tuple[float, float]], tasks: int, repeats: int, confidence: float
) -> Detectable:
    attempt_variance = fmean(attempt for attempt, _ in components)
    effect_variance = fmean(effect for _, effect in components)

    def smallest(tasks: int, repeats: int) -> float:
        return minimum_detectable_difference(
            tasks,
            repeats,
            attempt_variance=attempt_variance,
            effect_variance=effect_variance,
            confidence=confidence,
            power=POWER,
        )

    return Detectable(
        now=smallest(tasks, repeats),
        twice_the_repeats=smallest(tasks, 2 * repeats),
        twice_the_tasks=smallest(2 * tasks, repeats),
    )


def profile_from(report: AblationReport) -> Profile:
    """The switch changes that helped, over enough pairs. When two values of one switch helped,
    the better one. Every other switch is left out, and so stays at its default."""
    best: dict[str, tuple[float, bool | str]] = {}
    for switch in report.switches:
        if switch.verdict != "helps" or switch.difference is None:
            continue
        gain = switch.difference.value
        if switch.field not in best or gain > best[switch.field][0]:
            best[switch.field] = (gain, switch.value)
    chosen = {name: value for name, (_, value) in best.items()}
    return Profile(model=report.model, features=Features.model_validate(chosen))


def decisions(report: AblationReport) -> list[str]:
    """One line per variant: its verdict, the pairs behind it and what the profile makes of it.
    The report and the profile file both say it in these words."""
    chosen = profile_from(report).switches
    lines = []
    for switch in report.switches:
        if switch.verdict != "helps":
            outcome = "left at the default"
        elif chosen[switch.field] == switch.value:
            outcome = "set"
        else:
            outcome = "not set, another value of the switch helped more"
        used = f"{switch.pairs} of {report.pairs} pairs"
        lines.append(f"{switch.label}: {switch.verdict} ({used}), {outcome}")
    return lines


def _points(estimate: Estimate | None) -> str:
    if estimate is None:
        return "-"
    low, high = 100 * estimate.low, 100 * estimate.high
    return f"{100 * estimate.value:+.1f} ({low:+.1f} to {high:+.1f})"


def _change(estimate: Estimate | None, digits: int) -> str:
    if estimate is None:
        return "-"
    spec = f"+,.{digits}f"
    return f"{estimate.value:{spec}} ({estimate.low:{spec}} to {estimate.high:{spec}})"


def _configuration_row(result: ConfigurationResult) -> str:
    rate = result.pass_rate
    shown = "-" if rate is None else f"{rate.value:.1%} ({rate.low:.1%} to {rate.high:.1%})"
    tokens_per_s, first_token = speed(result)
    return (
        f"| `{result.label}` | {result.conclusive} of {result.attempts} | {shown} "
        f"| {tokens_per_s} | {first_token} |"
    )


def render_markdown(report: AblationReport) -> str:
    level = f"{report.confidence:.0%}"
    comparisons = len(report.switches)
    each = 1 - (1 - report.confidence) / comparisons
    results = (report.baseline, *report.variants)
    baseline = describe(report.baseline, repeats=report.repeats, confidence=report.confidence)
    lines = [
        f"# Switch ablation for `{report.model}`",
        "",
        f"{report.tasks} tasks, {report.repeats} repeat{'' if report.repeats == 1 else 's'} of "
        "each, per configuration, with seed "
        f"{report.seed}.",
    ]
    if report.missing:
        planned = report.pairs * len(results)
        lines += [
            "",
            "The ablation was still running when this was written: "
            f"{planned - report.missing} of {planned} attempts are recorded.",
        ]
    lines += [
        "",
        f"Baseline: {baseline}",
        "",
        "An attempt is inconclusive when the machine decided how it ended and not the model. It "
        "counts as neither a pass nor a failure: pass rates are over the conclusive attempts. "
        "The speeds are medians over the same attempts. They show whether the configurations "
        "ran under comparable conditions and decide nothing.",
        "",
        f"| configuration | conclusive | pass rate ({level} interval) | tokens/s | first token |",
        "|---|---|---|---|---|",
        *map(_configuration_row, results),
    ]
    excluded = [f"- `{result.label}`: {line}" for result in results for line in left_out(result)]
    if excluded:
        lines += ["", "Inconclusive attempts, which `--resume` makes again:", "", *excluded]
    lines += [
        "",
        "Each row changes one switch and is compared with the baseline on the same tasks and "
        "repeats. A pair with an inconclusive side is left out, and a comparison that keeps "
        f"less than {report.min_pairs:.0%} of its {report.pairs} pairs gets no verdict. The "
        "difference is in percentage points of pass rate; steps, tokens and seconds are changes "
        f"per attempt. Brackets hold a bootstrap interval over tasks. The intervals hold jointly "
        f"at {level} over the {comparisons} comparisons (each alone is a {each:.2%} interval), "
        "so a verdict of helps or hurts is one that chance is unlikely to explain.",
        "",
        "| switch | pairs | difference | steps | tokens | seconds | verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| `{switch.label}` | {switch.pairs} of {report.pairs} | {_points(switch.difference)} "
        f"| {_change(switch.steps, 1)} | {_change(switch.tokens, 0)} "
        f"| {_change(switch.seconds, 1)} | {switch.verdict} |"
        for switch in report.switches
    ]
    found = report.detectable
    if found is not None:
        lines += [
            "",
            f"A true difference under about {100 * found.now:.1f} points would probably go "
            f"unseen with this design ({POWER:.0%} power). Twice the repeats would bring that to "
            f"{100 * found.twice_the_repeats:.1f} points, twice the tasks to "
            f"{100 * found.twice_the_tasks:.1f} points.",
        ]
    if report.missing:
        lines += ["", "Profile: written when the ablation ends.", ""]
        return "\n".join(lines)
    chosen = profile_from(report).switches
    profile = (
        ", ".join(f"`{name} = {str(value).lower()}`" for name, value in chosen.items())
        if chosen
        else "no change helped; the defaults stand"
    )
    lines += ["", f"Profile: {profile}.", "", *(f"- {line}." for line in decisions(report)), ""]
    return "\n".join(lines)
