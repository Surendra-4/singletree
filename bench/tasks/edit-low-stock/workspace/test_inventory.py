import unittest

from inventory import find_item, low_stock, total_units

ITEMS = [
    {"sku": "KB-104", "qty": 12},
    {"sku": "MS-220", "qty": 7},
    {"sku": "HD-500", "qty": 0, "discontinued": True},
    {"sku": "CB-015", "qty": 3},
]


class LowStockTest(unittest.TestCase):
    def test_low_items_lowest_first(self):
        self.assertEqual(low_stock(ITEMS, 10), ["CB-015", "MS-220"])


class OtherHelpersTest(unittest.TestCase):
    def test_total_units(self):
        self.assertEqual(total_units(ITEMS), 22)

    def test_find_item(self):
        self.assertEqual(find_item(ITEMS, "MS-220"), {"sku": "MS-220", "qty": 7})
        self.assertIsNone(find_item(ITEMS, "ZZ-999"))


if __name__ == "__main__":
    unittest.main()
