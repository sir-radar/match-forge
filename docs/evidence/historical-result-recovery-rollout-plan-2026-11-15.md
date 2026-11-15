# Historical result recovery: changes, dry run and rollout plan (15 November 2026)

Follows the [investigation](historical-result-recovery-investigation-2026-11-15.md)
and its [before-state](historical-result-recovery-before-2026-11-15.json). Branch
`fix/historical-result-recovery`. **Status: code complete for the scope below;
not deployed. Deployment and any operating-data change wait for owner approval.**

## Changes, by root cause

| Root cause | Change | Commit |
| --- | --- | --- |
| No dataset-wide view | `result-recovery-audit`: one evidence-backed path per unresolved fixture | `8d841ed` |
| 1. Upcoming filter reads stored status | API derives `lifecycle_state` (`UPCOMING`, `LIVE`, `AWAITING_RESULT`, `RECOVERY_IN_PROGRESS`, `RECOVERY_BLOCKED` + `recovery_blocker`, `FINISHED`, `NOT_PLAYED`); the explorer filters, counts and badges by it | `3a77183` |
| 3. A provider hold stopped all recovery work | A hold suppresses requests only; replay, window classification and state writes continue | `3583e80` |
| 4, 5. Identity gaps; decisions did not wake recovery | Worklist covers provisional twins of finished fixtures and provider kickoff revisions; new admissions or duplicate resolutions wake blocked fixtures | `ca1ad0f` |
| 2. Last in-window request spent elsewhere | History backfill leaves `MATCHFORGE_API_FOOTBALL_DAILY_RESERVE`; one reserve request per date in its window's last six hours | `15a44dd` |
| 6. Resolution Center said "retrying" | `PROVIDER_WINDOW_EXPIRED` status, counted as a blocker | `5f3d10f` |

No migration. No result, forecast, settlement or identity row is written by
this code except through the existing owners when recovery runs.

## Verification

- Python: 2,266 unit tests; recovery integration (21, including hold, cooldown,
  last-chance, identity wake-up and retained replay), API-Football budget (8,
  including the floor) and public reports (40, including Go fixture serving) on
  a disposable database; ruff and mypy clean.
- Go: all packages pass; golangci-lint 0 issues.
- Web: 301 tests, lint and typecheck pass; production build succeeds. On the
  first run six tests in untouched storage and sync-admin components timed out
  under machine load and passed on rerun; they are timing-sensitive, not
  affected by this change.
- Not run: the full `make check integration` and browser e2e suites.

## Dry run on operating data (read-only)

| Measure | Before | After deployment (computed from current state) |
| --- | ---: | ---: |
| 8 November (Lagos) fixtures counted Upcoming | 86 | 0 |
| 8 November shown with a live badge | 24 | 0 |
| 8 November Awaiting result (blocked / in progress) | — | 110 (108 / 2) |
| Resolution Center cases shown as retrying although out of window | 1,116 | 0 |
| Worklist: provisional-twin cases / kickoff-revision tier-1 cases | 0 / 0 | 62 / 31 |
| Never-checked verified API-Football fixtures (9–23 October) | 90 | classified on the first run after deploy |

Recovered-result counts are not predicted: they depend on identity decisions
and provider responses after deployment, and are measured separately from
fetched records and unchanged verifications in each run summary.

## Rollout (needs owner approval)

1. Record the operating Git SHA and `goose status` (expect `202611150300`; the
   two interpretation migrations are pending independently of this branch).
2. Take a logical dump and restore it in an isolated cluster; capture P02 and
   protected-row hashes (`scripts/p02/preservation.sql`).
3. Rehearse on the restore: deploy the branch, run one `RESULT_RECOVERY` cycle
   with provider keys removed, compare hashes; only recovery state rows may
   change.
4. Deploy API, web and worker from the merge commit. Keep
   `MATCHFORGE_RESULT_RECOVERY_INTERVAL=30m`.
5. Observe four cycles: none fails, every held date records state, the
   expiring date receives at most one reserve request.
6. Rerun `result-recovery-audit` and compare with the before-state.
7. Identity: preview the `identity-backlog` plan; apply only cases the owner
   approves in the Resolution Center. Nothing is applied automatically.

Rollback: redeploy the previous build. All changes are code-only; recovery state
rows written meanwhile stay valid for the previous code.

## Not done

- **P04 server-sent events do not exist**, so committed recoveries reach the
  browser through its existing refresh; no new polling was added and the
  explorer now polls less.
- Resolution Center date views, bulk actions with live progress, and
  automated health checks and alerts for overdue age, queue depth, expired
  leases and window expiry are not implemented.
- Downstream updates (history, form, settlement) were not changed: recovered
  results use the existing owners, whose idempotency tests pass.
- 79 November 8 fixtures (519 across all dates) have no source MatchForge can
  read; they stay visible as `RECOVERY_BLOCKED` / `PROVIDER_RESTRICTED`.
- `ft/p03-backend-synchronization` (P03-01, P03-02) is in progress in another
  worktree and touches sync-run and refresh-work code; expect to rebase.
