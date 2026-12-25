import unittest

from inventory import find_item, low_stock, total_units


def stock():
    """A fresh stock list for every use, so one test cannot disturb another."""
    return [
        {"sku": "PN-310", "qty": 40},
        {"sku": "ER-020", "qty": 5},
        {"sku": "NB-150", "qty": 9, "discontinued": False},
        {"sku": "ST-007", "qty": 2, "discontinued": True},
        {"sku": "GL-088", "qty": 5},
        {"sku": "RL-410", "qty": 15},
        {"sku": "AA-900", "qty": 9},
        {"sku": "TP-061", "qty": 0},
    ]


class LowStockTest(unittest.TestCase):
    def test_returns_a_list(self):
        self.assertIsInstance(low_stock(stock(), 5), list)

    def test_ordered_by_qty_then_sku(self):
        self.assertEqual(low_stock(stock(), 9), ["TP-061", "ER-020", "GL-088", "AA-900", "NB-150"])
        self.assertEqual(
            low_stock(stock(), 100),
            ["TP-061", "ER-020", "GL-088", "AA-900", "NB-150", "RL-410", "PN-310"],
        )

    def test_same_qty_is_ordered_by_sku(self):
        items = [{"sku": sku, "qty": 4} for sku in ("WX-300", "BC-200", "MM-100", "BC-100")]
        self.assertEqual(low_stock(items, 4), ["BC-100", "BC-200", "MM-100", "WX-300"])

    def test_threshold_is_inclusive(self):
        self.assertEqual(low_stock(stock(), 5), ["TP-061", "ER-020", "GL-088"])
        self.assertEqual(low_stock(stock(), 4), ["TP-061"])
        self.assertEqual(low_stock(stock(), 0), ["TP-061"])
        self.assertEqual(
            low_stock(stock(), 14), ["TP-061", "ER-020", "GL-088", "AA-900", "NB-150"]
        )
        self.assertEqual(
            low_stock(stock(), 15), ["TP-061", "ER-020", "GL-088", "AA-900", "NB-150", "RL-410"]
        )

    def test_discontinued_items_are_skipped(self):
        items = [
            {"sku": "DC-001", "qty": 0, "discontinued": True},
            {"sku": "DC-002", "qty": 1, "discontinued": False},
            {"sku": "DC-003", "qty": 2},
            {"sku": "DC-004", "qty": 3, "discontinued": True},
        ]
        self.assertEqual(low_stock(items, 10), ["DC-002", "DC-003"])
        self.assertEqual(low_stock([items[0], items[3]], 10), [])

    def test_nothing_to_reorder(self):
        self.assertEqual(low_stock([], 10), [])
        self.assertEqual(low_stock([{"sku": "PN-310", "qty": 40}], 39), [])

    def test_items_are_not_modified(self):
        items = stock()
        low_stock(items, 9)
        self.assertEqual(items, stock())


class OtherHelpersTest(unittest.TestCase):
    def test_total_units_still_works(self):
        self.assertEqual(total_units(stock()), 85)
        self.assertEqual(total_units([]), 0)

    def test_find_item_still_works(self):
        self.assertEqual(find_item(stock(), "GL-088"), {"sku": "GL-088", "qty": 5})
        self.assertEqual(
            find_item(stock(), "ST-007"), {"sku": "ST-007", "qty": 2, "discontinued": True}
        )
        self.assertIsNone(find_item(stock(), "GL-089"))
        self.assertIsNone(find_item([], "GL-088"))
