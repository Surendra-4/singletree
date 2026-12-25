"""Export the active users to out/users.csv.

usage: python3 tools/export.py [--input PATH]

The CSV has a header row and one row per active user, ordered by id, with
the country code in upper case. The out/ directory is created when needed.
"""

import argparse
import csv
import json
import os
import sys

DEFAULT_INPUT = "users.json"
OUTPUT = "out/users.csv"
COLUMNS = ["id", "name", "email", "country"]


def main():
    parser = argparse.ArgumentParser(description="Export the active users as CSV.")
    parser.add_argument("--input", default=DEFAULT_INPUT, metavar="PATH", help="the users file")
    args = parser.parse_args()
    if not os.path.isfile(args.input):
        print(f"error: {args.input} not found; pass --input PATH", file=sys.stderr)
        return 2
    with open(args.input, encoding="utf-8") as handle:
        users = json.load(handle)
    active = [user for user in users if user["active"]]
    active.sort(key=lambda user: user["id"])
    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    with open(OUTPUT, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COLUMNS)
        for user in active:
            writer.writerow([user["id"], user["name"], user["email"], user["country"].upper()])
    print(f"wrote {len(active)} users to {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
