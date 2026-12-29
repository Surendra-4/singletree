"""The server's requests to addresses a model chose: what is refused, what is bounded."""

from __future__ import annotations

import asyncio
import gzip
import ipaddress
import itertools
import logging
import shutil
import ssl
import subprocess
import zlib
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from web_kit import PUBLIC, SEARCH_URL, FakeWeb, Page, client, gzipped, redirect, results

from singletree import __version__
from singletree.config import WebConfig
from singletree.tools.base import ToolFailure
from singletree.web import fetch
from singletree.web.fetch import WebClient, is_public

HOME = "https://example.com/"
NOT_PUBLIC = (
    "0.0.0.0",
    "0.1.2.3",
    "10.0.0.1",
    "100.64.0.1",
    "100.100.100.200",
    "127.0.0.1",
    "127.255.255.254",
    "169.254.169.254",
    "172.16.0.1",
    "172.31.255.255",
    "192.0.0.192",
    "192.0.2.1",
    "192.168.1.1",
    "198.18.0.1",
    "198.51.100.1",
    "203.0.113.1",
    "224.0.0.1",
    "239.255.255.250",
    "240.0.0.1",
    "255.255.255.255",
    "168.63.129.16",
    "::",
    "::1",
    "fe80::1",
    "fc00::1",
    "fd00:ec2::254",
    "fec0::1",
    "ff02::1",
    "100::1",
    "::ffff:127.0.0.1",
    "::ffff:10.0.0.1",
    "::ffff:8.8.8.8",
    "::127.0.0.1",
    "::ffff:0:127.0.0.1",
    "64:ff9b::7f00:1",
    "64:ff9b:1::a00:1",
    "2002:7f00:1::",
    "2001::1",
    "2001:db8::1",
    "3fff::1",
    "2600::5efe:7f00:1",
    "2600::200:5efe:a00:1",
)


async def failure(call: Awaitable[object]) -> ToolFailure:
    with pytest.raises(ToolFailure) as failed:
        await call
    return failed.value


@pytest.mark.parametrize("address", NOT_PUBLIC)
def test_an_address_off_the_public_web_is_not_public(address: str) -> None:
    assert not is_public(address)


@pytest.mark.parametrize(
    "address",
    ["1.1.1.1", "8.8.8.8", PUBLIC, "172.32.0.1", "100.128.0.1", "2606:4700:4700::1111", "2a00::1"],
)
def test_an_address_of_the_public_web_is(address: str) -> None:
    assert is_public(address)


@given(
    st.sampled_from(
        ["10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
         "192.168.0.0/16", "224.0.0.0/4", "240.0.0.0/4"]
    ),
    st.integers(min_value=0),
)  # fmt: skip
def test_no_address_of_a_private_range_passes_in_any_form(network: str, place: int) -> None:
    range_ = ipaddress.IPv4Network(network)
    address = range_[place % range_.num_addresses]

    assert not is_public(str(address))
    assert not is_public(f"::ffff:{address}")
    assert not is_public(f"::{address}")
    assert not is_public(f"64:ff9b::{address}")


async def test_a_page_is_fetched_from_the_address_that_was_checked_under_its_name() -> None:
    web = FakeWeb({"https://example.com/a?b=1": Page("<p>hello</p>")})

    page = await client(web).fetch("HTTPS://Example.COM:443/a?b=1#part")

    assert (page.url, page.text) == ("https://example.com/a?b=1", "hello")
    [request] = web.requests
    assert str(request.url) == f"https://{PUBLIC}/a?b=1"
    assert request.extensions["sni_hostname"] == "example.com"
    assert web.lookups == ["example.com"]  # looked up once: the name cannot answer twice


async def test_a_request_says_what_asks_and_nothing_else() -> None:
    web = FakeWeb(
        {
            HOME: Page(status=302, headers={"location": "/next", "set-cookie": "id=1"}),
            "https://example.com/next": Page("ok", "text/plain"),
        }
    )

    await client(web).fetch(HOME)

    for request in web.requests:
        assert dict(request.headers) == {
            "host": "example.com",
            "user-agent": f"Singletree/{__version__}",
            "accept": fetch._HEADERS["Accept"],
            "accept-encoding": "gzip, deflate",
            "connection": "close",
        }


