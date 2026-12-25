"""Edit distance with a cut-off, used to match a slightly wrong name to a real one."""

from __future__ import annotations


def edit_distance(a: str, b: str, limit: int) -> int | None:
    """The Levenshtein distance between `a` and `b`, or None when it is above `limit`.

    The cut-off keeps a comparison against thousands of names cheap: most of them are given
    up on after a few rows.
    """
    if abs(len(a) - len(b)) > limit:
        return None
    previous = list(range(len(b) + 1))
    for row, char_a in enumerate(a, 1):
        current = [row]
        for column, char_b in enumerate(b, 1):
            current.append(
                min(
                    previous[column] + 1,
                    current[column - 1] + 1,
                    previous[column - 1] + (char_a != char_b),
                )
            )
        if min(current) > limit:
            return None
        previous = current
    return previous[-1] if previous[-1] <= limit else None
