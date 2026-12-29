"""The two ends of a call: the arguments checked against the server's own schema before it, and
its answer read as text after it."""

from __future__ import annotations

import json
from collections.abc import Mapping

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from jsonschema.validators import validator_for
from mcp.types import (
    AudioContent,
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    TextContent,
)
from pydantic import JsonValue
from referencing import Registry

from singletree.events import ErrorInfo
from singletree.protocols import ToolOutput

_MAX_RESULT_CHARS = 1_000_000  # more than this is not even saved to the workspace
_MESSAGE_CHARS = 200
_LEFT_OUT: dict[type, str] = {
    ImageContent: "[an image was left out]",
    AudioContent: "[audio was left out]",
    EmbeddedResource: "[an embedded resource was left out]",
    ResourceLink: "[a link to a resource was left out]",
}


def argument_problem(args: Mapping[str, JsonValue], schema: dict[str, JsonValue]) -> str | None:
    """What is wrong with `args` by the server's own schema, in a sentence for the model. Raises
    when the schema cannot be checked against, as with a reference that leads outside it."""
    # An empty registry: a schema from outside must not make the library fetch an address.
    validator = validator_for(schema, default=Draft202012Validator)(schema, registry=Registry())
    error = best_match(validator.iter_errors(dict(args)))
    if error is None:
        return None
    where = "".join(f"{part}." for part in error.absolute_path)
    instance = error.instance
    if error.validator == "required" and isinstance(instance, dict):
        required = error.validator_value
        missing = next((name for name in required if name not in instance), "")
        return f"The argument '{where}{missing}' is required."
    field = where.removesuffix(".")
    subject = f"The argument '{field}' is" if field else "The arguments are"
    return f"{subject} not valid: {error.message[:_MESSAGE_CHARS].rstrip('.')}."


def read_result(name: str, result: CallToolResult) -> ToolOutput:
    """The answer of a call as the model reads it: its texts, a note for each thing that is not
    text, and its structured content where it has no text."""
    texts = [block.text for block in result.content if isinstance(block, TextContent)]
    if not texts and result.structured_content is not None:
        texts = [json.dumps(result.structured_content, ensure_ascii=False, separators=(",", ":"))]
    notes = [_LEFT_OUT[type(block)] for block in result.content if type(block) in _LEFT_OUT]
    output = "\n".join([*texts, *notes])
    if len(output) > _MAX_RESULT_CHARS:
        output = output[:_MAX_RESULT_CHARS] + "\n[the rest was left out]"
    if not result.is_error:
        return ToolOutput(ok=True, output=output or "(the tool returned nothing)")
    return ToolOutput(
        ok=False,
        output=output or f"{name} failed and gave no reason. Change the call or use another tool.",
        error=ErrorInfo(kind="tool_error", message=f"{name} reported an error."),
    )
