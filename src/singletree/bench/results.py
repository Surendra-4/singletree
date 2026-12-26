"""What one configuration did on the suite: its rates and costs over the attempts that count,
which attempts do not count and why, and how fast the model was while it ran.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from statistics import fmean, median

from singletree.bench.runner import AttemptRecord, Inconclusive
from singletree.bench.stats import Estimate, pass_at_k, pass_hat_k, pass_rate
from singletree.events import Frozen

Metric = Callable[[AttemptRecord], float]

_REASONS: dict[Inconclusive, str] = {
    "sandbox": "the sandbox was not available",
    "no_model_step": "no model step completed",
    "model_server": "the model server failed",
    "wall_clock": "stopped by the wall clock",
    "cancelled": "cancelled",
}


class ConfigurationResult(Frozen):
    label: str
    attempts: int  # recorded so far
    conclusive: int
    inconclusive: dict[Inconclusive, tuple[str, ...]]  # reason -> attempts, as `task.repeat`
    # The rest is over the conclusive attempts, and None when there is none to go by.
    pass_rate: Estimate | None
    pass_at_k: float | None  # k is the number of repeats; over tasks with all k conclusive
    pass_hat_k: float | None
    steps: float | None  # means per attempt
    tokens: float | None
    seconds: float | None
    tokens_per_s: float | None  # medians over attempts: the conditions the model ran under
    ttft_ms: float | None


def passed(record: AttemptRecord) -> float:
    return float(record.passed)


def steps(record: AttemptRecord) -> float:
    return float(record.steps)


def tokens(record: AttemptRecord) -> float:
    return float(record.prompt_tokens + record.completion_tokens)


def seconds(record: AttemptRecord) -> float:
    return record.seconds


def per_task(records: Sequence[AttemptRecord], metric: Metric) -> dict[str, list[float]]:
    """The metric of every attempt, by task: the form the statistics take."""
    values: dict[str, list[float]] = {}
    for record in records:
        values.setdefault(record.task, []).append(metric(record))
    return values


def configuration_result(
    label: str, records: Sequence[AttemptRecord], *, repeats: int, confidence: float = 0.95
) -> ConfigurationResult:
    """Sum up the records of one configuration, one per attempt."""
    conclusive = [record for record in records if record.inconclusive is None]
    inconclusive: dict[Inconclusive, tuple[str, ...]] = {}
    for record in records:
        if record.inconclusive is not None:
            named = inconclusive.get(record.inconclusive, ())
            inconclusive[record.inconclusive] = (*named, f"{record.task}.{record.repeat}")
    outcomes: dict[str, list[bool]] = {}
    for record in conclusive:
        outcomes.setdefault(record.task, []).append(record.passed)
    complete = {task: tries for task, tries in outcomes.items() if len(tries) == repeats}

    def mean(metric: Metric) -> float | None:
        return fmean(map(metric, conclusive)) if conclusive else None

    speeds = [r.tokens_per_s for r in conclusive if r.tokens_per_s is not None]
    waits = [r.ttft_ms for r in conclusive if r.ttft_ms is not None]
    return ConfigurationResult(
        label=label,
        attempts=len(records),
        conclusive=len(conclusive),
        inconclusive=inconclusive,
        pass_rate=pass_rate(outcomes, confidence=confidence) if outcomes else None,
        pass_at_k=pass_at_k(complete, repeats) if complete else None,
        pass_hat_k=pass_hat_k(complete, repeats) if complete else None,
        steps=mean(steps),
        tokens=mean(tokens),
        seconds=mean(seconds),
        tokens_per_s=median(speeds) if speeds else None,
        ttft_ms=median(waits) if waits else None,
    )


def describe(result: ConfigurationResult, *, repeats: int, confidence: float = 0.95) -> str:
    """The rates and costs of a configuration in a sentence or two."""
    if (
        result.pass_rate is None
        or result.steps is None
        or result.tokens is None
        or result.seconds is None
    ):
        return f"no conclusive attempt among {result.attempts}, so no pass rate."
    rate = result.pass_rate
    reach = ""
    if result.pass_at_k is not None and result.pass_hat_k is not None:
        reach = f", pass@{repeats} {result.pass_at_k:.1%}, pass^{repeats} {result.pass_hat_k:.1%}"
        if result.conclusive < result.attempts:
            reach += " (over the tasks with every repeat conclusive)"
    return (
        f"pass rate {rate.value:.1%} ({confidence:.0%} interval {rate.low:.1%} to "
        f"{rate.high:.1%}) over {result.conclusive} conclusive attempts of {result.attempts}"
        f"{reach}. Per attempt: {result.steps:.1f} steps, {result.tokens:,.0f} tokens, "
        f"{result.seconds:.1f} s."
    )


def speed(result: ConfigurationResult) -> tuple[str, str]:
    """The median generation speed and the median time to the first token, for a reader."""
    rate = "not recorded" if result.tokens_per_s is None else f"{result.tokens_per_s:.1f}"
    wait = "not recorded" if result.ttft_ms is None else f"{result.ttft_ms / 1000:.2f} s"
    return rate, wait


def left_out(result: ConfigurationResult) -> list[str]:
    """One line per reason, with the attempts it left out."""
    return [
        f"{_REASONS[reason]} ({len(names)}): {', '.join(names)}"
        for reason, names in result.inconclusive.items()
    ]
