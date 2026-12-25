import unittest

from statkit import mean, median


class MedianTest(unittest.TestCase):
    def check(self, cases):
        for values, expected in cases:
            with self.subTest(values=values):
                self.assertEqual(median(list(values)), expected)

    def test_odd_count(self):
        self.check(
            [
                ([7, 2, 9], 7),
                ([10, 8, 6, 4, 2], 6),
                ([3, 3, 1, 2, 3], 3),
                ([-5, 4, -1], -1),
                ([2, 1, 5, 4, 3, 7, 6], 4),
                ([1, 2, 3, 4, 5], 3),
            ]
        )

    def test_even_count(self):
        self.check(
            [
                ([9, 2], 5.5),
                ([1, 2], 1.5),
                ([8, 1, 6, 3], 4.5),
                ([10, 40, 20, 30], 25),
                ([6, 5, 4, 3, 2, 1], 3.5),
                ([2, 2, 4, 4], 3),
                ([-3, -1, -2, -4], -2.5),
                ([1, 2, 3, 4, 5, 6], 3.5),
            ]
        )

    def test_one_element(self):
        self.assertEqual(median([42]), 42)

    def test_floats(self):
        self.assertAlmostEqual(median([2.5, 0.5, 1.5]), 1.5)
        self.assertAlmostEqual(median([0.25, 1.75, 0.75, 1.25]), 1.0)

    def test_empty_list_is_an_error(self):
        with self.assertRaises(ValueError):
            median([])

    def test_argument_is_not_modified(self):
        for original in ([5, 3, 8, 1], [9, 7, 4]):
            with self.subTest(values=original):
                values = list(original)
                median(values)
                self.assertEqual(values, original)


class MeanTest(unittest.TestCase):
    def test_mean_still_works(self):
        self.assertEqual(mean([1, 2, 6]), 3)
        self.assertEqual(mean([10]), 10)
        with self.assertRaises(ValueError):
            mean([])
