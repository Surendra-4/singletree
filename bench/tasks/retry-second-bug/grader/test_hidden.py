import unittest

from cart import cart_total

# (items, tax_rate, total). No exact total lies near a half cent, so every sound way of
# rounding to 2 decimals gives the same answer.
CASES = [
    ([{"price": 19.99, "quantity": 3}], 0.0825, 64.92),
    ([{"price": 2.5, "quantity": 4}, {"price": 1.25, "quantity": 2}], 0.0, 12.5),
    ([{"price": 0.99, "quantity": 1}], 0.2, 1.19),
    ([{"price": 15.0, "quantity": 1}, {"price": 7.3, "quantity": 5}], 0.175, 60.51),
    ([{"price": 3, "quantity": 7}], 0.05, 22.05),
    ([{"price": 4.2, "quantity": 0}, {"price": 6.4, "quantity": 2}], 0.25, 16.0),
    ([{"price": 129.95, "quantity": 1, "name": "desk"}], 0.19, 154.64),
    (
        [
            {"price": 0.35, "quantity": 12},
            {"price": 2.49, "quantity": 3},
            {"price": 11.0, "quantity": 1},
        ],
        0.06,
        24.03,
    ),
]


class CartTotalTest(unittest.TestCase):
    def test_totals(self):
        for items, tax_rate, total in CASES:
            with self.subTest(items=items, tax_rate=tax_rate):
                self.assertAlmostEqual(cart_total(items, tax_rate), total, places=6)

    def test_empty_cart(self):
        self.assertEqual(cart_total([], 0.0825), 0)
        self.assertEqual(cart_total([], 0.0), 0)
