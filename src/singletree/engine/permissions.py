"""Permissions: whether a proposed tool call may run, must be approved first, or is refused.

The sandbox is the security boundary. These rules are about consent: what a session's owner
agreed to let the model change without asking.
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Literal

from pydantic import JsonValue

from singletree.events import ErrorInfo, ProposedCall, ToolRequested
from singletree.protocols import ToolSpec
from singletree.state import PendingCall

Mode = Literal["auto", "ask", "readonly"]
Decision = Literal["allow", "ask", "deny"]

HARNESS_DIR = ".singletree"  # the harness keeps saved outputs here; the model may read them

_REFUSALS = {
    "unknown_tool": "There is no tool named {name}.",
    "harness_dir": f"Writes under {HARNESS_DIR}/ are not allowed: it belongs to the harness.",
    "readonly": "This session is read-only, so {name} is not allowed.",
}


def judge(
    proposed: ProposedCall, spec: ToolSpec | None, mode: Mode, grants: frozenset[str]
) -> tuple[Decision, str]:
    """The decision for one call and the name of the rule that made it."""
    if proposed.invalid is not None:
        return "deny", "invalid"
    if spec is None:
        return "deny", "unknown_tool"
    if spec.mutating and _in_harness_dir(proposed.call.args.get("path")):
        return "deny", "harness_dir"
    if mode == "auto":
        return "allow", "auto"
    if not spec.mutating:
        return "allow", "not_mutating"
    if mode == "readonly":
        return "deny", "readonly"
    if proposed.call.name in grants:
        return "allow", "session_grant"
    return "ask", "ask"


def request(
    proposed: ProposedCall,
    model_call_id: str | None,
    *,
    mode: Mode,
    grants: frozenset[str],
    specs: Mapping[str, ToolSpec],
) -> ToolRequested:
    """The `tool.requested` event for a call the model proposed, with its decision."""
    decision, rule = judge(proposed, specs.get(proposed.call.name), mode, grants)
    return ToolRequested(
        call=proposed.call,
        model_call_id=model_call_id,
        repairs=proposed.repairs,
        invalid=proposed.invalid,
        decision=decision,
        rule=rule,
    )


def refusal(pending: PendingCall) -> ErrorInfo:
    """What the model is told about a call that was denied by a rule or by the user."""
    if pending.decision == "ask" and pending.resolution is not None:
        note = f" They said: {pending.resolution.note}" if pending.resolution.note else ""
        return ErrorInfo(kind="denied", message=f"The user did not allow this call.{note}")
    template = _REFUSALS.get(pending.rule, "{name} is not allowed here.")
    return ErrorInfo(kind="denied", message=template.format(name=pending.call.name))


def _in_harness_dir(path: JsonValue) -> bool:
    if not isinstance(path, str):
        return False
    parts = PurePosixPath(posixpath.normpath(path.replace("\\", "/"))).parts
    if not parts:
        return False
    if parts[0].startswith("/") or parts[0] == "..":
        # Not relative to the workspace root: refuse anything that could land in the directory.
        return HARNESS_DIR in parts
    return parts[0] == HARNESS_DIR
