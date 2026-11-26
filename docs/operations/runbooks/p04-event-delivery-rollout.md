# Runbook: roll out P04 committed events and browser delivery

**Status: STEPS 2–4 APPLIED on 15 November 2026** under owner decision
`AUTHORIZE_UNIFIED_P04_OPERATING_ROLLOUT_V1`
([record](../../evidence/owner-decision-authorize-p04-operating-rollout-2026-11-15.json),
[rollout evidence](../../evidence/p04-operating-rollout-2026-11-15.json)).
Step 5, the match-day observation, is open and closed by the owner. The
implementation [evidence](../../evidence/p04-event-delivery-2026-11-15.json)
comes from disposable databases. Every step marked **OWNER** needs a recorded
owner decision first.

**Scope:** migration `202611180100_committed_product_events.sql`, the Go API
build with `/v1/events` and `/v1/admin/events`, and the web build with the
`/api/events` bridge and shared event manager. Provider acquisition, P03
scheduling, result recovery, forecasts, models and settlement rules do not
change.

## Stop conditions

Stop and go to [Rollback](#rollback) if any of these happens:

- the migration fails, or a P03 sync or result recovery run fails with an error
  naming `product_events`, `product_event_streams` or `product_event_entities`;
- `SELECT count(*) FROM football.product_events WHERE stream_offset IS NULL`
  returns a non-zero count outside an open transaction;
- a scope shows a gap: `head_offset - retained_after` differs from the scope's
  event count;
- a fixture card shows an older score than `/v1/fixtures` for the same fixture
  after a reload;
- publication commit latency (p95) or WAL rate rises by more than 25% over the
  pre-rollout observation window.

## 1. Verify the starting point

1. Record the running API's `/version` (commit, lock hash, worktree state). A
   `code_commit_sha` of `unknown` blocks the rollout until the running build is
   identified.
2. Record every applied migration with its checksum from
   `goose ... status` against the operating database in a read-only session.
   Confirm `202611170200` (P03) is applied and `202611180100` is not. Git
   history does not prove a migration was applied.
3. Confirm the P03 schedules (operational sync, result recovery) are healthy
   for the last 24 hours, and record the baseline: fixture publication commit
   p95, WAL per hour and browser requests per minute on an open fixture page.

## 2. Back up and prove the restore (OWNER)

1. Take a manual backup through `/admin/backup` and record its receipt.
2. Restore it into an isolated database, apply `202611180100` there, run
   `goose ... down 1` and `up` again, and run one P03 operational sync against
   the restored copy. Record the result.

## 3. Apply the migration (OWNER)

The migration is additive and older API and web builds ignore the new tables,
so it can go in before the new binaries.

1. Pause scheduled syncs from Admin and wait for active runs to finish.
2. Apply the migration. The statement triggers start publishing at once.
   To apply it with publication held off, first run
   `ALTER DATABASE <operating database> SET matchforge.product_events = 'off';`
   (**OWNER**), then turn it on in step 5.
3. Resume the schedules and watch one full operational sync and one result
   recovery run complete.

## 4. Deploy the API, then the web build (OWNER)

1. Deploy and restart the API built from the merged commit. Check `/version`,
   `/readyz` and `GET /v1/events?scopes=reports` (expect `event: ready`).
2. Deploy and restart the web build. Open the fixture page and Data Sync and
   confirm "Live updates connected".
3. Deploy the API first. Against an older API the fixture, Data Sync,
   performance and predictions pages show "Live updates off" with a manual
   Refresh and do not poll, but External Sources job progress stops at its
   first reading because it has no stream to follow.

## 5. Observe before retiring compatibility (OWNER to close)

For at least one match day:

- `football.product_events` head offsets grow, `stream_offset IS NULL` stays 0;
- fixture changes reach an open page within about one second;
- browser data requests on idle pages stay at zero;
- the API's open streams stay below `64` and its memory grows by about
  170 kB per stream;
- publication commit p95 and WAL rate stay within the stop conditions.

Score-only updates for fixture members already hidden by an active
`DUPLICATE_RESOLVED` decision do not enter the public score stream. The
representative's events and changes to fixture identity or schedule still
publish. A capture that includes events from before this rule should check
the active resolution before treating a missing fixture row as a browser
delivery failure.

Only after this window may the per-run External Sources stream
(`/v1/admin/external-sources/runs/{run_id}/events`, kept for older web builds)
be removed in a follow-up change.

## Rollback

Each switch is independent and keeps committed data, identities, source
evidence, work results, event history and forecasts.

| Problem | Action | Effect |
| --- | --- | --- |
| Browser behaviour | Rebuild web with `NEXT_PUBLIC_MATCHFORGE_LIVE_EVENTS=off` or redeploy the previous web build | Pages load once and offer a manual Refresh; no polling |
| API streams | Restart the API with `MATCHFORGE_EVENT_STREAMS=off` | Streams return 503; publication and all syncs continue |
| Publication cost or errors | `ALTER DATABASE ... SET matchforge.product_events = 'off'` (**OWNER**), new sessions only | Triggers stop staging events; writers are unchanged |
| Remove the schema | `goose ... down 1` (**OWNER**) | Drops the event tables and triggers only |

Disabling any of these never stops provider synchronization, result recovery,
historical processing or external prediction settlement. The database setting
applies to new sessions, so restart the API and workers after changing it.
Changes committed while publication is off produce no events: open pages keep
their last data until the operator reloads, so reload open pages after turning
it back on.
