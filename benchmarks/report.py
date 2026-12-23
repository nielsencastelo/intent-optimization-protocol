"""Print Markdown tables for one run, computed only from its attempts.jsonl.

    python -m benchmarks.report runs/<run_id>
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

from benchmarks.replay import METHODS, percentile, total_ms


def tables(records):
    paired = defaultdict(dict)
    for record in records:
        key = record["seed"], record["condition"], record["step"], record["phase"]
        paired[key][record["method"]] = record
    cells = defaultdict(list)
    for (_, condition, _, phase), attempt in paired.items():
        cells[phase, condition].append(attempt)

    yield "Ratios compare each method with full on the same step; below 1 is faster than full."
    yield "They are medians of paired steps, without confidence intervals."
    for phase in ("after_change", "unique", "repeat"):
        yield f"\n### {phase}\n"
        yield ("| Condition | Steps | Groups changed | Method | P50 ms | P95 ms "
               "| Ratio, query | Ratio, query + writes |")
        yield "|---|---|---|---|---|---|---|---|"
        for (cell_phase, condition), attempts in cells.items():
            if cell_phase != phase:
                continue
            shares = [
                a["repair"]["changed_groups"] / a["repair"]["total_groups"]
                for a in attempts
                if a["repair"]["changed_groups"] is not None and a["repair"]["total_groups"]
            ]
            share = f"{median(shares):.2%}" if shares else "n/a"
            for method in METHODS:
                latencies = [a[method]["latency_ms"] for a in attempts]
                query = median(a[method]["latency_ms"] / a["full"]["latency_ms"] for a in attempts)
                total = median(total_ms(a[method]) / total_ms(a["full"]) for a in attempts)
                yield (
                    f"| {condition} | {len(attempts)} | {share} | {method} "
                    f"| {percentile(latencies, 0.5):.2f} | {percentile(latencies, 0.95):.2f} "
                    f"| {query:.2f} | {total:.2f} |"
                )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path)
    args = parser.parse_args(argv)
    with open(args.run / "attempts.jsonl", encoding="utf-8") as file:
        records = [json.loads(line) for line in file]
    failed = sum(not record["correct"] for record in records)
    print(f"Run `{args.run.name}`: {len(records)} attempts, {failed} incorrect or failed.")
    for line in tables(records):
        print(line)


if __name__ == "__main__":
    main()
