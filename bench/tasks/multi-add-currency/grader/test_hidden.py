import unittest

import invoice
import receipt
from fmt import format_price

LAMP = {"name": "Desk lamp", "qty": 2, "price": 1999}
BULB = {"name": "Bulb", "qty": 10, "price": 45}
MUG = {"name": "Mug", "qty": 1, "price": 700}


def order(order_id, currency, items):
    return {"id": order_id, "currency": currency, "items": items}


class FormatPriceTest(unittest.TestCase):
    def test_default_is_usd(self):
        self.assertEqual(format_price(1250), "12.50 USD")
        self.assertEqual(format_price(5), "0.05 USD")
        self.assertEqual(format_price(0), "0.00 USD")

    def test_each_allowed_currency(self):
        self.assertEqual(format_price(1250, currency="USD"), "12.50 USD")
        self.assertEqual(format_price(1999, currency="EUR"), "19.99 EUR")
        self.assertEqual(format_price(700, currency="GBP"), "7.00 GBP")

    def test_other_currencies_are_refused(self):
        for currency in ("JPY", "XYZ", "EURO", ""):
            with self.subTest(currency=currency):
                with self.assertRaises(ValueError):
                    format_price(1250, currency=currency)


class InvoiceTest(unittest.TestCase):
    def test_lines_use_the_currency_of_the_order(self):
        euro = order("A-17", "EUR", [LAMP, BULB])
        self.assertEqual(invoice.invoice_line(LAMP, euro), "2 x Desk lamp @ 19.99 EUR = 39.98 EUR")
        self.assertEqual(invoice.invoice_line(BULB, euro), "10 x Bulb @ 0.45 EUR = 4.50 EUR")
        pound = order("B-2", "GBP", [MUG])
        self.assertEqual(invoice.invoice_line(MUG, pound), "1 x Mug @ 7.00 GBP = 7.00 GBP")

    def test_usd_order_still_prints_usd(self):
        dollar = order("C-3", "USD", [LAMP, BULB])
        self.assertEqual(
            invoice.invoice_line(LAMP, dollar), "2 x Desk lamp @ 19.99 USD = 39.98 USD"
        )

    def test_header_is_unchanged(self):
        self.assertEqual(
            invoice.invoice_header(order("A-17", "EUR", [LAMP, BULB])), "Invoice A-17 (2 items)"
        )
        self.assertEqual(invoice.invoice_header(order("B-2", "GBP", [MUG])), "Invoice B-2 (1 item)")


class ReceiptTest(unittest.TestCase):
    def test_total_uses_the_currency_of_the_order(self):
        self.assertEqual(receipt.receipt_total(order("A-17", "EUR", [LAMP, BULB])), "TOTAL 44.48 EUR")
        self.assertEqual(receipt.receipt_total(order("B-2", "GBP", [MUG])), "TOTAL 7.00 GBP")
        self.assertEqual(receipt.receipt_total(order("C-3", "USD", [LAMP, BULB])), "TOTAL 44.48 USD")

    def test_order_total_is_unchanged(self):
        self.assertEqual(receipt.order_total(order("A-17", "EUR", [LAMP, BULB])), 4448)
