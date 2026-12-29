"""The text of a fetched body, and the addresses a session may fetch because of it."""

from __future__ import annotations

import codecs
import contextlib
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

from singletree import urls
from singletree.tools.base import ToolFailure

logger = logging.getLogger(__name__)

MAX_LINKS = 40  # addresses one page makes fetchable
MAX_LINK_CHARS = 500  # a longer address is passed over: it would crowd out the others
_TITLE_CHARS = 200
_LABEL_CHARS = 80
_HTML = ("text/html", "application/xhtml+xml")
_SKIPPED = frozenset({"script", "style", "noscript", "template", "svg"})
_ASIDE = frozenset({"nav", "header", "footer", "aside"})  # links in these are listed last
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_BLOCKS = _HEADINGS | _ASIDE | frozenset(
    {
        "address", "article", "blockquote", "body", "br", "caption", "dd", "details", "div",
        "dl", "dt", "fieldset", "figcaption", "figure", "form", "hr", "li", "main", "ol", "p",
        "pre", "section", "summary", "table", "title", "tr", "ul",
    }
)  # fmt: skip
_BOMS = (  # the longer marks first: one of UTF-32 begins with one of UTF-16
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
# The character sets a page may name. Python's codecs hold others that are no text encodings,
# and some of them (punycode) take quadratic time.
_CHARSETS = re.compile(
    r"utf-(8|16|32)(-[bl]e)?|ascii|cp\d+|iso8859-\d+|iso2022_\w+|koi8-[ru]|mac-\w+|"
    r"gb2312|gbk|gb18030|big5\w*|shift_jis\w*|euc_\w+"
)
_META_CHARSET = re.compile(rb"<meta\s[^>]{0,200}?charset\s*=\s*[\"']?([A-Za-z0-9_:.-]{1,40})", re.I)
# Control characters other than tab and line feed, which show nothing and mean nothing here.
_CONTROLS = dict.fromkeys((*range(9), *range(11, 32), *range(127, 160)))


@dataclass(frozen=True, slots=True)
class Document:
    url: str  # where the body came from, after redirects
    title: str  # empty when it names none
    text: str  # what the model reads below the first line
    links: tuple[str, ...]  # the addresses this body makes fetchable


def read_page(url: str, media_type: str, charset: str | None, body: bytes) -> Document:
    """A body of a text type as the model reads it. This is work for a thread: it grows with
    the body."""
    html = media_type in _HTML
    text = _decoded(body, charset, html=html)
    if "\x00" in text[:8192]:
        message = "The address does not hold readable text. Use another address."
        raise ToolFailure("not_text", message)
    text = text.replace("\r\n", "\n").replace("\r", "\n").translate(_CONTROLS)
    return _from_html(url, text) if html else _from_text(url, text)


def _decoded(body: bytes, charset: str | None, *, html: bool) -> str:
    """By the byte order mark, else by the charset the server named, else by the one the page
    names, else UTF-8. Bytes that are no character become U+FFFD."""
    for mark, marked in _BOMS:
        if body.startswith(mark):
            return body.decode(marked, errors="replace")
    codec = _codec(charset)
    if codec is None and html and (named := _META_CHARSET.search(body, 0, 4096)):
        codec = _codec(named[1].decode("ascii"))
        # A tag that could be read as ASCII is not in UTF-16 or UTF-32, whatever it says.
        if codec is not None and codec.startswith(("utf-16", "utf-32")):
            codec = None
    return body.decode(codec or "utf-8", errors="replace")


def _codec(charset: str | None) -> str | None:
    if not charset:
        return None
    try:
        name = codecs.lookup(charset).name
    except (LookupError, ValueError):
        return None
    if not _CHARSETS.fullmatch(name):
        return None
    # What says Latin-1 or ASCII is mostly Windows-1252, and browsers read it so.
    return "cp1252" if name in ("iso8859-1", "ascii") else name


def _from_text(url: str, text: str) -> Document:
    """Plain text, JSON, XML or Markdown, as it is. The addresses written in it are its links."""
    found = [a for a in urls.found_in(text) if len(a) <= MAX_LINK_CHARS and a != url]
    if len(found) > MAX_LINKS:
        text += f"\n\nOnly the first {MAX_LINKS} addresses in this text can be fetched."
    return Document(url=url, title="", text=text, links=tuple(found[:MAX_LINKS]))


def _from_html(url: str, html: str) -> Document:
    reader = _Reader(url)
    try:
        reader.feed(html)
        reader.close()
    except AssertionError:
        # The parser gives up so on some broken declarations. What it had read is the page.
        logger.info("a page was read only up to a declaration that the parser cannot read")
    reader.finish()
    links: dict[str, str] = {}  # address -> the first words that name it
    for address, label in (*reader.links, *reader.aside_links):
        if address != url and len(address) <= MAX_LINK_CHARS:
            links[address] = links.get(address) or label
    listed = list(links.items())[:MAX_LINKS]
    text = "\n".join(reader.lines) or "The page has no text outside its scripts."
    if listed:
        lines = (f"- {label}: {address}" if label else f"- {address}" for address, label in listed)
        text = "\n".join((text, "", "Links:", *lines))
    if len(links) > MAX_LINKS:
        text += f"\n{len(links) - MAX_LINKS} more links are not listed."
    return Document(url, reader.title, text, tuple(address for address, _ in listed))


class _Reader(HTMLParser):
    """Collects the lines of text of a page, its title and its links."""

    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.lines: list[str] = []
        self.links: list[tuple[str, str]] = []  # (address, label) in the page's content
        self.aside_links: list[tuple[str, str]] = []  # in its menus, header and footer
        self._base = url
        self._line: list[str] = []
        self._skipped = 0  # open elements whose content is not read
        self._aside = 0
        self._pre = 0
        self._title: list[str] | None = None  # the words of the open <title>
        self._link: tuple[str, list[str], str] | None = None  # the open <a>: href, words, name

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED:
            self._skipped += 1
        if self._skipped:
            return
        values = {name: value or "" for name, value in attrs}
        if tag in _BLOCKS:
            self._end_line()
        if tag in _HEADINGS:
            self._line.append("#" * int(tag[1]) + " ")
        elif tag == "li":
            self._line.append("- ")
        elif tag in ("td", "th") and self._line:
            self._line.append(" | ")
        elif tag == "title" and not self.title:
            self._title = []
        elif tag == "pre":
            self._pre += 1
        elif tag == "base" and values.get("href"):
            with contextlib.suppress(ValueError):  # no address: ignored, as a browser does
                self._base = urljoin(self._base, values["href"])
        elif tag == "a":
            self._end_link()
            if values.get("href"):
                name = values.get("title") or values.get("aria-label", "")
                self._link = (values["href"], [], name)
        elif tag == "img" and self._link is not None:
            self._link[1].append(values.get("alt", ""))
        if tag in _ASIDE:
            self._aside += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED:
            self._skipped = max(self._skipped - 1, 0)
            return
        if self._skipped:
            return
        if tag == "a":
            self._end_link()
        elif tag == "title":
            self._end_title()
        if tag in _BLOCKS:
            self._end_line()
        if tag == "pre":
            self._pre = max(self._pre - 1, 0)
        if tag in _ASIDE:
            self._aside = max(self._aside - 1, 0)

    def handle_data(self, data: str) -> None:
        if self._skipped:
            return
        if self._title is not None:
            self._title.append(data)
            return
        if self._link is not None:
            self._link[1].append(data)
        if not self._pre:
            self._line.append(data)
            return
        first, *others = data.split("\n")
        self._line.append(first)
        for line in others:
            self._end_line()
            self._line.append(line)

    def finish(self) -> None:
        """Take in what was still open where the page ended."""
        self._end_link()
        self._end_title()
        self._end_line()

    def _end_line(self) -> None:
        line = "".join(self._line)
        self._line.clear()
        if self._pre:  # spaces at the start of a line of code are part of it
            self.lines.append(line.rstrip())
            return
        line = " ".join(line.split())
        if line.strip("# -|"):  # a heading or a list item without words says nothing
            self.lines.append(line)

    def _end_title(self) -> None:
        if self._title is not None:
            self.title = " ".join("".join(self._title).split())[:_TITLE_CHARS]
            self._title = None

    def _end_link(self) -> None:
        if self._link is None:
            return
        href, words, name = self._link
        self._link = None
        href = re.sub(r"[\t\n\r]", "", href).strip().replace(" ", "%20")
        try:
            address = urls.normalize(urljoin(self._base, href))
        except ValueError:  # not an address of the web: mail, a script, or nonsense
            return
        label = " ".join("".join(words).split()) or " ".join(name.split())
        links = self.aside_links if self._aside else self.links
        links.append((address, label[:_LABEL_CHARS]))
