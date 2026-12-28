"""Serves the built web UI when it is bundled with the package, else a pointer to the API.

The UI keeps its own routes in the part of the address after `#`, so the server has one page,
at `/` and, for the admin view, at `/admin`, and the files of the build. Any other path is a
404.
"""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import os.path
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response

from singletree import __version__
from singletree.server.errors import not_found

STATIC_DIR = Path(__file__).parent / "static"

_PAGE = "index.html"
_PAGE_PATHS = ("", "admin")  # where the page is served besides its file's own name
_ASSETS = "assets/"  # the build puts content-hashed files here, so they can be cached for good
_IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}
_REVALIDATE = {"Cache-Control": "no-cache"}
_PAGE_HEADERS = {
    **_REVALIDATE,
    "X-Robots-Tag": "noindex",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
}
# A deployment is somebody's own server, not a site for search engines to list.
_ROBOTS = "User-agent: *\nDisallow: /\n"
# What Python 3.12 knows only from the system's own list, which the image does not have.
_MEDIA_TYPES = {".webp": "image/webp", ".woff2": "font/woff2"}


def add_root_routes(app: FastAPI, *, api_docs: bool) -> None:
    """Register `/robots.txt` and `/`: the UI's files if it was built, else a JSON pointer,
    which names the API reference when the deployment serves it (`api_docs`). The built UI is
    served at `/admin` too.

    Call this after every other route is registered: the UI route matches any path.
    """

    @app.get("/robots.txt", include_in_schema=False)
    async def robots() -> PlainTextResponse:
        return PlainTextResponse(_ROBOTS)

    root = STATIC_DIR.resolve()
    if not (root / _PAGE).is_file():

        @app.get("/", include_in_schema=False)
        async def pointer() -> dict[str, str]:
            where = {"name": "singletree", "version": __version__, "api": "/v1"}
            return where | {"docs": "/docs"} if api_docs else where

        return

    @app.get("/{path:path}", include_in_schema=False)
    async def ui(path: str, request: Request) -> Response:
        name = _PAGE if path in _PAGE_PATHS else path
        found = await asyncio.to_thread(_read_under, root, name)
        if found is None:
            raise not_found(f"resource /{path}")
        content, etag = found
        media_type = _media_type(name)
        if media_type == "text/html":
            headers = _PAGE_HEADERS
        else:
            headers = _IMMUTABLE if name.startswith(_ASSETS) else _REVALIDATE
        headers = headers | {"ETag": etag}
        if etag in _etags(request.headers.get("if-none-match", "")):
            return Response(status_code=304, headers=headers)
        return Response(content, media_type=media_type, headers=headers)


def _read_under(root: Path, name: str) -> tuple[bytes, str] | None:
    """The content and the ETag of the regular file `name` inside `root`, or None. Symlinks and
    `..` cannot lead out.

    The ETag is taken from the content, not from the file's time and size: two builds of the
    page are equally long, and an installed package may give every file the same date."""
    if "\x00" in name:
        return None
    file = (root / name).resolve()
    # Not `file.is_file()`: in Python 3.12 that raises for a name longer than a file may have.
    if not (file.is_relative_to(root) and os.path.isfile(file)):
        return None
    content = file.read_bytes()
    return content, f'"{hashlib.sha256(content).hexdigest()}"'


def _etags(if_none_match: str) -> set[str]:
    """The tags a client holds. A proxy that compresses marks them as weak (`W/`)."""
    return {tag.strip().removeprefix("W/") for tag in if_none_match.split(",")}


def _media_type(name: str) -> str:
    return (
        _MEDIA_TYPES.get(Path(name).suffix)
        or mimetypes.guess_type(name)[0]
        or "application/octet-stream"
    )
