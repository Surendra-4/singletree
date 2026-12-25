import unittest

from paginate import paginate


def expected_page(items, page, per_page):
    """The documented result, built by dealing the items out one at a time."""
    chunks = []
    for item in items:
        if not chunks or len(chunks[-1]) == per_page:
            chunks.append([])
        chunks[-1].append(item)
    on_page = chunks[page - 1] if page <= len(chunks) else []
    return {"items": on_page, "page": page, "pages": len(chunks), "has_next": page < len(chunks)}


class PaginateTest(unittest.TestCase):
    def test_partial_last_page(self):
        numbers = [10, 20, 30, 40, 50, 60, 70]
        self.assertEqual(
            paginate(numbers, 1, 3),
            {"items": [10, 20, 30], "page": 1, "pages": 3, "has_next": True},
        )
        self.assertEqual(
            paginate(numbers, 2, 3),
            {"items": [40, 50, 60], "page": 2, "pages": 3, "has_next": True},
        )
        self.assertEqual(
            paginate(numbers, 3, 3),
            {"items": [70], "page": 3, "pages": 3, "has_next": False},
        )

    def test_full_last_page(self):
        numbers = [1, 2, 3, 4, 5, 6]
        self.assertEqual(
            paginate(numbers, 2, 3),
            {"items": [4, 5, 6], "page": 2, "pages": 2, "has_next": False},
        )
        self.assertEqual(
            paginate(numbers, 1, 3),
            {"items": [1, 2, 3], "page": 1, "pages": 2, "has_next": True},
        )

    def test_everything_on_one_page(self):
        self.assertEqual(
            paginate(["x", "y"], 1, 10),
            {"items": ["x", "y"], "page": 1, "pages": 1, "has_next": False},
        )
        self.assertEqual(
            paginate(["x", "y"], 1, 2),
            {"items": ["x", "y"], "page": 1, "pages": 1, "has_next": False},
        )

    def test_one_item_per_page(self):
        self.assertEqual(
            paginate(["x", "y", "z"], 2, 1),
            {"items": ["y"], "page": 2, "pages": 3, "has_next": True},
        )
        self.assertEqual(
            paginate(["x", "y", "z"], 3, 1),
            {"items": ["z"], "page": 3, "pages": 3, "has_next": False},
        )

    def test_page_past_the_end(self):
        self.assertEqual(
            paginate([1, 2, 3, 4, 5], 4, 2),
            {"items": [], "page": 4, "pages": 3, "has_next": False},
        )
        self.assertEqual(
            paginate([1, 2, 3, 4], 9, 2),
            {"items": [], "page": 9, "pages": 2, "has_next": False},
        )

    def test_empty_list(self):
        self.assertEqual(
            paginate([], 1, 5), {"items": [], "page": 1, "pages": 0, "has_next": False}
        )
        self.assertEqual(
            paginate([], 3, 1), {"items": [], "page": 3, "pages": 0, "has_next": False}
        )

    def test_values_below_one_are_errors(self):
        for page, per_page in ((0, 3), (-1, 3), (1, 0), (2, -4), (0, 0)):
            for items in ([1, 2, 3, 4], []):
                with self.subTest(page=page, per_page=per_page, items=items):
                    with self.assertRaises(ValueError):
                        paginate(items, page, per_page)

    def test_every_small_combination(self):
        for count in range(13):
            for per_page in range(1, 7):
                for page in range(1, 9):
                    items = [f"item{number}" for number in range(count)]
                    with self.subTest(count=count, per_page=per_page, page=page):
                        result = paginate(items, page, per_page)
                        self.assertEqual(result, expected_page(items, page, per_page))
                        self.assertIsInstance(result["has_next"], bool)
                        self.assertIsInstance(result["items"], list)
