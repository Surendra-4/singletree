"""The simulated workloads keep showing what the README claims about fairness and affinity."""

from __future__ import annotations

from statistics import fmean

import pytest

from .simulation import MakeScheduler, affinity, flood_waits, naive, singletree


def test_first_come_first_served_makes_everyone_wait_behind_the_flood() -> None:
    waits = flood_waits(naive)

    assert max(waits["A"]) == pytest.approx(18)
    assert [waits[tenant] for tenant in "BCDEF"] == [
        pytest.approx([wait]) for wait in (19, 19, 19, 19, 21)
    ]


def test_singletree_serves_the_other_tenants_before_the_rest_of_the_flood() -> None:
    waits = flood_waits(singletree)

    # B to E get the four slots the flood frees at t=2. F is a fifth tenant on four slots:
    # it waits one more service time, for another small tenant and not for the flood.
    assert [waits[tenant] for tenant in "BCDEF"] == [
        pytest.approx([wait]) for wait in (1, 1, 1, 1, 3)
    ]
    assert len(waits["A"]) == 40
    assert max(waits["A"]) == pytest.approx(22)


def test_affinity_policy_doubles_the_calls_that_find_their_session_cached() -> None:
    def hit_rate(make: MakeScheduler) -> float:
        return fmean(affinity(make, seed, (30.0, 90.0)).hit_rate for seed in range(10))

    assert hit_rate(singletree) > 2 * hit_rate(naive)
    assert hit_rate(singletree) > 0.6
