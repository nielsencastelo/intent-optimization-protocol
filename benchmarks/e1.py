"""E1 pilot: executor cost only, without inference, network or transport.

Every method replays identical events on its own copy of the data. Output goes to runs/:
manifest.json, attempts.jsonl and summary.csv. Pilot results are exploratory.
"""
import argparse
import csv
import json
import math
import platform
import random
import sqlite3
import subprocess
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from iop.executor import execute
from iop.planner import Planner
from iop.store import FlightStore
from oracle import reference

PILOT_SEEDS = (11, 17, 23)  # other seeds stay reserved for the confirmatory run
METHODS = ("full", "invalidate", "repair", "adaptive")
FLIGHTS_PER_PASSENGER = 10
INTENT = {
    "version": 1,
    "metric": "completed_spend",
    "destination": "LON",
    "year": 2026,
    "count_gt": 1,
    "limit": 10,
    "freshness": "exact",
}


def passenger_name(index):
    letters = ""
    for _ in range(6):
        index, digit = divmod(index, 26)
        letters = chr(65 + digit) + letters
    return letters


class Workload:
    """Deterministic data and events. Tracks which flights feed the main intent."""

    def __init__(self, rows, distribution, seed):
        self._rng = random.Random(seed)
        passengers = max(1, rows // FLIGHTS_PER_PASSENGER)
        self.flights = []
        self._active = defaultdict(list)  # passenger -> flights that count for INTENT
        for flight_id in range(1, rows + 1):
            position = self._rng.random()
            if distribution == "skewed":
                position **= 3
            flight = (
                flight_id,
                passenger_name(int(position * passengers)),
                self._rng.choices(("LON", "PAR", "DUB"), (8, 1, 1))[0],
                2026,
                self._rng.randrange(1_000, 100_000),
                self._rng.random() < 0.9,
            )
            self.flights.append(flight)
            if flight[2] == "LON" and flight[5]:
                self._active[flight[1]].append(flight_id)
        self._next_id = rows + 1

    def _new_flight(self, passenger, destination):
        flight = (
            self._next_id, passenger, destination, 2026,
            self._rng.randrange(1_000, 100_000), True,
        )
        self._next_id += 1
        return flight

    def events(self, fraction):
        """Change that fraction of the active groups. Zero yields one irrelevant write."""
        if fraction == 0:
            return [("insert", self._new_flight("Z", "PAR"))]
        names = sorted(self._active)
        events = []
        for name in self._rng.sample(names, min(len(names), max(1, round(fraction * len(names))))):
            flights = self._active[name]
            kind = self._rng.choice(("insert", "cancel", "correct_amount"))
            if kind == "insert":
                flight = self._new_flight(name, "LON")
                flights.append(flight[0])
                events.append((kind, flight))
            elif kind == "cancel":
                events.append((kind, flights.pop(self._rng.randrange(len(flights)))))
                if not flights:
                    del self._active[name]
            else:
                cents = self._rng.randrange(1_000, 100_000)
                events.append((kind, self._rng.choice(flights), cents))
        return events


def apply_events(store, events):
    for kind, *values in events:
        getattr(store, kind)(*values)


def elapsed_ms(started):
    return (perf_counter() - started) * 1000


def percentile(values, q):
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def run_condition(args, seed, fraction, folder):
    """Yield one record per attempt for one seed and one changed fraction."""
    workload = Workload(args.rows, args.distribution, seed)
    stores = {}
    try:
        with FlightStore(":memory:") as base:
            base.load(workload.flights)
            for method in METHODS:
                path = ":memory:"
                if args.storage == "file":
                    path = Path(folder) / f"{seed}-{fraction}-{method}.db"
                # Only methods that read the log pay for writing it.
                stores[method] = base.clone(path, method in ("repair", "adaptive"))
        planners = {
            method: Planner(stores[method], method, args.threshold if method == "adaptive" else None)
            for method in METHODS
        }

        def query(step, phase, intent, order, maintenance=None, writes=0):
            truth = execute(stores["full"], intent)
            if args.verify_oracle:
                with stores["full"].snapshot() as snapshot:
                    flights = snapshot.db.execute("SELECT * FROM flights").fetchall()
                if truth["rows"] != reference(flights, intent):
                    raise AssertionError("SQL diverges from the oracle: inspect manually")
            for method in order:
                record = {
                    "seed": seed, "fraction": fraction, "step": step, "phase": phase,
                    "method": method, "writes": writes,
                    "maintenance_ms": maintenance[method] if maintenance else None,
                    "snapshot": None, "plan": None, "fallback_reason": None,
                    "cache_revision": None, "changed_groups": None, "total_groups": None,
                    "decision_ms": None, "correct": False, "stale": None, "error": None,
                }
                started = perf_counter()
                try:
                    answer, trace = planners[method].answer_with_trace(intent)
                    record["latency_ms"] = elapsed_ms(started)
                except Exception as error:  # failures are data and must stay in the log
                    record["latency_ms"] = elapsed_ms(started)
                    record["error"] = repr(error)
                else:
                    record |= vars(trace) | {
                        "snapshot": answer["snapshot"],
                        "plan": answer["plan"],
                        "fallback_reason": answer["fallback_reason"],
                        "stale": answer["snapshot"] < truth["snapshot"],
                        "correct": answer["rows"] == truth["rows"]
                        and answer["snapshot"] == truth["snapshot"],
                    }
                yield record

        yield from query(0, "cold", INTENT, METHODS)
        for step in range(1, args.steps + 1):
            # Rotate the order so that no method always runs first.
            shift = (seed + step) % len(METHODS)
            order = METHODS[shift:] + METHODS[:shift]
            events = workload.events(fraction)
            maintenance = {}
            for method in order:
                started = perf_counter()
                apply_events(stores[method], events)
                maintenance[method] = elapsed_ms(started)
            yield from query(step, "after_change", INTENT, order, maintenance, len(events))
            yield from query(step, "repeat", INTENT, order)
            yield from query(step, "unique", INTENT | {"limit": 10 + step}, order)
    finally:
        for store in stores.values():
            store.close()


def summarize(records):
    cells = defaultdict(list)
    for record in records:
        cells[record["fraction"], record["phase"], record["method"]].append(record)
    for (fraction, phase, method), cell in cells.items():
        latencies = [record["latency_ms"] for record in cell]
        writes = [r["maintenance_ms"] for r in cell if r["maintenance_ms"] is not None]
        yield {
            "fraction": fraction,
            "phase": phase,
            "method": method,
            "attempts": len(cell),
            "p50_ms": round(percentile(latencies, 0.50), 4),
            "p95_ms": round(percentile(latencies, 0.95), 4),
            "maintenance_p50_ms": round(percentile(writes, 0.50), 4) if writes else None,
            "correct": sum(record["correct"] for record in cell),
            "stale": sum(record["stale"] is True for record in cell),
            "errors": sum(record["error"] is not None for record in cell),
            "fallbacks": sum(record["fallback_reason"] is not None for record in cell),
        }


def git(*command):
    try:
        done = subprocess.run(
            ("git", *command), capture_output=True, text=True, check=True,
            cwd=Path(__file__).parent,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10_000)
    parser.add_argument("--steps", type=int, default=20, help="1 to 90")
    parser.add_argument("--seeds", type=int, nargs="+", choices=PILOT_SEEDS, default=[11])
    parser.add_argument("--fractions", type=float, nargs="+", default=[0, 0.001, 0.01, 0.1, 1])
    parser.add_argument("--distribution", choices=("uniform", "skewed"), default="uniform")
    parser.add_argument("--storage", choices=("memory", "file"), default="memory")
    parser.add_argument("--threshold", type=float, default=0.1, help="adaptive repair threshold")
    parser.add_argument("--verify-oracle", action="store_true", help="slow: check every query")
    parser.add_argument("--output", type=Path, default=Path("runs"))
    args = parser.parse_args(argv)
    if args.rows < 1 or not 1 <= args.steps <= 90:
        parser.error("rows must be positive and steps must be between 1 and 90")
    if not all(0 <= fraction <= 1 for fraction in args.fractions):
        parser.error("fractions must be between 0 and 1")
    return args


def main(argv=None):
    args = parse_args(argv)
    run_id = datetime.now(timezone.utc).strftime("e1-%Y%m%dT%H%M%S%fZ")
    output = args.output / run_id
    output.mkdir(parents=True)
    status = git("status", "--porcelain")
    commit = git("rev-parse", "HEAD")
    manifest = {
        "run_id": run_id,
        "kind": "pilot",
        "commit": commit,
        "uncommitted_changes": None if status is None else bool(status),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "system": platform.system(),
        "machine": platform.machine(),
        "parameters": vars(args) | {"output": None},
        "intent": INTENT,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    records = []
    with tempfile.TemporaryDirectory() as folder, open(
        output / "attempts.jsonl", "w", encoding="utf-8"
    ) as log:
        for seed in args.seeds:
            for fraction in args.fractions:
                for record in run_condition(args, seed, fraction, folder):
                    records.append(record)
                    log.write(json.dumps({"run_id": run_id, "commit": commit} | record) + "\n")

    summary = list(summarize(records))
    with open(output / "summary.csv", "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, summary[0])
        writer.writeheader()
        writer.writerows(summary)
    wrong = sum(not record["correct"] for record in records)
    print(f"{len(records)} attempts, {wrong} incorrect or failed. Results: {output}")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
