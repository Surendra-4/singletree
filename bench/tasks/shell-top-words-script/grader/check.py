"""Run top_words.sh on the sample and on hidden inputs and compare what it prints.

usage: python3 -I check.py                         (run from the workspace root)

Each case is `sh top_words.sh FILE`, run from the workspace root with a 30 second limit. Its
standard output must equal the expected text exactly; only one final newline may differ.
The sample is `sample.txt` in the workspace (grade.sh restores it first). The hidden inputs
are written to a temporary directory outside the workspace. Every input has at least three
different words, and its three answers do not depend on anything the rules leave open.
"""

import os
import subprocess
import sys
import tempfile

SCRIPT = "top_words.sh"
TIMEOUT_S = 30

SAMPLE = ("sample.txt", "11 the\n5 river\n4 boat\n")

# name, content, expected output
HIDDEN = [
    (
        "ties.txt",
        "zebra pear apple pear fig zebra apple fig kiwi zebra\nkiwi plum\n",
        "3 zebra\n2 apple\n2 fig\n",
    ),
    (
        "punctuation.txt",
        "Don't stop! DON'T stop... don't STOP? Well-made, well-made; WELL said.\n"
        "Stop2go: t-t-t\n",
        "6 t\n4 stop\n3 don\n",
    ),
    (
        "mixed_case.txt",
        "--- 2026 report ---\n\nAlpha beta\tGAMMA alpha.\nBeta alpha, gamma; Beta!\n(delta) alpha\n",
        "4 alpha\n3 beta\n2 gamma\n",
    ),
]


def without_final_newline(text):
    return text[:-1] if text.endswith(b"\n") else text


def problem(path, expected):
    """Return what is wrong with the script's output for one input, or None."""
    try:
        done = subprocess.run(
            ["sh", SCRIPT, path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return f"timed out after {TIMEOUT_S} s"
    if without_final_newline(done.stdout) == without_final_newline(expected.encode()):
        return None
    return f"expected {expected!r}, got {done.stdout[:400]!r}; stderr: {done.stderr[:400]!r}"


def main():
    if os.path.islink(SCRIPT) or not os.path.isfile(SCRIPT):
        sys.stderr.write(f"missing or not a regular file: {SCRIPT}\n")
        return 1
    failures = []
    found = problem(*SAMPLE)
    if found is not None:
        failures.append(f"{SAMPLE[0]}: {found}")
    with tempfile.TemporaryDirectory() as directory:
        for name, content, expected in HIDDEN:
            path = os.path.join(directory, name)
            with open(path, "w", encoding="ascii", newline="") as handle:
                handle.write(content)
            found = problem(path, expected)
            if found is not None:
                failures.append(f"{name}: {found}")
    for failure in failures:
        sys.stderr.write(failure + "\n")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
