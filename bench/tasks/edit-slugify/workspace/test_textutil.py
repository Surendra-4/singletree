import unittest

from textutil import slugify, truncate


class SlugifyTest(unittest.TestCase):
    def test_punctuation_and_spaces(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")

    def test_plain_word(self):
        self.assertEqual(slugify("Singletree"), "singletree")


class TruncateTest(unittest.TestCase):
    def test_short_text_is_kept(self):
        self.assertEqual(truncate("short", 10), "short")

    def test_long_text_is_cut(self):
        self.assertEqual(truncate("a long sentence", 10), "a long ...")


if __name__ == "__main__":
    unittest.main()
