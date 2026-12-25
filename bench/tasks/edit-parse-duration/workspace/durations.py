"""Parse short duration strings such as "1h30m" into seconds."""

import re

_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?")


def parse_duration(text):
    """Return the number of seconds in a duration string, as an int.

    A duration is written without spaces as up to three parts in this
    order: hours ("2h"), minutes ("30m"), seconds ("15s"). Each part is a
    whole number in digits followed by its unit letter in lower case.
    Every part is optional, but at least one must be present. Numbers are
    not limited to 59: "90m" is 5400.

        "45s" -> 45          "2h" -> 7200
        "1h30m" -> 5400      "1h30m15s" -> 5415

    Anything else raises ValueError: an empty string, a number without a
    unit ("90", "1h30"), a unit without a number ("h"), parts in the
    wrong order ("30m1h"), a repeated unit ("1h2h"), spaces, signs,
    fractions and unknown units.
    """
    match = _DURATION.fullmatch(text)
    if text == "" or match is None:
        raise ValueError(f"not a duration: {text!r}")
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    if hours:
        return hours * 3600 + seconds
    return minutes * 60 + seconds
