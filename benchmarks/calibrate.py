"""Suggest an adaptive repair threshold from a pilot run.

    python -m benchmarks.e1 --batch-writes --fractions 0.1 0.2 0.3 0.4 0.5
    python -m benchmarks.calibrate runs/<run_id>

Each step pairs the time to repair with the time to rebuild every group, which is what
`adaptive` does at the first change above the threshold. The rebuild time is the decision
time of the repair plus the time of a new intent on the same data. Only query time counts:
when a query arrives, the change log has already been paid for.
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

from benchmarks.replay import sequence_key


def load_pairs(run):
    """Return {seed: [(share of groups changed, repair ms, rebuild ms), ...]}."""
    steps = defaultdict(dict)
    with open(run / "attempts.jsonl", encoding="utf-8") as file:
        for record in map(json.loads, file):
            if record["method"] == "repair" and record["correct"]:
                key = sequence_key(record), record["condition"], record["step"]
                steps[key][record["phase"]] = record
    pairs = defaultdict(list)
    for ((seed, _), _, _), step in steps.items():
        repair, built = step.get("after_change"), step.get("unique")
        if repair and built and repair["plan"] == "repair":
            # The planner compares with the groups known before the change, a close count.
            share = repair["changed_groups"] / max(1, repair["total_groups"])
            rebuild = repair["decision_ms"] + built["latency_ms"]
            pairs[seed].append((share, repair["latency_ms"], rebuild))
    return dict(pairs)


def cost(pairs, threshold):
    return sum(repair if share <= threshold else rebuild for share, repair, rebuild in pairs)


def best_threshold(pairs):
    """Observed share with the lowest total cost; the lowest one wins ties."""
    candidates = sorted({0.0} | {min(1.0, share) for share, _, _ in pairs})
    return min(candidates, key=lambda threshold: cost(pairs, threshold))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("run", type=Path)
    pairs = load_pairs(parser.parse_args(argv).run)
    if not pairs:
        raise SystemExit("the run has no usable pairs")
    everything = [pair for group in pairs.values() for pair in group]
    threshold = best_threshold(everything)
    print(f"All seeds: threshold {threshold:.3f} from {len(everything)} steps")
    for name, value in (("always rebuild", -1), ("suggested", threshold), ("always repair", 2)):
        print(f"  {name}: {cost(everything, value) / len(everything):.2f} ms per query")
    if len(pairs) > 1:
        print("Held-out seed, threshold chosen on the others:")
        for seed, held_out in pairs.items():
            chosen = best_threshold([p for s, group in pairs.items() if s != seed for p in group])
            ideal = sum(min(repair, rebuild) for _, repair, rebuild in held_out)
            print(f"  seed {seed}: {chosen:.3f}, {cost(held_out, chosen) / ideal:.2f}x the ideal")


if __name__ == "__main__":
    main()
