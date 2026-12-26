"""Runs the app under uvicorn with a shutdown that open event streams cannot hold up."""

from __future__ import annotations

import asyncio
import socket

import uvicorn

from singletree.runtime import Runtime
from singletree.server.app import create_app
from singletree.server.state import state_of

_GRACEFUL_SHUTDOWN_S = 30  # how long requests in progress get to finish


class _Server(uvicorn.Server):
    """uvicorn waits for open connections before it runs the app's shutdown, and an event
    stream stays open for as long as its client likes. Setting `draining` ends the streams
    first; their clients reconnect to whichever process is serving next."""

    def __init__(self, config: uvicorn.Config, draining: asyncio.Event) -> None:
        super().__init__(config)
        self._draining = draining

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._draining.set()
        await super().shutdown(sockets=sockets)


def build_server(runtime: Runtime) -> uvicorn.Server:
    """A server for `runtime` on its configured host and port. `serve()` returns after a
    SIGINT or SIGTERM, once requests have finished, the worker has stopped and the runtime is
    closed."""
    app = create_app(runtime)
    config = uvicorn.Config(
        app,
        host=runtime.config.host,
        port=runtime.config.port,
        timeout_graceful_shutdown=_GRACEFUL_SHUTDOWN_S,
        log_config=None,  # uvicorn logs the way the rest of the process does
        # The app writes the access log. uvicorn's names client addresses and query strings, and
        # so do its lines about WebSocket requests, which nothing here answers.
        access_log=False,
        ws="none",
    )
    return _Server(config, state_of(app).draining)
