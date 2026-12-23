"""Choose between full recomputation, a cache hit and group-level repair."""
import heapq
import sqlite3
from dataclasses import dataclass
from time import perf_counter

from iop.cache import Entry, StateCache
from iop.errors import Unauthorized
from iop.executor import full_rows, response
from iop.intent import parse_intent

RULE_VERSION = 1  # bump when the meaning of an intent or of a cached state changes
LOCAL_SCOPE = "local"
POLICIES = ("full", "invalidate", "repair", "adaptive")

GROUPS_SQL = """
SELECT passenger, COUNT(*), SUM(cents) FROM flights
WHERE completed = 1 AND destination = ? AND year = ?
GROUP BY passenger
"""
GROUP_SQL = """
SELECT COUNT(*), SUM(cents) FROM flights
WHERE completed = 1 AND destination = ? AND year = ? AND passenger = ?
"""
# Passengers that contributed to the answer before or after any logged change.
AFFECTED_SQL = """
SELECT old_passenger FROM changes
WHERE revision > ? AND old_completed = 1 AND old_destination = ? AND old_year = ?
UNION
SELECT new_passenger FROM changes
WHERE revision > ? AND new_completed = 1 AND new_destination = ? AND new_year = ?
"""


@dataclass(frozen=True)
class Trace:
    """Execution metadata, kept out of the contract response."""

    cache_revision: int | None
    changed_groups: int | None  # None when the log was not consulted or not usable
    total_groups: int | None
    decision_ms: float


def _order(row):
    return -row[2], row[0]


def rank(groups, intent):
    eligible = ((p, n, total) for p, (n, total) in groups.items() if n > intent.count_gt)
    return tuple(heapq.nsmallest(intent.limit, eligible, key=_order))


def rerank(groups, intent, old_rows, affected):
    """Same result as rank(groups, intent), usually without scanning every group.

    An unaffected group missing from old_rows is either ineligible or sorts after the last
    old row. So the affected groups and the old rows decide the ranking, as long as they
    still fill it up to that old boundary. Otherwise, scan everything.
    """
    candidates = [row for row in old_rows if row[0] not in affected]
    for passenger in affected:
        count, total = groups.get(passenger, (0, 0))
        if count > intent.count_gt:
            candidates.append((passenger, count, total))
    candidates.sort(key=_order)
    top = tuple(candidates[: intent.limit])
    if len(old_rows) < intent.limit:
        return top  # old_rows already held every eligible group
    if len(top) == intent.limit and _order(top[-1]) <= _order(old_rows[-1]):
        return top
    return rank(groups, intent)


def allow_local(scope):
    return scope == LOCAL_SCOPE


