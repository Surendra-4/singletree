"""Billing arithmetic. Every amount is a whole number of cents."""

TAX_RATE_PERCENT = 8


def calc_total(items):
    """Return the price of all items together, in cents.

    Each item is a dict with "price" (cents for one unit) and "qty".
    """
    return sum(item["price"] * item["qty"] for item in items)


def calc_total_tax(items):
    """Return the tax owed on the items, in cents, rounded down."""
    return calc_total(items) * TAX_RATE_PERCENT // 100
