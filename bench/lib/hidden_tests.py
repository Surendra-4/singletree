"""Run a hidden unittest file against the workspace.

usage: python3 -I hidden_tests.py TEST_FILE        (run from the workspace root)

Exit code 0 only when at least one test ran and every test passed without being skipped.

The code under test is not trusted to report honestly. The tests run in a child process that
must end by printing a random token it was handed on stdin, so a module that exits early
(`sys.exit(0)`, `os._exit(0)`) or prints "OK" cannot produce a pass. On the import path the
workspace comes after the standard library, so a workspace file cannot replace `unittest`,
and before installed packages, so a package that happens to share a module's name cannot
replace the code under test.
"""

from __future__ import annotations

import importlib.util
import os
import secrets
import subprocess
import sys
import unittest

TIMEOUT_S = 90


def workspace_position(paths: list[str]) -> int:
    for index, path in enumerate(paths):
        if os.path.basename(path) in ("site-packages", "dist-packages"):
            return index
    return len(paths)


def run_child(test_file: str) -> None:
    token = sys.stdin.readline().strip()
    sys.dont_write_bytecode = True
    sys.path.insert(workspace_position(sys.path), os.getcwd())
    verdict = "FAIL"
    try:
        spec = importlib.util.spec_from_file_location("hidden_tests", test_file)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {test_file}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1).run(suite)
        if result.testsRun > 0 and result.wasSuccessful() and not result.skipped:
            verdict = "PASS"
    except BaseException as error:  # a SystemExit from the code under test is a failure too
        sys.stderr.write(f"hidden tests did not finish: {error!r}\n")
    sys.stdout.write(f"\n{token} {verdict}\n")
    sys.stdout.flush()


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        run_child(sys.argv[2])
        return 0
    if len(sys.argv) != 2:
        sys.stderr.write("usage: hidden_tests.py TEST_FILE\n")
        return 2
    token = secrets.token_hex(16)
    command = [sys.executable, "-I", os.path.abspath(__file__), "--child", sys.argv[1]]
    try:
        child = subprocess.run(
            command, input=token + "\n", capture_output=True, text=True, timeout=TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        sys.stderr.write(f"hidden tests timed out after {TIMEOUT_S} s\n")
        return 1
    sys.stderr.write(child.stderr)
    passed = child.returncode == 0 and child.stdout.splitlines()[-1:] == [f"{token} PASS"]
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
