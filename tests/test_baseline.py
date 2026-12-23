import json
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

from iop.errors import (
    BatchFailed,
    DuplicateRecord,
    RecordNotFound,
    InvalidRecord,
    InvalidIntent,
    SnapshotUnavailable,
)
from iop.executor import execute, explain
from iop.intent import parse_intent
from iop.store import FlightStore
from oracle import reference  # independent reference: allowed in tests only

FIXTURE = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "scenarios.json").read_text(encoding="utf-8")
)
INTENT = FIXTURE["intent"]


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.store = FlightStore(":memory:")
        self.addCleanup(self.store.close)
        self.store.load(FIXTURE["flights"])


class ScenarioTest(StoreCase):
    def test_scenarios_in_sequence(self):
        records = {row[0]: list(row) for row in FIXTURE["flights"]}
        for step in FIXTURE["steps"]:
            with self.subTest(step["case"]):
                if "cancel" in step:
                    self.store.cancel(step["cancel"])
                    records[step["cancel"]][5] = False
                elif "insert" in step:
                    self.store.insert(step["insert"])
                    records[step["insert"][0]] = list(step["insert"])
                elif "update" in step:
                    self.store.correct_amount(*step["update"])
                    records[step["update"][0]][4] = step["update"][1]
                query = INTENT | step.get("override", {})
                self.assertEqual(
                    execute(self.store, query),
                    {
                        "version": 1,
                        "snapshot": step["rev"],
                        "plan": "full",
                        "rows": step["expected"],
                        "fallback_reason": None,
                    },
                )
                self.assertEqual(reference(records.values(), query), step["expected"])


class DifferentialTest(unittest.TestCase):
    def test_one_hundred_random_changes(self):
        rng = random.Random(11)

        def flight(flight_id):
            return [
                flight_id,
                rng.choice("ABCDEFGH"),
                rng.choice(["LON", "PAR", "DUB"]),
                rng.choice([2025, 2026]),
                rng.randrange(0, 6) * 100,  # few values, to provoke ties
                rng.random() < 0.8,
            ]

        records = {i: flight(i) for i in range(1, 81)}
        with FlightStore(":memory:") as store:
            store.load(records.values())
            for revision in range(1, 101):
                kind = rng.choice(["insert", "cancel", "update"])
                if kind == "insert":
                    row = flight(len(records) + 1)
                    store.insert(row)
                    records[row[0]] = row
                else:
                    key = rng.choice(list(records))
                    if kind == "cancel":
                        store.cancel(key)
                        records[key][5] = False
                    else:
                        cents = rng.randrange(0, 6) * 100
                        store.correct_amount(key, cents)
                        records[key][4] = cents
                for destination in ("LON", "PAR", "DUB"):
                    query = INTENT | {
                        "destination": destination,
                        "year": rng.choice([2025, 2026]),
                        "count_gt": rng.randrange(0, 4),
                        "limit": rng.randrange(1, 9),
                    }
                    with self.subTest(revision=revision, kind=kind, query=query):
                        answer = execute(store, query)
                        self.assertEqual(answer["snapshot"], revision)
                        self.assertEqual(answer["rows"], reference(records.values(), query))


class InvalidIntentTest(StoreCase):
    def assert_invalid(self, raw):
        with self.assertRaises(InvalidIntent) as caught:
            execute(self.store, raw)
        self.assertEqual(caught.exception.code, "invalid_intent")

    def test_fields(self):
        for extra in ("sql", "snapshot", "scope", 1):
            with self.subTest(extra=extra):
                self.assert_invalid(INTENT | {extra: "x"})
        for name in INTENT:
            with self.subTest(missing=name):
                self.assert_invalid({k: v for k, v in INTENT.items() if k != name})
        for raw in (None, [], "x"):
            with self.subTest(raw=raw):
                self.assert_invalid(raw)

    def test_values(self):
        cases = {
            "version": [0, 2, True, 1.0, "1"],
            "metric": ["count", None, []],
            "destination": ["NYC", "lon", None, []],
            "year": [1999, 2101, True, 2026.0, "2026"],
            "count_gt": [-1, 1_000_001, True, False, 1.0, None],
            "limit": [0, 101, True, 1.0, None],
            "freshness": ["stale", None],
        }
        for name, values in cases.items():
            for value in values:
                with self.subTest(field=name, value=value):
                    self.assert_invalid(INTENT | {name: value})

    def test_compact_intent(self):
        """Contract v0.2 leaves out the constants. Both forms mean the same."""
        compact = {name: INTENT[name] for name in ("destination", "year", "count_gt", "limit")}
        self.assertEqual(parse_intent(compact), parse_intent(INTENT))
        for extra in ("version", "metric", "freshness", "sql"):
            with self.subTest(extra=extra):  # some constants are not enough
                self.assert_invalid(compact | {extra: INTENT.get(extra)})
        for name in compact:
            with self.subTest(missing=name):
                self.assert_invalid({k: v for k, v in compact.items() if k != name})
        self.assert_invalid(compact | {"limit": True})
        self.assert_invalid({})
        self.assertNotIn("version", compact)  # the caller's object is not changed

    def test_inclusive_limits(self):
        for name, values in {
            "year": [2000, 2100],
            "count_gt": [0, 1_000_000],
            "limit": [1, 100],
        }.items():
            for value in values:
                with self.subTest(field=name, value=value):
                    execute(self.store, INTENT | {name: value})


