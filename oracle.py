"""Reference only. Recompute from the entire in-memory snapshot for each case."""
import json
from pathlib import Path


def reference(rows, query):
    totals = {}
    for _, person, dest, year, cents, completed in rows:
        if completed and dest == query["destination"] and year == query["year"]:
            count, total = totals.get(person, (0, 0))
            totals[person] = count + 1, total + cents
    eligible = [[p, n, s] for p, (n, s) in totals.items() if n > query["count_gt"]]
    return sorted(eligible, key=lambda row: (-row[2], row[0]))[:query["limit"]]


def check():
    data = json.loads(Path(__file__).with_name("fixtures").joinpath("scenarios.json").read_text())
    records = {row[0]: row for row in data["flights"]}
    rev = 0
    for step in data["steps"]:
        if "cancel" in step:
            records[step["cancel"]][-1] = False
            rev += 1
        elif "insert" in step:
            row = step["insert"]
            if row[0] in records:
                raise ValueError("duplicate flight")
            records[row[0]] = row
            rev += 1
        elif "update" in step:
            key, cents = step["update"]
            records[key][4] = cents
            rev += 1
        result = reference(records.values(), data["intent"] | step.get("override", {}))
        if rev != step["rev"] or result != step["expected"]:
            raise ValueError((step["case"], rev, result))
        print("PASS", step["case"])


if __name__ == "__main__":
    check()
