import unittest

from cart import cart_total


class CartTotalTest(unittest.TestCase):
    def test_one_item_without_tax(self):
        items = [{"price": 9.99, "quantity": 2}]
        self.assertAlmostEqual(cart_total(items, 0.0), 19.98)

    def test_tax_is_added(self):
        items = [{"price": 10.0, "quantity": 3}, {"price": 4.5, "quantity": 1}]
        self.assertAlmostEqual(cart_total(items, 0.1), 37.95)

    def test_total_is_rounded_to_cents(self):
        items = [{"price": 0.99, "quantity": 3}]
        self.assertAlmostEqual(cart_total(items, 0.07), 3.18)

    def test_empty_cart(self):
        self.assertEqual(cart_total([], 0.2), 0)


if __name__ == "__main__":
    unittest.main()