class TransactionTest(StoreCase):
    def assert_unchanged_by(self, error, action):
        before = execute(self.store, INTENT)
        with self.assertRaises(error):
            action()
        self.assertEqual(execute(self.store, INTENT), before)

    def test_rejected_writes_keep_state(self):
        self.assert_unchanged_by(
            DuplicateRecord, lambda: self.store.insert([1, "Z", "LON", 2026, 1, True])
        )
        self.assert_unchanged_by(RecordNotFound, lambda: self.store.cancel(999))
        self.assert_unchanged_by(RecordNotFound, lambda: self.store.correct_amount(999, 1))
        self.assert_unchanged_by(InvalidRecord, lambda: self.store.correct_amount(1, -1))
        for row in (
            [20, "z", "LON", 2026, 1, True],
            [20, "Z", "NYC", 2026, 1, True],
            [20, "Z", "LON", 2026, True, True],
            [20, "Z", "LON", 2026, 1, 1],
            [20, "Z", "LON", 2026, 1],
        ):
            with self.subTest(row=row):
                self.assert_unchanged_by(InvalidRecord, lambda: self.store.insert(row))

    def test_failure_on_revision_rolls_back_data(self):
        # Failure injected after the flight changes and before the commit.
        self.store._db.execute(
            "CREATE TRIGGER fail BEFORE UPDATE ON state "
            "BEGIN SELECT RAISE(ABORT, 'injected'); END"
        )
        self.assert_unchanged_by(sqlite3.IntegrityError, lambda: self.store.cancel(2))

    def test_duplicate_in_load_rolls_back_everything(self):
        row = [1, "A", "LON", 2026, 1, True]
        with FlightStore(":memory:") as store:
            with self.assertRaises(DuplicateRecord):
                store.load([row, row])
            store.load([row])

    def test_load_requires_empty_store(self):
        self.assert_unchanged_by(ValueError, lambda: self.store.load([]))

    def test_read_failure_is_explicit(self):
        self.store._db.execute("DROP TABLE flights")
        with self.assertRaises(SnapshotUnavailable):
            execute(self.store, INTENT)


class BatchTest(StoreCase):
    def logged(self):
        with self.store.snapshot() as snapshot:
            found = snapshot.db.execute("SELECT revision FROM changes ORDER BY revision")
            return [row[0] for row in found]

    def test_each_write_keeps_its_revision(self):
        with self.store.batch():
            self.store.cancel(2)
            self.store.insert([10, "C", "LON", 2026, 50, True])
        self.assertEqual(self.logged(), [1, 2])
        self.assertEqual(
            execute(self.store, INTENT)["rows"], [["C", 2, 1350], ["B", 2, 1000]]
        )

    def test_failure_discards_everything(self):
        before = execute(self.store, INTENT)
        with self.assertRaises(RecordNotFound):
            with self.store.batch():
                self.store.cancel(2)
                self.store.cancel(999)
        with self.assertRaises(BatchFailed):
            with self.store.batch():
                self.store.cancel(2)
                with self.assertRaises(RecordNotFound):
                    self.store.cancel(999)
        self.assertEqual(execute(self.store, INTENT), before)
        self.assertEqual(self.logged(), [])
        self.store.cancel(2)  # later writes still work
        self.assertEqual(self.logged(), [1])

    def test_no_snapshot_or_nesting_inside(self):
        with self.store.batch():
            with self.assertRaises(SnapshotUnavailable):
                execute(self.store, INTENT)
            with self.assertRaises(ValueError):
                with self.store.batch():
                    pass
            self.store.cancel(2)
        self.assertEqual(self.logged(), [1])


class SnapshotTest(unittest.TestCase):
    def test_open_snapshot_ignores_later_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "flights.db"
            with FlightStore(path) as writer, FlightStore(path) as reader:
                writer.load(FIXTURE["flights"])
                sql = "SELECT completed FROM flights WHERE flight_id = 2"
                with reader.snapshot() as (db, revision, _):
                    writer.cancel(2)
                    self.assertEqual(revision, 0)
                    self.assertEqual(db.execute(sql).fetchone(), (1,))
                answer = execute(reader, INTENT)
                self.assertEqual(answer["snapshot"], 1)
                self.assertEqual(answer["rows"], [["B", 2, 1000], ["D", 2, 900]])


class QueryPlanTest(StoreCase):
    def test_full_uses_covering_index(self):
        plan = "\n".join(explain(self.store, INTENT))
        self.assertIn("COVERING INDEX flights_completed_spend", plan)


if __name__ == "__main__":
    unittest.main()
