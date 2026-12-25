"""Read settings from the environment, falling back to the values in defaults.py."""

import os

import defaults

ENV_PREFIX = "FETCHER"


def env_name(setting):
    """Return the name of the environment variable that overrides a setting."""
    return ENV_PREFIX + "_" + setting.upper()


def read_int(setting, default):
    """Return the setting from the environment as an integer, or the default."""
    value = os.environ.get(env_name(setting))
    if value is None:
        return default
    return int(value)


def connect_timeout():
    return read_int("connect_timeout", defaults.CONNECT_TIMEOUT_S)


def request_timeout():
    return read_int("request_timeout", defaults.REQUEST_TIMEOUT_S)


def max_retries():
    return read_int("retries", defaults.MAX_RETRIES)
