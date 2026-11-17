# Gates A–D operating execution, 17 November 2026

Operating execution of the Gate 5 owner gates A–D recorded in
[gate5-identity-recovery-2026-11-16.json](../gate5-identity-recovery-2026-11-16.json),
on the owner's instruction of 16–17 November 2026. The checkout was `main` at
`f3b1e5d1` (PR #284 merged, CI green). Times are UTC.

This is a dated log. Gate E readiness and the follow-up remediation are in [post-gate-report.md](post-gate-report.md); Gate F is recorded separately.

## Backup and restore rehearsal

| Item | Value |
| --- | --- |
| Method | server `pg_dump` 18.6 in the operating container, read-only session, custom format `-Z 1` |
| Dump | 23:55:08–23:59:55 on 16 November, 4,311,088,517 bytes |
| SHA-256 | `c5cb907f023458cbaccff43ab004e6a15fc5f7a006d5574df2bd282d2755f670` |
| Archive entries | 1,678 (`pg_restore -l`) |
| Restore | 00:00:26–00:11:52 into a new PostgreSQL 18.6 container with no network; 0 `pg_restore` errors |
| Check | Checksum matched, migration `202611190300`, 169/169 tables, every census row equal to the operating census |

The dump stays in the protected local evidence root. See [backup/](backup/).

## Gate A: duplicate fixtures (107 of 109 applied)

All 109 `RESOLVE_DUPLICATE` requests were re-previewed against current evidence. All 109 still qualified.

An independent check ([verify.csv](a/verify.csv)) then confirmed, for every pair:

- same competition and season
- no gender mismatch
- FotMob kickoff exactly equal to the twin's
- twin `VERIFIED`
- no active resolution
- no linked predictions or forecasts

107 scores agreed. The remaining 2 were **Atlético Madrid v Barcelona** and **Estrela v Benfica**. API-Football set both twins to `LIVE` on 8 November at 21:03 with no score and never sent another observation. The FotMob timelines are consistent through to the final whistle: 1-1 at half-time then 1-2, and 0-1 at 34' then 2-3. These were stale states, not score conflicts. Both twins are now `FINISHED` 1-2 and 2-3.

- **Applied:** 107. Per-case decisions and review event IDs are in [a/decisions.json](a/decisions.json).
- **Refused:** 2, by `guard_product_history_fixture_identity` (`P0001`): FotMob `5881205` (VfB Stuttgart v Borussia Mönchengladbach) and `5881202` (Mainz 05 v Werder Bremen). A third PitchAPI provisional copy is already in team history: `pitchapi:m_00TkE1` and `pitchapi:m_3xgItg`. All three copies agree at 2-3. Resolve the PitchAPI copies first, then re-preview.
- **Side effects** ([a/findings.json](a/findings.json)):
  - 36 FotMob team mappings were re-pointed to the twin's canonical team by `VERIFIED_OPERATOR_REVIEW` crosswalk admissions. The previous canonical team keeps its other providers in every case, so each club stays split between two canonical teams.
  - As a result, two Hoffenheim v Lyon predictions (`2bad79e3…`, `f8e9d364…`) moved from WON to PENDING (`NEEDS_REVIEW`, `MULTIPLE_CANDIDATES`). The cause is two `VERIFIED` fixtures for that match: `33d6d77c…` (TSG 1899 Hoffenheim) and `92b3d48a…` (1899 Hoffenheim). Both existed before Gate A. No existing Resolution Center action merges two verified fixtures; a canonical team merge is an owner decision.

| Count | Before | After |
| --- | --- | --- |
| Active duplicate-resolution members | 21,582 | 21,658 |
| Overdue provisional fixtures still `SCHEDULED` | 192 | 116 |
| Verified fixtures `LIVE` over 6 h | 31 | 29 |
| External predictions WON / LOST / PENDING / VOID | 1,105 / 345 / 298 / 3 | 1,109 / 345 / 294 / 3 |

## Gate B: provider associations (26 applied)

The 28-request [coverage-requests.json](../gate5-identity-2026-11-16/coverage-requests.json) already contains the two excluded cases: Resovia v Świt (`fotmob:5862756`) and Deportivo Madryn v Maipú (`fotmob:6546954`). The cap was therefore 26.

All 26 qualified on re-preview and passed the independent check ([b/verify.csv](b/verify.csv)): kickoff delta 0, consistent competition and gender, twin `VERIFIED`. FotMob and PitchAPI independently agree on three Bolivian finals.

A trial apply of each case in a rolled-back transaction ([b/trial-apply.json](b/trial-apply.json)) showed 40 provider team-mapping moves. None moved a team that serves upcoming fixtures from the same provider.

Applied in two passes, 18 FotMob then 8 PitchAPI, with a re-preview between them because the Bolivian pairs share twins. After the apply, all 26 twins are `FINISHED`/`VERIFIED` with the provider's score, the native is bound to the twin, and there are no new ingestion conflicts.

The team moves re-queued 1,296 external predictions. After the queue drained, the only state change was one PENDING → LOST.

## Gate C: season calendar inference (enabled)

The dry run on current data ([c/dry-run.json](c/dry-run.json)) found 68 verified-entity inferences (FotMob 47, PitchAPI 21), against 74 (57/17) on 16 November. All 68 infer `2026`.

`.env` already contained `MATCHFORGE_SEASON_CALENDAR_INFERENCE=true`, but the running stack had been started before it was added. The stack was restarted at 00:42:58. It stopped about 00:46 and was restarted at 01:21, detached, with inference on and `MATCHFORGE_PITCHAPI_LIVE_ENABLED=false`.

Inferred admissions since the restart ([c/admissions.txt](c/admissions.txt)): 45 (FotMob 40, PitchAPI 5).

- Every one is in the single dated season covering its kickoff.
- None has a verified twin in the same competition within 2 h sharing a team.
- 30 are `VERIFIED`, 15 `PROVISIONAL`, all `SCHEDULED`.

No cross-year case occurred, so that path is covered only by the PR #284 integration tests.

## Gate D: result recovery and settlement

- **Verified fixtures `LIVE` over 6 h: 31 before, 25 after.** Six were recovered by Gates A and B. Of the remaining 25:
  - 24 are API-Football-only, and their recovery is refused with `OUTSIDE_PROVIDER_DATE_WINDOW`; the plan's `request_window_days` is 1.
  - Ümraniyespor v Boluspor is also bound to FotMob, which no longer returns it.
  - Deportivo Madryn v Maipú was abandoned.

  No status was changed without evidence ([d/live-over-6h-after-ab.txt](d/live-over-6h-after-ab.txt)).
- **Bounded `recover-results --limit 8`:** FotMob made 8 requests (25 unchanged, 5 not returned, 2 not yet published); PitchAPI selected no dates. There were no new recoveries and no corrections. Overall: 1,273 overdue fixtures, of which 1,419 provider checks returned `PROVIDER_UNAVAILABLE` (the API-Football window) and 752 are identity-pending.
- **Settlement audit (read-only)** ([d/settlement-audit.json](d/settlement-audit.json)): no prediction is eligible. 293 open predictions are blocked:

  | Blocker | Predictions |
  | --- | --- |
  | `FIXTURE_IDENTITY` | 164 |
  | `CONTEXTUAL_FIXTURE_PROVISIONAL` | 62 |
  | `QUALIFIED_SCORE_UNAVAILABLE` | 26 |
  | `MATCH_NOT_FINISHED` | 23 |
  | `UNSUPPORTED_MARKET` | 13 |
  | `IDENTITY_CONFLICT` | 4 |
  | `AMBIGUOUS_IDENTITY` | 1 |
- **Downstream:** of the 129 distinct twins finished by Gates A and B, 128 are in team history with 0 score mismatches. The exception is the NWSL playoff decided in extra time (`EXTRA_TIME` basis), which team history does not take.

## Rollback

- Gates A and B: each decision is an append-only Resolution Center event. Revoke through the Resolution Center, or restore the dump under a separate recovery decision.
- Gate C: set `MATCHFORGE_SEASON_CALENDAR_INFERENCE=false` and restart the stack.

## Owner decisions outstanding

1. Merge the duplicate canonical teams behind the Gate A/B team moves, starting with Hoffenheim (`1c9a00ff…` and `25a7b6c5…`), then settle the two Hoffenheim v Lyon predictions.
2. Resolve PitchAPI copies `m_00TkE1` and `m_3xgItg`, then re-run the two refused Gate A cases.
3. The API-Football plan window, which blocks 24 stuck `LIVE` results and most overdue recovery.
