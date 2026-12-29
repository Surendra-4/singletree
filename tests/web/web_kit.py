"""A web the test lays out: what each name resolves to and what each address answers."""

from __future__ import annotations

import gzip
import json
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence

import httpx

from singletree.config import WebConfig
from singletree.web.fetch import WebClient

PUBLIC = "93.184.216.34"
SEARCH_URL = "http://search.internal:8888"


class Chunks(httpx.AsyncByteStream):
    """A body that arrives in pieces, as it does from a connection."""

    def __init__(self, chunks: Iterable[bytes] | AsyncIterator[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if isinstance(self._chunks, AsyncIterator):
            async for chunk in self._chunks:
                yield chunk
        else:
            for chunk in self._chunks:
                yield chunk


class Page:
    def __init__(
        self,
        body: str | bytes | AsyncIterator[bytes] | Iterable[bytes] = b"",
        content_type: str | None = "text/html; charset=utf-8",
        status: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.body = body.encode() if isinstance(body, str) else body
        self.status = status
        self.headers = dict(headers or {})
        if content_type is not None:
            self.headers["content-type"] = content_type

    def response(self) -> httpx.Response:
        chunks = [self.body] if isinstance(self.body, bytes) else self.body
        return httpx.Response(self.status, headers=self.headers, stream=Chunks(chunks))


def redirect(location: str, status: int = 302) -> Page:
    return Page(status=status, headers={"location": location}, content_type=None)


def gzipped(data: bytes, content_type: str = "text/plain") -> Page:
    return Page(gzip.compress(data), content_type, headers={"content-encoding": "gzip"})


def results(*found: Mapping[str, object]) -> Page:
    return Page(json.dumps({"query": "q", "results": list(found)}), "application/json")


class FakeWeb:
    """Pages by the address a browser would show. A request reaches an IP address, so the
    page is found by the request's Host header, not by where it was sent."""

    def __init__(
        self,
        pages: Mapping[str, Page | Exception] | None = None,
        names: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        self.pages = dict(pages or {})
        self.names = {"example.com": [PUBLIC], **(names or {})}
        self.requests: list[httpx.Request] = []
        self.lookups: list[str] = []

    async def resolve(self, host: str, port: int) -> Sequence[str]:
        self.lookups.append(host)
        if host not in self.names:
            raise OSError("no such name")
        return self.names[host]

    def transport(self) -> httpx.AsyncBaseTransport:
        return httpx.MockTransport(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        address = f"{request.url.scheme}://{request.headers['host']}{request.url.raw_path.decode()}"
        if str(request.url).startswith(SEARCH_URL):
            address = f"{SEARCH_URL}/search"
        page = self.pages.get(address, Page("not here", "text/plain", status=404))
        if isinstance(page, Exception):
            raise page
        return page.response()

    def asked(self) -> list[str]:
        """The addresses requests were made for, as a browser would show them."""
        return [
            f"{each.url.scheme}://{each.headers['host']}{each.url.raw_path.decode()}"
            for each in self.requests
        ]


def client(web: FakeWeb, **options: object) -> WebClient:
    config = WebConfig.model_validate({"fetch": True, "search_url": SEARCH_URL, **options})
    return WebClient(config, resolve=web.resolve, transport=web.transport)
