"""Timing rules of the background worker.

Every function uses the settings from config.json unless a settings dict is passed in.
"""

from settings import load_settings


def poll_interval(settings=None):
    """Return the seconds between two polls: a tenth of the request time limit, at least 1."""
    if settings is None:
        settings = load_settings()
    return max(1, settings["timeout"] // 10)


def job_budget(settings=None):
    """Return the most seconds one job may take.

    A job makes one attempt plus `retries` more. Each attempt may use the
    time allowed for connecting and then the full request time limit.
    """
    if settings is None:
        settings = load_settings()
    attempts = 1 + settings["retries"]
    return attempts * (settings["connect_timeout"] + settings["timeout"])
