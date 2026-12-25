"""The statistics keep their invariants, and their intervals behave as stated in simulation."""

from __future__ import annotations

import math
import random

import pytest
from hypothesis import given
from hypothesis import strategies as st

from singletree.bench.stats import (
    minimum_detectable_difference,
    paired_difference,
    pass_at_k,
    pass_hat_k,
    pass_rate,
    variance_components,
)

EPSILON = 1e-12


@st.composite
def outcome_tables(draw: st.DrawFn) -> dict[str, list[bool]]:
    repeats = draw(st.integers(1, 6))
    rows = draw(st.lists(st.lists(st.booleans(), min_size=repeats, max_size=repeats), min_size=1))
    return {f"task-{index}": row for index, row in enumerate(rows)}


def simulate(rng: random.Random, rates: list[float], repeats: int) -> dict[str, list[bool]]:
    return {
        f"task-{index}": [rng.random() < rate for _ in range(repeats)]
        for index, rate in enumerate(rates)
    }


@given(outcome_tables())
def test_pass_hat_k_is_at_most_the_pass_rate_which_is_at_most_pass_at_k(
    outcomes: dict[str, list[bool]],
) -> None:
    rate = pass_rate(outcomes).value
    repeats = len(next(iter(outcomes.values())))
    assert math.isclose(pass_at_k(outcomes, 1), rate, abs_tol=EPSILON)
    assert math.isclose(pass_hat_k(outcomes, 1), rate, abs_tol=EPSILON)
    for k in range(1, repeats + 1):
        assert pass_hat_k(outcomes, k) <= rate + EPSILON
        assert rate <= pass_at_k(outcomes, k) + EPSILON
    for k in range(2, repeats + 1):
        assert pass_at_k(outcomes, k) >= pass_at_k(outcomes, k - 1) - EPSILON
        assert pass_hat_k(outcomes, k) <= pass_hat_k(outcomes, k - 1) + EPSILON


def test_pass_at_k_and_pass_hat_k_count_ways_of_picking_k_attempts() -> None:
    outcomes = {"a": [True, False, False], "b": [True, True, True], "c": [False, False, False]}
    assert pass_at_k(outcomes, 2) == pytest.approx((2 / 3 + 1 + 0) / 3)
    assert pass_hat_k(outcomes, 2) == pytest.approx((0 + 1 + 0) / 3)
    assert pass_at_k(outcomes, 3) == pytest.approx(2 / 3)
    with pytest.raises(ValueError, match="fewest repeats"):
        pass_at_k(outcomes, 4)
    with pytest.raises(ValueError, match="fewest repeats"):
        pass_hat_k(outcomes, 0)


@given(outcome_tables(), st.sampled_from([0.8, 0.95, 0.99]))
def test_pass_rate_interval_holds_the_estimate_and_stays_in_range(
    outcomes: dict[str, list[bool]], confidence: float
) -> None:
    estimate = pass_rate(outcomes, confidence=confidence)
    attempts = [passed for repeats in outcomes.values() for passed in repeats]
    assert estimate.value == pytest.approx(sum(attempts) / len(attempts))
    assert 0 <= estimate.low <= estimate.value <= estimate.high <= 1
    assert estimate.high - estimate.low > 0


def test_pass_rate_is_the_wilson_interval_when_every_task_ran_once() -> None:
    outcomes = {f"task-{index}": [index < 5] for index in range(10)}
    estimate = pass_rate(outcomes)
    assert (estimate.low, estimate.high) == pytest.approx((0.2366, 0.7634), abs=5e-4)


def test_repeats_of_a_task_that_always_agree_add_no_confidence() -> None:
    once = {f"task-{index}": [index < 5] for index in range(10)}
    five_times = {task: passed * 5 for task, passed in once.items()}
    assert pass_rate(five_times).low == pytest.approx(pass_rate(once).low, abs=0.02)

    all_pass = pass_rate({f"task-{index}": [True] * 5 for index in range(10)})
    assert (all_pass.value, all_pass.high) == (1.0, 1.0)
    assert all_pass.low == pytest.approx(0.7225, abs=5e-4)  # Wilson for 10 of 10, not 50 of 50


def test_repeats_that_disagree_narrow_the_interval() -> None:
    rng = random.Random(1)
    few = pass_rate(simulate(rng, [0.5] * 30, 1))
    many = pass_rate(simulate(rng, [0.5] * 30, 8))
    assert many.high - many.low < 0.75 * (few.high - few.low)


def test_pass_rate_interval_covers_the_true_rate_about_as_often_as_it_says() -> None:
    rng = random.Random(2)
    covered = 0
    trials = 400
    for _ in range(trials):
        rates = [rng.betavariate(0.6, 0.4) for _ in range(30)]
        truth = sum(rates) / len(rates)
        estimate = pass_rate(simulate(rng, rates, 3))
        covered += estimate.low <= truth <= estimate.high
    assert covered / trials >= 0.93


@given(outcome_tables())
def test_a_configuration_does_not_differ_from_itself(outcomes: dict[str, list[bool]]) -> None:
    if len(outcomes) < 2:
        return
    estimate = paired_difference(outcomes, outcomes, resamples=200)
    assert (estimate.low, estimate.value, estimate.high) == (0.0, 0.0, 0.0)


