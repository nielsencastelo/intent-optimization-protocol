"""Paired replay shared by the synthetic (e1) and real-data (retail) benchmarks.

Every method applies identical events to its own copy of the data. Each run writes
manifest.json, attempts.jsonl, summary.csv and memory.json.
"""
import csv
import json
import math
import platform
import sqlite3
import subprocess
import tempfile
import tracemalloc
from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Iterable

from iop.executor import execute
from iop.planner import Planner
from iop.store import FlightStore
from oracle import reference

METHODS = ("full", "invalidate", "repair", "adaptive", "adaptive_lazy")
LOGGED = ("repair", "adaptive", "adaptive_lazy")  # only these pay for the change log
MINIMUM = "observed_minimum"  # offline control: the fastest attempt, never a real decision


@dataclass
class Condition:
    name: str
    seed: int | None
    rows: list
    batches: Iterable  # each batch is a list of (FlightStore method, *arguments)
    intent: dict
    replicate: int = 0  # independent sequences share a seed and differ here
    store: type = FlightStore


def make_planner(store, method, threshold):
    if method.startswith("adaptive"):
        return Planner(store, "adaptive", threshold, lazy_state=method == "adaptive_lazy")
    return Planner(store, method)


def apply_events(store, events, batch_writes):
    with store.batch() if batch_writes else nullcontext():
        for kind, *values in events:
            getattr(store, kind)(*values)


def elapsed_ms(started):
    return (perf_counter() - started) * 1000


def percentile(values, q):
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def unique_intent(intent, step):
    """An intent that no earlier step asked for."""
    turn, offset = divmod(step - 1, 90)
    return intent | {"limit": 11 + offset, "count_gt": intent["count_gt"] + turn}


def oracle_query(domain, asked):
    """The oracle reads rows by position and only knows the names used for flights."""
    return asked | {"destination": asked[domain.segment], "year": asked[domain.period]}


def run_condition(condition, args, folder):
    """Yield one record per attempt."""
    stores = {}
    intent = condition.intent
    try:
        with condition.store(":memory:") as base:
            base.load(condition.rows)
            for method in METHODS:
                path = ":memory:"
                if args.storage == "file":
                    name = f"{condition.seed}-{condition.replicate}-{condition.name}-{method}.db"
                    path = Path(folder) / name
                stores[method] = base.clone(path, method in LOGGED)
        domain = stores["full"].domain
        planners = {m: make_planner(stores[m], m, args.threshold) for m in METHODS}

        def query(step, phase, asked, order, maintenance=None, writes=0):
            truth = execute(stores["full"], asked)
            if args.verify_oracle:
                with stores["full"].snapshot() as snapshot:
                    rows = snapshot.db.execute(f"SELECT * FROM {domain.table}").fetchall()
                if truth["rows"] != reference(rows, oracle_query(domain, asked)):
                    raise AssertionError("SQL diverges from the oracle: inspect manually")
            for method in order:
                record = {
                    "seed": condition.seed, "replicate": condition.replicate,
                    "condition": condition.name, "step": step,
                    "phase": phase, "method": method, "writes": writes,
                    "maintenance_ms": maintenance[method] if maintenance else None,
                    "snapshot": None, "plan": None, "fallback_reason": None,
                    "cache_revision": None, "changed_groups": None, "total_groups": None,
                    "decision_ms": None, "correct": False, "stale": None, "error": None,
                }
                started = perf_counter()
                try:
                    answer, trace = planners[method].answer_with_trace(asked)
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

        yield from query(0, "cold", intent, METHODS)
        for step, events in enumerate(condition.batches, 1):
            # Rotate the order so that no method always runs first.
            shift = ((condition.seed or 0) + step) % len(METHODS)
            order = METHODS[shift:] + METHODS[:shift]
            maintenance = {}
            for method in order:
                started = perf_counter()
                apply_events(stores[method], events, args.batch_writes)
                maintenance[method] = elapsed_ms(started)
            yield from query(step, "after_change", intent, order, maintenance, len(events))
            yield from query(step, "repeat", intent, order)
            yield from query(step, "unique", unique_intent(intent, step), order)
    finally:
        for store in stores.values():
            store.close()


