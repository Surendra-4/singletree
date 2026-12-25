"""Figures for one invoice. Items are the dicts that billing.py describes."""

from billing import calc_total, calc_total_tax


def invoice_summary(items):
    """Return the subtotal, the tax and the amount due for the items, in cents."""
    subtotal = calc_total(items)
    tax = calc_total_tax(items)
    return {"subtotal": subtotal, "tax": tax, "due": subtotal + tax}


def is_free_shipping(items, threshold=5000):
    """Tell whether the items together cost at least `threshold` cents."""
    return calc_total(items) >= threshold
