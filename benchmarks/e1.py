"""E1 pilot on synthetic data: executor cost only, without inference or transport.

Results go to runs/ and are exploratory. See benchmarks/replay.py for the method.
"""
import argparse
import random
from collections import defaultdict

from benchmarks.replay import Condition, add_arguments, run

PILOT_SEEDS = (11, 17, 23)  # other seeds stay reserved for the confirmatory run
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


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10_000)
    parser.add_argument("--steps", type=int, default=20)
    parser.add_argument("--seeds", type=int, nargs="+", choices=PILOT_SEEDS, default=[11])
    parser.add_argument("--fractions", type=float, nargs="+", default=[0, 0.001, 0.01, 0.1, 1])
    parser.add_argument("--distribution", choices=("uniform", "skewed"), default="uniform")
    add_arguments(parser)
    args = parser.parse_args(argv)
    if args.rows < 1 or args.steps < 1:
        parser.error("rows and steps must be positive")
    if not all(0 <= fraction <= 1 for fraction in args.fractions):
        parser.error("fractions must be between 0 and 1")
    return args


def conditions(args):
    for seed in args.seeds:
        for fraction in args.fractions:
            workload = Workload(args.rows, args.distribution, seed)
            # Lazy: each batch is drawn after the previous one was replayed.
            batches = (workload.events(fraction) for _ in range(args.steps))
            yield Condition(f"{fraction:g}", seed, workload.flights, batches, INTENT)


def main(argv=None):
    args = parse_args(argv)
    return run("e1", conditions(args), args)


if __name__ == "__main__":
    raise SystemExit(main())
