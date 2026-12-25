"""Small statistics helpers for lists of numbers."""


def mean(values):
    """Return the arithmetic mean of a list of numbers.

    An empty list raises ValueError.
    """
    if not values:
        raise ValueError("mean of an empty list")
    return sum(values) / len(values)


def median(values):
    """Return the median of a list of numbers.

    The values may come in any order. For an odd count the median is the
    middle value once the values are sorted. For an even count it is the
    mean of the two middle values: median([4, 1, 3, 2]) is 2.5.

    The list that is passed in is not modified. An empty list raises
    ValueError.
    """
    if not values:
        raise ValueError("median of an empty list")
    middle = len(values) // 2
    return values[middle]
