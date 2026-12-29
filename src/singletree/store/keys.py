"""Secrets: API keys, the codes and session tokens of the admin page, and those of a sign-in
through an identity provider.

A secret carries 256 random bits, so stores keep only its SHA-256: the hash can be looked up
directly, and neither reversed nor guessed. What a secret begins with says which kind it is,
to a person and to a scanner that looks for leaked ones.
"""

from __future__ import annotations

import hashlib
import secrets

API_KEY_PREFIX = "st_"
ADMIN_CODE_PREFIX = "stlink_"  # the one-time code of a sign-in link
ADMIN_SESSION_PREFIX = "stadmin_"  # a signed-in session of the admin page
SIGNIN_STATE_PREFIX = "ststate_"  # the `state` a sign-in takes to the identity provider
SIGNIN_FLOW_PREFIX = "stflow_"  # the cookie that ties that state to the browser it left from
SIGNIN_SESSION_PREFIX = "stsignin_"  # a browser that a person is signed in on
_PREFIX_CHARS = 10


def new_secret(prefix: str = API_KEY_PREFIX) -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def secret_prefix(secret: str) -> str:
    """The part of a secret that is safe to show, so a user can tell their keys apart."""
    return secret[:_PREFIX_CHARS]
