"""Write events as rows for the spreadsheet import."""

from helpers import shorten, slug, parse_date


def export_row(title, date_text):
    """Return "slug;DD/MM/YYYY" for an event title and its "YYYY-MM-DD" date.

    The slug is cut to 20 characters.
    """
    day = parse_date(date_text)
    return f"{shorten(slug(title), 20)};{day.day:02d}/{day.month:02d}/{day.year}"
