"""API key secrets.

A secret carries 256 random bits, so stores keep only its SHA-256: the hash can be looked up
directly, and neither reversed nor guessed.
"""

from __future__ import annotations

import hashlib
import secrets

_PREFIX_CHARS = 10


def new_secret() -> str:
    return f"st_{secrets.token_urlsafe(32)}"


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def secret_prefix(secret: str) -> str:
    """The part of a secret that is safe to show, so a user can tell their keys apart."""
    return secret[:_PREFIX_CHARS]
