"""The short receipt printed at the till. Orders are described in invoice.py."""

from fmt import format_price


def order_total(order):
    """Return the total of the order in cents."""
    return sum(item["qty"] * item["price"] for item in order["items"])


def receipt_total(order):
    """Return the last line of the receipt, like "TOTAL 44.48 USD"."""
    return "TOTAL " + format_price(order_total(order))
