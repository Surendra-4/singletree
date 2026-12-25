"""Measure each harness switch: a baseline against one changed `Features` field at a time.

Every variant runs the same tasks and repeats as the baseline, so each comparison is paired.
The report says, per changed switch, what happened to the pass rate and to the cost, and the
profile keeps the changes that helped beyond what chance explains.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from statistics import fmean
from typing import Literal, get_args, get_origin

from singletree.bench.profiles import Profile
from singletree.bench.runner import AttemptRecord, AttemptSink, run_tasks
from singletree.bench.stats import (
    Estimate,
    minimum_detectable_difference,
    paired_difference,
    pass_at_k,
    pass_hat_k,
    pass_rate,
    variance_components,
)
from singletree.bench.tasks import Task
from singletree.events import Features, Frozen, SessionConfig
from singletree.runtime import Runtime

BASELINE = "baseline"
RESAMPLES = 20_000  # enough for the far tails that a joint interval over a dozen switches needs
POWER = 0.8

_Results = dict[str, list[AttemptRecord]]  # task -> its attempts in repeat order
_Metric = Callable[[AttemptRecord], float]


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


def variants(baseline: Features, fields: Sequence[str] = ()) -> list[Variant]:
    """Every one-switch change from the baseline, over all switches or just those named."""
    unknown = sorted(set(fields) - set(Features.model_fields))
    if unknown:
        raise ValueError(f"not a switch: {', '.join(unknown)}")
    return [
        Variant(field=name, value=value)
        for name, info in Features.model_fields.items()
        if not fields or name in fields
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


# Gets every record so far and the variants that have finished, each time one finishes.
VariantSink = Callable[[Sequence[AttemptRecord], Sequence[Variant]], Awaitable[None]]


async def run_ablation(
    runtime: Runtime,
    tasks: Sequence[Task],
    baseline: SessionConfig,
    changed: Sequence[Variant],
    *,
    repeats: int,
    concurrency: int,
    on_attempt: AttemptSink | None = None,
    on_variant: VariantSink | None = None,
    measured: Sequence[AttemptRecord] = (),
) -> list[AttemptRecord]:
    """Run the baseline and then each variant on the same tasks and repeats.

    An ablation on a slow model runs for hours. `on_variant` lets the caller write a report
    after each finished variant, so a run that is stopped early still leaves its comparisons,
    and `measured` (the records such a run left) lets the next one go on where it stopped.
    """

    async def run(label: str, config: SessionConfig) -> list[AttemptRecord]:
        return await run_tasks(
            runtime,
            tasks,
            config,
            label=label,
            repeats=repeats,
            concurrency=concurrency,
            on_attempt=on_attempt,
            measured=measured,
        )

    records = await run(BASELINE, baseline)
    for done, variant in enumerate(changed, 1):
        records += await run(variant.label, with_variant(baseline, variant))
        if on_variant is not None:
            await on_variant(records, changed[:done])
    return records


class BaselineResult(Frozen):
    pass_rate: Estimate
    pass_at_k: float  # k is the number of repeats
    pass_hat_k: float
    steps: float  # means per attempt
    tokens: float
    seconds: float


class SwitchResult(Variant):
    pass_rate: Estimate
    difference: Estimate  # pass rate with the change minus the baseline's
    steps: Estimate  # paired change per attempt, as are tokens and seconds
    tokens: Estimate
    seconds: Estimate
    helps: bool  # the whole interval of `difference` is above 0


class Detectable(Frozen):
    """The smallest true pass-rate difference a comparison would find with 80% power."""

    now: float
    twice_the_repeats: float
    twice_the_tasks: float


class AblationReport(Frozen):
    model: str
    tasks: int
    repeats: int
    confidence: float  # of the pass-rate intervals, and jointly of all difference intervals
    baseline: BaselineResult
    switches: tuple[SwitchResult, ...]
    detectable: Detectable
    pending: tuple[str, ...] = ()  # planned variants that had not finished when this was written


def _by_config(records: Sequence[AttemptRecord]) -> dict[str, _Results]:
    grouped: dict[str, _Results] = {}
    for record in sorted(records, key=lambda record: (record.task, record.repeat)):
        grouped.setdefault(record.config, {}).setdefault(record.task, []).append(record)
    return grouped


def _design(results: _Results) -> dict[str, list[int]]:
    return {task: [attempt.repeat for attempt in attempts] for task, attempts in results.items()}


def _passes(results: _Results) -> dict[str, list[bool]]:
    return {task: [attempt.passed for attempt in attempts] for task, attempts in results.items()}


def _values(results: _Results, metric: _Metric) -> dict[str, list[float]]:
    return {task: [metric(attempt) for attempt in attempts] for task, attempts in results.items()}


def _passed(record: AttemptRecord) -> float:
    return float(record.passed)


def _steps(record: AttemptRecord) -> float:
    return float(record.steps)


def _tokens(record: AttemptRecord) -> float:
    return float(record.prompt_tokens + record.completion_tokens)


def _seconds(record: AttemptRecord) -> float:
    return record.seconds


def _mean(results: _Results, metric: _Metric) -> float:
    return fmean(metric(attempt) for attempts in results.values() for attempt in attempts)


def _compare(
    baseline: _Results,
    results: _Results,
    variant: Variant,
    *,
    confidence: float,
    each: float,
    seed: int,
) -> SwitchResult:
    def change(metric: _Metric) -> Estimate:
        return paired_difference(
            _values(baseline, metric),
            _values(results, metric),
            confidence=each,
            resamples=RESAMPLES,
            seed=seed,
        )

    difference = change(_passed)
    return SwitchResult(
        field=variant.field,
        value=variant.value,
        pass_rate=pass_rate(_passes(results), confidence=confidence),
        difference=difference,
        steps=change(_steps),
        tokens=change(_tokens),
        seconds=change(_seconds),
        helps=difference.low > 0,
    )


def analyse(
    records: Sequence[AttemptRecord],
    changed: Sequence[Variant],
    *,
    model: str,
    confidence: float = 0.95,
    seed: int = 0,
    pending: Sequence[Variant] = (),
) -> AblationReport:
    """Compare each variant's records with the baseline's.

    `confidence` holds for all the difference intervals together: with m variants each interval
    is computed at 1 - (1 - confidence) / m (Bonferroni), so that looking at a dozen switches
    does not turn up a "helpful" one by chance more often than 1 - confidence says.

    `pending` names planned variants that have not run yet. They count towards m, so the
    intervals of a report written part-way are the ones the finished report will show.
    """
    if not changed:
        raise ValueError("an ablation needs at least one variant")
    by_config = _by_config(records)
    labels = [BASELINE, *(variant.label for variant in changed)]
    missing = [label for label in labels if label not in by_config]
    if missing:
        raise ValueError(f"no records for: {', '.join(missing)}")
    baseline = by_config[BASELINE]
    design = _design(baseline)
    if any(len(set(repeats)) != len(repeats) for repeats in design.values()):
        raise ValueError("the baseline has two records for the same task and repeat")
    unpaired = [label for label in labels if _design(by_config[label]) != design]
    if unpaired:
        raise ValueError(f"not the same tasks and repeats as the baseline: {', '.join(unpaired)}")

    each = 1 - (1 - confidence) / (len(changed) + len(pending))
    switches = tuple(
        _compare(
            baseline, by_config[variant.label], variant, confidence=confidence, each=each, seed=seed
        )
        for variant in changed
    )
    components = [
        variance_components(_values(baseline, _passed), _values(by_config[label], _passed))
        for label in labels[1:]
    ]
    attempt_variance = fmean(attempt for attempt, _ in components)
    effect_variance = fmean(effect for _, effect in components)

    def detectable(tasks: int, repeats: int) -> float:
        return minimum_detectable_difference(
            tasks,
            repeats,
            attempt_variance=attempt_variance,
            effect_variance=effect_variance,
            confidence=each,
            power=POWER,
        )

    tasks = len(baseline)
    repeats = min(len(attempts) for attempts in baseline.values())
    passes = _passes(baseline)
    return AblationReport(
        model=model,
        tasks=tasks,
        repeats=repeats,
        confidence=confidence,
        baseline=BaselineResult(
            pass_rate=pass_rate(passes, confidence=confidence),
            pass_at_k=pass_at_k(passes, repeats),
            pass_hat_k=pass_hat_k(passes, repeats),
            steps=_mean(baseline, _steps),
            tokens=_mean(baseline, _tokens),
            seconds=_mean(baseline, _seconds),
        ),
        switches=switches,
        detectable=Detectable(
            now=detectable(tasks, repeats),
            twice_the_repeats=detectable(tasks, 2 * repeats),
            twice_the_tasks=detectable(2 * tasks, repeats),
        ),
        pending=tuple(variant.label for variant in pending),
    )


def profile_from(report: AblationReport) -> Profile:
    """The switch changes that helped. When two values of one switch helped, the better one."""
    best: dict[str, SwitchResult] = {}
    for switch in report.switches:
        held = best.get(switch.field)
        if switch.helps and (held is None or switch.difference.value > held.difference.value):
            best[switch.field] = switch
    chosen = {name: switch.value for name, switch in best.items()}
    return Profile(model=report.model, features=Features.model_validate(chosen))


def _points(estimate: Estimate) -> str:
    low, high = 100 * estimate.low, 100 * estimate.high
    return f"{100 * estimate.value:+.1f} ({low:+.1f} to {high:+.1f})"


def _change(estimate: Estimate, digits: int) -> str:
    spec = f"+,.{digits}f"
    return f"{estimate.value:{spec}} ({estimate.low:{spec}} to {estimate.high:{spec}})"


def _verdict(switch: SwitchResult) -> str:
    if switch.helps:
        return "helps"
    return "hurts" if switch.difference.high < 0 else "no clear difference"


def render_markdown(report: AblationReport) -> str:
    base = report.baseline
    level = f"{report.confidence:.0%}"
    k = report.repeats
    comparisons = len(report.switches) + len(report.pending)
    each = 1 - (1 - report.confidence) / comparisons
    lines = [
        f"# Switch ablation for `{report.model}`",
        "",
        f"{report.tasks} tasks, {k} repeats of each, per configuration.",
        "",
        f"Baseline: pass rate {base.pass_rate.value:.1%} ({level} interval "
        f"{base.pass_rate.low:.1%} to {base.pass_rate.high:.1%}), pass@{k} {base.pass_at_k:.1%}, "
        f"pass^{k} {base.pass_hat_k:.1%}. Per attempt: {base.steps:.1f} steps, "
        f"{base.tokens:,.0f} tokens, {base.seconds:.1f} s.",
        "",
        "Each row changes one switch and is compared with the baseline on the same tasks and "
        "repeats. The difference is in percentage points of pass rate; steps, tokens and "
        "seconds are changes per attempt. Brackets hold a bootstrap interval over tasks. The "
        f"intervals hold jointly at {level} over the {comparisons} comparisons (each alone is a "
        f"{each:.2%} interval), so a verdict of helps or hurts is one that chance is unlikely "
        "to explain.",
        "",
        "| switch | pass rate | difference | steps | tokens | seconds | verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| `{switch.label}` | {switch.pass_rate.value:.1%} "
        f"| {_points(switch.difference)} | {_change(switch.steps, 1)} "
        f"| {_change(switch.tokens, 0)} | {_change(switch.seconds, 1)} | {_verdict(switch)} |"
        for switch in report.switches
    ]
    if report.pending:
        waiting = ", ".join(f"`{label}`" for label in report.pending)
        lines += [
            "",
            f"The ablation was still running when this was written. Not run yet: {waiting}.",
        ]
    found = report.detectable
    chosen = profile_from(report).switches
    profile = (
        ", ".join(f"`{name} = {str(value).lower()}`" for name, value in chosen.items())
        if chosen
        else "no change helped; the defaults stand"
    )
    lines += [
        "",
        f"A true difference under about {100 * found.now:.1f} points would probably go unseen "
        f"with this design ({POWER:.0%} power). Twice the repeats would bring that to "
        f"{100 * found.twice_the_repeats:.1f} points, twice the tasks to "
        f"{100 * found.twice_the_tasks:.1f} points.",
        "",
        f"Profile: {profile}.",
        "",
    ]
    return "\n".join(lines)
