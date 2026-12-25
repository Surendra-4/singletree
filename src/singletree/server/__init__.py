"""The HTTP API: REST routes, the session event stream, auth, limits and the bundled UI."""

from __future__ import annotations

from singletree.server.app import create_app
from singletree.server.run import build_server

__all__ = ["build_server", "create_app"]
