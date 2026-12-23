"""Cost of the local MCP transport: the same answers in process and over stdio.

Both sides read the same database file. Tool results over MCP include JSON encoding, the
pipe and the client's parsing, but no language model.
"""
import argparse
import json
import platform
import sqlite3
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from benchmarks.e1 import INTENT, PILOT_SEEDS, Workload
from benchmarks.replay import elapsed_ms, percentile
from iop.executor import execute
from iop.mcp_client import StdioClient
from iop.planner import Planner
from iop.store import FlightStore

ROOT = Path(__file__).parents[1]


def measure(rows, calls, seed):
    """Return ({(plan, side): latencies in ms}, bytes sent and received per call)."""
    latencies = defaultdict(list)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "flights.db"
        with FlightStore(path) as store:
            store.load(Workload(rows, "uniform", seed).rows)
            planner = Planner(store)
            command = [sys.executable, "-m", "iop.mcp_server", "--db", str(path)]
            with StdioClient(command, cwd=ROOT) as client:

                def remote(tool):
                    result = client.call_tool(tool, INTENT)
                    if result["isError"]:
                        raise RuntimeError(result["content"])
                    return result["structuredContent"]

                sides = {
                    ("hit", "in process"): lambda: planner.answer(INTENT),
                    ("hit", "mcp"): lambda: remote("iop_query"),
                    ("full", "in process"): lambda: execute(store, INTENT),
                    ("full", "mcp"): lambda: remote("iop_query_full"),
                }
                for ask in sides.values():  # warm up, so that later queries hit
                    ask()
                sent, received = client.bytes_sent, client.bytes_received
                names = list(sides)
                for call in range(calls):
                    shift = call % len(names)
                    answers = []
                    for name in names[shift:] + names[:shift]:
                        started = perf_counter()
                        answer = sides[name]()
                        latencies[name].append(elapsed_ms(started))
                        if answer["plan"] != name[0]:
                            raise AssertionError(f"expected {name[0]}, got {answer['plan']}")
                        answers.append(answer["rows"])
                    if any(answer != answers[0] for answer in answers):
                        raise AssertionError("the two sides disagree")
                per_call = {
                    "sent": (client.bytes_sent - sent) / (2 * calls),
                    "received": (client.bytes_received - received) / (2 * calls),
                }
    return latencies, per_call


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--calls", type=int, default=300)
    parser.add_argument("--seed", type=int, choices=PILOT_SEEDS, default=11)
    parser.add_argument("--output", type=Path, default=Path("runs"))
    args = parser.parse_args(argv)
    if min(args.rows, args.calls) < 1:
        parser.error("rows and calls must be positive")

    latencies, per_call = measure(args.rows, args.calls, args.seed)
    run_id = datetime.now(timezone.utc).strftime("transport-%Y%m%dT%H%M%S%fZ")
    args.output.mkdir(parents=True, exist_ok=True)
    result = {
        "run_id": run_id, "kind": "pilot", "rows": args.rows, "calls": args.calls,
        "seed": args.seed, "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version, "system": platform.system(),
        "bytes_per_call": per_call,
        "latency_ms": {" / ".join(name): values for name, values in latencies.items()},
    }
    (args.output / f"{run_id}.json").write_text(json.dumps(result), encoding="utf-8")
    print("| Plan | Side | P50 ms | P95 ms |\n|---|---|---|---|")
    for (plan, side), values in latencies.items():
        print(f"| {plan} | {side} | {percentile(values, 0.5):.3f} | {percentile(values, 0.95):.3f} |")
    print(f"Bytes per call: {per_call['sent']:.0f} sent, {per_call['received']:.0f} received")


if __name__ == "__main__":
    main()
