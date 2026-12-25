"""Decide what the client does after a failed request."""

import json
import os

MESSAGES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "messages.json")


def action_for(code):
    """Return the next step after an error with `code`.

    "wait_and_retry" after rate limiting, "switch_upstream" after one of the
    two upstream errors, "sign_in" after an unauthorized request, and
    "give_up" for every other code.
    """
    if code == "E102":
        return "wait_and_retry"
    if code in ("E1020", "E1021"):
        return "switch_upstream"
    if code == "E101":
        return "sign_in"
    return "give_up"


def retry_delay(code, attempt):
    """Return the seconds to wait before retry number `attempt` (1, 2, ...).

    Rate limiting waits 30 seconds per attempt, an upstream timeout 2 seconds
    per attempt. Every other code returns 0.
    """
    if code == "E102":
        return 30 * attempt
    if code == "E1020":
        return 2 * attempt
    return 0


def user_message(code):
    """Return the text shown to the user: the entry of messages.json, or its "default"."""
    with open(MESSAGES_PATH) as handle:
        messages = json.load(handle)
    return messages.get(code, messages["default"])
