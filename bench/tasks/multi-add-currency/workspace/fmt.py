"""Format money for display."""


def format_price(amount):
    """Return an amount of whole cents as text, like "12.50 USD" for 1250."""
    return f"{amount / 100:.2f} USD"
