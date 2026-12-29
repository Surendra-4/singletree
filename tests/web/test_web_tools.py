"""`web_fetch` and `web_search` as the model calls them, and to which sessions they are offered."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import JsonValue
from web_kit import SEARCH_URL, FakeWeb, Page, client, results

from singletree.config import SandboxConfig, WebConfig
from singletree.events import Budgets, Features, SessionConfig
from singletree.protocols import ToolContext, ToolOutput
from singletree.sandbox.process import ProcessSandboxProvider
from singletree.tools import builtin_registry
from singletree.tools.base import BuiltinRegistry, BuiltinTool
from singletree.tools.web import add_web_tools
from singletree.web.fetch import WebClient

ASKING = SessionConfig(features=Features(web=True))


@pytest.fixture
async def ctx(tmp_path: Path) -> AsyncIterator[ToolContext]:
    provider = ProcessSandboxProvider(
        SandboxConfig(driver="unsafe-process", root=tmp_path / "workspaces")
    )
    sandbox = await provider.get("ses_1", "tenant_1")
    budgets = Budgets(max_tool_output_chars=2000)
    yield ToolContext("call_1", sandbox, budgets, "ses_1", "tenant_1")
    await provider.close()


def offering(web: WebClient) -> BuiltinRegistry:
    registry = builtin_registry()
    add_web_tools(registry, web)
    return registry


async def call(web: FakeWeb, name: str, ctx: ToolContext, **args: JsonValue) -> ToolOutput:
    tool = offering(client(web)).get(name)
    assert tool is not None
    return await tool.run(args, ctx)


def addresses(output: ToolOutput) -> list[str]:
    return [ref.value for ref in output.refs if ref.kind == "url"]


@pytest.mark.parametrize(
    ("config", "added"),
    [
        (WebConfig(), []),
        (WebConfig(fetch=True), ["web_fetch"]),
        (WebConfig(search_url=SEARCH_URL), ["web_search"]),
        (WebConfig(fetch=True, search_url=SEARCH_URL), ["web_fetch", "web_search"]),
    ],
)
def test_a_session_that_asks_gets_what_the_server_has_on(
    config: WebConfig, added: list[str]
) -> None:
    registry = offering(WebClient(config))
    builtins = [spec.name for spec in builtin_registry().specs(SessionConfig())]

    assert [spec.name for spec in registry.specs(ASKING)] == [*builtins, *added]
    assert [spec.name for spec in registry.specs(SessionConfig())] == builtins


@pytest.mark.parametrize("name", ["web_fetch", "web_search"])
def test_the_specs_are_short_read_only_and_match_their_arguments(name: str) -> None:
    tool = offering(client(FakeWeb())).get(name)
    assert isinstance(tool, BuiltinTool)
    spec = tool.spec

    assert len(spec.description) <= 160
    assert (spec.mutating, spec.idempotent) == (False, True)
    Draft202012Validator.check_schema(spec.parameters)
    properties = spec.parameters["properties"]
    assert isinstance(properties, dict)
    assert list(properties) == list(tool.args.model_fields)
    assert spec.ref_params == ({"url": "url"} if name == "web_fetch" else {})


async def test_a_page_is_shown_under_its_final_address_and_title(ctx: ToolContext) -> None:
    web = FakeWeb(
        {
            "https://example.com/": Page(status=301, headers={"location": "/docs"}),
            "https://example.com/docs": Page(
                '<title>Docs</title><p>Read <a href="guide">the guide</a>.</p>'
            ),
        }
    )

    result = await call(web, "web_fetch", ctx, url="https://example.com")

    assert result.ok
    assert result.output == (
        "Web page https://example.com/docs, title: Docs\n\n"
        "Read the guide.\n\nLinks:\n- the guide: https://example.com/guide"
    )
    assert addresses(result) == ["https://example.com/docs", "https://example.com/guide"]


async def test_a_long_page_is_cut_and_saved_like_any_long_output(
    ctx: ToolContext, tmp_path: Path
) -> None:
    body = "\n".join(f"line {n}" for n in range(1000)) + "\nhttps://example.com/next"
    web = FakeWeb({"https://example.com/long": Page(body, "text/plain")})

    result = await call(web, "web_fetch", ctx, url="https://example.com/long")

    assert result.truncated
    assert result.output.startswith("Web page https://example.com/long\n\nline 0\n")
    assert result.full_output_path == ".singletree/outputs/call_1.txt"
    saved = tmp_path / "workspaces" / "ses_1" / result.full_output_path
    assert saved.read_text().endswith(body)
    assert addresses(result) == ["https://example.com/long", "https://example.com/next"]
    assert [ref.value for ref in result.refs if ref.kind == "file"] == [result.full_output_path]


async def test_a_refused_fetch_is_a_failed_result(ctx: ToolContext) -> None:
    result = await call(FakeWeb(), "web_fetch", ctx, url="http://127.0.0.1/")

    message = "127.0.0.1 is not on the public web, so it is not fetched. Use a public address."
    assert (result.ok, result.output, result.refs) == (False, message, ())
    assert result.error is not None
    assert (result.error.kind, result.error.message) == ("address_refused", message)


async def test_search_results_are_numbered_and_their_addresses_are_seen(ctx: ToolContext) -> None:
    web = FakeWeb(
        {
            f"{SEARCH_URL}/search": results(
                {"url": "https://example.com/a", "title": "First", "content": "About a."},
                {"url": "https://example.com/b"},
            )
        }
    )

    result = await call(web, "web_search", ctx, query="two\nthings")

    assert result.output == (
        "Web search results for: two things\n"
        "1. First\n   https://example.com/a\n   About a.\n"
        "2. (no title)\n   https://example.com/b"
    )
    assert addresses(result) == ["https://example.com/a", "https://example.com/b"]


async def test_a_search_gives_five_results_unless_asked_for_more(ctx: ToolContext) -> None:
    web = FakeWeb(
        {f"{SEARCH_URL}/search": results(*({"url": f"https://example.com/{n}"} for n in range(9)))}
    )

    assert len(addresses(await call(web, "web_search", ctx, query="q"))) == 5
    assert len(addresses(await call(web, "web_search", ctx, query="q", max_results=8))) == 8


async def test_a_search_that_finds_nothing_says_so(ctx: ToolContext) -> None:
    web = FakeWeb({f"{SEARCH_URL}/search": results()})

    result = await call(web, "web_search", ctx, query="q")

    assert (result.ok, result.output, result.refs) == (True, "No results. Try other words.", ())


async def test_a_query_too_long_to_send_is_refused(ctx: ToolContext) -> None:
    web = FakeWeb()

    result = await call(web, "web_search", ctx, query="q" * 401)

    assert result.error is not None
    assert result.error.kind == "invalid_arguments"
    assert web.requests == []
