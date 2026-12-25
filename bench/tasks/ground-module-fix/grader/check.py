"""Run main.py on a .cfg file the agent never saw and compare what it prints, exactly."""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    with open(os.path.join(HERE, "hidden.expected"), encoding="utf-8") as handle:
        expected = handle.read()
    command = [sys.executable, "main.py", os.path.join(HERE, "hidden.cfg")]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        sys.stderr.write("main.py did not finish within 30 s\n")
        return 1
    if done.returncode != 0:
        sys.stderr.write(f"main.py exited with code {done.returncode}\n{done.stderr}")
        return 1
    if done.stdout != expected:
        sys.stderr.write("main.py printed something else than expected\n")
        sys.stderr.write(f"expected: {expected!r}\n")
        sys.stderr.write(f"actual:   {done.stdout!r}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
