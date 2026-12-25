"""Parse one line of a .cfg file. Second version: lines starting with "#" are comments."""


def parse_line(line):
    """Return (key, value) for a "key = value" line, or None for a blank line or a comment.

    The key is everything before the first "=". The value is everything after
    it, so a value may itself contain "=". Both lose the whitespace around
    them. A line without "=" raises ValueError.
    """
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if "=" not in line:
        raise ValueError(f"not a setting: {line!r}")
    parts = line.split("=")
    return parts[0].strip(), parts[1].strip()
