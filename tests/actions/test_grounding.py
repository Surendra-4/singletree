"""Reference parameters are held to values that a tool result has shown or that exist."""

from __future__ import annotations

from singletree.actions.distance import edit_distance
from singletree.actions.grounding import ground_arguments
from singletree.protocols import ExistenceCheck, ToolSpec

REFS = {"file": ("README.md", "src/app.py", "src/util/helpers.py", "tests/test_app.py")}


async def test_a_live_reference_passes_untouched(read_file: ToolSpec) -> None:
    args = {"path": "src/app.py", "max_lines": 5}

    assert await ground_arguments(args, read_file, REFS, repair=True) == (args, (), None)


async def test_a_near_miss_is_replaced_by_the_only_close_live_value(read_file: ToolSpec) -> None:
    args, notes, invalid = await ground_arguments(
        {"path": "src/ap.py"}, read_file, REFS, repair=True
    )

    assert args == {"path": "src/app.py"}
    assert notes == ('path: "src/ap.py" read as "src/app.py", the closest known file',)
    assert invalid is None


async def test_without_repair_a_near_miss_is_refused_with_the_suggestion(
    read_file: ToolSpec,
) -> None:
    args, notes, invalid = await ground_arguments(
        {"path": "src/ap.py"}, read_file, REFS, repair=False
    )

    assert (args, notes) == ({"path": "src/ap.py"}, ())
    assert invalid is not None
    assert invalid.kind == "unknown_reference"
    assert invalid.message == '"src/ap.py" is not a known file. Closest: "src/app.py".'


async def test_two_close_values_are_ambiguous_so_the_call_is_refused(read_file: ToolSpec) -> None:
    refs = {"file": ("a1.py", "a2.py", "b.txt")}

    args, notes, invalid = await ground_arguments({"path": "a3.py"}, read_file, refs, repair=True)

    assert (args, notes) == ({"path": "a3.py"}, ())
    assert invalid is not None
    assert invalid.message == '"a3.py" is not a known file. Closest: "a1.py", "a2.py".'


async def test_the_right_name_in_the_wrong_directory_is_suggested(read_file: ToolSpec) -> None:
    _, _, invalid = await ground_arguments({"path": "helpers.py"}, read_file, REFS, repair=True)

    assert invalid is not None
    assert invalid.message == ('"helpers.py" is not a known file. Closest: "src/util/helpers.py".')


async def test_at_most_five_values_are_suggested_nearest_first(read_file: ToolSpec) -> None:
    refs = {"file": ("mod_10.py", "mod_11.py", "m0d_2x.py", *(f"mod_{n}.py" for n in range(2, 9)))}

    _, _, invalid = await ground_arguments({"path": "mod_1.py"}, read_file, refs, repair=True)

    assert invalid is not None
    assert invalid.message == (
        '"mod_1.py" is not a known file. Closest: "mod_10.py", "mod_11.py", "mod_2.py", '
        '"mod_3.py", "mod_4.py".'
    )


async def test_nothing_close_and_nothing_known_each_get_a_hint(read_file: ToolSpec) -> None:
    _, _, far = await ground_arguments({"path": "docs/guide.rst"}, read_file, REFS, repair=True)
    _, _, empty = await ground_arguments({"path": "docs/guide.rst"}, read_file, {}, repair=True)

    assert far is not None
    assert far.message == (
        '"docs/guide.rst" is not a known file. Use a file that a tool result has shown.'
    )
    assert empty is not None
    assert empty.message == (
        '"docs/guide.rst" is not a known file. No file is known yet; list what exists first.'
    )


async def test_parameters_that_are_not_references_are_not_checked(
    tools: tuple[ToolSpec, ...],
) -> None:
    write_file = tools[3]
    args = {"path": "brand/new.py", "content": "x"}

    assert await ground_arguments(args, write_file, REFS, repair=True) == (args, (), None)


def workspace(*paths: str) -> tuple[ExistenceCheck, list[tuple[str, str]]]:
    """An existence check over `paths`, and the list of what it was asked."""
    asked: list[tuple[str, str]] = []

    async def exists(kind: str, value: str) -> bool:
        asked.append((kind, value))
        return value in paths

    return exists, asked


async def test_a_known_reference_is_accepted_without_asking_the_environment(
    read_file: ToolSpec,
) -> None:
    exists, asked = workspace()
    args = {"path": "src/app.py"}

    result = await ground_arguments(args, read_file, REFS, repair=True, exists=exists)

    assert result == (args, (), None)
    assert asked == []


async def test_a_file_that_exists_is_accepted_even_when_no_tool_has_shown_it(
    read_file: ToolSpec,
) -> None:
    exists, asked = workspace("build/report.txt")
    args = {"path": "build/report.txt"}

    assert await ground_arguments(args, read_file, {}, repair=True, exists=exists) == (
        args,
        (),
        None,
    )
    assert await ground_arguments(args, read_file, REFS, repair=False, exists=exists) == (
        args,
        (),
        None,
    )
    assert asked == [("file", "build/report.txt")] * 2


async def test_a_file_that_exists_is_not_replaced_by_a_known_file_of_a_similar_name(
    read_file: ToolSpec,
) -> None:
    exists, _ = workspace("src/ap.py")
    args = {"path": "src/ap.py"}

    assert await ground_arguments(args, read_file, REFS, repair=True, exists=exists) == (
        args,
        (),
        None,
    )


async def test_a_near_miss_that_does_not_exist_is_still_replaced(read_file: ToolSpec) -> None:
    exists, _ = workspace()

    args, notes, invalid = await ground_arguments(
        {"path": "src/ap.py"}, read_file, REFS, repair=True, exists=exists
    )

    assert args == {"path": "src/app.py"}
    assert notes == ('path: "src/ap.py" read as "src/app.py", the closest known file',)
    assert invalid is None


async def test_a_value_the_environment_denies_is_refused_as_not_existing(
    read_file: ToolSpec,
) -> None:
    exists, _ = workspace()

    _, _, wrong_dir = await ground_arguments(
        {"path": "helpers.py"}, read_file, REFS, repair=True, exists=exists
    )
    _, _, nothing_known = await ground_arguments(
        {"path": "notes.txt"}, read_file, {}, repair=True, exists=exists
    )

    assert wrong_dir is not None
    assert wrong_dir.kind == "unknown_reference"
    assert wrong_dir.message == 'There is no file "helpers.py". Closest: "src/util/helpers.py".'
    assert nothing_known is not None
    assert nothing_known.message == (
        'There is no file "notes.txt". No file is known yet; list what exists first.'
    )


def test_edit_distance_counts_edits_up_to_the_limit() -> None:
    assert edit_distance("kitten", "sitting", 3) == 3
    assert edit_distance("kitten", "sitting", 2) is None
    assert edit_distance("same", "same", 0) == 0
    assert edit_distance("", "ab", 2) == 2
    assert edit_distance("short", "much longer text", 4) is None
