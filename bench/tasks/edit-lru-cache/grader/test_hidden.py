import random
import unittest

from lru import LRUCache

MISSING = object()


class Reference:
    """The documented behaviour, written the slow and obvious way."""

    def __init__(self, capacity):
        self.capacity = capacity
        self.entries = []  # (key, value) pairs, least recently used first

    def get(self, key, default=None):
        for index, (stored, value) in enumerate(self.entries):
            if stored == key:
                self.entries.append(self.entries.pop(index))
                return value
        return default

    def put(self, key, value):
        for index, (stored, _) in enumerate(self.entries):
            if stored == key:
                del self.entries[index]
                break
        else:
            if len(self.entries) >= self.capacity:
                del self.entries[0]
        self.entries.append((key, value))


def filled(capacity, *keys):
    cache = LRUCache(capacity)
    for key in keys:
        cache.put(key, key.upper())
    return cache


class LRUCacheTest(unittest.TestCase):
    def assertHolds(self, cache, present, absent):
        """Check membership without depending on the order of the checks."""
        self.assertEqual(len(cache), len(present))
        for key in absent:
            self.assertIs(cache.get(key, MISSING), MISSING, f"{key!r} should be gone")
        for key in present:
            self.assertEqual(cache.get(key, MISSING), key.upper(), f"{key!r} should be kept")

    def test_get_returns_the_value_or_the_default(self):
        cache = LRUCache(3)
        cache.put("x", 10)
        cache.put("none", None)
        cache.put("zero", 0)
        self.assertEqual(cache.get("x"), 10)
        self.assertIsNone(cache.get("y"))
        self.assertEqual(cache.get("y", "fallback"), "fallback")
        self.assertIsNone(cache.get("none", "fallback"))
        self.assertEqual(cache.get("zero", "fallback"), 0)
        self.assertEqual(len(cache), 3)

    def test_the_oldest_entry_is_removed_first(self):
        cache = filled(2, "p", "q", "r")
        self.assertHolds(cache, present=["q", "r"], absent=["p"])
        cache = filled(3, "p", "q", "r", "s", "t")
        self.assertHolds(cache, present=["r", "s", "t"], absent=["p", "q"])

    def test_get_marks_the_key_as_used(self):
        cache = filled(2, "p", "q")
        self.assertEqual(cache.get("p"), "P")
        cache.put("r", "R")
        self.assertHolds(cache, present=["p", "r"], absent=["q"])

        cache = filled(3, "p", "q", "r")
        cache.get("q")
        cache.get("p")
        cache.put("s", "S")
        cache.put("t", "T")
        self.assertHolds(cache, present=["p", "s", "t"], absent=["q", "r"])

    def test_a_miss_is_not_a_use(self):
        cache = filled(2, "p", "q")
        cache.get("r")
        self.assertEqual(len(cache), 2)
        cache.put("s", "S")
        self.assertHolds(cache, present=["q", "s"], absent=["p", "r"])

    def test_put_on_an_existing_key_removes_nothing(self):
        for key in ("p", "q", "r"):
            with self.subTest(key=key):
                cache = filled(3, "p", "q", "r")
                cache.put(key, "new")
                self.assertEqual(len(cache), 3)
                self.assertEqual(cache.get(key), "new")
                cache.put(key, key.upper())
                self.assertHolds(cache, present=["p", "q", "r"], absent=[])

    def test_put_on_an_existing_key_counts_as_a_use(self):
        cache = filled(3, "p", "q", "r")
        cache.put("p", "P")
        cache.put("s", "S")
        self.assertHolds(cache, present=["p", "r", "s"], absent=["q"])

    def test_capacity_of_one(self):
        cache = LRUCache(1)
        cache.put("p", 1)
        cache.put("p", 2)
        self.assertEqual(cache.get("p"), 2)
        cache.put("q", 3)
        self.assertIs(cache.get("p", MISSING), MISSING)
        self.assertEqual(cache.get("q"), 3)
        self.assertEqual(len(cache), 1)

    def test_capacity_below_one_is_an_error(self):
        for capacity in (0, -1):
            with self.subTest(capacity=capacity):
                with self.assertRaises(ValueError):
                    LRUCache(capacity)

    def test_long_runs_match_the_documented_behaviour(self):
        rng = random.Random(20261225)
        for capacity in (1, 2, 3, 4, 5):
            cache, reference = LRUCache(capacity), Reference(capacity)
            for step in range(600):
                key = rng.randrange(8)
                if rng.random() < 0.5:
                    cache.put(key, step)
                    reference.put(key, step)
                else:
                    got, expected = cache.get(key, MISSING), reference.get(key, MISSING)
                    self.assertEqual(got, expected, f"capacity {capacity}, step {step}")
                self.assertEqual(len(cache), len(reference.entries))
