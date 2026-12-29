"""The one spelling of a web address, and the addresses a text holds."""

from __future__ import annotations

import ipaddress
import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from singletree.urls import MAX_URL_CHARS, BadAddress, found_in, normalize


@pytest.mark.parametrize(
    ("written", "compared"),
    [
        ("HTTP://Example.COM", "http://example.com/"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("http://example.com:80/", "http://example.com/"),
        ("https://example.com:80/", "https://example.com:80/"),
        ("http://example.com:0080/", "http://example.com/"),
        ("http://example.com:/", "http://example.com/"),
        ("https://example.com./A/B#part", "https://example.com/A/B"),
        ("https://example.com/a?B=C&b=%2f", "https://example.com/a?B=C&b=%2f"),
        ("https://example.com?q=1", "https://example.com/?q=1"),
        ("https://example.com/?", "https://example.com/"),
        ("https://bücher.example/über", "https://xn--bcher-kva.example/über"),
        ("https://xn--bcher-kva.example/", "https://xn--bcher-kva.example/"),
        ("http://8.8.8.8/", "http://8.8.8.8/"),
        ("http://8.8.8.8./", "http://8.8.8.8/"),
        ("http://[2606:4700:0:0:0:0:0:1111]:8080/", "http://[2606:4700::1111]:8080/"),
        ("http://my_host.example/", "http://my_host.example/"),
    ],
)
def test_an_address_has_one_spelling(written: str, compared: str) -> None:
    assert normalize(written) == compared
    assert normalize(compared) == compared


@pytest.mark.parametrize(
    "address",
    [
        "example.com",
        "/path",
        "ftp://example.com/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http:example.com",
        "http:///path",
        "http://user@example.com/",
        "http://:password@example.com/",
        "http://example.com /",
        "http://exa\tmple.com/",
        "http://example.com\\@other.example/",
        "http://example.com/\x00",
        "http://example.com/a\r\nHost: other",
        "http://example..com/",
        "http://.example.com/",
        "http://example.com../",
        "http://[::1/",
        "http://[fe80::1%25eth0]/",
        "http://::1/",
        "http://%65xample.com/",
        "http://ex!ample.com/",
        "http://example.com:0/",
        "http://example.com:65536/",
        "http://example.com:-1/",
        "http://example.com:8a/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://017700000001/",
        "http://127.1/",
        "http://0177.0.0.1/",
        "http://127.0.0.01/",
        "http://256.0.0.1/",
        "http://1.2.3.4.5/",
        "http://example.0x7f/",
        "http://\uff11\uff12\uff17.0.0.1/",  # full-width digits
        "http://" + "a" * 64 + ".example/",
        "http://example.com/" + "a" * MAX_URL_CHARS,
        "",
    ],
)
def test_what_is_never_fetched_has_no_spelling(address: str) -> None:
    with pytest.raises(BadAddress):
        normalize(address)


@given(
    st.integers(min_value=0, max_value=2**32 - 1),
    st.sampled_from(["{n}", "0x{n:x}", "0{n:o}", "{a}.{rest}", "0x{a:x}.{b}.{c}.{d}"]),
)
def test_no_other_way_of_writing_an_ipv4_address_is_accepted(number: int, form: str) -> None:
    a, b, c, d = number.to_bytes(4, "big")
    host = form.format(n=number, a=a, rest=number & 0xFFFFFF, b=b, c=c, d=d)

    with pytest.raises(BadAddress):
        normalize(f"http://{host}/")
    assert normalize(f"http://{ipaddress.IPv4Address(number)}/")


@given(st.text(alphabet="htp:/.?#@[]%-_ 019aAzZé。\\", max_size=60))
def test_a_spelling_is_its_own_spelling(address: str) -> None:
    for written in (address, f"http://{address}", f"https://example.com/{address}"):
        try:
            once = normalize(written)
        except BadAddress:
            continue
        assert normalize(once) == once
        assert once.startswith(("http://", "https://"))


@pytest.mark.parametrize(
    ("text", "addresses"),
    [
        ("Read https://example.com/a, then stop.", ["https://example.com/a"]),
        ("Is it https://example.com/?", ["https://example.com/"]),
        ("(see http://example.com/a)", ["http://example.com/a"]),
        ("[docs](https://example.com/a_(b)) here", ["https://example.com/a_(b)"]),
        ("<https://example.com/a> and 'https://example.com/b'", ["https://example.com/a",
                                                                "https://example.com/b"]),
        ('"url": "https://example.com/?q=[1]",', ["https://example.com/?q=[1]"]),
        ("**HTTPS://EXAMPLE.COM/X** twice https://example.com/X", ["https://example.com/X"]),
        ("example.com/a and www.example.com have no scheme", []),
        ("http://user:pw@example.com/ and http://127.1/ are never fetched", []),
        ("", []),
    ],
)  # fmt: skip
def test_the_addresses_written_in_a_text_are_found(text: str, addresses: list[str]) -> None:
    assert found_in(text) == addresses


@pytest.mark.parametrize(
    "end",
    ["(" * 30_000 + ")" * 30_000, "." * 60_000, ")" * 60_000],
    ids=["brackets", "dots", "closing"],
)
def test_a_long_tail_of_punctuation_costs_its_length_only(end: str) -> None:
    started = time.monotonic()

    found_in(f"http://example.com/{end}")

    assert time.monotonic() - started < 2
