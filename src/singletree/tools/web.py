"""The web tools: `web_fetch` reads a page, `web_search` finds some. The server carries both
out (see `web/fetch.py`), and both only read.

An address is something a session has seen or it is not fetched: `url` is a reference of the
kind `urls.KIND`, and these tools add to it what they show.
"""

from __future__ import annotations

import functools

from pydantic import Field

from singletree import urls
from singletree.events import Ref
from singletree.protocols import Tool, ToolContext, ToolOutput, ToolSpec
from singletree.tools.base import Args, BuiltinRegistry, BuiltinTool
from singletree.web.fetch import WebClient

_MAX_QUERY_CHARS = 400
_RESULTS = 5  # how many a search gives when the model does not say
_MOST_RESULTS = 10


class FetchArgs(Args):
    url: str


class SearchArgs(Args):
    query: str = Field(min_length=1, max_length=_MAX_QUERY_CHARS)
    max_results: int = Field(default=_RESULTS, ge=1, le=_MOST_RESULTS)


FETCH_SPEC = ToolSpec(
    name="web_fetch",
    description=(
        "Read a web page or text file from the web. Only an address that the user gave or a "
        "tool showed can be fetched."
    ),
    parameters={
        "type": "object",
        "properties": {"url": {"type": "string", "description": "The address, copied exactly."}},
        "required": ["url"],
        "additionalProperties": False,
    },
    ref_params={"url": urls.KIND},
)

SEARCH_SPEC = ToolSpec(
    name="web_search",
    description="Search the web. Each result has a title, an address and a line of its text.",
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Words to search for.",
                "minLength": 1,
                "maxLength": _MAX_QUERY_CHARS,
            },
            "max_results": {
                "type": "integer",
                "description": "How many results to return.",
                "minimum": 1,
                "maximum": _MOST_RESULTS,
                "default": _RESULTS,
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
)


def add_web_tools(registry: BuiltinRegistry, web: WebClient) -> None:
    """Offer the web tools the server has switched on to the sessions that ask for the web."""
    tools: list[Tool] = []
    if web.config.fetch:
        tools.append(BuiltinTool(FETCH_SPEC, FetchArgs, functools.partial(_fetch, web)))
    if web.config.search_url is not None:
        tools.append(BuiltinTool(SEARCH_SPEC, SearchArgs, functools.partial(_search, web)))
    registry.add(tools, lambda config: config.features.web)


async def _fetch(web: WebClient, args: FetchArgs, ctx: ToolContext) -> ToolOutput:
    page = await web.fetch(args.url)
    first = f"Web page {page.url}"
    if page.title:
        first += f", title: {page.title}"
    return ToolOutput(ok=True, output=f"{first}\n\n{page.text}", refs=_seen(page.url, *page.links))


async def _search(web: WebClient, args: SearchArgs, ctx: ToolContext) -> ToolOutput:
    hits = await web.search(args.query, args.max_results)
    if not hits:
        return ToolOutput(ok=True, output="No results. Try other words.")
    lines = [f"Web search results for: {' '.join(args.query.split())}"]
    for number, hit in enumerate(hits, 1):
        lines += [f"{number}. {hit.title or '(no title)'}", f"   {hit.url}"]
        if hit.snippet:
            lines.append(f"   {hit.snippet}")
    return ToolOutput(ok=True, output="\n".join(lines), refs=_seen(*(hit.url for hit in hits)))


def _seen(*addresses: str) -> tuple[Ref, ...]:
    return tuple(Ref(kind=urls.KIND, value=address) for address in dict.fromkeys(addresses))
