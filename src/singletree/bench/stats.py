"""Statistics for bench results. Pure functions: per-task results in, estimates out.

Results are keyed by task, with one value per repeat. Repeats of a task are not independent
draws from the suite (a task the model cannot do fails every time), so every interval here
treats the task as the unit that was sampled and keeps a task's repeats together.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from statistics import NormalDist, fmean, variance

from singletree.events import Frozen

Outcomes = Mapping[str, Sequence[bool]]  # task -> pass or fail of each repeat
Values = Mapping[str, Sequence[float]]  # task -> a measurement of each repeat

_NORMAL = NormalDist()


class Estimate(Frozen):
    value: float
    low: float
    high: float


def _task_means(values: Values) -> list[float]:
    if not values:
        raise ValueError("no tasks")
    empty = [task for task, repeats in values.items() if not repeats]
    if empty:
        raise ValueError(f"tasks without attempts: {', '.join(empty)}")
    return [fmean(repeats) for repeats in values.values()]


def _variance(values: Sequence[float]) -> float:
    return float(variance(float(value) for value in values))


def _check_level(name: str, level: float) -> None:
    if not 0 < level < 1:
        raise ValueError(f"{name} must be between 0 and 1")


def _t_quantile(p: float, df: int) -> float:
    """Student's t quantile from the normal one (Abramowitz and Stegun 26.7.5).

    Within 1% for 2 or more degrees of freedom at the levels used here, which is enough for
    interval widths and avoids a dependency for one function.
    """
    z = _NORMAL.inv_cdf(p)
    terms = (
        (z**3 + z) / 4,
        (5 * z**5 + 16 * z**3 + 3 * z) / 96,
        (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / 384,
        (79 * z**9 + 776 * z**7 + 1482 * z**5 - 1920 * z**3 - 945 * z) / 92160,
    )
    return z + sum(term / df**power for power, term in enumerate(terms, start=1))


def pass_rate(outcomes: Outcomes, *, confidence: float = 0.95) -> Estimate:
    """The mean over tasks of each task's pass fraction, with a Wilson score interval.

    The interval is computed for the effective number of independent attempts: p(1-p) divided
    by the variance of the estimate as the spread of the task means shows it (with one repeat
    per task that is exactly the number of tasks, the plain Wilson interval). That number is
    never taken to be more than the attempts made, and when every attempt passed or every
    attempt failed (no spread to learn from) it is the number of tasks, the cautious end.
    """
    _check_level("confidence", confidence)
    means = _task_means(outcomes)
    tasks = len(means)
    attempts = sum(len(repeats) for repeats in outcomes.values())
    p = fmean(means)
    effective = float(tasks)
    if tasks > 1 and 0 < p < 1:
        spread = fmean((mean - p) ** 2 for mean in means) / tasks
        effective = attempts if spread == 0 else min(p * (1 - p) / spread, attempts)
    z = _NORMAL.inv_cdf(0.5 + confidence / 2)
    shrink = 1 + z * z / effective
    centre = (p + z * z / (2 * effective)) / shrink
    half = z * math.sqrt(p * (1 - p) / effective + z * z / (4 * effective**2)) / shrink
    low, high = max(0.0, centre - half), min(1.0, centre + half)
    return Estimate(value=p, low=min(p, low), high=max(p, high))


def _repeats_for(outcomes: Outcomes, k: int) -> None:
    _task_means(outcomes)
    fewest = min(len(repeats) for repeats in outcomes.values())
    if not 1 <= k <= fewest:
        raise ValueError(f"k must be between 1 and the fewest repeats of a task ({fewest})")


def pass_at_k(outcomes: Outcomes, k: int) -> float:
    """The chance that at least one of k attempts at a task passes, averaged over tasks.

    For a task with n attempts of which c passed this is 1 - C(n-c, k) / C(n, k), the unbiased
    estimate from every way of picking k of the n attempts.
    """
    _repeats_for(outcomes, k)
    return fmean(
        1 - math.comb(len(repeats) - sum(repeats), k) / math.comb(len(repeats), k)
        for repeats in outcomes.values()
    )


def pass_hat_k(outcomes: Outcomes, k: int) -> float:
    """pass^k: the chance that all of k attempts at a task pass, averaged over tasks.

    C(c, k) / C(n, k) per task. It measures reliability where `pass_at_k` measures reach.
    """
    _repeats_for(outcomes, k)
    return fmean(
        math.comb(sum(repeats), k) / math.comb(len(repeats), k) for repeats in outcomes.values()
    )


def _task_differences(baseline: Values, variant: Values) -> list[float]:
    if baseline.keys() != variant.keys():
        raise ValueError("the two configurations did not run the same tasks")
    _task_means(variant)
    _task_means(baseline)
    return [fmean(variant[task]) - fmean(baseline[task]) for task in baseline]


def paired_difference(
    baseline: Values,
    variant: Values,
    *,
    confidence: float = 0.95,
    resamples: int = 10_000,
    seed: int = 0,
) -> Estimate:
    """The mean over tasks of (variant mean - baseline mean), with a bootstrap interval.

    Each task contributes one difference, so resampling tasks with replacement resamples
    whole clusters: all repeats of a task, under both configurations, stay together. The
    interval is the expanded percentile interval (Hesterberg 2015): the plain percentile
    interval is too narrow for a few dozen tasks, so the tail it cuts is shrunk to the one a
    t interval with tasks - 1 degrees of freedom would use.
    """
    _check_level("confidence", confidence)
    differences = _task_differences(baseline, variant)
    tasks = len(differences)
    if tasks < 2:
        raise ValueError("a difference needs at least 2 tasks")
    if resamples < 100:
        raise ValueError("resamples must be at least 100")
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    means = sorted(math.fsum(rng.choices(differences, k=tasks)) / tasks for _ in range(resamples))
    stretch = math.sqrt(tasks / (tasks - 1)) * _t_quantile(0.5 + confidence / 2, tasks - 1)
    tail = _NORMAL.cdf(-stretch)
    value = fmean(differences)
    low = means[min(resamples - 1, math.floor(tail * resamples))]
    high = means[max(0, math.ceil((1 - tail) * resamples) - 1)]
    return Estimate(value=value, low=min(low, value), high=max(high, value))


def variance_components(baseline: Values, variant: Values) -> tuple[float, float]:
    """Split the variance of per-task differences into (attempt variance, effect variance).

    Attempt variance is the variance of one attempt within its task and configuration: noise
    that more repeats average away. Effect variance is how much the true difference varies
    from task to task: only more tasks average that away. With one repeat per task the two
    cannot be told apart, and everything is reported as effect variance.
    """
    differences = _task_differences(baseline, variant)
    if len(differences) < 2:
        raise ValueError("variance components need at least 2 tasks")
    within = [
        _variance(repeats)
        for results in (baseline, variant)
        for repeats in results.values()
        if len(repeats) > 1
    ]
    attempt = fmean(within) if within else 0.0
    noise = fmean(
        (_variance(results[task]) / len(results[task]) if len(results[task]) > 1 else 0.0)
        for results in (baseline, variant)
        for task in baseline
    )
    return attempt, max(0.0, _variance(differences) - 2 * noise)


def minimum_detectable_difference(
    tasks: int,
    repeats: int,
    *,
    attempt_variance: float,
    effect_variance: float = 0.0,
    confidence: float = 0.95,
    power: float = 0.8,
) -> float:
    """The smallest true paired difference that `tasks` x `repeats` finds with `power`.

    "Finds" means the two-sided interval at `confidence` excludes 0. A task's observed
    difference is its true effect (variance `effect_variance` across tasks) plus the noise of
    two means of `repeats` attempts (variance `attempt_variance` each, at most 0.25 for pass
    or fail). Estimate both with `variance_components`, or plan for the worst case with
    `attempt_variance=0.25`.
    """
    _check_level("confidence", confidence)
    _check_level("power", power)
    if tasks < 3 or repeats < 1:
        raise ValueError("a design needs at least 3 tasks and 1 repeat")
    if attempt_variance < 0 or effect_variance < 0:
        raise ValueError("variances cannot be negative")
    standard_error = math.sqrt((2 * attempt_variance / repeats + effect_variance) / tasks)
    df = tasks - 1
    return (_t_quantile(0.5 + confidence / 2, df) + _t_quantile(power, df)) * standard_error
