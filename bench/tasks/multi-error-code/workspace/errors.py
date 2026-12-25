"""Error codes of the sync service."""

ERROR_NAMES = {
    "E100": "invalid_request",
    "E101": "unauthorized",
    "E102": "rate_limited",
    "E103": "not_found",
    "E1020": "upstream_timeout",
    "E1021": "upstream_refused",
}

RETRYABLE = {"E102", "E1020"}


def name_of(code):
    """Return the name of an error code, or "unknown" for a code that does not exist."""
    return ERROR_NAMES.get(code, "unknown")


def is_retryable(code):
    """Tell whether a request that failed with `code` may be sent again."""
    return code in RETRYABLE
