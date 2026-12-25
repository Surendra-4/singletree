import unittest

from textutil import slugify, truncate


class SlugifyTest(unittest.TestCase):
    def test_cases(self):
        cases = {
            "Hello, World!": "hello-world",
            "Singletree": "singletree",
            "  Leading and trailing  ": "leading-and-trailing",
            "a -- b": "a-b",
            "Already-Good": "already-good",
            "Top 10 Lists": "top-10-lists",
            "snake_case_name": "snake-case-name",
            "--dashes--": "dashes",
            "!!!": "",
            "": "",
        }
        for title, slug in cases.items():
            with self.subTest(title=title):
                self.assertEqual(slugify(title), slug)


class TruncateTest(unittest.TestCase):
    def test_truncate_still_works(self):
        self.assertEqual(truncate("short", 10), "short")
        self.assertEqual(truncate("exactly ten", 11), "exactly ten")
        self.assertEqual(truncate("a long sentence", 10), "a long ...")
