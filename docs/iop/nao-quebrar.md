# Invariants: do not break

Verify all of them with `python -m unittest discover -v` and `python oracle.py`.

| Invariant | Why | Test |
|---|---|---|
| Production code never imports `oracle.py`; expected values are never edited to match the code | The reference is only useful while independent | None: check in review |
| `rows` and `snapshot` come from the same read transaction | Otherwise an answer may claim the wrong revision | `SnapshotTest` |
| Every accepted write adds exactly 1 to the revision, in the same transaction, even if it does not affect any query | Gap detection depends on a contiguous sequence | `ScenarioTest`, `DifferentialTest`, `test_failure_on_revision_rolls_back_data` |
| The log entry is written in the same transaction as the change | A missing entry must be a visible gap, never a silent one | `test_rolled_back_write_is_not_logged` |
| A gap in the log forces `full` | Repairing from an incomplete log gives wrong answers | `FallbackTest` |
| Repair considers passengers from both the old and the new image | A flight can move between passengers or leave the filter | `PlanTest` |
| Cached state keeps groups below the cutoff | They can enter the ranking without changing | `test_unchanged_group_enters_ranking` |
| Cache entries match by `epoch` and revision | The initial load keeps revision 0; equal numbers can describe different histories | `test_initial_load_does_not_match_empty_cache` |
| `rerank` always equals `rank` | The shortcut is only valid down to the old boundary | `RerankTest` |
| Groups are dropped only at the second consecutive large change, and a repair never starts from dropped or outdated groups | Dropping them at the first burst made the workload slower ([D03](discovery/D03-large-changes.md)) | `DropStateTest` |
| Bootstrap resamples whole sequences | Steps in a sequence are dependent; resampling them would make intervals too narrow | `RatioIntervalTest` covers the ratios; check the unit in review |
| Entries are immutable, published after the read succeeds, and never replace a newer revision | A failure or a slow reader must not corrupt the cache | `FailureTest`, `CacheTest` |
| Authorization runs on every call, before the cache, with a scope from the host | Revoked access must not be served from cache | `ScopeTest` |
| Only seeds 11, 17 and 23 run in the pilot | Reserved seeds would be contaminated | None: enforced by `argparse` in `benchmarks/e1.py` |
| Model-written code runs only inside `benchmarks/sandbox.py`: no network, host files, writable disk or privileges | It is untrusted | `SandboxTest` (skipped without Docker) |
| Model-written SQL runs only through `ReadOnlySql`, never in the production server | Same reason; the contract does not accept SQL | `ReadOnlySqlTest` |
| Real data stays in `data/` and results in `runs/`, both ignored by Git; reports never list customers | License, size and privacy | None: check in review |
| A batch gives each write its own revision and log entry, and saves nothing if any write fails | Skipped or partial entries would hide a gap | `BatchTest` |
| A rejected write changes neither data nor revision | Same reason | `TransactionTest` |
| Order is sum descending, passenger ascending, and the limit comes last | Ties must be deterministic | `cold_tie` scenario, `DifferentialTest` |
| Missing or extra fields and booleans used as integers are rejected | Clients must not smuggle in SQL, scope or revision | `InvalidIntentTest` |
| Intents of contract v0.1 stay valid, and an intent with only some of its constants is rejected | Existing clients and the fixtures use v0.1; a partial form is probably a mistake | `test_compact_intent`, `ScenarioTest` |
| Domains are defined in code, never by a client | Their names go into the SQL text | None: check in review |
| One database file holds one domain | Two domains would share revisions and log columns | `test_domains_do_not_mix` |
| The log may be read partially only when the answer will be recomputed | A partial set of affected groups would give a wrong repair | `EarlyStopTest` |
| The flag filter (`completed = 1`, `paid = 1`) stays literal in the SQL | SQLite only uses the partial index if it can prove the predicate | `QueryPlanTest` |
