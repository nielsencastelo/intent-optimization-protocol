"""E1 pilot on synthetic data: executor cost only, without inference or transport.

Results go to runs/ and are exploratory. See benchmarks/replay.py for the method.
"""
import argparse
import random
from collections import defaultdict
from dataclasses import dataclass

from benchmarks.replay import Condition, add_arguments, run
from iop.store import FlightStore, OrderStore

PILOT_SEEDS = (11, 17, 23)  # other seeds stay reserved for the confirmatory run
INTENT = {
    "version": 1,
    "metric": "completed_spend",
    "destination": "LON",
    "year": 2026,
    "count_gt": 1,
    "limit": 10,
    "freshness": "exact",
}


@dataclass(frozen=True)
class Shape:
    store: type
    intent: dict
    segments: tuple  # the first one is queried and receives 80% of the rows
    group_size: int  # average rows for each group


SHAPES = {
    # Many small groups: a passenger has few flights.
    "flights": Shape(FlightStore, INTENT, ("LON", "PAR", "DUB"), 10),
    # Fewer, larger groups: a product has many orders.
    "orders": Shape(
        OrderStore,
        {
            "version": 1,
            "metric": "paid_revenue",
            "region": "NORTH",
            "year": 2026,
            "count_gt": 1,
            "limit": 10,
            "freshness": "exact",
        },
        ("NORTH", "SOUTH", "EAST"),
        200,
    ),
}


def group_name(index):
    letters = ""
    for _ in range(6):
        index, digit = divmod(index, 26)
        letters = chr(65 + digit) + letters
    return letters


class Workload:
    """Deterministic data and events. Tracks which rows feed the main intent."""

    def __init__(self, rows, distribution, seed, replicate=0, shape=SHAPES["flights"],
                 group_size=None):
        self._segments = shape.segments
        self._rng = random.Random(f"{seed}/{replicate}" if replicate else seed)
        groups = max(1, rows // (group_size or shape.group_size))
        self.rows = []
        self._active = defaultdict(list)  # group -> rows that count for the intent
        for key in range(1, rows + 1):
            position = self._rng.random()
            if distribution == "skewed":
                position **= 3
            row = (
                key,
                group_name(int(position * groups)),
                self._rng.choices(self._segments, (8, 1, 1))[0],
                2026,
                self._rng.randrange(1_000, 100_000),
                self._rng.random() < 0.9,
            )
            self.rows.append(row)
            if row[2] == self._segments[0] and row[5]:
                self._active[row[1]].append(key)
        self._next_id = rows + 1

    def _new_row(self, group, segment):
        row = (
            self._next_id, group, segment, 2026,
            self._rng.randrange(1_000, 100_000), True,
        )
        self._next_id += 1
        return row

    def events(self, fraction):
        """Change that fraction of the active groups. Zero yields one irrelevant write."""
        if fraction == 0:
            return [("insert", self._new_row("Z", self._segments[1]))]
        names = sorted(self._active)
        events = []
        for name in self._rng.sample(names, min(len(names), max(1, round(fraction * len(names))))):
            keys = self._active[name]
            kind = self._rng.choice(("insert", "cancel", "correct_amount"))
            if kind == "insert":
                row = self._new_row(name, self._segments[0])
                keys.append(row[0])
                events.append((kind, row))
            elif kind == "cancel":
                events.append((kind, keys.pop(self._rng.randrange(len(keys)))))
                if not keys:
                    del self._active[name]
            else:
                cents = self._rng.randrange(1_000, 100_000)
                events.append((kind, self._rng.choice(keys), cents))
        return events


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", choices=SHAPES, default="flights")
    parser.add_argument("--group-size", type=int, help="average rows per group")
    parser.add_argument("--rows", type=int, default=10_000)
    parser.add_argument("--steps", type=int, default=20)
    parser.add_argument("--seeds", type=int, nargs="+", choices=PILOT_SEEDS, default=[11])
    parser.add_argument("--fractions", type=float, nargs="*", default=[0, 0.001, 0.01, 0.1, 1])
    parser.add_argument(
        "--sequences", type=int, default=1, help="independent sequences for each seed"
    )
    parser.add_argument(
        "--mixed", action="store_true",
        help="alternate 1%% and 50%% changes: single bursts and long periods",
    )
    parser.add_argument("--distribution", choices=("uniform", "skewed"), default="uniform")
    add_arguments(parser)
    args = parser.parse_args(argv)
    if min(args.rows, args.steps, args.sequences) < 1:
        parser.error("rows, steps and sequences must be positive")
    if args.group_size is not None and args.group_size < 1:
        parser.error("group-size must be positive")
    if not args.fractions and not args.mixed:
        parser.error("choose at least one fraction or --mixed")
    if not all(0 <= fraction <= 1 for fraction in args.fractions):
        parser.error("fractions must be between 0 and 1")
    return args


def burst_fraction(step):
    """One step in five changes half of the groups."""
    return 0.5 if step % 5 == 3 else 0.01


def period_fraction(step):
    """Five calm steps, then five that change half of the groups each."""
    return 0.5 if (step - 1) // 5 % 2 else 0.01


def conditions(args):
    shape = SHAPES[args.domain]
    schedules = {f"{f:g}": [f] * args.steps for f in args.fractions}
    if args.mixed:
        steps = range(1, args.steps + 1)
        schedules["bursts"] = [burst_fraction(step) for step in steps]
        schedules["periods"] = [period_fraction(step) for step in steps]
    for replicate in range(args.sequences):
        for seed in args.seeds:
            for name, fractions in schedules.items():
                workload = Workload(
                    args.rows, args.distribution, seed, replicate, shape, args.group_size
                )
                # Lazy: each batch is drawn after the previous one was replayed.
                batches = map(workload.events, fractions)
                yield Condition(
                    name, seed, workload.rows, batches, shape.intent, replicate, shape.store
                )


def main(argv=None):
    args = parse_args(argv)
    return run("e1", conditions(args), args)


if __name__ == "__main__":
    raise SystemExit(main())
