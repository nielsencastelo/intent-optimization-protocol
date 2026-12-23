"""Full plan: recompute the whole intent with parameterized SQL."""
from iop.intent import parse_intent

# `completed = 1` must be a literal for SQLite to use the partial index.
FULL_SQL = """
SELECT passenger, COUNT(*), SUM(cents)
FROM flights
WHERE completed = 1 AND destination = ? AND year = ?
GROUP BY passenger
HAVING COUNT(*) > ?
ORDER BY SUM(cents) DESC, passenger ASC
LIMIT ?
"""


def _parameters(intent):
    return intent.destination, intent.year, intent.count_gt, intent.limit


def full_rows(db, intent):
    return db.execute(FULL_SQL, _parameters(intent)).fetchall()


def response(revision, plan, rows, fallback_reason=None):
    return {
        "version": 1,
        "snapshot": revision,
        "plan": plan,
        "rows": [list(row) for row in rows],
        "fallback_reason": fallback_reason,
    }


def execute(store, raw_intent):
    """Validate before touching the database and return the contract response."""
    intent = parse_intent(raw_intent)
    with store.snapshot() as snapshot:
        rows = full_rows(snapshot.db, intent)
    return response(snapshot.revision, "full", rows)


def explain(store, raw_intent):
    """EXPLAIN QUERY PLAN rows for the full query."""
    intent = parse_intent(raw_intent)
    with store.snapshot() as snapshot:
        plan = snapshot.db.execute("EXPLAIN QUERY PLAN " + FULL_SQL, _parameters(intent))
        return [row[3] for row in plan]
