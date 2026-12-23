"""Choose between full recomputation, a cache hit and group-level repair."""
import heapq
import sqlite3
from dataclasses import dataclass, replace
from time import perf_counter

from iop.cache import Entry, StateCache
from iop.errors import Unauthorized
from iop.executor import full_rows, response
from iop.intent import parse_intent

RULE_VERSION = 1  # bump when the meaning of an intent or of a cached state changes
LOCAL_SCOPE = "local"
POLICIES = ("full", "invalidate", "repair", "adaptive")


@dataclass(frozen=True)
class Trace:
    """Execution metadata, kept out of the contract response."""

    cache_revision: int | None
    # None when the log was not consulted or not usable. Above the threshold it is a lower
    # bound, because reading stops there.
    changed_groups: int | None
    total_groups: int | None  # last known count; the groups may no longer be cached
    decision_ms: float


def _order(row):
    return -row[2], row[0]


def rank(groups, intent):
    eligible = ((g, n, total) for g, (n, total) in groups.items() if n > intent.count_gt)
    return tuple(heapq.nsmallest(intent.limit, eligible, key=_order))


def rerank(groups, intent, old_rows, affected):
    """Same result as rank(groups, intent), usually without scanning every group.

    An unaffected group missing from old_rows is either ineligible or sorts after the last
    old row. So the affected groups and the old rows decide the ranking, as long as they
    still fill it up to that old boundary. Otherwise, scan everything.
    """
    candidates = [row for row in old_rows if row[0] not in affected]
    for group in affected:
        count, total = groups.get(group, (0, 0))
        if count > intent.count_gt:
            candidates.append((group, count, total))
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
    adaptive: repair while affected groups <= repair_threshold * known groups. The
        first change above it rebuilds the groups, betting that it was a single burst. If
        the next one is also above it, recompute only the answer and drop the groups until
        a change is small enough to repair.
        Without a threshold there is no cost estimate, so it never builds groups.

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
        intent = parse_intent(raw_intent, self._store.domain)
        if self._authorize(scope) is not True:
            raise Unauthorized("the scope may not run this intent")

        key = (scope, RULE_VERSION, self._keeps_groups, intent)
        with self._store.snapshot() as snapshot:
            cached = None if self._policy == "full" else self._cache.get(key)
            plan, reason, affected = self._decide(snapshot, intent, cached)
            decision_ms = (perf_counter() - started) * 1000
            if plan == "full":
                known = cached.group_count if cached else None
                entry = replace(
                    self._recompute(snapshot, intent, self._builds_groups(cached, reason), known),
                    after_large_change=reason == "above_threshold",
                )
            elif plan == "repair":
                entry = self._repair(snapshot, intent, cached, affected)
            else:
                entry = replace(cached, revision=snapshot.revision)

        # Publish only after the read transaction has finished successfully.
        if self._policy != "full":
            self._cache.publish(key, entry)
        trace = Trace(
            cache_revision=cached.revision if cached else None,
            changed_groups=None if affected is None else len(affected),
            total_groups=entry.group_count,
            decision_ms=decision_ms,
        )
        return response(snapshot.revision, plan, entry.rows, reason), trace

    def _decide(self, snapshot, intent, cached):
        """Return (plan, fallback reason, affected groups or None)."""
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

        most = None  # affected groups that may still be repaired, when known
        if self._policy == "adaptive" and self._threshold is not None:
            if cached.group_count is not None:
                most = self._threshold * cached.group_count
        try:
            affected = self._affected(snapshot, intent, cached.revision, most)
        except sqlite3.Error:
            return "full", "log_unavailable", None
        if affected is None:
            return "full", "log_incomplete", None
        if not affected:
            return "hit", None, affected  # changes proven irrelevant
        if self._policy == "adaptive":
            if self._threshold is None:
                return "full", "no_estimate", affected
            if most is not None and len(affected) > most:
                return "full", "above_threshold", affected
        if cached.groups is None:
            return "full", "state_missing", affected
        return "repair", None, affected

    def _builds_groups(self, cached, reason):
        """Whether a full recomputation should also prepare a later repair."""
        if not self._keeps_groups:
            return False
        if reason == "above_threshold":
            return not cached.after_large_change
        if self._policy == "adaptive" and self._threshold is None:
            return False
        return not (self._lazy_state and cached is None)

    def _affected(self, snapshot, intent, since, most):
        """Return the affected groups, or None if the log has a gap.

        Stop as soon as there are more than `most`. The answer is then recomputed, so the
        rest of the log, including any gap in it, no longer matters.
        """
        image = (since, intent.segment, intent.period)
        affected = set()
        for (group,) in snapshot.db.execute(self._store.domain.affected_sql, image * 2):
            affected.add(group)
            if most is not None and len(affected) > most:
                return affected
        # Revisions are unique, so an equal count proves there is no gap.
        logged = snapshot.db.execute(
            "SELECT COUNT(*) FROM changes WHERE revision > ? AND revision <= ?",
            (since, snapshot.revision),
        ).fetchone()[0]
        if logged != snapshot.revision - since:
            return None
        return affected

    def _recompute(self, snapshot, intent, with_groups, known_groups):
        if not with_groups:
            rows = tuple(full_rows(snapshot.db, self._store.domain, intent))
            return Entry(snapshot.epoch, snapshot.revision, rows, None, known_groups)
        found = snapshot.db.execute(
            self._store.domain.groups_sql, (intent.segment, intent.period)
        )
        groups = {group: (count, total) for group, count, total in found}
        rows = rank(groups, intent)
        return Entry(snapshot.epoch, snapshot.revision, rows, groups, len(groups))

    def _repair(self, snapshot, intent, cached, affected):
        groups = dict(cached.groups)
        for group in affected:
            count, total = snapshot.db.execute(
                self._store.domain.group_sql, (intent.segment, intent.period, group)
            ).fetchone()
            if count:
                groups[group] = count, total
            else:
                groups.pop(group, None)
        rows = rerank(groups, intent, cached.rows, affected)
        return Entry(snapshot.epoch, snapshot.revision, rows, groups, len(groups))
