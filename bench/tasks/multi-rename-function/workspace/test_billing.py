import unittest

from billing import calc_total, calc_total_tax

ITEMS = [{"price": 1250, "qty": 2}, {"price": 499, "qty": 1}]


class TotalTest(unittest.TestCase):
    def test_total(self):
        self.assertEqual(calc_total(ITEMS), 2999)

    def test_no_items(self):
        self.assertEqual(calc_total([]), 0)


class TaxTest(unittest.TestCase):
    def test_tax(self):
        self.assertEqual(calc_total_tax(ITEMS), 239)


if __name__ == "__main__":
    unittest.main()
