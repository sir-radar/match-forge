# P03 follow-up, PitchAPI live activation and rollout gate

Status: `PROPOSED / NOT APPROVED` follow-up plan. It records work that the P03
implementation ([evidence](../../evidence/p03-backend-synchronization-2026-11-15.json),
owner decision `AUTHORIZE_UNIFIED_P03_BACKEND_SYNCHRONIZATION_IMPLEMENTATION_V1`)
found but did not take on. Nothing here is authorized by that decision.

## 1. Provider identity linking and coverage (P08/P09)

The live-score census on 15 November found that missing live scores are mostly
an identity-linking problem, not a scheduling or publication one:

| Finding | Count |
| --- | --- |
| Verified fixtures played in 7 days | 3,024 |
| Of those, covered only by API-Football | 2,881 |
| FotMob matches bound per run | about 81 of 552 |
| PitchAPI matches bound per run | 0 of about 71 |
| FotMob refusals per run: provider season label unavailable | about 263 |
| FotMob refusals per run: no exact canonical candidate | about 219 |
| FotMob refusals per run: explicit cross-provider evidence required | about 34 |

Owner: P08 (identity contracts) with P09 (authentic data recovery). Required:

- Derive provider season labels from provider evidence (for example the
  provider's league catalogue) instead of refusing the binding, through the
  existing identity resolver and reviewed-mapping workflow.
- Reconcile competitions and seasons so an exact canonical candidate exists
  where the provider's competition is already a verified mapping.
- Route "explicit cross-provider evidence required" cases through the
  cross-provider evidence path of PR #239 and the Resolution Center.
- Measure coverage per provider and competition before and after, using the
  census queries recorded in the evidence file.
- Never bind by names alone, approximate dates or majority vote; keep the
  existing duplicate and conflict guards.

These changes must not block or be folded into the P03 pull request.

## 2. Matches stuck in LIVE (P09)

The census found 86 fixtures still marked LIVE more than 150 minutes after
kickoff: 52 verified, API-Football-only, with no score and no live
observation; 33 provisional with a score; 1 verified with a score. One more
fixture with a future kickoff is marked LIVE.

Owner: P09, reusing the pre-P03 result-recovery state machine
(`product_result_recovery_candidates`, retained-evidence replay, per-fixture
deadlines and outcome classes). Required behaviour:

- Treat LIVE beyond a match-duration threshold as a recovery candidate; the
  API already serves such rows with `lifecycle_state` `AWAITING_RESULT`,
  `RECOVERY_IN_PROGRESS` or `RECOVERY_BLOCKED` (with `recovery_blocker`), and
  result recovery (#256) already selects stuck LIVE fixtures as candidates.
- Recheck qualified providers for a verified result or corrected status;
  use a fallback provider only when its binding qualifies.
- Correct the status only from authoritative evidence; never invent a score,
  final result or status.
- Send unresolved or conflicting cases to the Resolution Center and stop
  reprocessing a case until new evidence arrives.

## 3. PitchAPI live-score activation (separate P03 follow-up)

The branch adds `PitchApiClient.live_match`, `parse_pitchapi_live_snapshot`
and `PitchApiLiveBudget` but schedules nothing. Activation needs its own
owner decision and must:

1. Show that PitchAPI binds a useful share of in-play canonical fixtures
   (today 0 of about 71 per run). Poll only fixtures with a qualified binding.
2. Convert snapshots into the existing observation and canonical-publication
   path (`_store_observation`, `_update_canonical_fixture`); the snapshot time
   is PitchAPI's `fetched_at`, and a `stale` snapshot keeps its original time.
3. Run inside the existing `PITCHAPI_SYNC` lane and work registry, within
   60 live requests a minute per key and 10 s per match, honouring
   `Retry-After` for the whole key.
4. Verify ordering against FotMob for the same fixtures (freshness, duplicate
   and stale handling) and measure coverage and latency before choosing any
   provider priority.
5. Verify fallback: FotMob keeps publishing while PitchAPI is down or
   limited, and vice versa.
6. Define monitoring (requests per minute, 429 count, snapshot age, accepted
   versus refused observations) and acceptance thresholds from a measured
   rehearsal, with a configuration switch to stop polling as rollback.

## 4. Production rollout gate for this branch

Applied on 15 November under `AUTHORIZE_UNIFIED_P03_OPERATING_ROLLOUT_V1`;
the [rollout evidence](../../evidence/p03-operating-rollout-2026-11-15.json)
records each item below and the 24-hour monitoring still open. The gate as
written before approval:

- CI and `make check integration` results for the merged commit.
- A fresh backup and isolated restore check for the operating database.
- Compatibility: the API and worker probe for `external_context_pending_days`
  and `expand_external_context_pending_days`, so new code runs against a
  database without `202611170200`. Old code against the new schema would leave
  pending days unexpanded, so the code release must precede or accompany
  the migration.
- Migration `202611170200`: apply with `make migrate` after the code release;
  rollback is one `goose down` step (to `202611170100`), which replays pending days through
  the restored trigger (rehearsed in
  `tests/integration/test_affected_only_enqueue.py`).
- Monitoring for 24 hours after apply: `pg_stat_user_tables.n_tup_upd` on
  `product_report_refresh_work` and `external_prediction_refresh_work`,
  pending-day count, `external_prediction_refresh_work` backlog and oldest
  age, PUBLIC_REPORTS `busy_or_complete` share, WAL rate, and external
  settlement outcomes.
- Optional configuration, off by default: `MATCHFORGE_LIVE_SYNC_MAX_RUNTIME`.
  A value of `15m` would have stopped 6 of 1,879 successful live runs in the
  48-hour baseline (longest 77 minutes); choose it from a fresh measurement.
- Known limitations: the identity gaps above; rate-limit and outage
  `score_availability` codes are not produced yet.
