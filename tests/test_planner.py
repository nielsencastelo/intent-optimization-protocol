import random
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from iop.cache import Entry, StateCache
from iop.errors import InvalidIntent, SnapshotUnavailable, Unauthorized
from iop.executor import execute
from iop.intent import parse_intent
from iop.planner import Planner, rank, rerank
from iop.store import FlightStore
from oracle import reference
from tests.test_baseline import FIXTURE, INTENT, StoreCase


class PlannerCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.planner = Planner(self.store, "repair")
        self.planner.answer(INTENT)

    def check(self, plan, reason=None, planner=None, intent=INTENT):
        answer = (planner or self.planner).answer(intent)
        full = execute(self.store, intent)
        self.assertEqual((answer["rows"], answer["snapshot"]), (full["rows"], full["snapshot"]))
        self.assertEqual((answer["plan"], answer["fallback_reason"]), (plan, reason))
        return answer


class PlanTest(PlannerCase):
    def test_scenarios_under_every_policy(self):
        for policy in ("full", "invalidate", "repair", "adaptive"):
            with FlightStore(":memory:") as store:
                store.load(FIXTURE["flights"])
                planner = Planner(store, policy, repair_threshold=0.5)
                for step in FIXTURE["steps"]:
                    if "cancel" in step:
                        store.cancel(step["cancel"])
                    elif "insert" in step:
                        store.insert(step["insert"])
                    elif "update" in step:
                        store.correct_amount(*step["update"])
                    with self.subTest(policy=policy, case=step["case"]):
                        answer = planner.answer(INTENT | step.get("override", {}))
                        self.assertEqual(answer["rows"], step["expected"])
                        self.assertEqual(answer["snapshot"], step["rev"])

    def test_identical_revision_hits(self):
        self.check("hit")

    def test_unchanged_group_enters_ranking(self):
        self.store.cancel(2)
        self.assertEqual(self.check("repair")["rows"], [["B", 2, 1000], ["D", 2, 900]])

    def test_irrelevant_changes_advance_revision(self):
        self.store.cancel(6)
        self.store.correct_amount(7, 1)
        self.assertEqual(self.check("hit")["snapshot"], 2)

    def test_passenger_change_repairs_both_groups(self):
        self.store.replace([3, "D", "LON", 2026, 700, True])
        _, trace = self.planner.answer_with_trace(INTENT)
        self.assertEqual(trace.changed_groups, 2)
        self.check("hit")

    def test_change_leaving_and_entering_the_filter(self):
        self.store.replace([1, "A", "PAR", 2026, 400, True])
        self.check("repair")
        self.store.replace([1, "A", "LON", 2026, 400, True])
        self.check("repair")

    def test_deleting_a_whole_group(self):
        self.store.delete(3)
        self.store.delete(4)
        self.check("repair")

    def test_answers_do_not_expose_cached_state(self):
        self.planner.answer(INTENT)["rows"].clear()
        self.check("hit")


class RerankTest(unittest.TestCase):
    def test_matches_full_ranking(self):
        rng = random.Random(23)
        for case in range(3000):
            intent = parse_intent(
                INTENT | {"count_gt": rng.randrange(3), "limit": rng.randrange(1, 6)}
            )

            def group():
                return rng.randrange(1, 5), rng.randrange(6) * 100

            groups = {name: group() for name in "ABCDEFGH" if rng.random() < 0.8}
            old_rows = rank(groups, intent)
            affected = frozenset(rng.sample("ABCDEFGH", rng.randrange(1, 5)))
            for name in affected:
                groups.pop(name, None)
                if rng.random() < 0.7:
                    groups[name] = group()
            with self.subTest(case=case):
                self.assertEqual(rerank(groups, intent, old_rows, affected), rank(groups, intent))

    def test_scans_only_when_the_boundary_drops(self):
        intent = parse_intent(INTENT | {"limit": 2})
        groups = {"A": (2, 900), "B": (2, 800), "C": (2, 700), "D": (2, 600)}
        old_rows = rank(groups, intent)
        with mock.patch("iop.planner.rank", side_effect=AssertionError("scanned")):
            changed = groups | {"D": (2, 850)}
            self.assertEqual(
                rerank(changed, intent, old_rows, {"D"}), (("A", 2, 900), ("D", 2, 850))
            )
            with self.assertRaisesRegex(AssertionError, "scanned"):
                rerank(groups | {"A": (2, 1)}, intent, old_rows, {"A"})


