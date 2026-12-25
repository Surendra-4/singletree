import unittest

from fmt import format_price


class FormatPriceTest(unittest.TestCase):
    def test_default_currency(self):
        self.assertEqual(format_price(1250), "12.50 USD")

    def test_other_currency(self):
        self.assertEqual(format_price(1250, currency="EUR"), "12.50 EUR")

    def test_unknown_currency(self):
        with self.assertRaises(ValueError):
            format_price(1250, currency="XYZ")


if __name__ == "__main__":
    unittest.main()