@given(outcome_tables(), st.randoms(use_true_random=False))
def test_swapping_the_configurations_mirrors_the_interval(
    outcomes: dict[str, list[bool]], rng: random.Random
) -> None:
    if len(outcomes) < 2:
        return
    other = {task: [rng.random() < 0.5 for _ in repeats] for task, repeats in outcomes.items()}
    forward = paired_difference(outcomes, other, resamples=200, seed=3)
    backward = paired_difference(other, outcomes, resamples=200, seed=3)
    assert forward.low <= forward.value <= forward.high
    assert (backward.low, backward.value, backward.high) == pytest.approx(
        (-forward.high, -forward.value, -forward.low)
    )


def test_paired_difference_resamples_tasks_not_attempts() -> None:
    """Twenty repeats of two tasks are still two tasks: the interval must stay wide."""
    baseline = {"a": [False] * 20, "b": [False] * 20, "c": [True] * 20}
    variant = {"a": [True] * 20, "b": [False] * 20, "c": [True] * 20}
    estimate = paired_difference(baseline, variant, resamples=2000)
    assert estimate.value == pytest.approx(1 / 3)
    assert estimate.low == 0.0
    assert estimate.high == 1.0


def test_paired_difference_works_on_any_measurement() -> None:
    baseline = {f"task-{index}": [10.0, 12.0] for index in range(12)}
    variant = {f"task-{index}": [13.0 + index % 2, 15.0] for index in range(12)}
    estimate = paired_difference(baseline, variant, resamples=2000)
    assert estimate.value == pytest.approx(3.25)
    assert 3.0 <= estimate.low < estimate.value < estimate.high <= 3.5


def test_paired_difference_refuses_designs_it_cannot_judge() -> None:
    with pytest.raises(ValueError, match="same tasks"):
        paired_difference({"a": [True], "b": [True]}, {"a": [True], "c": [True]})
    with pytest.raises(ValueError, match="at least 2 tasks"):
        paired_difference({"a": [True]}, {"a": [False]})
    with pytest.raises(ValueError, match="without attempts"):
        paired_difference({"a": [True], "b": []}, {"a": [True], "b": [True]})


def test_identical_configurations_rarely_look_different() -> None:
    """Same true pass rates, independent attempts: the interval excludes 0 in about 5%."""
    rng = random.Random(4)
    trials = 400
    false_alarms = 0
    for trial in range(trials):
        rates = [rng.betavariate(0.6, 0.4) for _ in range(30)]
        estimate = paired_difference(
            simulate(rng, rates, 3), simulate(rng, rates, 3), resamples=500, seed=trial
        )
        false_alarms += not estimate.low <= 0 <= estimate.high
    assert false_alarms / trials <= 0.075


def test_a_planted_difference_of_the_detectable_size_is_found_at_the_stated_power() -> None:
    tasks, repeats, power = 40, 4, 0.8
    planted = minimum_detectable_difference(tasks, repeats, attempt_variance=0.25, power=power)
    assert 0.1 < planted < 0.25
    rng = random.Random(5)
    trials = 300
    found = 0
    for trial in range(trials):
        baseline = simulate(rng, [0.5 - planted / 2] * tasks, repeats)
        variant = simulate(rng, [0.5 + planted / 2] * tasks, repeats)
        found += paired_difference(baseline, variant, resamples=500, seed=trial).low > 0
    assert power - 0.07 <= found / trials <= power + 0.1


def test_minimum_detectable_difference_matches_the_t_based_formula() -> None:
    # (t(0.975, 29) + t(0.8, 29)) * sqrt(2 * 0.25 / 3 / 30) with table values 2.04523, 0.85419
    assert minimum_detectable_difference(30, 3, attempt_variance=0.25) == pytest.approx(
        0.21611, abs=2e-4
    )
    # (t(0.995, 9) + t(0.9, 9)) * sqrt(0.04 / 10) with table values 3.24984 and 1.38303
    assert minimum_detectable_difference(
        10, 1, attempt_variance=0.0, effect_variance=0.04, confidence=0.99, power=0.9
    ) == pytest.approx(0.29301, abs=1e-3)


def test_more_repeats_cannot_average_away_differences_between_tasks() -> None:
    def detectable(tasks: int, repeats: int) -> float:
        return minimum_detectable_difference(
            tasks, repeats, attempt_variance=0.2, effect_variance=0.05
        )

    assert detectable(30, 6) < detectable(30, 3)
    assert detectable(60, 3) < detectable(30, 6)
    floor = minimum_detectable_difference(30, 1, attempt_variance=0.0, effect_variance=0.05)
    assert detectable(30, 10_000) == pytest.approx(floor, rel=1e-3)
    with pytest.raises(ValueError, match="at least 3 tasks"):
        minimum_detectable_difference(2, 3, attempt_variance=0.25)


def test_variance_components_separate_attempt_noise_from_task_effects() -> None:
    rng = random.Random(6)
    tasks = 1600
    effects = [0.3 if index % 2 else 0.0 for index in range(tasks)]  # variance 0.0225
    baseline = simulate(rng, [0.4] * tasks, 6)
    variant = simulate(rng, [0.4 + effect for effect in effects], 6)
    attempt, effect = variance_components(baseline, variant)
    assert attempt == pytest.approx((0.24 + (0.24 + 0.21) / 2) / 2, abs=0.01)
    assert effect == pytest.approx(0.0225, abs=0.01)


def test_variance_components_with_one_repeat_report_everything_as_effect() -> None:
    baseline = {"a": [False], "b": [False], "c": [True]}
    variant = {"a": [True], "b": [False], "c": [True]}
    assert variance_components(baseline, variant) == (0.0, pytest.approx(1 / 3))
