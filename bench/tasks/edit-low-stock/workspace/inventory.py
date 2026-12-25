"""Helpers for a shop's stock list.

Every item is a dict with a "sku" (a string) and a "qty" (a whole number).
An item may also have "discontinued": True. When that key is absent or
False, the item is not discontinued.
"""


def total_units(items):
    """Return the sum of qty over all items."""
    return sum(item["qty"] for item in items)


def find_item(items, sku):
    """Return the item with the given sku, or None when there is none."""
    for item in items:
        if item["sku"] == sku:
            return item
    return None


def low_stock(items, threshold):
    """Return the skus of the items that need reordering, as a list.

    An item needs reordering when its qty is less than or equal to
    `threshold`. Discontinued items are never included. The skus are
    ordered by qty, lowest first; items with the same qty are ordered by
    sku (plain string order). `items` itself is not modified.
    """
    raise NotImplementedError