class Planner:
    """Answer intents under one policy.

    full: always recompute.
    invalidate: reuse visible rows only while the revision is identical.
    repair: repair whenever the log allows it.
    adaptive: repair while affected groups <= repair_threshold * cached groups.
        Without a threshold there is no cost estimate, so it recomputes.

    With lazy_state=True, the first answer of an intent caches only its rows. The groups
    needed for repair are built when the data changes and the intent is asked again.

    `scope` comes from the trusted host, never from the intent. `authorize(scope)` runs
    on every call, before the cache is consulted.
    """

    def __init__(self, store, policy="adaptive", repair_threshold=None, cache=None,
                 authorize=allow_local, lazy_state=False):
        if policy not in POLICIES:
            raise ValueError(f"policy must be one of {POLICIES}")
        if repair_threshold is not None and not 0 <= repair_threshold <= 1:
            raise ValueError("repair_threshold must be between 0 and 1")
        self._store = store
        self._policy = policy
        self._threshold = repair_threshold
        self._cache = StateCache() if cache is None else cache
        self._authorize = authorize
        self._keeps_groups = policy in ("repair", "adaptive")
        self._lazy_state = lazy_state

    def answer(self, raw_intent, scope=LOCAL_SCOPE):
        return self.answer_with_trace(raw_intent, scope)[0]

    def answer_with_trace(self, raw_intent, scope=LOCAL_SCOPE):
        started = perf_counter()
        intent = parse_intent(raw_intent)
        if self._authorize(scope) is not True:
            raise Unauthorized("the scope may not run this intent")

        key = (scope, RULE_VERSION, self._keeps_groups, intent)
        with self._store.snapshot() as snapshot:
            cached = None if self._policy == "full" else self._cache.get(key)
            plan, reason, affected = self._decide(snapshot, intent, cached)
            decision_ms = (perf_counter() - started) * 1000
            if plan == "full":
                with_groups = self._keeps_groups and not (self._lazy_state and cached is None)
                entry = self._recompute(snapshot, intent, with_groups)
            elif plan == "repair":
                entry = self._repair(snapshot, intent, cached, affected)
            else:
                entry = Entry(snapshot.epoch, snapshot.revision, cached.rows, cached.groups)

        # Publish only after the read transaction has finished successfully.
        if self._policy != "full":
            self._cache.publish(key, entry)
        trace = Trace(
            cache_revision=cached.revision if cached else None,
            changed_groups=None if affected is None else len(affected),
            total_groups=None if entry.groups is None else len(entry.groups),
            decision_ms=decision_ms,
        )
        return response(snapshot.revision, plan, entry.rows, reason), trace

    def _decide(self, snapshot, intent, cached):
        """Return (plan, fallback reason, affected passengers or None)."""
        if cached is None:
            return "full", None, None
        if cached.epoch != snapshot.epoch:
            return "full", "history_changed", None
        if cached.revision == snapshot.revision:
            return "hit", None, frozenset()
        if cached.revision > snapshot.revision:
            return "full", "older_snapshot", None
        if not self._keeps_groups:
            return "full", "invalidated", None

        try:
            affected = self._affected(snapshot, intent, cached.revision)
        except sqlite3.Error:
            return "full", "log_unavailable", None
        if affected is None:
            return "full", "log_incomplete", None
        if not affected:
            return "hit", None, affected  # changes proven irrelevant
        if cached.groups is None:
            return "full", "state_missing", affected
        if self._policy == "adaptive":
            if self._threshold is None:
                return "full", "no_estimate", affected
            if len(affected) > self._threshold * len(cached.groups):
                return "full", "above_threshold", affected
        return "repair", None, affected

    @staticmethod
    def _affected(snapshot, intent, since):
        # Revisions are unique, so an equal count proves there is no gap.
        logged = snapshot.db.execute(
            "SELECT COUNT(*) FROM changes WHERE revision > ? AND revision <= ?",
            (since, snapshot.revision),
        ).fetchone()[0]
        if logged != snapshot.revision - since:
            return None
        image = (since, intent.destination, intent.year)
        return frozenset(row[0] for row in snapshot.db.execute(AFFECTED_SQL, image * 2))

    @staticmethod
    def _recompute(snapshot, intent, with_groups):
        if not with_groups:
            rows = tuple(full_rows(snapshot.db, intent))
            return Entry(snapshot.epoch, snapshot.revision, rows, None)
        found = snapshot.db.execute(GROUPS_SQL, (intent.destination, intent.year))
        groups = {passenger: (count, total) for passenger, count, total in found}
        return Entry(snapshot.epoch, snapshot.revision, rank(groups, intent), groups)

    @staticmethod
    def _repair(snapshot, intent, cached, affected):
        groups = dict(cached.groups)
        for passenger in affected:
            count, total = snapshot.db.execute(
                GROUP_SQL, (intent.destination, intent.year, passenger)
            ).fetchone()
            if count:
                groups[passenger] = count, total
            else:
                groups.pop(passenger, None)
        rows = rerank(groups, intent, cached.rows, affected)
        return Entry(snapshot.epoch, snapshot.revision, rows, groups)
