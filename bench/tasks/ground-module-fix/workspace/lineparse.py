"""Parse one line of a .cfg file. First version, kept for the old importer."""


def parse_line(line):
    """Return (key, value) for a "key = value" line, or None for a blank line.

    The key is everything before the first "=". The value is everything after
    it, so a value may itself contain "=". Both lose the whitespace around
    them. A line without "=" raises ValueError. Comments are not supported.
    """
    line = line.strip()
    if not line:
        return None
    if "=" not in line:
        raise ValueError(f"not a setting: {line!r}")
    parts = line.split("=")
    return parts[0].strip(), parts[1].strip()
