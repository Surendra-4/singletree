import unittest

from durations import parse_duration


class ParseDurationTest(unittest.TestCase):
    def test_valid_durations(self):
        cases = {
            "7s": 7,
            "120s": 120,
            "25m": 1500,
            "90m": 5400,
            "3h": 10800,
            "100h": 360000,
            "2h45m": 9900,
            "12h5m": 43500,
            "10m30s": 630,
            "3h5s": 10805,
            "1h1m1s": 3661,
            "2h10m40s": 7840,
            "1h90m": 9000,
        }
        for text, seconds in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_duration(text), seconds)

    def test_invalid_durations(self):
        cases = [
            "",
            "7",
            "120",
            "1h30",
            "2m15",
            "1h30m15s20",
            "h",
            "ms",
            "1hm",
            "30m1h",
            "5s2m",
            "10s1h",
            "1h2h",
            "5m5m",
            "3s3s",
            " 1h",
            "1h ",
            "1h 30m",
            "-5s",
            "+5s",
            "1.5h",
            "0.5m",
            "5d",
            "10x",
            "1h30x",
            "2H",
            "abc",
        ]
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    parse_duration(text)
