"""What of an MCP server's tool list a small model is shown.

A server can list dozens of tools with long descriptions and deep schemas, and llama.cpp turns
only a part of JSON Schema into the grammar a reply is decoded under. So names are made safe,
descriptions are cut, the number of tools is capped and each schema is rewritten to what a
grammar can be made from. The rewritten schema accepts everything the server's own schema does;
a call is checked against the server's own before it is made.

The pin and the names two tools would share are decided here too, so that `mcp list` says what
the manager does.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from jsonschema import Draft202012Validator
from jsonschema.validators import validator_for
from mcp.types import Tool as ListedTool
from pydantic import JsonValue

from singletree.actions.render import quoted
from singletree.config import McpServerConfig
from singletree.protocols import ToolSpec

_UNSAFE_IN_NAME = re.compile(r"[^A-Za-z0-9_-]")
_MAX_NAME_CHARS = 64  # of the name the model calls a tool by
_MAX_LISTED_NAME_CHARS = 128  # of the name a server gives it
_DESCRIPTION_CHARS = 160
_SENTENCE_END = re.compile(r"[.!?](?= )")
_SHORTEST_SENTENCE = 40  # below this, a full stop is more likely one of an abbreviation

_MAX_DEPTH = 4  # objects and arrays inside one another
_MAX_NODES = 100  # of one rewritten schema: references can multiply without end
_MAX_BRANCHES = 8
_MAX_ENUM_VALUES = 150
_MAX_SCHEMA_CHARS = 3000  # as the prompt writes it
_MAX_SOURCE_CHARS = 100_000  # a server's schema longer than this is not offered at all
_TYPES = ("object", "array", "string", "integer", "number", "boolean", "null")
# `{}` alone is any object to llama.cpp, and a schema with only a description is an error there.
_ANY_VALUE: dict[str, JsonValue] = {
    "type": ["object", "array", "string", "number", "boolean", "null"]
}
_FREE_FORM: dict[str, JsonValue] = {"type": "object"}


@dataclass(frozen=True, slots=True)
class Offered:
    """A tool of a server that is offered: what a model is shown of it, and what a call needs."""

    spec: ToolSpec
    tool: str  # the server's name for it
    schema: dict[str, JsonValue]  # the server's own, which arguments are checked against


@dataclass(frozen=True, slots=True)
class Listing:
    """What of one server's list is offered."""

    offered: tuple[Offered, ...] = ()
    left_out: tuple[tuple[str, str], ...] = ()  # the server's name for a tool, and why


def shortlist(server: McpServerConfig, tools: Sequence[ListedTool]) -> Listing:
    """The tools of a server's list that the model is offered, in the order of the configured
    allow-list, or of the server's list without one."""
    listed: dict[str, ListedTool] = {}
    for tool in tools:
        listed.setdefault(tool.name, tool)
    wanted = list(listed) if server.tools is None else list(dict.fromkeys(server.tools))
    left_out = [(name, "not in the configured tools list") for name in listed if name not in wanted]
    offered: list[Offered] = []
    for name in wanted:
        found = listed.get(name)
        if found is None:
            left_out.append((name, "the server has no tool of this name"))
        elif (problem := _problem(found)) is not None:
            left_out.append((name, problem))
        elif len(offered) >= server.max_tools:
            left_out.append((name, f"over the limit of {server.max_tools} tools (max_tools)"))
        else:
            offered.append(Offered(_shown(server, found), name, found.input_schema))
    return Listing(tuple(offered), tuple(left_out))


def pin(tools: Sequence[ListedTool]) -> str:
    """A digest of everything a server's list says that reaches the model or the permission
    rules, whatever order the server lists in."""
    listed = [
        json.dumps(
            {
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": tool.input_schema,
                "read_only": _hints(tool)[0],
                "idempotent": _hints(tool)[1],
            },
            sort_keys=True,
        )
        for tool in tools
    ]
    return hashlib.sha256("\n".join(sorted(listed)).encode()).hexdigest()


def differs_from_pin(server: McpServerConfig, digest: str) -> bool:
    """Whether a list of this digest is not the one the server is pinned to: then none of its
    tools is offered."""
    return server.pin is not None and digest != server.pin


@dataclass(frozen=True, slots=True)
class Clash:
    """A tool that cannot have the name it would be offered under."""

    server: str
    tool: Offered
    holder: tuple[str, Offered] | None  # the server and tool that have the name; None: Singletree


