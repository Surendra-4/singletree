"""Questions about when events happen. Dates are "YYYY-MM-DD" texts."""

from helpers import parse_date


def days_between(first_text, second_text):
    """Return the number of days from the first date to the second."""
    return (parse_date(second_text) - parse_date(first_text)).days


def is_weekend(date_text):
    """Tell whether the date falls on a Saturday or a Sunday."""
    return parse_date(date_text).weekday() >= 5
