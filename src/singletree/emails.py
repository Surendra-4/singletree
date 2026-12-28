"""Email addresses: who may open the admin page, and how a user can be told from another.

Nothing is ever sent to one, so the check is a light one and not the grammar of the mail
standards.
"""

from __future__ import annotations

_LONGEST = 254


def is_email(address: str) -> bool:
    """One `@` with something on both sides, no space or unprintable character, and at most
    254 characters."""
    local, _, domain = address.partition("@")
    return (
        bool(local and domain)
        and "@" not in domain
        and len(address) <= _LONGEST
        and address.isprintable()
        and " " not in address
    )


def compared(address: str) -> str:
    """The form in which two addresses are compared: without the space around them and
    without regard to case."""
    return address.strip().casefold()
