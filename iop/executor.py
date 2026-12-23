"""Full plan: recompute the whole intent with parameterized SQL."""
from iop.intent import parse_intent


def full_rows(db, domain, intent):
    parameters = intent.segment, intent.period, intent.count_gt, intent.limit
    return db.execute(domain.full_sql, parameters).fetchall()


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
    intent = parse_intent(raw_intent, store.domain)
    with store.snapshot() as snapshot:
        rows = full_rows(snapshot.db, store.domain, intent)
    return response(snapshot.revision, "full", rows)


def explain(store, raw_intent):
    """EXPLAIN QUERY PLAN rows for the full query."""
    intent = parse_intent(raw_intent, store.domain)
    parameters = intent.segment, intent.period, intent.count_gt, intent.limit
    with store.snapshot() as snapshot:
        plan = snapshot.db.execute("EXPLAIN QUERY PLAN " + store.domain.full_sql, parameters)
        return [row[3] for row in plan]