@pytest.mark.parametrize("address", NOT_PUBLIC)
async def test_a_name_that_leads_off_the_public_web_is_not_fetched(address: str) -> None:
    web = FakeWeb(names={"inside.example": [address]})

    failed = await failure(client(web).fetch("http://inside.example/"))

    assert (failed.kind, failed.message) == (
        "address_refused",
        "inside.example is not on the public web, so it is not fetched. Use a public address.",
    )
    assert web.requests == []


async def test_a_name_with_one_public_and_one_private_address_is_not_fetched() -> None:
    web = FakeWeb(names={"both.example": [PUBLIC, "10.0.0.5"]})

    failed = await failure(client(web).fetch("http://both.example/"))

    assert failed.kind == "address_refused"
    assert web.requests == []


@pytest.mark.parametrize(
    "address",
    [
        "http://127.0.0.1/",
        "http://127.0.0.1./",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0x7f.0.0.1/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://127.0.1/",
        "http://0/",
        "http://localhost/",
        "http://LOCALHOST./",
        "http://\uff11\uff12\uff17.0.0.1/",  # full-width digits
        "http://127。0。0。1/",
        "http://ⓛocalhost/",
        "http://%31%32%37.0.0.1/",
        "http://user@127.0.0.1/",
        "http://example.com@127.0.0.1/",
        "http://127.0.0.1\\@example.com/",
    ],
)
async def test_no_way_of_writing_a_private_host_gets_a_request_out(address: str) -> None:
    web = FakeWeb(names={"localhost": ["127.0.0.1", "::1"]})

    failed = await failure(client(web).fetch(address))

    assert failed.kind == "address_refused"
    assert web.requests == []


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1/admin",
        "http://[::ffff:169.254.169.254]/",
        "http://2130706433/",
        "//internal.example/",
        "file:///etc/passwd",
        "gopher://example.com/",
        "http://user:password@example.com/",
        "http://example.com:22/",
    ],
)
async def test_a_redirect_is_checked_like_the_first_address(target: str) -> None:
    web = FakeWeb({HOME: redirect(target)}, names={"internal.example": ["10.0.0.1"]})

    failed = await failure(client(web).fetch(HOME))

    assert failed.kind == "address_refused"
    assert web.asked() == [HOME]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirects_are_followed_and_the_page_is_where_they_end(status: int) -> None:
    web = FakeWeb(
        {
            HOME: redirect("docs/", status),
            "https://example.com/docs/": redirect("https://other.example/a b"),
            "https://other.example/a%20b": Page("there", "text/plain"),
        },
        names={"other.example": ["2606:4700:4700::1111"]},
    )

    page = await client(web).fetch(HOME)

    assert (page.url, page.text) == ("https://other.example/a%20b", "there")
    assert web.lookups == ["example.com", "example.com", "other.example"]
    assert web.requests[-1].url.host == "2606:4700:4700::1111"


async def test_redirects_end_at_the_limit() -> None:
    web = FakeWeb({HOME: redirect("/")})

    failed = await failure(client(web, max_redirects=2).fetch(HOME))

    assert (failed.kind, failed.message) == (
        "too_many_redirects",
        "The address redirects more than 2 times. Use another address.",
    )
    assert len(web.requests) == 3


async def test_only_the_allowed_ports_are_fetched_from() -> None:
    web = FakeWeb({"http://example.com:8080/": Page("ok", "text/plain")})

    failed = await failure(client(web).fetch("http://example.com:8080/"))

    assert failed.message == "Port 8080 is not allowed. The ports allowed are: 80, 443."
    assert web.lookups == []
    assert (await client(web, ports=[8080]).fetch("http://example.com:8080/")).text == "ok"


async def test_the_operator_can_rule_hosts_out_or_allow_only_some() -> None:
    web = FakeWeb(
        {"https://docs.example.com/": Page("ok", "text/plain")},
        names={"docs.example.com": [PUBLIC], "example.org": [PUBLIC]},
    )
    blocked = client(web, block_hosts=["*.example.com"])
    only = client(web, allow_hosts=["Example.com."])

    for reader, address in ((blocked, "https://docs.example.com/"), (only, "https://example.org/")):
        failed = await failure(reader.fetch(address))
        assert failed.message.startswith("This server does not fetch from ")
    assert web.requests == []
    assert (await only.fetch("https://docs.example.com/")).text == "ok"


