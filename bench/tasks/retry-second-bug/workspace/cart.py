"""Price a shopping cart."""


def cart_total(items, tax_rate):
    """Return the total price of a cart, tax included, as a float.

    Each item is a dict with a "price" (the price of one unit) and a
    "quantity" (how many units). The subtotal is the sum of price times
    quantity over all items. The total is the subtotal plus the tax,
    which is subtotal * tax_rate. The total is rounded to 2 decimals with
    round(total, 2). An empty cart costs 0.
    """
    subtotal = 0
    for item in items:
        subtotal += item["price"] * item["qty"]
    total = subtotal + subtotal * tax_rate
    return int(total)
