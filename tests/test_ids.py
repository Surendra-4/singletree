from __future__ import annotations

from singletree.ids import new_id


def test_ids_are_unique_and_carry_their_prefix() -> None:
    ids = [new_id("ses") for _ in range(50)]
    assert len(set(ids)) == 50
    assert all(i.startswith("ses_") and len(i) == 30 for i in ids)
