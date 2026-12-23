"""The second domain must follow the same contract as flights."""
import contextlib
import io
import random
import tempfile
import unittest
from pathlib import Path

from benchmarks.e1 import SHAPES, main
from benchmarks.replay import oracle_query
from iop.domain import ORDERS
from iop.errors import InvalidIntent, InvalidRecord
from iop.executor import execute, explain
from iop.mcp_server import Server, tools
from iop.planner import Planner
from iop.store import FlightStore, OrderStore
from oracle import reference
from tests.test_baseline import INTENT as FLIGHT_INTENT

INTENT = SHAPES["orders"].intent
ROWS = [
    (1, "PEN", "NORTH", 2026, 400, True),
    (2, "PEN", "NORTH", 2026, 600, True),
    (3, "CUP", "NORTH", 2026, 500, True),
    (4, "CUP", "NORTH", 2026, 300, True),
    (5, "BAG", "SOUTH", 2026, 900, True),
]


class OrdersTest(unittest.TestCase):
    def setUp(self):
        self.store = OrderStore(":memory:")
        self.addCleanup(self.store.close)
        self.store.load(ROWS)

    def test_repair(self):
        planner = Planner(self.store, "repair")
        self.assertEqual(planner.answer(INTENT)["rows"], [["PEN", 2, 1000], ["CUP", 2, 800]])
        self.store.correct_amount(3, 900)
        answer = planner.answer(INTENT)
        self.assertEqual(answer["plan"], "repair")
        self.assertEqual(answer["rows"], [["CUP", 2, 1200], ["PEN", 2, 1000]])

    def test_covering_index(self):
        self.assertIn(f"COVERING INDEX {ORDERS.index}", "\n".join(explain(self.store, INTENT)))

    def test_domains_do_not_mix(self):
        with self.assertRaises(InvalidIntent):
            execute(self.store, FLIGHT_INTENT)
        with self.assertRaises(InvalidRecord):
            self.store.insert((9, "PEN", "LON", 2026, 1, True))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data.db"
            FlightStore(path).close()
            with self.assertRaisesRegex(ValueError, "another domain"):
                OrderStore(path)
            with FlightStore(path) as store:  # the failed attempt left nothing behind
                names = store._db.execute("SELECT name FROM sqlite_master").fetchall()
            self.assertNotIn(("orders",), names)

    def test_mcp_schema_and_call(self):
        schema = tools(ORDERS)[0]["inputSchema"]
        fields = {"region", "year", "count_gt", "limit"}
        self.assertEqual(set(schema["properties"]), fields)
        server = Server(self.store, Planner(self.store))
        for intent in (INTENT, {name: INTENT[name] for name in fields}):
            result = server._call("iop_query", intent)
            self.assertEqual(result["structuredContent"]["rows"][0], ["PEN", 2, 1000])

    def test_random_changes_match_the_oracle(self):
        rng = random.Random(23)

        def order(key):
            return (key, rng.choice("ABCDEF"), rng.choice(["NORTH", "SOUTH"]), 2026,
                    rng.randrange(6) * 100, rng.random() < 0.8)

        records = {key: order(key) for key in range(1, 61)}
        plans = set()
        with OrderStore(":memory:") as store:
            store.load(records.values())
            planners = [Planner(store, "repair"), Planner(store, "adaptive", 0.3)]
            for step in range(150):
                for key in rng.sample(sorted(records), rng.randrange(4)):
                    records[key] = order(key)
                    store.replace(records[key])
                expected = reference(records.values(), oracle_query(ORDERS, INTENT))
                for planner in planners:
                    with self.subTest(step=step):
                        answer = planner.answer(INTENT)
                        plans.add(answer["plan"])
                        self.assertEqual(answer["rows"], expected)
        self.assertEqual(plans, {"full", "hit", "repair"})

    def test_benchmark(self):
        with tempfile.TemporaryDirectory() as folder:
            with contextlib.redirect_stdout(io.StringIO()):
                code = main(["--domain", "orders", "--group-size", "20", "--rows", "400",
                             "--steps", "2", "--fractions", "0", "0.2", "--verify-oracle",
                             "--output", folder])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
