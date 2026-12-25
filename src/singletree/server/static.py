"""Serves the built web UI when it is bundled with the package, else a pointer to the API."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from singletree import __version__
from singletree.server.errors import not_found

STATIC_DIR = Path(__file__).parent / "static"

_ASSETS = "assets/"  # the build puts content-hashed files here, so they can be cached for good
_NOT_PAGES = ("v1/", _ASSETS)  # a miss under these is a 404, never the app shell
_IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}
_REVALIDATE = {"Cache-Control": "no-cache"}
_DOCUMENT_HEADERS = {
    **_REVALIDATE,
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
}


def add_root_routes(app: FastAPI, *, api_docs: bool) -> None:
    """Register `/`: the UI with single-page-app fallback if it was built, else a JSON pointer,
    which names the API reference when the deployment serves it (`api_docs`).

    Call this after every other route is registered: the UI route matches any path.
    """
    root = STATIC_DIR.resolve()
    index = root / "index.html"
    if not index.is_file():

        @app.get("/", include_in_schema=False)
        async def pointer() -> dict[str, str]:
            where = {"name": "singletree", "version": __version__, "api": "/v1"}
            return where | {"docs": "/docs"} if api_docs else where

        return

    @app.get("/{path:path}", include_in_schema=False)
    async def ui(path: str) -> FileResponse:
        file = await asyncio.to_thread(_file_under, root, path)
        if file is not None:
            headers = _IMMUTABLE if path.startswith(_ASSETS) else _REVALIDATE
            return FileResponse(file, headers=headers)
        if path.startswith(_NOT_PAGES):
            raise not_found(f"resource /{path}")
        return FileResponse(index, headers=_DOCUMENT_HEADERS)


def _file_under(root: Path, path: str) -> Path | None:
    """The regular file `path` names inside `root`, or None. Symlinks and `..` cannot lead out."""
    if "\x00" in path:
        return None
    candidate = (root / path).resolve()
    if candidate.is_relative_to(root) and candidate.is_file() and candidate != root / "index.html":
        return candidate
    return None