async def test_an_ip_address_the_operator_blocks_is_not_reached_by_any_name() -> None:
    web = FakeWeb()

    failed = await failure(client(web, block_hosts=[PUBLIC]).fetch(HOME))

    assert failed.kind == "address_refused"
    assert web.requests == []


async def test_the_allow_list_does_not_open_the_private_network() -> None:
    web = FakeWeb(names={"wiki.internal": ["10.0.0.1"]})

    failed = await failure(
        client(web, allow_hosts=["wiki.internal"]).fetch("http://wiki.internal/")
    )

    assert failed.kind == "address_refused"


async def test_a_name_without_an_address_is_said_to_have_none() -> None:
    failed = await failure(client(FakeWeb()).fetch("http://nothing.example/"))

    assert (failed.kind, failed.message) == (
        "unknown_host",
        "No IP address was found for nothing.example. Check the name.",
    )


async def test_the_next_address_of_a_name_is_tried_when_one_does_not_connect() -> None:
    web = FakeWeb(names={"two.example": ["2606:4700:4700::1111", PUBLIC]})

    def first_fails() -> httpx.AsyncBaseTransport:
        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.host != PUBLIC:
                raise httpx.ConnectError("unreachable")
            return Page("ok", "text/plain").response()

        return httpx.MockTransport(answer)

    reader = WebClient(WebConfig(fetch=True), resolve=web.resolve, transport=first_fails)

    assert (await reader.fetch("http://two.example/")).text == "ok"


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (httpx.ConnectError("refused"), "Could not connect to example.com. Try again later"),
        (httpx.RemoteProtocolError("cut"), "The connection to example.com broke off."),
    ],
)
async def test_a_failing_connection_is_a_result_the_model_can_read(
    error: Exception, says: str
) -> None:
    failed = await failure(client(FakeWeb({HOME: error})).fetch(HOME))

    assert failed.kind == "connection_failed"
    assert failed.message.startswith(says)


async def test_why_a_connection_could_not_be_made_is_logged_for_the_operator(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="singletree.web.fetch")
    refused = httpx.ConnectError("certificate verify failed")

    await failure(client(FakeWeb({HOME: refused})).fetch(HOME))

    (record,) = [each for each in caplog.records if each.name == "singletree.web.fetch"]
    assert record.error == "certificate verify failed"


@pytest.mark.parametrize(
    ("status", "says"),
    [(404, "404 Not Found"), (500, "500 Internal Server Error"), (599, "599"), (304, "304 ")],
)
async def test_an_answer_that_is_not_a_page_gives_its_status(status: int, says: str) -> None:
    failed = await failure(client(FakeWeb({HOME: Page("secret", status=status)})).fetch(HOME))

    assert failed.kind == "http_status"
    assert failed.message.startswith(f"The address answered {says}")
    assert "secret" not in failed.message


@pytest.mark.parametrize(
    "content_type",
    [
        "text/html",
        "application/xhtml+xml",
        "Text/Plain; charset=utf-8",
        "text/markdown",
        "text/xml",
        "application/xml",
        "application/json",
        "application/ld+json",
        "application/atom+xml",
    ],
)
async def test_text_is_read(content_type: str) -> None:
    web = FakeWeb({HOME: Page("words", content_type)})

    assert "words" in (await client(web).fetch(HOME)).text


@pytest.mark.parametrize(
    "content_type",
    ["image/png", "image/svg+xml", "application/pdf", "application/octet-stream", "text/css"],
)
async def test_anything_but_text_is_refused_by_its_type(content_type: str) -> None:
    web = FakeWeb({HOME: Page("words", content_type)})

    failed = await failure(client(web).fetch(HOME))

    assert (failed.kind, failed.message) == (
        "not_text",
        f"The address holds {content_type}, not text. "
        "Only web pages, plain text, JSON, XML and Markdown can be read.",
    )


@pytest.mark.parametrize("content_type", [None, "", "not a type, and long" * 20])
async def test_a_body_of_no_stated_type_is_refused(content_type: str | None) -> None:
    web = FakeWeb({HOME: Page("words", content_type)})

    failed = await failure(client(web).fetch(HOME))

    assert failed.message.startswith("The address does not say that it holds text.")


def endless(piece: bytes) -> AsyncIterator[bytes]:
    async def pieces() -> AsyncIterator[bytes]:
        for _ in itertools.count():
            await asyncio.sleep(0)
            yield piece

    return pieces()


