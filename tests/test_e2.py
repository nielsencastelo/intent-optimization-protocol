import tempfile
import unittest
from pathlib import Path

from benchmarks import e2, sandbox
from benchmarks.e1 import Workload
from benchmarks.e2_server import MAX_ROWS, ReadOnlySql
from iop.store import FlightStore

SQL = (
    "SELECT passenger, COUNT(*), SUM(cents) FROM flights WHERE completed = 1 "
    "AND destination = '{destination}' AND year = {year} GROUP BY passenger "
    "HAVING COUNT(*) > {count_gt} ORDER BY SUM(cents) DESC, passenger LIMIT {limit}"
)


class ReadOnlySqlTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "flights.db"
        with FlightStore(self.path) as store:
            store.load(Workload(2_000, "uniform", 11).rows)
        self.sql = ReadOnlySql(self.path, seconds=0.2)
        self.addCleanup(self.sql.close)

    def test_select_works(self):
        self.assertEqual(self.sql.run("SELECT COUNT(*) FROM flights"), [[2_000]])

    def test_everything_else_is_refused(self):
        for query in (
            "DELETE FROM flights",
            "DROP TABLE flights",
            "CREATE TABLE x (y)",
            "PRAGMA journal_mode = DELETE",
            "ATTACH DATABASE 'other.db' AS other",
            "SELECT load_extension('x')",
            "SELECT 1; SELECT 2",
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT i FROM n",
        ):
            with self.subTest(query), self.assertRaises(e2.sqlite3.Error):
                self.sql.run(query)

    def test_time_and_rows_are_bounded(self):
        with self.assertRaises(e2.sqlite3.OperationalError):
            self.sql.run("SELECT COUNT(*) FROM flights a, flights b, flights c")
        with self.assertRaisesRegex(ValueError, str(MAX_ROWS)):
            self.sql.run("SELECT * FROM flights")


class SequenceTest(unittest.TestCase):
    def test_mix_and_reproducibility(self):
        def plan():
            return e2.plan_sequence(Workload(1_000, "uniform", 11), 10, 0.01, 11, 0)

        phases = [step[0] for step in plan()]
        self.assertEqual(plan(), plan())
        self.assertEqual(phases[0], "new")
        self.assertEqual(
            {phase: phases.count(phase) for phase in phases},
            {"new": 2, "repeat": 4, "after_change": 4},
        )

    def test_repeats_keep_the_intent_and_only_changes_write(self):
        previous = None
        for phase, events, intent, _ in e2.plan_sequence(
            Workload(1_000, "uniform", 17), 30, 0.01, 17, 1
        ):
            self.assertEqual(bool(events), phase == "after_change")
            if phase == "repeat":
                self.assertEqual(intent, previous)
            previous = intent


class FakeModel:
    """Answers with scripted tool arguments. `script(step)` may return None for no call."""

    def __init__(self, script):
        self._script = script
        self.step = 0
        self.seen = []

    def chat(self, messages, tools, limit=512):
        reply = {"role": "assistant", "content": ""}
        if limit > 1:
            self.step += 1
            self.seen.append(messages[-1])
            arguments = self._script(self.step)
            if arguments is not None:
                name = tools[0]["function"]["name"]
                reply["tool_calls"] = [{"function": {"name": name, "arguments": arguments}}]
        return {"message": reply, "prompt_eval_count": 10, "eval_count": 5}


