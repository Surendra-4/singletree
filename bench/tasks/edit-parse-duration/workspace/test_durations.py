import unittest

from durations import parse_duration


class ParseDurationTest(unittest.TestCase):
    def test_seconds_only(self):
        self.assertEqual(parse_duration("45s"), 45)

    def test_hours_only(self):
        self.assertEqual(parse_duration("2h"), 7200)

    def test_hours_and_minutes(self):
        self.assertEqual(parse_duration("1h30m"), 5400)

    def test_all_three_parts(self):
        self.assertEqual(parse_duration("1h30m15s"), 5415)

    def test_number_without_a_unit_is_an_error(self):
        with self.assertRaises(ValueError):
            parse_duration("90")


if __name__ == "__main__":
    unittest.main()
