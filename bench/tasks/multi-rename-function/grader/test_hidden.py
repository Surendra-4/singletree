import unittest

import billing
import invoice
import report

# 3 * 1999 + 4 * 250 + 1 * 5 = 7002 cents; 8 % of that, rounded down, is 560.
ITEMS = [{"price": 1999, "qty": 3}, {"price": 250, "qty": 4}, {"price": 5, "qty": 1}]
SMALL = [{"price": 100, "qty": 1}]
ORDERS = [ITEMS, SMALL, []]


class BillingTest(unittest.TestCase):
    def test_new_name_works(self):
        self.assertEqual(billing.compute_total(ITEMS), 7002)
        self.assertEqual(billing.compute_total(SMALL), 100)
        self.assertEqual(billing.compute_total([]), 0)

    def test_old_name_is_gone(self):
        self.assertFalse(hasattr(billing, "calc_total"))

    def test_tax_function_keeps_its_name(self):
        self.assertEqual(billing.calc_total_tax(ITEMS), 560)
        self.assertEqual(billing.calc_total_tax(SMALL), 8)
        self.assertFalse(hasattr(billing, "compute_total_tax"))


class InvoiceTest(unittest.TestCase):
    def test_summary(self):
        self.assertEqual(
            invoice.invoice_summary(ITEMS), {"subtotal": 7002, "tax": 560, "due": 7562}
        )

    def test_free_shipping(self):
        self.assertTrue(invoice.is_free_shipping(ITEMS))
        self.assertFalse(invoice.is_free_shipping(SMALL))
        self.assertTrue(invoice.is_free_shipping(SMALL, threshold=100))


class ReportTest(unittest.TestCase):
    def test_revenue(self):
        self.assertEqual(report.revenue(ORDERS), 7102)
        self.assertEqual(report.revenue([]), 0)

    def test_largest_order(self):
        self.assertEqual(report.largest_order(ORDERS), 7002)
        self.assertEqual(report.largest_order([]), 0)

    def test_tax_collected(self):
        self.assertEqual(report.tax_collected(ORDERS), 568)