def measure_memory(condition, threshold):
    """Python heap used by one cold answer, in KiB. Excludes memory owned by SQLite."""
    usage = {}
    with condition.store(":memory:") as store:
        store.load(condition.rows)
        for method in METHODS:
            planner = make_planner(store, method, threshold)
            tracemalloc.start()
            try:
                planner.answer(condition.intent)
                kept, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            usage[method] = {"kept_kib": round(kept / 1024, 1), "peak_kib": round(peak / 1024, 1)}
    return usage


def sequence_key(record):
    return record["seed"], record.get("replicate", 0)


def total_ms(record):
    return record["latency_ms"] + (record["maintenance_ms"] or 0)


def summarize(records):
    cells = defaultdict(list)
    attempts = defaultdict(list)
    for record in records:
        cells[record["condition"], record["phase"], record["method"]].append(record)
        key = sequence_key(record), record["condition"], record["step"], record["phase"]
        attempts[key].append(record)
    for (_, condition, _, phase), group in attempts.items():
        correct = [record for record in group if record["correct"]]
        if correct:
            cells[condition, phase, MINIMUM].append(min(correct, key=total_ms))

    for (condition, phase, method), cell in cells.items():
        latencies = [record["latency_ms"] for record in cell]
        totals = [total_ms(record) for record in cell]
        yield {
            "condition": condition,
            "phase": phase,
            "method": method,
            "attempts": len(cell),
            "p50_ms": round(percentile(latencies, 0.50), 4),
            "p95_ms": round(percentile(latencies, 0.95), 4),
            "with_writes_p50_ms": round(percentile(totals, 0.50), 4),
            "with_writes_p95_ms": round(percentile(totals, 0.95), 4),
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


def add_arguments(parser):
    parser.add_argument("--storage", choices=("memory", "file"), default="memory")
    parser.add_argument(
        "--batch-writes", action="store_true", help="one transaction per step, not per write"
    )
    parser.add_argument("--threshold", type=float, default=0.1, help="adaptive repair threshold")
    parser.add_argument("--verify-oracle", action="store_true", help="slow: check every query")
    parser.add_argument("--output", type=Path, default=Path("runs"))


def run(name, conditions, args, details=None):
    """Replay every condition and return the process exit code."""
    run_id = datetime.now(timezone.utc).strftime(f"{name}-%Y%m%dT%H%M%S%fZ")
    output = args.output / run_id
    output.mkdir(parents=True)
    status = git("status", "--porcelain")
    commit = git("rev-parse", "HEAD")
    parameters = {
        key: value for key, value in vars(args).items() if not isinstance(value, Path)
    }
    manifest = {
        "run_id": run_id,
        "kind": "pilot",
        "commit": commit,
        "uncommitted_changes": None if status is None else bool(status),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "system": platform.system(),
        "machine": platform.machine(),
        "parameters": parameters,
        "details": details,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    records = []
    memory = None
    with tempfile.TemporaryDirectory() as folder, open(
        output / "attempts.jsonl", "w", encoding="utf-8"
    ) as log:
        for condition in conditions:
            for record in run_condition(condition, args, folder):
                records.append(record)
                log.write(json.dumps({"run_id": run_id, "commit": commit} | record) + "\n")
            if memory is None:
                memory = measure_memory(condition, args.threshold)
    (output / "memory.json").write_text(json.dumps(memory, indent=2), encoding="utf-8")

    summary = list(summarize(records))
    with open(output / "summary.csv", "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, summary[0])
        writer.writeheader()
        writer.writerows(summary)
    wrong = sum(not record["correct"] for record in records)
    print(f"{len(records)} attempts, {wrong} incorrect or failed. Results: {output}")
    return 1 if wrong else 0
