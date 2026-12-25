"""The three modules load, work, and take parse_date from dates.py.

How a module imports the function is its own business (`from dates import parse_date`,
`import dates`, an alias). So the second half of the tests does not look at the source: it
puts a stand-in `dates` module in place whose `parse_date` reads "DD.MM.YYYY" instead, and
checks that each module then reads that format. A module with its own copy of the function
does not.
"""

import datetime
import importlib
import sys
import types
import unittest

MODULES = ("ingest", "export_rows", "schedule", "helpers", "dates")


def forget_modules():
    for name in MODULES:
        sys.modules.pop(name, None)


def load(name):
    """Import a workspace module afresh, with the real `dates`."""
    forget_modules()
    return importlib.import_module(name)


def load_with_dotted_dates(name):
    """Import a workspace module afresh while `dates.parse_date` reads "DD.MM.YYYY"."""
    real = load("dates")
    stand_in = types.ModuleType("dates")
    for key, value in vars(real).items():
        if not key.startswith("__"):
            setattr(stand_in, key, value)

    def parse_date(text):
        day, month, year = text.strip().split(".")
        return datetime.date(int(year), int(month), int(day))

    stand_in.parse_date = parse_date
    forget_modules()
    sys.modules["dates"] = stand_in
    return importlib.import_module(name)


class WorkingModulesTest(unittest.TestCase):
    def tearDown(self):
        forget_modules()

    def test_ingest(self):
        ingest = load("ingest")
        self.assertEqual(
            ingest.read_event("2024-03-09,Spring Sale"),
            {"date": datetime.date(2024, 3, 9), "slug": "spring-sale"},
        )
        events = ingest.read_events(["2024-01-02,New Year Party\n", "\n", "2023-12-31, Year End\n"])
        self.assertEqual(
            events,
            [
                {"date": datetime.date(2024, 1, 2), "slug": "new-year-party"},
                {"date": datetime.date(2023, 12, 31), "slug": "year-end"},
            ],
        )

    def test_export_rows(self):
        export_rows = load("export_rows")
        self.assertEqual(export_rows.export_row("Spring Sale", "2024-03-09"), "spring-sale;09/03/2024")
        self.assertEqual(
            export_rows.export_row("The Very Long Autumn Clearance", "2023-11-05"),
            "the-very-long-autumn;05/11/2023",
        )

    def test_schedule(self):
        schedule = load("schedule")
        self.assertEqual(schedule.days_between("2024-02-27", "2024-03-01"), 3)
        self.assertEqual(schedule.days_between("2024-03-01", "2024-02-27"), -3)
        self.assertTrue(schedule.is_weekend("2024-03-09"))
        self.assertTrue(schedule.is_weekend("2024-03-10"))
        self.assertFalse(schedule.is_weekend("2024-03-11"))


class ParseDateComesFromDatesTest(unittest.TestCase):
    def tearDown(self):
        forget_modules()

    def test_ingest(self):
        ingest = load_with_dotted_dates("ingest")
        self.assertEqual(
            ingest.read_event("09.03.2024,Spring Sale"),
            {"date": datetime.date(2024, 3, 9), "slug": "spring-sale"},
        )

    def test_export_rows(self):
        export_rows = load_with_dotted_dates("export_rows")
        self.assertEqual(export_rows.export_row("Spring Sale", "09.03.2024"), "spring-sale;09/03/2024")

    def test_schedule(self):
        schedule = load_with_dotted_dates("schedule")
        self.assertEqual(schedule.days_between("27.02.2024", "01.03.2024"), 3)
        self.assertTrue(schedule.is_weekend("09.03.2024"))
