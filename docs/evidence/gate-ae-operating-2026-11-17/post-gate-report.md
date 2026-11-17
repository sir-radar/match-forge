# Gate E readiness and post Gate A–D remediation, 17 November 2026

A dated log, continuing [README.md](README.md). Times are UTC.

## Phase 1: security and operating readiness

- **[PR #285](https://github.com/sir-radar/match-forge/pull/285)** pins Next.js and `eslint-config-next` to 16.4.6. Only the Next.js packages changed in the lockfile; the Radix entries only moved. All 7 CI jobs passed on head `1b06d3df`. It was marked ready, and it merged as `dc4de826` after the required owner review. The operating web app now runs 16.4.6, installed from the merged lockfile, and no longer shows the vulnerability notice.
- **Stack health:** the API (`readyz` 200), web (200), SSE (`/v1/events?scopes=fixtures:2026-11-17` returns `ready`) and sync workers all run detached from any terminal. `scripts/dev.sh` has parent PID 1, and the web app runs under `nohup`.
- **Recovery point:** `archive_mode` is `off`, so no WAL/PITR exists. The repository's policy is logical recovery points ([recovery.md](../../recovery.md)). The latest verified point is the 23:55 dump, restore-rehearsed in [README.md](README.md). No new full backup was taken: the only operating writes in this phase were four append-only, revocable Resolution Center decisions.
- **Baseline:** [p4/baseline.txt](p4/baseline.txt).

## Phase 2: Gate E (PitchAPI live rehearsal): NOT RUN, verdict INCONCLUSIVE

The target window 18:45–22:45 on 17 November has 19 fixtures: English and Scottish non-league plus friendlies. All 19 are FotMob-bound and none is PitchAPI-bound. Fallback polling would select zero fixtures, so no FotMob gap could be tested ([e/readiness.json](e/readiness.json)).

The next suitable window is **18 November 22:15 to 19 November 02:15**. It contains four verified, PitchAPI-bound Brazilian Série A fixtures:

- Coritiba v Santos, which is also FotMob-bound
- Remo v Chapecoense, PitchAPI only
- Cruzeiro v Palmeiras, PitchAPI only
- Flamengo v Athletico Paranaense, PitchAPI only

`MATCHFORGE_PITCHAPI_LIVE_ENABLED` is read when the API starts, so enabling and disabling each need a stack restart. Activation needs explicit owner approval at the window. Gate E has not passed.

## Phase 3: identity and result recovery

### Stuttgart v Gladbach and Mainz v Bremen: resolved

PitchAPI provisional copies `m_00TkE1` and `m_3xgItg` (FINISHED 2-3, `REGULATION_90`, exact kickoff) were resolved into the verified API-Football twins. The two FotMob cases Gate A had refused (`5881205` and `5881202`) were then re-previewed and applied.

Each match is now one canonical fixture with API-Football, FotMob and PitchAPI bindings. It has a single forecast-eligible history row at 2-3, and the old copies are `DUPLICATE_RESOLVED` members.

Before applying, I confirmed that resolved members never stay forecast-eligible: 0 resolved members are eligible where their representative is also eligible, out of 19,720 precedent pairs. The whole chain was first trialled in a rolled-back transaction ([tools/p3-chain-probe.py](tools/p3-chain-probe.py)).

### Duplicate canonical teams: owner decision

[p3/canonical-team-splits.txt](p3/canonical-team-splits.txt) lists 63 provider team mappings moved by Gates A, B and this phase. Most follow one systemic split:

- a historical canonical team (openfootball and football-data.co.uk, 150–400 fixtures and the club's history)
- an operational canonical team (API-Football, 20–50 recent fixtures)

The reviewed-mapping applies moved FotMob from the first to the second. Form and history for these clubs are divided between two IDs. Merging them is a bulk canonical-team change, and no existing action performs it. Hoffenheim (`1c9a00ff…` and `25a7b6c5…`) and its two Hoffenheim v Lyon predictions are the first case.

### 231 identity-blocked predictions

| Context classification | Predictions | Remedy |
| --- | --- | --- |
| `UNMATCHED` / `NO_CORRESPONDING_FIXTURE` | 68 | needs fixture coverage (Gate F) |
| `UNMATCHED` / `ONE_TEAM_ONLY` | 12 | team identity review |
| `CONTEXTUAL_MATCH` to a provisional fixture | 65 | settles once that fixture is verified or resolved |
| `NEEDS_REVIEW` / `MULTIPLE_CANDIDATES` | 52 | 33 are pairs of provisional fixtures with the same kickoff and score, which need identity admission. The others involve verified twins, which need the canonical-team merge, or two different kickoffs. |
| `NEEDS_REVIEW` / `OPPONENT_UNCONFIRMED` | 23 | review |
| other review reasons | 11 | review |

No safe bulk action exists. The Resolution Center's `RESOLVE_DUPLICATE` only binds a provider match to a verified twin.

### Verified fixtures stuck `LIVE`: 25, unchanged

- 24 are API-Football-only. `MATCHFORGE_API_FOOTBALL_RECOVERY_WINDOW_DAYS=1` is deliberate (commit `3860dca7`): on 14 November, 7 of 8 older-date requests were refused by the plan and still spent quota. FotMob and PitchAPI do not list these matches.
- Ümraniyespor v Boluspor is not returned by FotMob.
- Deportivo Madryn v Maipú was abandoned.

Recovering these needs a larger API-Football plan or another provider (Gate F). No status was changed.

### NWSL extra time: by design

Team history accepts only `REGULATION_90` results (`sync_storage.py` and the `product_result_recovery_candidates` view). The NWSL fixture stores its after-extra-time 1-0 with basis `EXTRA_TIME` and no regulation-time score. Excluding it keeps goal-based history at 90 minutes. Including it would require a regulation-time score from a provider.

### New defect: stale same-provider finals in eligible history

Three forecast-eligible history rows keep FotMob's first published final after FotMob corrected it. All three are Colombian Primera B:

| Fixture | Fixture score | History row | FotMob finals |
| --- | --- | --- | --- |
| `b5ebcb7b…` | 1-1 | 0-0 | 0-0, then 1-1 |
| `cf76e8a1…` | 1-0 | 0-0 | 0-0, then 1-0 |
| `2d810f18…` | 0-1 | 0-2 | 0-2, then 0-1; API-Football also 0-1 |

`_apply_finished_result` records a conflict and never updates history after `FINISHED`. Because the conflict key includes the snapshot, the same three conflicts were logged 62 times. The fixtures themselves are correct. This needs a code change to correction handling, with tests, proposed as a separate task.

## Phase 4: settlement and verification

- **Settlement audit** ([p4/settlement-audit.json](p4/settlement-audit.json)): identical to Gate D. Of 1,751 predictions, 1,455 are settled and 3 voided. None of the 293 open is eligible: 231 are identity-blocked, 26 lack a qualified score, 23 are unfinished and 13 use unsupported markets. No settlement replay ran.
- **Refresh churn:** the same 28 Premier League contextual predictions carry refresh `generation` values around 10,000–14,745, so they are re-queued on almost every sync. This is a queue-amplification inefficiency, not a correctness issue.
- **Integrity since the 23:55 baseline:** no new same-provider double bindings, no native bound to two fixtures, no new identity-ingestion conflicts, and no finished fixture missing a score. Verified `LIVE` fell from 34 to 28, and active duplicate-resolution members rose from 21,582 to 21,663. 227 forecasts were published, all for upcoming fixtures, through the normal refresh queue.

## Rollback

Each Resolution Center decision is append-only and revocable in the Resolution Center. Season inference turns off with `MATCHFORGE_SEASON_CALENDAR_INFERENCE=false` and a stack restart. Restoring the 23:55 dump requires a separate recovery decision.

## Owner approvals required

1. Gate E activation for 18 November 22:15 to 19 November 02:15 (FotMob primary, PitchAPI fallback, at most 20 matches).
2. The canonical-team merge programme, starting with Hoffenheim.
3. The API-Football plan, which blocks 24 stuck `LIVE` results.
4. The history correction fix for same-provider corrected finals (a code change).
