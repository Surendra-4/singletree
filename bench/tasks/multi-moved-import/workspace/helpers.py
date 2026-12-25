"""Small text helpers."""

import re


def slug(text):
    """Lower-case `text` and join its words with hyphens: "Spring Sale!" gives "spring-sale"."""
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))


def shorten(text, limit):
    """Cut `text` to at most `limit` characters."""
    return text[:limit]
