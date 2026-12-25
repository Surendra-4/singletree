"""Price quotes for the print shop. All prices are in euros."""

UNIT_PRICE = 18.00

# Bulk discount by quantity: (minimum quantity, fraction taken off).
# The rows are checked from top to bottom and the first one that fits is used.
BULK_DISCOUNTS = [
    (50, 0.20),
    (25, 0.12),
    (10, 0.05),
]

# Tier discount: the fraction taken off for each customer tier.
TIER_DISCOUNTS = {
    "standard": 0.00,
    "silver": 0.04,
    "gold": 0.10,
}

# Coupons: code -> (euros taken off, smallest total the coupon works on).
COUPONS = {
    "WELCOME": (5.00, 0.00),
    "SPRING": (20.00, 150.00),
    "BIGORDER": (60.00, 500.00),
}

SHIPPING_FEE = 7.50
FREE_SHIPPING_FROM = 200.00


def bulk_discount(quantity):
    """Return the bulk discount for a quantity, or 0 when no row fits."""
    for minimum, fraction in BULK_DISCOUNTS:
        if quantity >= minimum:
            return fraction
    return 0.0


def quote(quantity, tier, coupon=None):
    """Return the price of an order as a number of euros with two decimals."""
    if quantity < 1:
        raise ValueError("quantity must be at least 1")
    if tier not in TIER_DISCOUNTS:
        raise ValueError(f"unknown tier: {tier}")

    total = quantity * UNIT_PRICE
    total = total * (1 - bulk_discount(quantity))
    total = total * (1 - TIER_DISCOUNTS[tier])

    if coupon is not None:
        amount, smallest_total = COUPONS[coupon]
        if total >= smallest_total:
            total = total - amount

    if total < FREE_SHIPPING_FROM:
        total = total + SHIPPING_FEE

    return round(total, 2)
