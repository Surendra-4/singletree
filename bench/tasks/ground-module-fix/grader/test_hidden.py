import unittest

from lineparse_v2 import parse_line


class ParseLineTest(unittest.TestCase):
    def test_value_keeps_everything_after_the_first_equals_sign(self):
        cases = {
            "url = https://example.com/?a=1": ("url", "https://example.com/?a=1"),
            "q = a=1&b=2&c=3": ("q", "a=1&b=2&c=3"),
            "token = c2VjcmV0==": ("token", "c2VjcmV0=="),
            "rule = x == y": ("rule", "x == y"),
            "pair==": ("pair", "="),
            "eq = =": ("eq", "="),
        }
        for line, parsed in cases.items():
            with self.subTest(line=line):
                self.assertEqual(parse_line(line), parsed)

    def test_plain_lines_still_work(self):
        self.assertEqual(parse_line("name = demo"), ("name", "demo"))
        self.assertEqual(parse_line("mode=fast\n"), ("mode", "fast"))
        self.assertEqual(parse_line("   port   =   8080   \n"), ("port", "8080"))
        self.assertEqual(parse_line("motto = keep it simple"), ("motto", "keep it simple"))
        self.assertEqual(parse_line("empty ="), ("empty", ""))

    def test_blank_lines_and_comments_give_none(self):
        for line in ("", "\n", "    ", "# a comment", "  # url = https://example.com/?a=1\n"):
            with self.subTest(line=line):
                self.assertIsNone(parse_line(line))

    def test_line_without_equals_sign_is_refused(self):
        with self.assertRaises(ValueError):
            parse_line("just some words")
