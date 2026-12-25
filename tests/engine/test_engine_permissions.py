"""Permission modes, session grants and the `.singletree/` write denial."""

from __future__ import annotations

import pytest
from engine_kit import SPECS, bad_call, call

from singletree.engine.permissions import judge, request
from singletree.events import ProposedCall, ToolRequested

WRITE = call("c1", "write_file", path="src/a.py", content="x")
READ = call("c2", "read_file", path="src/a.py")
NO_GRANTS: frozenset[str] = frozenset()


@pytest.mark.parametrize(
    ("mode", "proposed", "expected"),
    [
        ("auto", WRITE, ("allow", "auto")),
        ("auto", READ, ("allow", "auto")),
        ("ask", WRITE, ("ask", "ask")),
        ("ask", READ, ("allow", "not_mutating")),
        ("readonly", WRITE, ("deny", "readonly")),
        ("readonly", READ, ("allow", "not_mutating")),
    ],
)
def test_each_mode_treats_mutating_and_reading_tools_as_documented(
    mode: str, proposed: ProposedCall, expected: tuple[str, str]
) -> None:
    assert judge(proposed, SPECS[proposed.call.name], mode, NO_GRANTS) == expected


def test_a_session_grant_allows_that_tool_without_asking() -> None:
    grants = frozenset({"write_file"})
    assert judge(WRITE, SPECS["write_file"], "ask", grants) == ("allow", "session_grant")
    run = call("c3", "run", command="make")
    assert judge(run, SPECS["run"], "ask", grants) == ("ask", "ask")


def test_a_grant_does_not_lift_readonly() -> None:
    grants = frozenset({"write_file"})
    assert judge(WRITE, SPECS["write_file"], "readonly", grants) == ("deny", "readonly")


@pytest.mark.parametrize(
    "path",
    [
        ".singletree/outputs/c1.txt",
        "./.singletree/x",
        ".singletree",
        "src/../.singletree/x",
        ".singletree\\x",
        "/workspace/.singletree/x",
        "../workspace/.singletree/x",
    ],
)
@pytest.mark.parametrize("mode", ["auto", "ask", "readonly"])
def test_writes_under_the_harness_directory_are_denied_in_every_mode(mode: str, path: str) -> None:
    write = call("c1", "write_file", path=path, content="x")
    assert judge(write, SPECS["write_file"], mode, frozenset({"write_file"})) == (
        "deny",
        "harness_dir",
    )


@pytest.mark.parametrize("path", ["src/.singletree/x", "singletree/x", ".singletree.txt", ""])
def test_other_paths_are_not_mistaken_for_the_harness_directory(path: str) -> None:
    write = call("c1", "write_file", path=path, content="x")
    assert judge(write, SPECS["write_file"], "auto", NO_GRANTS) == ("allow", "auto")


def test_reading_the_harness_directory_is_allowed() -> None:
    read = call("c1", "read_file", path=".singletree/outputs/c1.txt")
    assert judge(read, SPECS["read_file"], "readonly", NO_GRANTS) == ("allow", "not_mutating")


def test_invalid_calls_and_unknown_tools_are_never_allowed() -> None:
    assert judge(bad_call("c1"), SPECS["read_file"], "auto", NO_GRANTS) == ("deny", "invalid")
    assert judge(call("c1", "browse"), None, "auto", NO_GRANTS) == ("deny", "unknown_tool")


def test_the_request_event_carries_the_call_its_repairs_and_the_decision() -> None:
    repaired = WRITE.model_copy(update={"repairs": ("name: Write_File -> write_file",)})
    assert request(repaired, "g1", mode="ask", grants=NO_GRANTS, specs=SPECS) == ToolRequested(
        call=WRITE.call,
        model_call_id="g1",
        repairs=("name: Write_File -> write_file",),
        decision="ask",
        rule="ask",
    )
