# Experimental contract v0.2

Scope: read-only queries, one process, local SQLite and synthetic data from a single domain. The unit of consistency is the snapshot opened at the start of the query. Later writes appear in the next query. The concurrency test must distinguish these two moments.

This document describes the target. See the [roadmap](../README.md#roadmap) for what is implemented.

## Domains

This version describes flights. The code also supports synthetic orders, with the same rules and different names: `paid_revenue` ranks each `product` by paid orders, filtered by `region` (`NORTH`, `SOUTH`, `EAST` or `WEST`) and `year`.

## Input

```json
{"destination":"LON","year":2026,"count_gt":1,"limit":2}
```

Require every field and reject extra fields.

| Field | Accepted values |
|---|---|
| `destination` | `LON`, `PAR` or `DUB` |
| `year` | integer from 2000 to 2100 |
| `count_gt` | integer from 0 to 1000000 |
| `limit` | integer from 1 to 100 |

Answers are always exact, and each domain has a single metric, so neither is part of the input.

### Contract v0.1

The longer v0.1 form is still accepted, as in `fixtures/scenarios.json`. It adds three constants: `version` (the integer 1), `metric` (`completed_spend`) and `freshness` (`exact`). An intent with any of them must have all of them. Both forms mean the same and share cached state. Version 0.2 dropped the constants because writing them made a model slower than writing SQL ([D08](iop/discovery/D08-end-to-end-local-model.md)).

Reject booleans as integers. The client cannot supply SQL, functions, a database path, a revision or an authorization scope.

Each flight is a single record with a unique identifier, an uppercase ASCII passenger, a destination, a UTC departure year, a non-negative price in cents of a single currency and a completion flag. Count completed flights only. Group by passenger. Apply a count strictly greater than `count_gt`, sort by descending sum and ascending passenger, and only then apply the limit. With no eligible rows, return an empty list.

## Proposed response

```json
{"version":1,"snapshot":1,"plan":"repair","rows":[["B",2,1000],["D",2,900]],"fallback_reason":null}
```

Compare `rows` and `snapshot` with the reference. Execution metadata stays out of the content used to evaluate the model. Explicit errors include `invalid_intent`, `unauthorized` and `snapshot_unavailable`. Never serve an old answer on failure.

## Algorithm

1. Validate input and authorization before consulting any cache. Derive the key from the canonical intent, the trusted scope and the rule version. Keep the revision with the entry. If multiple users are supported, isolate state by scope and revalidate access on every call.
2. Read data, revision and changes in one consistent transaction. Record the before and after images in the same transaction as each write. Detect gaps through a contiguous sequence, including revisions that do not affect the filter.
3. With no cache, run `full`. With an identical revision, use `hit`. If the log is incomplete, the version is incompatible or capabilities are missing, run `full`. For changes proven irrelevant, advance the revision.
4. For `repair`, compute the union of passengers affected before and after the change. Query all relevant rows of each one again. Remove empty groups. Keep every group, including those below the cutoff. Redo the ordering and the limit. Update state only after success, and prevent an old revision from overwriting a newer one.
5. Choose `repair` only below a threshold of affected groups tuned in the pilot. Record decision and maintenance costs. Without an estimate, prefer `full`. Compare with repair whenever possible and with full invalidation.
6. Refuse the query if access has been revoked. On log failure, use an authorized full read. Test a crash between the write and the cache publication, passenger changes, deletion, missing data and simultaneous changes.

## Future extension

An adapter may declare aggregations, a change cursor, minimum retention, a revision and snapshot support. Without a consistent read guarantee, disable exact repair. Study an independent protocol only after reproducing the same contract on two providers with equivalent semantics.
