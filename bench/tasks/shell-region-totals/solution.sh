#!/bin/sh
set -eu
python3 - <<'EOF'
import csv

totals = {}
with open("sales.csv", newline="") as handle:
    for row in csv.DictReader(handle):
        revenue = int(row["units"]) * int(row["unit_price"])
        totals[row["region"]] = totals.get(row["region"], 0) + revenue
with open("report.csv", "w") as handle:
    handle.write("region,revenue\n")
    for region, revenue in sorted(totals.items(), key=lambda item: -item[1]):
        handle.write(f"{region},{revenue}\n")
EOF