class LazyStateTest(PlannerCase):
    def test_groups_are_built_after_the_first_relevant_change(self):
        planner = Planner(self.store, "repair", lazy_state=True)
        self.assertIsNone(planner.answer_with_trace(INTENT)[1].total_groups)
        self.check("hit", None, planner)
        self.store.cancel(6)
        self.check("hit", None, planner)
        self.store.cancel(2)
        self.check("full", "state_missing", planner)
        self.store.correct_amount(3, 100)
        self.check("repair", None, planner)


class DropStateTest(PlannerCase):
    def groups_cached(self, planner):
        return next(iter(planner._cache._entries.values())).groups is not None

    def change(self, *flight_ids, cents):
        for flight_id in flight_ids:
            self.store.correct_amount(flight_id, cents)

    def test_single_burst_keeps_groups(self):
        planner = Planner(self.store, "adaptive", 0.25)  # one of the four groups
        planner.answer(INTENT)
        for cents in (10, 20):  # a small change in between resets the count
            self.change(1, 3, cents=cents)
            self.check("full", "above_threshold", planner)
            self.assertTrue(self.groups_cached(planner))
            self.change(1, cents=cents + 1)
            self.check("repair", None, planner)

    def test_repeated_large_changes_drop_groups_until_a_small_one(self):
        planner = Planner(self.store, "adaptive", 0.25)
        planner.answer(INTENT)
        for cents, kept in ((10, True), (11, False), (12, False)):
            self.change(1, 3, cents=cents)
            self.check("full", "above_threshold", planner)
            self.assertEqual(self.groups_cached(planner), kept)
            self.store.cancel(6)  # irrelevant: changes nothing in this decision
            self.check("hit", None, planner)
        self.store.correct_amount(1, 20)
        self.check("full", "state_missing", planner)
        self.assertTrue(self.groups_cached(planner))
        self.store.correct_amount(1, 30)
        self.check("repair", None, planner)

    def test_without_threshold_groups_are_never_built(self):
        planner = Planner(self.store)
        planner.answer(INTENT)
        self.store.cancel(2)
        self.check("full", "no_estimate", planner)
        self.assertFalse(self.groups_cached(planner))


class EarlyStopTest(PlannerCase):
    def test_log_reading_stops_above_the_threshold(self):
        planner = Planner(self.store, "adaptive", 0.25)  # at most one of the four groups
        planner.answer(INTENT)
        for flight_id in (1, 3, 5, 8):
            self.store.correct_amount(flight_id, 10)
        answer, trace = planner.answer_with_trace(INTENT)
        self.assertEqual(answer["fallback_reason"], "above_threshold")
        self.assertEqual(trace.changed_groups, 2)
        self.assertEqual(answer["rows"], execute(self.store, INTENT)["rows"])

    def test_gap_is_still_found_below_the_threshold(self):
        planner = Planner(self.store, "adaptive", 0.25)
        planner.answer(INTENT)
        self.store.cancel(2)
        self.store.correct_amount(1, 10)
        self.store.prune_changes(1)
        self.check("full", "log_incomplete", planner)


class FallbackTest(PlannerCase):
    def test_pruned_log(self):
        self.store.cancel(2)
        self.store.cancel(6)
        self.store.prune_changes(1)
        self.check("full", "log_incomplete")

    def test_untracked_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "flights.db"
            with FlightStore(path) as store, FlightStore(path, track_changes=False) as writer:
                store.load(FIXTURE["flights"])
                planner = Planner(store, "repair")
                planner.answer(INTENT)
                writer.cancel(2)
                answer = planner.answer(INTENT)
                self.assertEqual(answer["fallback_reason"], "log_incomplete")
                self.assertEqual(answer["rows"], [["B", 2, 1000], ["D", 2, 900]])

    def test_unreadable_log(self):
        self.store.cancel(2)
        self.store._db.execute("DROP TABLE changes")
        self.check("full", "log_unavailable")

    def test_threshold(self):
        cases = ((None, "full", "no_estimate"), (0.1, "full", "above_threshold"),
                 (0.25, "repair", None))
        planners = [Planner(self.store, "adaptive", threshold) for threshold, _, _ in cases]
        for planner in planners:
            planner.answer(INTENT)
        self.store.cancel(2)  # one of the four cached groups
        for planner, (threshold, plan, reason) in zip(planners, cases):
            with self.subTest(threshold=threshold):
                self.check(plan, reason, planner)

    def test_invalidate_policy(self):
        planner = Planner(self.store, "invalidate")
        self.check("full", None, planner)
        self.check("hit", None, planner)
        self.store.cancel(6)
        self.check("full", "invalidated", planner)

    def test_initial_load_does_not_match_empty_cache(self):
        with FlightStore(":memory:") as store:
            planner = Planner(store, "repair")
            self.assertEqual(planner.answer(INTENT)["rows"], [])
            store.load(FIXTURE["flights"])
            answer = planner.answer(INTENT)
            self.assertEqual(answer["fallback_reason"], "history_changed")
            self.assertEqual(answer["rows"], [["A", 2, 1000], ["B", 2, 1000]])


