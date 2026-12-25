"""Read raw event lines such as "2024-03-09,Spring Sale"."""

from helpers import parse_date, slug


def read_event(line):
    """Return {"date": datetime.date, "slug": str} for one "date,title" line."""
    date_text, title = line.strip().split(",", 1)
    return {"date": parse_date(date_text), "slug": slug(title)}


def read_events(lines):
    """Return the events of all lines that are not blank, in order."""
    return [read_event(line) for line in lines if line.strip()]
