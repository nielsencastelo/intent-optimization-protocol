"""Suggest an adaptive repair threshold from pilot runs made with --threshold 0.

    python -m benchmarks.e1 --threshold 0 --batch-writes --fractions 0.01 0.05 0.1 0.2 0.5 1
    python -m benchmarks.calibrate runs/<run_id>

With threshold 0, `adaptive` always rebuilds its groups, so each step pairs the cost of
rebuilding with the cost of repairing. Only query time counts: when a query arrives, the
change log has already been paid for.
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path


def load_pairs(run):
    """Return {seed: [(share of groups changed, repair ms, rebuild ms), ...]}."""
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    if manifest["parameters"]["threshold"] != 0:
        raise SystemExit("the run must use --threshold 0")
    steps = defaultdict(dict)
    with open(run / "attempts.jsonl", encoding="utf-8") as file:
        for record in map(json.loads, file):
            if record["phase"] == "after_change" and record["correct"]:
                key = record["seed"], record["condition"], record["step"]
                steps[key][record["method"]] = record
    pairs = defaultdict(list)
    for (seed, _, _), step in steps.items():
        repair, rebuild = step.get("repair"), step.get("adaptive")
        if not repair or not rebuild or repair["plan"] != "repair":
            continue
        if rebuild["fallback_reason"] != "above_threshold":
            continue
        # The planner compares with the cached groups; the rebuilt total is within one step.
        share = repair["changed_groups"] / max(1, repair["total_groups"])
        pairs[seed].append((share, repair["latency_ms"], rebuild["latency_ms"]))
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
