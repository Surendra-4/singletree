"""Sales figures over many orders. An order is a list of items."""

import billing


def revenue(orders):
    """Return the total of all orders, in cents."""
    return sum(billing.calc_total(order) for order in orders)


def largest_order(orders):
    """Return the total of the largest order in cents, or 0 when there are no orders."""
    return max((billing.calc_total(order) for order in orders), default=0)


def tax_collected(orders):
    """Return the tax owed on all orders, in cents."""
    return sum(billing.calc_total_tax(order) for order in orders)