class Names:
    """Who has each name that tools of MCP servers are offered under. The servers whose tools are
    offered claim names in the order of the configuration: a name goes to the first tool that
    claims it, unless Singletree has a tool of that name."""

    def __init__(self, taken: Callable[[str], bool]) -> None:
        self.held: dict[str, tuple[str, Offered]] = {}  # by name: the server and tool that have it
        self._taken = taken

    def claim(self, server: str, tool: Offered) -> Clash | None:
        """None when the tool gets its name."""
        name = tool.spec.name
        if self._taken(name) or name in self.held:
            return Clash(server, tool, self.held.get(name))  # a name Singletree has is not held
        self.held[name] = (server, tool)
        return None


def model_name(server: str, tool: str) -> str:
    return _UNSAFE_IN_NAME.sub("_", f"{server}_{tool}")[:_MAX_NAME_CHARS]


def short(text: str) -> str:
    """One line of at most 160 characters, cut at the end of a sentence where there is one.

    It is text from outside that lands in the prompt, so it is one line, without characters
    that do not show, and marked if it starts like a line of the harness."""
    line = quoted(" ".join("".join(c for c in text if c.isprintable() or c.isspace()).split()))
    if len(line) <= _DESCRIPTION_CHARS:
        return line
    head = line[: _DESCRIPTION_CHARS + 1]
    ends = [m.end() for m in _SENTENCE_END.finditer(head) if m.end() >= _SHORTEST_SENTENCE]
    if ends:
        return head[: ends[-1]]
    word_end = head.rfind(" ")
    return head[: word_end if word_end > _SHORTEST_SENTENCE else _DESCRIPTION_CHARS]


