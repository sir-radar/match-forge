# Historical result recovery: investigation and before-state (15 November 2026)

Phase 0 of the historical result recovery task. Read-only: every query ran with
`default_transaction_read_only=on`, no provider was called and nothing was
written. Machine-readable figures and the per-fixture November 8 records are in
[the before-state evidence](historical-result-recovery-before-2026-11-15.json).

## Operating state

| Item | Value |
| --- | --- |
| Code | `main` at `abcccc3` (PR #255) |
| Latest applied migration | `202611150300_sync_run_lane_claims`; `202611160100` and `202611160200` (forecast interpretation) are merged but not applied |
| Fixture route | `LEGACY` (`football.product_serving_fixtures`) |
| Scheduled recovery | Running; `RESULT_RECOVERY` cycles succeed every 30 minutes |
| API-Football, 15 November | 100 of 100 requests used by 00:39 UTC; every recovery cycle since 01:28 is held until 16 November |
| P03 / P04 | Not implemented. No server-sent events exist; recovery is the pre-P03 worker on the existing Go scheduler and sync-run lanes |

Recovery, the identity evidence engine (`identity_evidence`, `identity-backlog`),
the duplicate worklist, the Resolution Center result section and external
settlement all exist and are reused below. Nothing here duplicates them.

## November 8 reproduction cohort (Africa/Lagos)

The Lagos calendar day is 2026-11-07T23:00Z to 2026-11-08T23:00Z. The public
fixture route serves 121 unresolved fixtures for it: 86 `SCHEDULED`, 24 `LIVE`
and 11 `POSTPONED`. The reported 88 were 86 plus two fixtures FotMob recovery
finished on 14 November (08:23Z and 19:44Z).

Every one of the 121 has an evidence-backed path:

| Path | Fixtures | What it means |
| --- | ---: | --- |
| `PROVIDER_WINDOW_EXPIRED` | 79 | Mapped to API-Football only. The free plan serves yesterday to tomorrow, so the date can no longer be requested, and no retained or other-provider evidence names the match |
| `ALTERNATE_PROVIDER_EVIDENCE` | 12 | API-Football fixture past its window; FotMob or PitchAPI holds a validated final for the same teams and kickoff that no fixture holds, because the provider's team or competition is not admitted |
| `NOT_PLAYED_POSTPONED` | 11 | Provider says postponed; there is no result to recover |
| `RETAINED_FINAL_IDENTITY_BLOCKED` | 10 | FotMob `PROVISIONAL` fixtures with a retained final; most duplicate a finished API-Football fixture under a differently spelt team (`Bochum` / `VfL Bochum`) |
| `DUPLICATE_OF_FINISHED_FIXTURE` | 7 | FotMob `PROVISIONAL` twin of a finished, verified API-Football fixture with the same normalized names, competition and kickoff |
| `RETAINED_FINAL_KICKOFF_MOVED` | 2 | Verified FotMob fixture whose provider now reports the match one day earlier, where a finished API-Football twin already exists |

None is automatically recoverable today: 31 can be recovered from retained
evidence once identity review admits a mapping or resolves a duplicate, 79 have
no source MatchForge can read, and 11 were not played.

## Dataset-wide audit

Same predicates, every date (`football.product_result_recovery_candidates`,
reason `OVERDUE_UNFINISHED`): 1,418 unresolved fixtures, 1,412 of them served.

| Category | Fixtures | Paths |
| --- | ---: | --- |
| Provider restricted | 519 | `PROVIDER_WINDOW_EXPIRED` |
| Not played | 354 | `NOT_PLAYED_POSTPONED` |
| Identity blocked | 324 | `IDENTITY_NOT_VERIFIED` 107, `DUPLICATE_OF_FINISHED_FIXTURE` 97, `ALTERNATE_PROVIDER_EVIDENCE` 54, `RETAINED_FINAL_IDENTITY_BLOCKED` 51, `RETAINED_FINAL_KICKOFF_MOVED` 15 |
| Recoverable automatically | 213 | `AUTOMATIC_RECOVERY_ACTIVE` 123, `AWAITING_FIRST_CHECK` 90 |
| Source unavailable | 8 | `NO_RECOVERY_ROUTE` 5, `RETAINED_FINAL_BASIS_UNKNOWN` 3 |

Recoverable with evidence MatchForge already holds, after identity review: 217.

The November 7–8 provider-window cohort recorded on 14 November (173) is now 146:
91 have no other evidence, 20 have another provider's final, 35 were postponed.

## Root causes

1. **The web Upcoming filter reads the stored status.** The API already sends
   `lifecycle_state: RESULT_OVERDUE`, but `web/lib/fixture-filters.ts` and the
   explorer's counts treat every `SCHEDULED` fixture as upcoming. This is the
   whole of the visible "88 Upcoming".
2. **API-Football's last chance is spent elsewhere.** The free plan serves a
   date only until the end of the next UTC day. On 15 November the daily
   `MVP_SYNC` (fixtures plus the history queue) used all 100 requests by 00:39
   UTC, before late kickoffs of 14 November had been published. Recovery's
   50-request reserve protects live sync from recovery, but nothing protects the
   expiring date from bulk history work. Matches from the evening of day D in
   the Americas and Africa therefore expire unread.
3. **A provider hold stops all recovery work, not only requests.** When
   API-Football is held (live-sync reserve or provider cooldown), `run_recovery`
   returns before processing any date. Retained-evidence replay and the
   outside-window classification need no request, yet they are skipped, and no
   state is written, so the next run selects the same eight dates again. 90
   verified fixtures from 9–23 October have never been checked.
4. **Identity gaps hide authentic results.** FotMob and PitchAPI fetched 507
   and 224 matches for 8 November; 444 and 224 are linked to no fixture because
   their competition or teams are not admitted. Where one duplicates an
   API-Football fixture, the FotMob `PROVISIONAL` copy is served as an extra
   `SCHEDULED` match. The duplicate worklist only starts from verified
   candidates within two hours, so provisional twins and moved kickoffs never
   reach review.
5. **New identity decisions do not wake recovery.** A new match mapping wakes a
   fixture, but an admitted team or competition mapping does not: the fixture
   waits out its 7-day `IDENTITY_UNRESOLVED` recheck.
6. **The Resolution Center misnames provider limits.** A fixture whose only
   route is outside the API-Football window shows as `REQUEST_FAILED_RETRYING`,
   which suggests it will recover by itself.

## Not defects

- `POSTPONED` fixtures are correctly unfinished; they need a reschedule, not a result.
- PitchAPI finals without a duration (`UNKNOWN` basis) are not replayed as
  regulation-time results, by design.
- Fixtures with no provider evidence anywhere stay unresolved; MatchForge does
  not infer a result from elapsed time.
