"""Apply schema migrations.

usage: python3 tools/migrate.py status
       python3 tools/migrate.py apply NUMBER

Migrations are the files migrations/NUMBER_name.txt. Applying one appends
its lines to db/schema.txt and records its number in db/state.json.
"""

import json
import os
import sys

MIGRATIONS = "migrations"
SCHEMA = "db/schema.txt"
STATE = "db/state.json"


def available():
    """Map each migration number to its file name."""
    found = {}
    for name in sorted(os.listdir(MIGRATIONS)):
        if name.endswith(".txt"):
            found[name.split("_")[0]] = name
    return found


def load_state():
    with open(STATE, encoding="utf-8") as handle:
        return json.load(handle)


def status():
    applied = load_state()["applied"]
    for number, name in available().items():
        print("applied" if number in applied else "pending", name)
    return 0


def apply(number):
    migrations = available()
    state = load_state()
    if number not in migrations:
        print(f"error: there is no migration {number}", file=sys.stderr)
        return 2
    if number in state["applied"]:
        print(f"error: migration {number} is already applied", file=sys.stderr)
        return 2
    for earlier in migrations:
        if earlier < number and earlier not in state["applied"]:
            print(f"error: migration {earlier} must be applied before {number}", file=sys.stderr)
            return 2
    with open(os.path.join(MIGRATIONS, migrations[number]), encoding="utf-8") as handle:
        lines = handle.read()
    with open(SCHEMA, "a", encoding="utf-8") as handle:
        handle.write(lines)
    state["applied"].append(number)
    with open(STATE, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(state, indent=2) + "\n")
    print(f"applied {migrations[number]}")
    return 0


def main(argv):
    if argv == ["status"]:
        return status()
    if len(argv) == 2 and argv[0] == "apply":
        return apply(argv[1])
    print("usage: python3 tools/migrate.py status | apply NUMBER", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
