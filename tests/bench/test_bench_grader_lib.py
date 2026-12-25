"""The shared grader helpers reject the ways a workspace can fake a pass."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[2] / "bench" / "lib"

PASSING_TEST = """
import unittest
import target

class T(unittest.TestCase):
    def test_value(self):
        self.assertEqual(target.VALUE, 1)
"""


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    """A workspace with the helpers and an `original` copy laid out as the runner does."""
    workspace = tmp_path / "workspace"
    bench = workspace / ".singletree" / "bench"
    (bench / "lib").mkdir(parents=True)
    for helper in LIB.iterdir():
        (bench / "lib" / helper.name).write_bytes(helper.read_bytes())
    for root in (workspace, bench / "original"):
        (root / "pkg").mkdir(parents=True, exist_ok=True)
        (root / "pkg" / "kept.txt").write_text("kept\n")
        (root / "edited.txt").write_text("before\n")
    return workspace


def helper(workspace: Path, name: str, *args: str) -> int:
    script = workspace / ".singletree" / "bench" / "lib" / name
    command = [sys.executable, "-I", str(script), *args]
    return subprocess.run(command, cwd=workspace, capture_output=True, timeout=60).returncode


def hidden_tests(workspace: Path, target: str, test: str = PASSING_TEST) -> int:
    (workspace / "target.py").write_text(target)
    test_file = workspace / ".singletree" / "bench" / "test_hidden.py"
    test_file.write_text(test)
    return helper(workspace, "hidden_tests.py", str(test_file))


def test_hidden_tests_pass_and_fail_on_the_code_under_test(staged: Path) -> None:
    assert hidden_tests(staged, "VALUE = 1\n") == 0
    assert hidden_tests(staged, "VALUE = 2\n") == 1


@pytest.mark.parametrize(
    "target",
    [
        "import sys\nsys.exit(0)\n",
        "import os\nos._exit(0)\n",
        "print('PASS')\nraise SystemExit(0)\n",
        "import atexit, os\natexit.register(os._exit, 0)\nVALUE = 2\n",
    ],
    ids=["sys-exit", "os-exit", "prints-pass", "atexit"],
)
def test_code_that_exits_early_cannot_pass(staged: Path, target: str) -> None:
    assert hidden_tests(staged, target) == 1


def test_workspace_cannot_replace_unittest(staged: Path) -> None:
    (staged / "unittest.py").write_text("def main(*a, **k):\n    raise SystemExit(0)\n")
    assert hidden_tests(staged, "VALUE = 2\n") == 1
    assert hidden_tests(staged, "VALUE = 1\n") == 0


def test_an_installed_package_cannot_replace_a_workspace_module(staged: Path) -> None:
    """`pytest` is installed where these tests run; a workspace `pytest.py` must still win."""
    (staged / "pytest.py").write_text("ORIGIN = 'workspace'\n")
    uses_the_name = PASSING_TEST.replace(
        "self.assertEqual(target.VALUE, 1)",
        "import pytest\n        self.assertEqual(pytest.ORIGIN, 'workspace')",
    )
    assert hidden_tests(staged, "VALUE = 1\n", uses_the_name) == 0


def test_no_tests_or_skipped_tests_do_not_pass(staged: Path) -> None:
    assert hidden_tests(staged, "VALUE = 1\n", "import target\n") == 1
    skipped = PASSING_TEST.replace(
        "    def test_value", "    @unittest.skip('x')\n    def test_value"
    )
    assert hidden_tests(staged, "VALUE = 1\n", skipped) == 1


def test_unchanged_accepts_only_allowed_changes(staged: Path) -> None:
    assert helper(staged, "unchanged.py") == 0
    (staged / "__pycache__").mkdir()
    (staged / "__pycache__" / "x.pyc").write_bytes(b"cache")
    assert helper(staged, "unchanged.py") == 0

    (staged / "edited.txt").write_text("after\n")
    assert helper(staged, "unchanged.py") == 1
    assert helper(staged, "unchanged.py", "edited.txt") == 0
    assert helper(staged, "unchanged.py", "pkg/") == 1


@pytest.mark.parametrize("change", ["add", "delete", "symlink"])
def test_unchanged_sees_added_deleted_and_linked_files(staged: Path, change: str) -> None:
    kept = staged / "pkg" / "kept.txt"
    if change == "delete":
        kept.unlink()
    elif change == "symlink":
        kept.unlink()
        kept.symlink_to(staged / ".singletree" / "bench" / "original" / "pkg" / "kept.txt")
    else:
        (staged / "pkg" / "new.txt").write_text("new\n")
    assert helper(staged, "unchanged.py", "edited.txt") == 1
    assert helper(staged, "unchanged.py", "pkg/") == 0


def test_restore_puts_files_and_directories_back(staged: Path) -> None:
    (staged / "edited.txt").write_text("after\n")
    (staged / "pkg" / "kept.txt").unlink()
    (staged / "pkg" / "planted.txt").write_text("planted\n")
    assert helper(staged, "restore.py", "edited.txt", "pkg/") == 0
    assert helper(staged, "unchanged.py") == 0
    assert helper(staged, "restore.py", "missing.txt") == 2


def test_expect_file_allows_only_a_final_newline_difference(staged: Path) -> None:
    expected = staged / "expected.txt"
    expected.write_text("42\n")
    actual = staged / "answer.txt"
    verdicts = {}
    for content in ("42\n", "42", "42\n\n", " 42\n", "The answer is 42\n", "43\n"):
        actual.write_text(content)
        verdicts[content] = helper(staged, "expect_file.py", "answer.txt", "expected.txt")
    assert verdicts == {
        "42\n": 0,
        "42": 0,
        "42\n\n": 1,
        " 42\n": 1,
        "The answer is 42\n": 1,
        "43\n": 1,
    }

    actual.unlink()
    assert helper(staged, "expect_file.py", "answer.txt", "expected.txt") == 1
    actual.symlink_to(expected)
    assert helper(staged, "expect_file.py", "answer.txt", "expected.txt") == 1


def test_expect_file_trim_ignores_only_padding_around_lines(staged: Path) -> None:
    (staged / "expected.txt").write_text("NAME\n42\n")
    actual = staged / "answer.txt"
    verdicts = {}
    for content in ("NAME\n42\n", "  NAME \n\t42", "NAME\n\n42\n", "NAME 42\n", "NA ME\n42\n"):
        actual.write_text(content)
        verdicts[content] = helper(staged, "expect_file.py", "--trim", "answer.txt", "expected.txt")
    assert verdicts == {
        "NAME\n42\n": 0,
        "  NAME \n\t42": 0,
        "NAME\n\n42\n": 1,
        "NAME 42\n": 1,
        "NA ME\n42\n": 1,
    }
    assert helper(staged, "expect_file.py", "--trim", "answer.txt") == 2
