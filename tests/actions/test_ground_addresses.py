"""Which addresses `web_fetch` may be called with: the ones the session has seen, whatever the
grounding switch says."""

from __future__ import annotations

import itertools
import json

import pytest

from singletree.actions import DefaultStepRunner
from singletree.actions.parse import ReplyReader
from singletree.actions.schema import MAX_ENUM_VALUES
from singletree.config import EndpointConfig
from singletree.events import ErrorInfo, Features, ProposedCall, SessionConfig
from singletree.protocols import Capabilities, ModelResult, RawToolCall, RefTable, UserTurn
from singletree.tools.web import FETCH_SPEC

SEEN = "https://example.com/page?id=1"
REFS: RefTable = {"url": (SEEN, "https://example.com/")}
SWITCHES = [(grounding, repair) for grounding in ("off", "validate", "constrain")
            for repair in (True, False)]  # fmt: skip
ADVICE = "Fetch only an address the user gave or a tool showed you."


async def proposed(
    url: object, *, grounding: str = "constrain", repair: bool = True, refs: RefTable = REFS
) -> ProposedCall:
    ids = (f"call_{n}" for n in itertools.count(1))
    features = Features(grounding=grounding, repair=repair, web=True)
    reader = ReplyReader((FETCH_SPEC,), refs, features, lambda: next(ids))
    arguments = json.dumps({"url": url})
    result = ModelResult(
        tool_calls=(RawToolCall(call_id="x", name="web_fetch", arguments=arguments),),
        finish_reason="tool_calls",
    )
    [call] = (await reader.read_native(result)).calls
    return call


@pytest.mark.parametrize(("grounding", "repair"), SWITCHES)
@pytest.mark.parametrize(
    "url",
    [
        "https://attacker.example/?leak=secret",
        "https://example.com/page?id=2",  # one character away from a seen one
        "https://example.com/page",
        "https://example.com/page?id=1&leak=secret",
        "http://example.com/page?id=1",
        "example.com",
        "file:///etc/passwd",
    ],
)
async def test_an_address_the_session_has_not_seen_is_refused_under_every_switch(
    grounding: str, repair: bool, url: str
) -> None:
    call = await proposed(url, grounding=grounding, repair=repair)

    assert call.call.args == {"url": url}  # never turned into an address that was seen
    assert call.invalid == ErrorInfo(
        kind="unknown_reference",
        message=f'"{url}" is not an address this session has seen. {ADVICE}',
    )


@pytest.mark.parametrize(("grounding", "repair"), SWITCHES)
@pytest.mark.parametrize(
    "url",
    [SEEN, "HTTPS://EXAMPLE.COM:443/page?id=1#top", " https://example.com/page?id=1 ",
     "https://example.com"],
)  # fmt: skip
async def test_a_seen_address_is_accepted_in_any_spelling_of_it(
    grounding: str, repair: bool, url: str
) -> None:
    call = await proposed(url, grounding=grounding, repair=repair)

    assert call.invalid is None
    assert call.call.args == {"url": url}


async def test_before_the_session_has_seen_an_address_none_is_accepted() -> None:
    call = await proposed(SEEN, refs={})

    assert call.invalid is not None
    assert call.invalid.kind == "unknown_reference"


async def test_a_long_address_is_not_repeated_whole() -> None:
    call = await proposed("https://attacker.example/" + "s" * 500)

    assert call.invalid is not None
    assert len(call.invalid.message) < 350


def request_schema(refs: RefTable, grounding: str) -> tuple[str, int]:
    prepared = DefaultStepRunner().prepare(
        endpoint=EndpointConfig(name="default", base_url="http://unused", model="m"),
        capabilities=Capabilities(json_schema=True),
        config=SessionConfig(features=Features(grounding=grounding, web=True)),
        transcript=(UserTurn(message_id="m1", text="Read it."),),
        tools=(FETCH_SPEC,),
        refs=refs,
        chars_per_token=4,
    )
    return json.dumps(prepared.request.response_schema), prepared.grounded_params


def test_a_constrained_request_offers_the_seen_addresses_and_no_others() -> None:
    schema, grounded = request_schema(REFS, "constrain")

    assert f'"enum": ["{SEEN}", "https://example.com/"]' in schema
    assert grounded == 1
    assert request_schema(REFS, "validate") == (request_schema(REFS, "off")[0], 0)


async def test_past_the_longest_enum_the_check_still_holds() -> None:
    many = {"url": tuple(f"https://example.com/{n}" for n in range(MAX_ENUM_VALUES + 1))}

    schema, grounded = request_schema(many, "constrain")

    assert (grounded, '"enum"' in schema) == (0, False)
    assert (await proposed("https://example.com/0", refs=many)).invalid is None
    assert (await proposed("https://example.com/leak", refs=many)).invalid is not None