def model_schema(schema: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The schema as the model is shown it and decodes under: only what llama.cpp turns into a
    grammar, to a bounded depth and size. Arguments of any form where that cannot be done."""
    if "\\u0000" in json.dumps(schema):
        return dict(_FREE_FORM)
    try:
        rewritten = _Rewrite(schema).node(schema, 0)
    except _TooLarge:
        return dict(_FREE_FORM)
    if rewritten.get("type") != "object":
        return dict(_FREE_FORM)
    if _length(rewritten) > _MAX_SCHEMA_CHARS:
        rewritten = _without_descriptions(rewritten)
    return rewritten if _length(rewritten) <= _MAX_SCHEMA_CHARS else dict(_FREE_FORM)


def _problem(tool: ListedTool) -> str | None:
    """Why a tool of the list cannot be offered at all."""
    if len(tool.name) > _MAX_LISTED_NAME_CHARS or not tool.name.isprintable():
        return "its name is too long or has characters that do not show"
    if len(json.dumps(tool.input_schema)) > _MAX_SOURCE_CHARS:
        return "its argument schema is too large"
    try:
        validator_for(tool.input_schema, default=Draft202012Validator).check_schema(
            tool.input_schema
        )
    except Exception:  # whatever a schema from outside makes the library raise
        return "its argument schema is not valid JSON Schema"
    return None


def _hints(tool: ListedTool) -> tuple[bool, bool]:
    """Whether the server says the tool only reads, and whether it says it is idempotent."""
    annotations = tool.annotations
    if annotations is None:
        return False, False
    return bool(annotations.read_only_hint), bool(annotations.idempotent_hint)


def _shown(server: McpServerConfig, tool: ListedTool) -> ToolSpec:
    read_only, idempotent = (False, False) if server.ignore_annotations else _hints(tool)
    return ToolSpec(
        name=model_name(server.name, tool.name),
        description=short(tool.description or ""),
        parameters=model_schema(tool.input_schema),
        mutating=not read_only,
        idempotent=read_only or idempotent,
    )


class _TooLarge(Exception):
    pass


class _Rewrite:
    """One schema of a server rewritten node by node. Every node that comes out has a type, a
    constant, an enum or a union, and accepts whatever the node it came from accepts."""

    def __init__(self, root: dict[str, JsonValue]) -> None:
        self._root = root
        self._nodes = 0

    def node(self, schema: JsonValue, depth: int) -> dict[str, JsonValue]:
        self._nodes += 1
        if self._nodes > _MAX_NODES:
            raise _TooLarge
        if not isinstance(schema, dict):
            return dict(_ANY_VALUE)
        described = schema.get("description")
        wrapped = schema.get("allOf")
        # How some libraries attach a description to a reference: the only member of an `allOf`.
        if (
            isinstance(wrapped, list)
            and len(wrapped) == 1
            and isinstance(wrapped[0], dict)
            and set(schema) <= {"allOf", "description", "title", "default"}
        ):
            schema = wrapped[0]
            described = described or schema.get("description")
        if "$ref" in schema:
            schema = self._followed(schema["$ref"])
            described = described or schema.get("description")
        note: dict[str, JsonValue] = {}
        if isinstance(described, str) and (text := short(described)):
            note = {"description": text}
        if "const" in schema and _is_scalar(schema["const"]):
            return {"const": schema["const"], **note}
        values = schema.get("enum")
        if (
            isinstance(values, list)
            and 0 < len(values) <= _MAX_ENUM_VALUES
            and all(_is_scalar(value) for value in values)
        ):
            return {"enum": values, **note}
        declared = schema.get("type")
        candidates = declared if isinstance(declared, list) else [declared]
        kinds = [kind for kind in candidates if isinstance(kind, str) and kind in _TYPES]
        if not kinds:
            if isinstance(schema.get("properties"), dict):
                kinds = ["object"]
            elif "items" in schema:
                kinds = ["array"]
            else:
                branches = schema.get("anyOf") or schema.get("oneOf")
                if isinstance(branches, list) and len(branches) <= _MAX_BRANCHES:
                    return {"anyOf": [self.node(each, depth) for each in branches], **note}
                return {**_ANY_VALUE, **note}
        out: dict[str, JsonValue] = {"type": kinds[0] if len(kinds) == 1 else [*kinds], **note}
        if depth < _MAX_DEPTH:
            if "object" in kinds:
                self._object(schema, out, depth)
            if "array" in kinds and isinstance(schema.get("items"), dict):
                out["items"] = self.node(schema["items"], depth + 1)
        return out

    def _object(self, schema: dict[str, JsonValue], out: dict[str, JsonValue], depth: int) -> None:
        properties = schema.get("properties")
        others = schema.get("additionalProperties")
        if isinstance(properties, dict):
            out["properties"] = {
                name: self.node(each, depth + 1) for name, each in properties.items()
            }
            required = schema.get("required")
            if isinstance(required, list):
                named = [name for name in required if isinstance(name, str) and name in properties]
                if named:
                    out["required"] = [*named]
            if others is False and "patternProperties" not in schema:
                out["additionalProperties"] = False
        elif isinstance(others, dict):
            out["additionalProperties"] = self.node(others, depth + 1)

    def _followed(self, reference: JsonValue) -> dict[str, JsonValue]:
        """What a reference into this schema points at, through any further references. Empty,
        which stands for any value, for one that leads outside, nowhere or in a circle."""
        seen: set[str] = set()
        while isinstance(reference, str) and reference.startswith("#/") and reference not in seen:
            seen.add(reference)
            node: JsonValue = self._root
            for part in reference[2:].split("/"):
                key = part.replace("~1", "/").replace("~0", "~")
                if isinstance(node, dict):
                    node = node.get(key)
                elif isinstance(node, list) and key.isdecimal() and int(key) < len(node):
                    node = node[int(key)]
                else:
                    return {}
            if not isinstance(node, dict):
                return {}
            if "$ref" not in node:
                return node
            reference = node["$ref"]
        return {}


def _is_scalar(value: JsonValue) -> bool:
    return value is None or isinstance(value, str | int | float)


def _length(schema: dict[str, JsonValue]) -> int:
    return len(json.dumps(schema, ensure_ascii=False))


def _without_descriptions(node: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """A rewritten schema without its descriptions; an argument may be called `description`."""
    out = {key: value for key, value in node.items() if key != "description"}
    if isinstance(properties := out.get("properties"), dict):
        out["properties"] = {name: _bare(each) for name, each in properties.items()}
    for key in ("items", "additionalProperties"):
        if isinstance(out.get(key), dict):
            out[key] = _bare(out[key])
    if isinstance(branches := out.get("anyOf"), list):
        out["anyOf"] = [_bare(each) for each in branches]
    return out


def _bare(node: JsonValue) -> JsonValue:
    return _without_descriptions(node) if isinstance(node, dict) else node
