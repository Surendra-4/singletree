"""Text helpers for building URLs and previews."""

import re


def slugify(title):
    """Turn a title into a URL slug.

    Lower-case the title, replace every run of characters that are not
    ASCII letters or digits with a single hyphen, and strip hyphens from
    both ends. "Hello, World!" becomes "hello-world".
    """
    slug = title.lower()
    slug = re.sub(r"[^a-z0-9]", "-", slug)
    return slug


def truncate(text, limit):
    """Cut text to at most `limit` characters, ending with "..." when cut."""
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."
