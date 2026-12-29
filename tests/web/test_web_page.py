"""A fetched body as the model reads it: its text, its links, its character set."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from singletree.tools.base import ToolFailure
from singletree.web.page import MAX_LINKS, Document, read_page

URL = "https://example.com/docs/"


def html(body: str, *, charset: str | None = "utf-8") -> Document:
    return read_page(URL, "text/html", charset, body.encode())


def test_a_page_keeps_its_words_and_its_shape_and_drops_the_rest() -> None:
    page = html(
        """<!doctype html><html><head><title> The  docs </title>
        <style>body { color: red }</style><script>var secret = "<p>no</p>";</script></head>
        <body><h1>Install</h1><p>Run   the
        <b>command</b>&nbsp;below.</p><noscript>turn scripts on</noscript>
        <template><p>not shown</p></template><svg><title>icon</title><text>x</text></svg><svg/>
        <ul><li>first</li><li></li><li>second</li></ul>
        <table><tr><th>name</th><th>size</th></tr><tr><td>a</td><td>2</td></tr></table>
        <pre>def f():
    return 1

# done</pre>
        <h2></h2><h3>End</h3></body></html>"""
    )

    assert page.title == "The docs"
    assert page.text == (
        "# Install\n"
        "Run the command below.\n"
        "- first\n"
        "- second\n"
        "name | size\n"
        "a | 2\n"
        "def f():\n"
        "    return 1\n"
        "\n"
        "# done\n"
        "### End"
    )
    assert page.links == ()


def test_links_are_listed_with_their_words_and_full_addresses() -> None:
    page = html(
        """<nav><a href="/">Home</a></nav>
        <p>See <a href="install#top">the <em>install</em> guide</a>,
        <a href="../api?v=2">the API</a>, <a href="install">again</a>,
        <a href="//other.example/x y">elsewhere</a>, <a href="#here">here</a>,
        <a href="mailto:someone@example.com">mail</a>, <a href="javascript:go()">run</a>,
        <a href="https://user@example.com/">with a name</a>,
        <a href="/logo" title="Start"><img src="l.png"></a>
        <a href="/photo"><img alt="A photo" src="p.png"></a>
        <a href="/bare"></a><a name="anchor">no address</a></p>
        <footer><a href="/terms">Terms</a></footer>"""
    )

    listed = page.text.split("Links:\n")[1].split("\n")
    assert listed == [
        "- the install guide: https://example.com/docs/install",
        "- the API: https://example.com/api?v=2",
        "- elsewhere: https://other.example/x%20y",
        "- Start: https://example.com/logo",
        "- A photo: https://example.com/photo",
        "- https://example.com/bare",
        "- Home: https://example.com/",  # menus and footers come after the content
        "- Terms: https://example.com/terms",
    ]
    assert page.links == tuple(line.split(" ")[-1] for line in listed)


def test_a_base_address_moves_the_relative_links() -> None:
    page = html('<base href="https://cdn.example.com/v2/"><a href="a">A</a>')

    assert page.links == ("https://cdn.example.com/v2/a",)


def test_one_page_makes_only_so_many_addresses_fetchable() -> None:
    links = "".join(f'<a href="/{n}">{n}</a>' for n in range(MAX_LINKS + 3))
    long = f'<a href="/{"x" * 600}">long</a>'

    page = html(long + links)

    assert MAX_LINKS == 40
    assert page.links == tuple(f"https://example.com/{n}" for n in range(MAX_LINKS))
    assert page.text.endswith("- 39: https://example.com/39\n3 more links are not listed.")


@pytest.mark.parametrize(
    "body",
    ["<p>kept</p><![broken", "<p>kept</p><!x", "<p>kept</p><a href='", "<p>kept</p></", "<p>kept"],
)
def test_a_broken_page_gives_what_could_be_read(body: str) -> None:
    assert html(body).text.startswith("kept")


def test_a_page_without_text_says_so() -> None:
    assert html("<script>app()</script>").text == "The page has no text outside its scripts."


@given(st.text(alphabet="<>/!-[]=\"' abph\n&#;?", max_size=200))
def test_no_markup_breaks_the_reader(body: str) -> None:
    html(body)


@pytest.mark.parametrize(
    ("body", "charset", "text"),
    [
        ("café".encode(), None, "café"),
        ("café".encode("cp1252"), "ISO-8859-1", "café"),
        ("“quoted”".encode("cp1252"), "us-ascii", "“quoted”"),
        ("привет".encode("koi8-r"), "KOI8-R", "привет"),
        ("日本".encode("shift_jis"), "Shift_JIS", "日本"),
        ("\ufeffmarked".encode(), "iso-8859-1", "marked"),
        ("wide".encode("utf-16"), None, "wide"),
        ("wide".encode("utf-32"), "utf-8", "wide"),
        (b"caf\xff", None, "caf\ufffd"),
        (b"plain", "no-such-charset", "plain"),
        (b"abc-", "punycode", "abc-"),
        (b"plain", "rot13", "plain"),
        (b"plain", "base64", "plain"),
        (b"plain", "undefined", "plain"),
        (b"plain", "idna", "plain"),
    ],
)
def test_the_character_set_is_the_named_one_and_a_safe_one(
    body: bytes, charset: str | None, text: str
) -> None:
    assert read_page(URL, "text/plain", charset, body).text == text


@pytest.mark.parametrize(
    "tag",
    [
        '<meta charset="windows-1251">',
        '<META http-equiv="Content-Type" content="text/html; charset=windows-1251">',
    ],
)
def test_a_page_may_name_its_character_set_itself(tag: str) -> None:
    body = tag.encode() + "<p>привет</p>".encode("cp1251")

    assert read_page(URL, "text/html", None, body).text == "привет"


def test_a_tag_that_claims_a_wide_character_set_is_not_believed() -> None:
    assert read_page(URL, "text/html", None, b'<meta charset="utf-16"><p>ascii</p>').text == "ascii"


def test_a_body_that_is_not_text_is_refused() -> None:
    with pytest.raises(ToolFailure) as failed:
        read_page(URL, "text/plain", None, b"\x89PNG\r\n\x1a\n\x00\x00\x00")

    assert failed.value.message == "The address does not hold readable text. Use another address."


def test_other_text_is_read_as_it_is_and_its_addresses_are_its_links() -> None:
    body = (
        b"# Index\r\n[Guide](https://example.com/guide) and \x1b[31m<https://example.com/a_(b)>"
        b'\r\n{"next": "https://example.com/p?page=2"}\rsee https://example.com/end.'
    )

    page = read_page(URL, "text/markdown", None, body)

    assert page.title == ""
    assert page.text == (
        "# Index\n[Guide](https://example.com/guide) and [31m<https://example.com/a_(b)>\n"
        '{"next": "https://example.com/p?page=2"}\nsee https://example.com/end.'
    )
    assert page.links == (
        "https://example.com/guide",
        "https://example.com/a_(b)",
        "https://example.com/p?page=2",
        "https://example.com/end",
    )


def test_text_with_many_addresses_says_how_far_they_can_be_followed() -> None:
    body = "\n".join(f"https://example.com/{n}" for n in range(MAX_LINKS + 1)).encode()

    page = read_page(URL, "text/plain", None, body)

    assert page.links == tuple(f"https://example.com/{n}" for n in range(MAX_LINKS))
    assert page.text.endswith("\n\nOnly the first 40 addresses in this text can be fetched.")
