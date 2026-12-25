"""Date helpers."""

import datetime


def parse_date(text):
    """Return the datetime.date for text like "2024-03-09"."""
    year, month, day = text.strip().split("-")
    return datetime.date(int(year), int(month), int(day))


def format_date(day):
    """Return a datetime.date as text like "09/03/2024"."""
    return f"{day.day:02d}/{day.month:02d}/{day.year}"