@pytest.mark.parametrize(
    "page",
    [
        Page(b"x" * 1001, "text/plain"),
        Page([b"x" * 600, b"x" * 600], "text/plain"),
        gzipped(b"x" * 10_000_000),
        Page(zlib.compress(b"x" * 100_000), "text/plain", headers={"content-encoding": "deflate"}),
    ],
    ids=["one-piece", "two-pieces", "gzip-bomb", "deflate"],
)
async def test_a_body_over_the_limit_is_refused(page: Page) -> None:
    failed = await failure(client(FakeWeb({HOME: page}), max_bytes=1000).fetch(HOME))

    assert (failed.kind, failed.message) == (
        "too_large",
        "The answer is larger than 1000 bytes, the most this server reads. Use another address.",
    )


async def test_a_body_that_never_ends_is_left_at_the_limit() -> None:
    web = FakeWeb({HOME: Page(endless(b"x" * 100), "text/plain")})

    failed = await failure(client(web, max_bytes=1000).fetch(HOME))

    assert failed.kind == "too_large"


@pytest.mark.parametrize(
    "page",
    [
        gzipped(b"hello"),
        Page(
            gzip.compress(b"hel") + gzip.compress(b"lo"),
            "text/plain",
            headers={"content-encoding": "gzip"},
        ),
        Page(zlib.compress(b"hello"), "text/plain", headers={"content-encoding": "deflate"}),
    ],
    ids=["gzip", "gzip-in-parts", "deflate"],
)
async def test_a_packed_body_is_unpacked(page: Page) -> None:
    assert (await client(FakeWeb({HOME: page})).fetch(HOME)).text == "hello"


@pytest.mark.parametrize(
    ("packing", "says"),
    [
        ("br", "The answer is packed in a way this server cannot unpack. Use another address."),
        ("gzip", "The answer could not be unpacked. Use another address."),
    ],
)
async def test_a_body_that_cannot_be_unpacked_is_refused(packing: str, says: str) -> None:
    web = FakeWeb({HOME: Page("plain words", "text/plain", headers={"content-encoding": packing})})

    failed = await failure(client(web).fetch(HOME))

    assert (failed.kind, failed.message) == ("not_text", says)


async def test_a_body_that_stops_arriving_ends_at_the_time_limit() -> None:
    async def stalls() -> AsyncIterator[bytes]:
        yield b"a beginning"
        await asyncio.Event().wait()

    web = FakeWeb({HOME: Page(stalls(), "text/plain")})

    failed = await failure(client(web, timeout_s=0.02).fetch(HOME))

    assert (failed.kind, failed.message) == (
        "timeout",
        "Fetching the page took longer than 0.02 s. Try again, or go on without it.",
    )


async def test_a_name_that_is_not_answered_ends_at_the_time_limit() -> None:
    async def silent(host: str, port: int) -> list[str]:
        await asyncio.Event().wait()
        return []

    reader = WebClient(WebConfig(fetch=True, timeout_s=0.02), resolve=silent)

    assert (await failure(reader.fetch(HOME))).kind == "timeout"


async def test_no_more_fetches_run_at_once_than_configured() -> None:
    release = asyncio.Event()

    async def held() -> AsyncIterator[bytes]:
        await release.wait()
        yield b"done"

    web = FakeWeb(
        {HOME: Page(held(), "text/plain"), "https://example.com/b": Page("b", "text/plain")}
    )
    reader = client(web, max_concurrent=1)
    first = asyncio.create_task(reader.fetch(HOME))
    second = asyncio.create_task(reader.fetch("https://example.com/b"))
    for _ in range(20):
        await asyncio.sleep(0)

    assert web.asked() == [HOME]
    release.set()
    assert [(await first).text, (await second).text] == ["done", "b"]


# ---- search


