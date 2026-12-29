"""Web addresses: the one spelling in which they are compared and fetched, and the ones a text
holds.

Which addresses a session may fetch is decided by comparing them, and what is sent to the web is
the compared spelling and never the model's own: so a model cannot put anything into a request
that the session had not seen in that address. See `docs/SECURITY.md`.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
from urllib.parse import urlsplit

import httpx

KIND = "url"  # the kind of reference that `web_fetch.url` names
MAX_URL_CHARS = 2000
DEFAULT_PORTS = {"http": 80, "https": 443}

# What readers of an address disagree on, and some of them drop or rewrite without a word.
_AMBIGUOUS = re.compile(r"[\s\x00-\x1f\x7f-\x9f\ud800-\udfff\\]")
_AUTHORITY = re.compile(r"(?P<host>\[[^\[\]]*\]|[^\[\]:]*)(?::(?P<port>[0-9]*))?")
# A host whose last label is a number is read as an IPv4 address by whoever resolves it.
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")
_LABEL = re.compile(r"[a-z0-9_-]{1,63}")
_IN_TEXT = re.compile(r"https?://[^\s<>\"'`{}|\\^\x00-\x1f\x7f-\x9f]+", re.IGNORECASE)
_SENTENCE = ".,;:!?*"  # punctuation that follows an address in a sentence and is not part of it
_BAD_HOST = "The host is not a name or an IP address."
_TOO_LONG = f"The address is longer than {MAX_URL_CHARS} characters."


class BadAddress(ValueError):
    """An address that is never fetched. The message is a sentence that says why."""


def normalize(address: str) -> str:
    """The spelling in which an address is compared and fetched.

    Scheme and host in lower case, an international host name in its ASCII (`xn--`) form, no dot
    at the end of the host, no default port and no leading zeros in another, "/" for an empty
    path, no fragment. Path and query stay as written: another query is another address. Raises
    BadAddress for what is never fetched: a scheme other than http and https, a user name or
    password, a character that has no place in an address, and a host that is not a plain name or
    a plain IP address.
    """
    if len(address) > MAX_URL_CHARS:
        raise BadAddress(_TOO_LONG)
    if _AMBIGUOUS.search(address):
        raise BadAddress("The address holds a space, a backslash or a control character.")
    try:
        parts = urlsplit(address)
    except ValueError:
        raise BadAddress(_BAD_HOST) from None
    if parts.scheme not in DEFAULT_PORTS or not parts.netloc:
        raise BadAddress("Only http and https addresses can be fetched.")
    if "@" in parts.netloc:
        raise BadAddress("An address with a user name or password in it cannot be fetched.")
    authority = _AUTHORITY.fullmatch(parts.netloc)
    if authority is None:
        raise BadAddress(_BAD_HOST)
    netloc = host_name(authority["host"])
    if authority["port"]:
        port = int(authority["port"])
        if not 1 <= port <= 65535:
            raise BadAddress("The port is not a number from 1 to 65535.")
        if port != DEFAULT_PORTS[parts.scheme]:
            netloc = f"{netloc}:{port}"
    query = f"?{parts.query}" if parts.query else ""
    normal = f"{parts.scheme}://{netloc}{parts.path or '/'}{query}"
    if len(normal) > MAX_URL_CHARS:  # the ASCII form of a host can be longer than the written one
        raise BadAddress(_TOO_LONG)
    return normal


def host_name(host: str) -> str:
    """A host in its one spelling: a name in lower-case ASCII without a dot at its end, an IPv4
    address as four decimal numbers, an IPv6 address in brackets.

    Raises BadAddress for anything else, among it the other ways to write an IPv4 address
    (2130706433, 0x7f000001, 0177.0.0.1, 127.1), which a resolver would read and a check of the
    text would not.
    """
    if host.startswith("["):
        try:
            address = ipaddress.IPv6Address(host.removeprefix("[").removesuffix("]"))
        except ValueError:
            raise BadAddress(_BAD_HOST) from None
        if address.scope_id is not None:
            raise BadAddress(_BAD_HOST)
        return f"[{address.compressed}]"
    if "%" in host:
        raise BadAddress(_BAD_HOST)
    if not host.isascii():
        try:  # the IDNA rules httpx itself would apply when it sends the request
            host = httpx.URL(f"http://{host}/").raw_host.decode("ascii")
        except (httpx.InvalidURL, UnicodeError):
            raise BadAddress(_BAD_HOST) from None
    host = host.lower().removesuffix(".")
    labels = host.split(".")
    if _NUMBER.fullmatch(labels[-1]):
        with contextlib.suppress(ValueError):
            if str(ipaddress.IPv4Address(host)) == host:
                return host
        raise BadAddress("The host is a number written in an unusual way.")
    if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in labels):
        raise BadAddress(_BAD_HOST)
    return host


def found_in(text: str) -> list[str]:
    """The addresses written out in a text, with their `http://` or `https://`: normalised,
    each once, in their order. One that is never fetched is left out."""
    found: dict[str, None] = {}
    for match in _IN_TEXT.finditer(text):
        with contextlib.suppress(BadAddress):
            found[normalize(_without_punctuation(match[0]))] = None
    return list(found)


def _without_punctuation(address: str) -> str:
    """The address less what the sentence around it put at its end. A closing bracket belongs to
    the address only while the address opens it."""
    unopened = {
        ")": address.count(")") - address.count("("),
        "]": address.count("]") - address.count("["),
    }
    end = len(address)
    while end:
        last = address[end - 1]
        if unopened.get(last, 0) > 0:
            unopened[last] -= 1
        elif last not in _SENTENCE:
            break
        end -= 1
    return address[:end]
