"""How the service talks to the API.

Every function uses the settings from config.json unless a settings dict is passed in.
"""

from settings import load_settings


def base_url(settings=None):
    """Return the URL every request starts with."""
    if settings is None:
        settings = load_settings()
    return f"https://{settings['host']}:{settings['port']}/v1"


def deadline(started_at, settings=None):
    """Return the time, in seconds, at which a request started at `started_at` gives up."""
    if settings is None:
        settings = load_settings()
    return started_at + settings["timeout"]


def summary(settings=None):
    """Return one line for the log, like "api.example.com: connect 5s, total 30s"."""
    if settings is None:
        settings = load_settings()
    return (
        f"{settings['host']}: connect {settings['connect_timeout']}s, "
        f"total {settings['timeout']}s"
    )
