import unittest

from paginate import paginate


class PaginateTest(unittest.TestCase):
    def test_first_page_of_five_items(self):
        self.assertEqual(
            paginate(["a", "b", "c", "d", "e"], 1, 2),
            {"items": ["a", "b"], "page": 1, "pages": 3, "has_next": True},
        )

    def test_last_page_of_four_items(self):
        self.assertEqual(
            paginate(["a", "b", "c", "d"], 2, 2),
            {"items": ["c", "d"], "page": 2, "pages": 2, "has_next": False},
        )

    def test_page_zero_is_an_error(self):
        with self.assertRaises(ValueError):
            paginate(["a", "b", "c"], 0, 2)


if __name__ == "__main__":
    unittest.main()
