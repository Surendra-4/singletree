"""Load the service settings from config.json."""

import json
import os

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
REQUIRED_KEYS = ("host", "port", "timeout", "connect_timeout", "retries")


def load_settings(path=CONFIG_PATH):
    """Return the settings in the JSON file at `path` as a dict.

    Raises KeyError with the name of the first required key that is missing.
    """
    with open(path) as handle:
        settings = json.load(handle)
    for key in REQUIRED_KEYS:
        if key not in settings:
            raise KeyError(key)
    return settings
