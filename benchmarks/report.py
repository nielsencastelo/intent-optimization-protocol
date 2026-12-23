"""Print Markdown tables for one run, computed only from its attempts.jsonl.

    python -m benchmarks.report runs/<run_id>
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import fmean, median

from benchmarks.bootstrap import p95, ratio_interval
from benchmarks.replay import METHODS, percentile, sequence_key, total_ms


def tables(records):
    paired = defaultdict(dict)
    for record in records:
        key = sequence_key(record), record["condition"], record["step"], record["phase"]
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


def interval_table(records, resamples):
    """P95 and mean ratios against full. Whole sequences are resampled, never single steps."""
    values = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: ([], []))))
    for record in records:
        if record["phase"] == "after_change":
            query, total = values[record["condition"]][record["method"]][sequence_key(record)]
            query.append(record["latency_ms"])
            total.append(total_ms(record))

    def cell(method, full, index, statistic):
        pairs = [(method[key][index], full[key][index]) for key in full]
        ratio, low, high = ratio_interval(pairs, resamples, statistic)
        return f"{ratio:.2f}" + (" (n/a)" if low is None else f" ({low:.2f} to {high:.2f})")

    yield "\n### Ratios after a change, with 95% bootstrap intervals\n"
    yield ("| Condition | Sequences | Method | P95, query | P95, query + writes "
           "| Mean, query | Mean, query + writes |")
    yield "|---|---|---|---|---|---|---|"
    for condition, methods in values.items():
        full = methods["full"]
        for method in METHODS[1:]:
            cells = [cell(methods[method], full, index, statistic)
                     for statistic in (p95, fmean) for index in (0, 1)]
            yield f"| {condition} | {len(full)} | {method} | {' | '.join(cells)} |"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path)
    parser.add_argument("--resamples", type=int, default=10_000)
    args = parser.parse_args(argv)
    with open(args.run / "attempts.jsonl", encoding="utf-8") as file:
        records = [json.loads(line) for line in file]
    failed = sum(not record["correct"] for record in records)
    print(f"Run `{args.run.name}`: {len(records)} attempts, {failed} incorrect or failed.")
    for line in (*tables(records), *interval_table(records, args.resamples)):
        print(line)


if __name__ == "__main__":
    main()
