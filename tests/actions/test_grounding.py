"""Reference parameters are held to values the environment has shown."""

from __future__ import annotations

from singletree.actions.distance import edit_distance
from singletree.actions.grounding import ground_arguments
from singletree.protocols import ToolSpec

REFS = {"file": ("README.md", "src/app.py", "src/util/helpers.py", "tests/test_app.py")}


def test_a_live_reference_passes_untouched(read_file: ToolSpec) -> None:
    args = {"path": "src/app.py", "max_lines": 5}

    assert ground_arguments(args, read_file, REFS, repair=True) == (args, (), None)


def test_a_near_miss_is_replaced_by_the_only_close_live_value(read_file: ToolSpec) -> None:
    args, notes, invalid = ground_arguments({"path": "src/ap.py"}, read_file, REFS, repair=True)

    assert args == {"path": "src/app.py"}
    assert notes == ('path: "src/ap.py" read as "src/app.py", the closest known file',)
    assert invalid is None


def test_without_repair_a_near_miss_is_refused_with_the_suggestion(read_file: ToolSpec) -> None:
    args, notes, invalid = ground_arguments({"path": "src/ap.py"}, read_file, REFS, repair=False)

    assert (args, notes) == ({"path": "src/ap.py"}, ())
    assert invalid is not None
    assert invalid.kind == "unknown_reference"
    assert invalid.message == '"src/ap.py" is not a known file. Closest: "src/app.py".'


def test_two_close_values_are_ambiguous_so_the_call_is_refused(read_file: ToolSpec) -> None:
    refs = {"file": ("a1.py", "a2.py", "b.txt")}

    args, notes, invalid = ground_arguments({"path": "a3.py"}, read_file, refs, repair=True)

    assert (args, notes) == ({"path": "a3.py"}, ())
    assert invalid is not None
    assert invalid.message == '"a3.py" is not a known file. Closest: "a1.py", "a2.py".'


def test_the_right_name_in_the_wrong_directory_is_suggested(read_file: ToolSpec) -> None:
    _, _, invalid = ground_arguments({"path": "helpers.py"}, read_file, REFS, repair=True)

    assert invalid is not None
    assert invalid.message == ('"helpers.py" is not a known file. Closest: "src/util/helpers.py".')


def test_at_most_five_values_are_suggested_nearest_first(read_file: ToolSpec) -> None:
    refs = {"file": ("mod_10.py", "mod_11.py", "m0d_2x.py", *(f"mod_{n}.py" for n in range(2, 9)))}

    _, _, invalid = ground_arguments({"path": "mod_1.py"}, read_file, refs, repair=True)

    assert invalid is not None
    assert invalid.message == (
        '"mod_1.py" is not a known file. Closest: "mod_10.py", "mod_11.py", "mod_2.py", '
        '"mod_3.py", "mod_4.py".'
    )


def test_nothing_close_and_nothing_known_each_get_a_hint(read_file: ToolSpec) -> None:
    _, _, far = ground_arguments({"path": "docs/guide.rst"}, read_file, REFS, repair=True)
    _, _, empty = ground_arguments({"path": "docs/guide.rst"}, read_file, {}, repair=True)

    assert far is not None
    assert far.message == (
        '"docs/guide.rst" is not a known file. Use a file that a tool result has shown.'
    )
    assert empty is not None
    assert empty.message == (
        '"docs/guide.rst" is not a known file. No file is known yet; list what exists first.'
    )


def test_parameters_that_are_not_references_are_not_checked(tools: tuple[ToolSpec, ...]) -> None:
    write_file = tools[3]
    args = {"path": "brand/new.py", "content": "x"}

    assert ground_arguments(args, write_file, REFS, repair=True) == (args, (), None)


def test_edit_distance_counts_edits_up_to_the_limit() -> None:
    assert edit_distance("kitten", "sitting", 3) == 3
    assert edit_distance("kitten", "sitting", 2) is None
    assert edit_distance("same", "same", 0) == 0
    assert edit_distance("", "ab", 2) == 2
    assert edit_distance("short", "much longer text", 4) is None
