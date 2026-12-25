#!/bin/sh
set -eu
python3 - <<'EOF'
import csv

totals = {}
with open("orders.csv", newline="") as handle:
    for row in csv.DictReader(handle):
        if row["status"] == "paid":
            totals[row["customer_id"]] = totals.get(row["customer_id"], 0) + int(row["amount"])
with open("answer.txt", "w") as handle:
    handle.write(max(totals, key=totals.get) + "\n")
EOF