class FailureTest(PlannerCase):
    def test_read_failure_never_serves_old_answer(self):
        self.store._db.execute("DROP TABLE state")
        with self.assertRaises(SnapshotUnavailable):
            self.planner.answer(INTENT)

    def test_failure_during_repair_keeps_old_entry(self):
        self.store.cancel(2)
        with mock.patch.object(Planner, "_repair", side_effect=sqlite3.OperationalError):
            with self.assertRaises(SnapshotUnavailable):
                self.planner.answer(INTENT)
        self.check("repair")

    def test_crash_between_write_and_publication(self):
        self.store.cancel(2)
        with mock.patch.object(StateCache, "publish", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.planner.answer(INTENT)
        self.check("repair")

    def test_rolled_back_write_is_not_logged(self):
        self.store._db.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON changes "
            "BEGIN SELECT RAISE(ABORT, 'injected'); END"
        )
        with self.assertRaises(Exception):
            self.store.cancel(2)
        self.check("hit")


class ScopeTest(PlannerCase):
    def test_scopes_are_isolated_and_revalidated(self):
        allowed = {"x", "y"}
        planner = Planner(self.store, "repair", authorize=lambda scope: scope in allowed)
        self.assertEqual(planner.answer(INTENT, "x")["plan"], "full")
        self.assertEqual(planner.answer(INTENT, "y")["plan"], "full")
        self.assertEqual(planner.answer(INTENT, "x")["plan"], "hit")
        allowed.remove("x")
        with self.assertRaises(Unauthorized):
            planner.answer(INTENT, "x")

    def test_scope_cannot_come_from_the_intent(self):
        with self.assertRaises(InvalidIntent):
            self.planner.answer(INTENT | {"scope": "y"})


class CacheTest(PlannerCase):
    def test_older_revision_does_not_overwrite(self):
        cache = StateCache()
        self.assertTrue(cache.publish("k", Entry("e", 2, (), {})))
        self.assertFalse(cache.publish("k", Entry("e", 1, (), {})))
        self.assertEqual(cache.get("k").revision, 2)

    def test_reader_behind_the_cache_recomputes(self):
        cache = StateCache()
        planner = Planner(self.store, "repair", cache=cache)
        planner.answer(INTENT)
        key = next(iter(cache._entries))
        current = cache.get(key)
        cache.publish(key, Entry(current.epoch, 99, (), {}))
        self.check("full", "older_snapshot", planner)
        self.assertEqual(cache.get(key).revision, 99)

    def test_capacity(self):
        cache = StateCache(max_entries=2)
        for key in "abc":
            cache.publish(key, Entry("e", 0, (), {}))
        self.assertIsNone(cache.get("a"))
        self.assertIsNotNone(cache.get("c"))


class PlannerDifferentialTest(unittest.TestCase):
    def test_random_changes_match_the_oracle(self):
        rng = random.Random(17)

        def flight(flight_id):
            return (
                flight_id, rng.choice("ABCDEFGH"), rng.choice(["LON", "PAR"]),
                rng.choice([2025, 2026]), rng.randrange(0, 6) * 100, rng.random() < 0.8,
            )

        records = {i: flight(i) for i in range(1, 41)}
        next_id = 41
        plans = set()
        with FlightStore(":memory:") as store:
            store.load(records.values())
            planners = [Planner(store, "repair"), Planner(store, "adaptive", 0.3),
                        Planner(store, "invalidate"),
                        Planner(store, "repair", lazy_state=True)]
            for step in range(300):
                for _ in range(rng.randrange(0, 4)):
                    kind = rng.choice(["insert", "replace", "cancel", "delete"])
                    key = rng.choice(list(records))
                    if kind == "insert":
                        records[next_id] = flight(next_id)
                        store.insert(records[next_id])
                        next_id += 1
                    elif kind == "replace":
                        records[key] = flight(key)
                        store.replace(records[key])
                    elif kind == "cancel":
                        records[key] = (*records[key][:5], False)
                        store.cancel(key)
                    else:
                        del records[key]
                        store.delete(key)
                intent = INTENT | {"count_gt": rng.randrange(0, 3), "limit": rng.choice([1, 3])}
                expected = reference(records.values(), intent)
                for index, planner in enumerate(planners):
                    with self.subTest(step=step, planner=index):
                        answer = planner.answer(intent)
                        plans.add(answer["plan"])
                        self.assertEqual(answer["rows"], expected)
        self.assertEqual(plans, {"full", "hit", "repair"})


if __name__ == "__main__":
    unittest.main()