class ReplayTest(unittest.TestCase):
    def setUp(self):
        workload = Workload(1_000, "uniform", 11)
        rows = list(workload.rows)
        self.plan = e2.plan_sequence(workload, 5, 0.05, 11, 0)
        self.base = FlightStore(":memory:")
        self.addCleanup(self.base.close)
        self.base.load(rows)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def replay(self, method, script, truths=None, box=None):
        model = FakeModel(script)
        truths = [] if truths is None else truths
        records = list(
            e2.run_method(method, self.plan, self.base, self.folder, model, box, 0.5, truths)
        )
        return records, model

    def intent(self, step):
        return self.plan[step - 1][2]

    def test_correct_answers_from_intent_and_sql(self):
        truths = []
        by_intent, _ = self.replay("iop", self.intent, truths)
        by_sql, _ = self.replay(
            "sql", lambda step: {"query": SQL.format(**self.intent(step))}, truths
        )
        self.assertTrue(all(record["correct"] for record in by_intent + by_sql))
        self.assertEqual(
            {(record["phase"], record["plan"]) for record in by_intent},
            {("new", "full"), ("repeat", "hit"), ("after_change", "repair")},
        )

    def test_compact_intent(self):
        varying = ("destination", "year", "count_gt", "limit")
        records, _ = self.replay(
            "iop_compact", lambda step: {name: self.intent(step)[name] for name in varying}
        )
        self.assertTrue(all(record["correct"] for record in records))
        records, _ = self.replay("iop_compact", lambda turn: e2.INTENT)  # no constants accepted
        self.assertTrue(all("invalid_intent" in record["error"] for record in records))

    def test_compact_full_always_recomputes(self):
        fields = ("destination", "year", "count_gt", "limit")
        records, _ = self.replay(
            "compact_full", lambda step: {name: self.intent(step)[name] for name in fields}
        )
        self.assertTrue(all(record["correct"] for record in records))
        self.assertEqual({record["plan"] for record in records}, {"full"})

    def test_a_wrong_intent_is_a_silent_error(self):
        records, _ = self.replay("iop", lambda step: self.intent(step) | {"limit": 1})
        self.assertTrue(all(record["silent_error"] for record in records))
        self.assertFalse(any(record["correct"] for record in records))

    def test_errors_go_back_to_the_model_and_count(self):
        script = lambda turn: None if turn % 2 else self.intent((turn + 1) // 2)
        records, model = self.replay("iop", script)
        self.assertTrue(all(record["correct"] for record in records))
        self.assertEqual({record["attempts"] for record in records}, {2})
        self.assertEqual({record["output_tokens"] for record in records}, {10})
        self.assertIn("call the tool", model.seen[1]["content"])

    def test_attempts_are_limited(self):
        records, _ = self.replay("sql", lambda turn: {"query": "SELECT 1"})
        self.assertEqual({record["attempts"] for record in records}, {e2.MAX_ATTEMPTS})
        self.assertFalse(any(r["correct"] or r["silent_error"] for r in records))
        self.assertIn("rows must be", records[0]["error"])

    @unittest.skipUnless(sandbox.available(), "needs Docker and the sandbox image")
    def test_code_conditions(self):
        with sandbox.Sandbox() as box:
            by_sql, _ = self.replay(
                "code_sql",
                lambda step: {
                    "code": f'answer = sql_query("""{SQL.format(**self.intent(step))}""")'
                },
                box=box,
            )
            by_iop, _ = self.replay(
                "code_iop",
                lambda step: {"code": f"answer = iop_query(**{self.intent(step)!r})"},
                box=box,
            )
        self.assertTrue(all(record["correct"] for record in by_sql + by_iop))


@unittest.skipUnless(sandbox.available(), "needs Docker and the sandbox image")
class SandboxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.box = sandbox.Sandbox(seconds=1)
        cls.addClassCleanup(cls.box.close)

    def run_code(self, code, **tools):
        return self.box.run(code, tools)

    def assert_fails(self, code, pattern=""):
        with self.assertRaisesRegex(sandbox.SandboxError, pattern):
            self.run_code(code)
        self.assertEqual(self.run_code("answer = 1"), 1)  # still usable

    def test_tools_and_their_errors(self):
        self.assertEqual(self.run_code("answer = double(4)", double=lambda x: 2 * x), 8)
        code = "try:\n    boom()\nexcept RuntimeError as e:\n    answer = str(e)"

        def boom():
            raise ValueError("no")

        self.assertEqual(self.run_code(code, boom=boom), "no")

    def test_last_expression_is_the_answer(self):
        self.assertEqual(self.run_code("x = 2\nx + 1"), 3)
        self.assertEqual(self.run_code("answer = 5\nprint"), 5)
        self.assert_fails("x = 2", "did not set answer")

    def test_only_offered_tools_can_be_called(self):
        self.assert_fails("double(4)", "NameError")

    def test_no_network(self):
        self.assert_fails(
            "import socket\nsocket.create_connection(('1.1.1.1', 53), 0.5)\nanswer = 1", "OSError"
        )

    def test_no_writable_files(self):
        for path in ("/tmp/x", "/dev/shm/x", "/var/tmp/x", "/x"):
            with self.subTest(path):
                self.assert_fails(f"open({path!r}, 'w')\nanswer = 1", "Error")

    def test_no_host_files_and_no_privileges(self):
        code = "import os\nanswer = [os.getuid(), os.path.exists('/mnt/d'), os.listdir('/home')]"
        self.assertEqual(self.run_code(code), [65534, False, []])
        self.assert_fails("import os\nos.setuid(0)\nanswer = 1", "PermissionError")

    def test_time_memory_and_processes_are_bounded(self):
        self.assert_fails("while True: pass", "time limit")
        self.assert_fails("x = bytearray(10**9)\nanswer = 1")
        self.assert_fails("import os\nfor _ in range(100):\n    if os.fork() == 0:\n"
                          "        import time; time.sleep(9)\nanswer = 1", "BlockingIOError")

    def test_state_does_not_leak_between_programs(self):
        self.run_code("import builtins\nbuiltins.leak = 1\nanswer = 1")
        self.assert_fails("answer = leak", "NameError")


if __name__ == "__main__":
    unittest.main()
