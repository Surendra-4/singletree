"""Requests to the web, made by the server for a model.

The sandbox has no network, so a page is fetched by the server process, which can reach what no
session may: the server itself and the machines around it. So every address is checked, every
redirect like the first one, and a page's request goes to the very IP address that was checked:
the name is not looked up a second time, when it could answer otherwise.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import ipaddress
import logging
import re
import socket
import ssl
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, ValidationError

from singletree import __version__, urls
from singletree.config import WebConfig
from singletree.tools.base import ToolFailure
from singletree.web.page import MAX_LINK_CHARS, Document, read_page

logger = logging.getLogger(__name__)

# The same for every deployment: it tells a site what asks, and nothing of who runs it.
USER_AGENT = f"Singletree/{__version__}"
_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html, text/plain, text/markdown, application/json, application/xml, */*;q=0.1",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "close",
}
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_CONNECT_TIMEOUT_S = 10.0  # one address that answers nothing must not use up the whole call
_TEXT_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "text/html",
        "text/json",
        "text/markdown",
        "text/plain",
        "text/x-markdown",
        "text/xml",
    }
)
_MEDIA_TYPE = re.compile(r"[a-z0-9.+-]{1,60}/[a-z0-9.+-]{1,60}")
_CHARSET = re.compile(r";\s*charset\s*=\s*\"?([^\";\s]+)", re.IGNORECASE)
_PACKINGS = frozenset({"identity", "gzip", "x-gzip", "deflate"})
_GZIP_OR_ZLIB = zlib.MAX_WBITS | 32  # zlib tells the two apart by the first bytes
_SEARCH_LINE_CHARS = 200

# Addresses that are not on the public web. The list is written out, and not left to what a
# version of Python calls private, so that it is the same everywhere.
_NOT_PUBLIC = tuple(
    ipaddress.ip_network(network)
    for network in (
        "0.0.0.0/8",  # "this network", the unspecified address among it
        "10.0.0.0/8",
        "100.64.0.0/10",  # carrier-grade NAT
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local, where cloud metadata services answer
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",  # multicast
        "240.0.0.0/4",  # reserved, the broadcast address among it
        "168.63.129.16/32",  # a public number that answers inside Azure, for its own services
        "2001::/23",  # protocol assignments, Teredo among them
        "2001:db8::/32",
        "2002::/16",  # 6to4, which carries an IPv4 address
        "3fff::/20",
    )
)
# All that is handed out of IPv6 for the public internet. What carries an IPv4 address in
# another way (mapped, compatible, translated, NAT64) lies outside it, as do loopback,
# link-local, unique local and multicast addresses.
_PUBLIC_IPV6 = ipaddress.ip_network("2000::/3")
_ISATAP = frozenset({0x00005EFE, 0x02005EFE})  # in this form the last 32 bits are IPv4

Resolve = Callable[[str, int], Awaitable[Sequence[str]]]  # a name's IP addresses
OpenTransport = Callable[[], httpx.AsyncBaseTransport]


def is_public(address: str) -> bool:
    """Whether an IP address is one of the public web."""
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip not in _PUBLIC_IPV6 or (int(ip) >> 32) & 0xFFFFFFFF in _ISATAP
    ):
        return False
    return ip.is_global and not any(ip in network for network in _NOT_PUBLIC)


@dataclass(frozen=True, slots=True)
class Hit:
    title: str
    url: str
    snippet: str


@dataclass(frozen=True, slots=True)
class _Body:
    media_type: str
    charset: str | None
    data: bytes


class _Result(BaseModel):
    url: str = ""
    title: str | None = None
    content: str | None = None


class _Results(BaseModel):
    """What is read of a SearXNG answer."""

    results: list[_Result]


class WebClient:
    """Fetches pages and asks the search service, within the limits of the configuration. Its
    failures are `ToolFailure`s: a model reads them."""

    def __init__(
        self,
        config: WebConfig,
        *,
        resolve: Resolve | None = None,
        transport: OpenTransport | None = None,
    ) -> None:
        self.config = config
        self._resolve = resolve or _system_resolve
        self._open = transport or self._network
        self._running = asyncio.Semaphore(config.max_concurrent)

    async def fetch(self, address: str) -> Document:
        """The page at an address, or where it redirects to."""
        async with self._turn("Fetching the page"):
            try:
                url = urls.normalize(address.strip())
            except urls.BadAddress as refused:
                raise ToolFailure("address_refused", str(refused)) from None
            for _ in range(self.config.max_redirects + 1):
                answer = await self._hop(url)
                if isinstance(answer, _Body):
                    return await asyncio.to_thread(
                        read_page, url, answer.media_type, answer.charset, answer.data
                    )
                url = _redirected(url, answer)
            times = self.config.max_redirects
            message = f"The address redirects more than {times} times. Use another address."
            raise ToolFailure("too_many_redirects", message)

    async def search(self, query: str, max_results: int) -> list[Hit]:
        """What the search service finds. Its address is the operator's, and is not checked as
        a page's is: it is usually on the server's own network."""
        assert self.config.search_url is not None  # `web_search` is offered only when it is set
        request = httpx.Request(
            "GET",
            f"{self.config.search_url.rstrip('/')}/search",
            params={"q": query, "format": "json"},
            headers=_HEADERS,
        )
        async with self._turn("The search"):
            try:
                async with self._answer(request) as response:
                    if response.status_code != HTTPStatus.OK:
                        logger.warning(
                            "the search service refused a search",
                            extra={"status": response.status_code},
                        )
                        message = (
                            f"The search service answered {_status(response.status_code)}. "
                            "Go on without searching."
                        )
                        raise ToolFailure("search_failed", message)
                    body = await self._body(response)
            except httpx.HTTPError as error:
                logger.warning(
                    "the search service did not answer", extra={"error": type(error).__name__}
                )
                message = "The search service did not answer. Go on without searching."
                raise ToolFailure("search_failed", message) from None
        try:
            found = _Results.model_validate_json(body).results
        except ValidationError:
            logger.warning("the search service did not send results as JSON")
            message = "The search service did not send results. Go on without searching."
            raise ToolFailure("search_failed", message) from None
        return _hits(found, max_results)

    @contextlib.asynccontextmanager
    async def _turn(self, what: str) -> AsyncIterator[None]:
        """Wait for one of the `max_concurrent` places, and hold the whole call, the wait
        included, to the time limit."""
        try:
            async with asyncio.timeout(self.config.timeout_s), self._running:
                yield
        except TimeoutError:
            message = (
                f"{what} took longer than {self.config.timeout_s:g} s. "
                "Try again, or go on without it."
            )
            raise ToolFailure("timeout", message) from None

    async def _hop(self, url: str) -> _Body | str:
        """One request: the body of the answer, or where it sends on to."""
        parts = urlsplit(url)
        host = parts.hostname or ""  # `url` is normalised: it has one
        port = parts.port or urls.DEFAULT_PORTS[parts.scheme]
        self._permit(host, port)
        headers = {"Host": parts.netloc, **_HEADERS}
        extensions: dict[str, object] = {"timeout": {"connect": _CONNECT_TIMEOUT_S}}
        if not _is_ip(host):
            extensions["sni_hostname"] = host  # the name the certificate has to be for
        for address in await self._addresses(host, port):
            netloc = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
            target = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
            request = httpx.Request("GET", target, headers=headers, extensions=extensions)
            try:
                async with self._answer(request) as response:
                    return await self._read(response)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                # Another address of the name may answer. A certificate that does not verify
                # ends up here too, which only the operator can do something about.
                logger.info("could not connect to a web address", extra={"error": str(error)[:200]})
                continue
            except httpx.HTTPError:
                message = f"The connection to {host} broke off. Try again."
                raise ToolFailure("connection_failed", message) from None
        message = f"Could not connect to {host}. Try again later, or use another source."
        raise ToolFailure("connection_failed", message)

    def _permit(self, host: str, port: int) -> None:
        """Refuse what the configuration rules out, before the name is even looked up."""
        if port not in self.config.ports:
            allowed = ", ".join(str(each) for each in self.config.ports)
            message = f"Port {port} is not allowed. The ports allowed are: {allowed}."
            raise ToolFailure("address_refused", message)
        only = self.config.allow_hosts
        if _listed(host, self.config.block_hosts) or (only and not _listed(host, only)):
            message = f"This server does not fetch from {host}. Use another source."
            raise ToolFailure("address_refused", message)

    async def _addresses(self, host: str, port: int) -> Sequence[str]:
        """The IP addresses of a host, all of them public: a name that also leads somewhere
        else is not trusted with any of them."""
        if _is_ip(host):
            found: Sequence[str] = [host]
        else:
            try:
                found = list(dict.fromkeys(await self._resolve(host, port)))
            except OSError:
                found = []
        if not found:
            message = f"No IP address was found for {host}. Check the name."
            raise ToolFailure("unknown_host", message)
        blocked = self.config.block_hosts
        for address in found:
            if not is_public(address) or ipaddress.ip_address(address).compressed in blocked:
                message = f"{host} is not on the public web, so it is not fetched."
                raise ToolFailure("address_refused", f"{message} Use a public address.")
        return found

    @contextlib.asynccontextmanager
    async def _answer(self, request: httpx.Request) -> AsyncIterator[httpx.Response]:
        """One request on a connection of its own, closed with the answer. So no connection
        is used again for another name, and nothing of one answer, a cookie say, goes into the
        next request. There is no proxy: the transport takes none from the environment."""
        async with self._open() as transport:
            response = await transport.handle_async_request(request)
            try:
                yield response
            finally:
                await response.aclose()

    async def _read(self, response: httpx.Response) -> _Body | str:
        status = response.status_code
        location: str | None = response.headers.get("location")
        if status in _REDIRECTS and location:
            return location
        if not HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES:
            message = f"The address answered {_status(status)}. Use another address."
            raise ToolFailure("http_status", message)
        content_type = response.headers.get("content-type", "")
        media_type = content_type.partition(";")[0].strip().lower()
        if not _is_text(media_type):
            named = _MEDIA_TYPE.fullmatch(media_type)
            held = f"holds {media_type}, not" if named else "does not say that it holds"
            message = (
                f"The address {held} text. "
                "Only web pages, plain text, JSON, XML and Markdown can be read."
            )
            raise ToolFailure("not_text", message)
        charset = _CHARSET.search(content_type)
        return _Body(media_type, charset[1] if charset else None, await self._body(response))

    async def _body(self, response: httpx.Response) -> bytes:
        """The whole body, unpacked, unless it is longer than this server reads. It is
        unpacked here and not by httpx, which unpacks each piece whole, however large that
        makes it."""
        packing = response.headers.get("content-encoding", "identity").strip().lower()
        if packing not in _PACKINGS:
            message = "The answer is packed in a way this server cannot unpack."
            raise ToolFailure("not_text", f"{message} Use another address.")
        unpack = None if packing == "identity" else zlib.decompressobj(_GZIP_OR_ZLIB)
        limit = self.config.max_bytes
        body = bytearray()
        async for piece in response.aiter_raw():
            while piece:
                if unpack is None:
                    body += piece
                    piece = b""
                else:
                    try:  # one byte more than fits is enough to tell that it does not
                        body += unpack.decompress(piece, limit + 1 - len(body))
                    except zlib.error:
                        message = "The answer could not be unpacked. Use another address."
                        raise ToolFailure("not_text", message) from None
                    piece = unpack.unused_data  # gzip may come as several parts in a row
                    if unpack.eof:
                        unpack = zlib.decompressobj(_GZIP_OR_ZLIB)
                if len(body) > limit:
                    message = (
                        f"The answer is larger than {limit} bytes, the most this server reads. "
                        "Use another address."
                    )
                    raise ToolFailure("too_large", message)
        return bytes(body)

    def _network(self) -> httpx.AsyncBaseTransport:
        return httpx.AsyncHTTPTransport(verify=self._tls, trust_env=False)

    @functools.cached_property
    def _tls(self) -> ssl.SSLContext:
        """Made once: reading the certificate store takes a moment."""
        return httpx.create_ssl_context(trust_env=False)


async def _system_resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(entry[4][0]) for entry in found]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _listed(host: str, names: Sequence[str]) -> bool:
    """Whether a host is one of `names`, or a subdomain of one."""
    return any(host == name or host.endswith(f".{name}") for name in names)


def _is_text(media_type: str) -> bool:
    return media_type in _TEXT_TYPES or (
        media_type.startswith("application/") and media_type.endswith(("+json", "+xml"))
    )


def _redirected(url: str, location: str) -> str:
    """Where a redirect leads, normalised: it is checked like any address."""
    try:
        return urls.normalize(urljoin(url, location.strip().replace(" ", "%20")))
    except urls.BadAddress as refused:
        reason = str(refused)
    except ValueError:
        reason = "It is not a web address."
    message = f"The address redirects to one that is not fetched. {reason}"
    raise ToolFailure("address_refused", message)


def _status(status: int) -> str:
    try:
        return f"{status} {HTTPStatus(status).phrase}"
    except ValueError:
        return str(status)


def _hits(found: Sequence[_Result], limit: int) -> list[Hit]:
    """The first `limit` results with an address that could be fetched, each address once."""
    hits: dict[str, Hit] = {}
    for result in found:
        try:
            url = urls.normalize(result.url)
        except urls.BadAddress:
            continue
        if len(url) <= MAX_LINK_CHARS and url not in hits:
            title = " ".join((result.title or "").split())[:_SEARCH_LINE_CHARS]
            snippet = " ".join((result.content or "").split())[:_SEARCH_LINE_CHARS]
            hits[url] = Hit(title, url, snippet)
        if len(hits) == limit:
            break
    return list(hits.values())