async def test_a_search_asks_the_operators_service_and_lists_what_it_finds() -> None:
    web = FakeWeb(
        {
            f"{SEARCH_URL}/search": results(
                {"url": "HTTPS://Example.com/a#x", "title": "A\npage", "content": "first\n\nline"},
                {"url": "https://example.com/a", "title": "again"},
                {"url": "javascript:alert(1)", "title": "no"},
                {"url": "https://example.com/" + "x" * 600, "title": "too long"},
                {"title": "without an address"},
                {"url": "https://example.com/b", "title": None, "content": None},
                {"url": "https://example.com/c", "title": "C", "content": "y" * 500},
                {"url": "https://example.com/d"},
            )
        }
    )

    hits = await client(web).search("how to & why", 3)

    assert [(hit.url, hit.title, hit.snippet) for hit in hits] == [
        ("https://example.com/a", "A page", "first line"),
        ("https://example.com/b", "", ""),
        ("https://example.com/c", "C", "y" * 200),
    ]
    [request] = web.requests
    assert dict(request.url.params) == {"q": "how to & why", "format": "json"}
    assert request.url.host == "search.internal"  # the operator's own, on a private network
    assert request.headers["user-agent"] == f"Singletree/{__version__}"
    assert web.lookups == []


@pytest.mark.parametrize(
    ("page", "says"),
    [
        (
            Page("no", status=403),
            "The search service answered 403 Forbidden. Go on without searching.",
        ),
        (
            redirect("http://127.0.0.1/"),
            "The search service answered 302 Found. Go on without searching.",
        ),
        (
            Page("<html>", "text/html"),
            "The search service did not send results. Go on without searching.",
        ),
        (
            httpx.ConnectError("down"),
            "The search service did not answer. Go on without searching.",
        ),
    ],
)
async def test_a_search_service_that_fails_is_a_result_the_model_can_read(
    page: Page | Exception, says: str
) -> None:
    web = FakeWeb({f"{SEARCH_URL}/search": page})

    failed = await failure(client(web).search("anything", 5))

    assert (failed.kind, failed.message) == ("search_failed", says)
    assert len(web.requests) == 1


# ---- over real connections, on this machine


class Server:
    """Answers every request with one page, and keeps what was asked."""

    def __init__(self) -> None:
        self.heads: list[bytes] = []
        self.port = 0

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.heads.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n"
            b"Connection: close\r\n\r\nok"
        )
        await writer.drain()
        writer.close()


@pytest.fixture
def this_machine_is_public(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only so that a test can have a server to fetch from."""
    monkeypatch.setattr(fetch, "is_public", lambda address: address == "127.0.0.1")


async def on_this_machine(host: str, port: int) -> list[str]:
    return ["127.0.0.1"]


@pytest.mark.usefixtures("this_machine_is_public")
async def test_a_real_connection_goes_to_the_checked_address_and_to_no_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    server = Server()
    async with await asyncio.start_server(server.serve, "127.0.0.1", 0) as listening:
        port = listening.sockets[0].getsockname()[1]
        reader = WebClient(WebConfig(fetch=True, ports=(port,)), resolve=on_this_machine)

        page = await reader.fetch(f"http://page.example.com:{port}/a?b=%20c")

    assert page.text == "ok"
    [head] = server.heads
    assert head.startswith(b"GET /a?b=%20c HTTP/1.1\r\n")
    assert f"Host: page.example.com:{port}\r\n".encode() in head


@pytest.mark.usefixtures("this_machine_is_public")
async def test_over_tls_the_certificate_is_checked_for_the_name_not_the_address(
    tmp_path: Path,
) -> None:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("no openssl to make a certificate with")
    certificate, key = tmp_path / "certificate.pem", tmp_path / "key.pem"
    await asyncio.to_thread(
        subprocess.run,
        [
            openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=page.example.com", "-addext", "subjectAltName=DNS:page.example.com",
            "-keyout", str(key), "-out", str(certificate),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    presented = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    presented.load_cert_chain(certificate, key)
    named: list[str | None] = []
    presented.sni_callback = lambda connection, name, context: named.append(name)
    trusted = ssl.create_default_context(cafile=str(certificate))
    server = Server()
    async with await asyncio.start_server(server.serve, "127.0.0.1", 0, ssl=presented) as listening:
        port = listening.sockets[0].getsockname()[1]
        reader = WebClient(
            WebConfig(fetch=True, ports=(port,)),
            resolve=on_this_machine,
            transport=lambda: httpx.AsyncHTTPTransport(verify=trusted, trust_env=False),
        )

        page = await reader.fetch(f"https://page.example.com:{port}/")
        failed = await failure(reader.fetch(f"https://other.example.com:{port}/"))

    assert page.text == "ok"
    assert named == ["page.example.com", "other.example.com"]
    assert failed.kind == "connection_failed"
    assert len(server.heads) == 1
