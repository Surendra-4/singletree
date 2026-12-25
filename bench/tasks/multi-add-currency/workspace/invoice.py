"""Lines of a printed invoice.

An order looks like this (prices are whole cents for one unit):

    {"id": "A-17", "currency": "EUR",
     "items": [{"name": "Desk lamp", "qty": 2, "price": 1999}]}

The currency of the order is not used yet: every price is printed in USD.
"""

from fmt import format_price


def invoice_header(order):
    """Return the first line of the invoice, like "Invoice A-17 (2 items)"."""
    count = len(order["items"])
    noun = "item" if count == 1 else "items"
    return f"Invoice {order['id']} ({count} {noun})"


def invoice_line(item, order):
    """Return the invoice line for `item`, which is one of the items of `order`.

    The line shows the quantity, the name, the unit price and the line total,
    like "2 x Desk lamp @ 19.99 USD = 39.98 USD".
    """
    unit = format_price(item["price"])
    total = format_price(item["qty"] * item["price"])
    return f"{item['qty']} x {item['name']} @ {unit} = {total}"
