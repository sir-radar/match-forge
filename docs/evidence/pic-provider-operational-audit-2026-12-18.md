# MatchForge — Complete Provider Admission, Suspension, Reinstatement, and Outstanding Operational Work Audit

- **Audit Date:** 2026-12-18
- **Programme:** Provider Integrity Center (PIC) — Mother PR #1566 (`93fb7c45`, merged `2026-12-18T20:12:40Z`)
- **Database Snapshot:** Live operating PostgreSQL (`football-forecasting-postgres-1`, database `football`), queried strictly read-only (`default_transaction_read_only=on`)
- **Scope:** Operational inventory and backlog audit only. No providers were approved, reinstated, suspended, or modified. No data remediation was executed.

---

## Executive Summary & Operational Readiness Verdict

**Verdict: The PIC programme is NOT yet operationally complete.**

Although Mother PR #1566 (`93fb7c45`, `integration/1565-pic-completion-programme`) is now **merged into `main`** (`2026-12-18T20:12:40Z`), merging the implementation does not equate to provider admission, remediation, or reinstatement. At audit snapshot time, the following blockers prevent declaring PIC operationally complete:

1. **Partial live deployment of PR #1566 migrations:** `football.provider_integrity_incidents`, `provider_integrity_incident_events`, `provider_integrity_recurrence_fingerprints`, and `provider_integrity_resolution_cases` now exist in `football` (with `0` rows in incidents, events, and recurrence fingerprints). Migrations `20261218200003` (impact findings) and `20261218200004` (reinstatement) had not yet appeared at snapshot time.
2. **Assessment coverage is 1 of 17 real providers:** Only `soccervital` has completed PIC assessments (`3` `FULL` runs from 2026-12-13 to 2026-12-15). **16 real providers** (and **30 orphaned test rows**) have `0` PIC assessments.
3. **OpenFootball remains `SUSPENDED`:** `openfootball` has `0` live PIC assessments, `55,045` active `OPERATOR_HOLD` quarantines (`82,830` OpenFootball-only matches; `30,138` unquarantined), `0` owner confirmations, and `0` reinstatement trials. `docs/evidence/pic-openfootball-audit-verification-2026-12-18.md` is a repository code/policy-wiring receipt only, not a live remediation or reinstatement.
4. **Three staging providers remain unapproved:** `btfscores` (`55,260` unlinked staging observations across `430` matches), `statsultra` (`0` data), and `opta_power_rankings` (`0` data) remain `RESTRICTED / STAGING_ONLY / NONE` (`NEW_PROVIDER`) with `INTENT = NULL` and `0` assessments.
5. **Stage 23 dispatcher coverage gap:** `_load_generic_records` in `python/football/src/football/product/provider_integrity/providers.py` only reads `football.product_provider_fixture_observations`. Ten real providers with `0` rows in that table (including data-bearing providers such as `football_data_uk`, `football_data_org`, and `statsbomb_open_data`) will assess as `population_count = 0` (`INSUFFICIENT_EVIDENCE`), and the `30` orphaned `provider_*` test rows will be swept into assessments unless retired or filtered.
6. **Substantial unresolved historical integrity backlogs:**
   - `55,154` active `product_result_quarantines` (`55,045` OpenFootball `OPERATOR_HOLD`, `107` active `PROVIDER_FINAL_DISAGREEMENT`, `2` interrupted-play `OPERATOR_HOLD`).
   - `923` `NEEDS_ADMIN_REVIEW` result review cases (`58` `NO_LONGER_CONFLICTING` closeable with evidence).
   - `2,030` `product_source_result_conflicts`.
   - `15,469` `fixture_identity_ingestion_conflicts`.
   - `7,905` open `soccerway` coverage gaps (`5,260` `QUEUED`, `2,641` `AWAITING_EVIDENCE`, `4` `COVERAGE_UNKNOWN`).
   - `99` `high_probability_prediction_settlements` attached to actively disputed fixtures (`0` on OpenFootball-held fixtures).
   - `11,937` unlinked `soccervital` fixture observations (`1,652` distinct matches across `226` competitions).
7. **Registry hygiene and trust/intent inconsistencies:**
   - `30` orphaned Aug–Sep 2026 `provider_*` test rows carry `CONDITIONAL / FULL / FULL / ENABLED` from baseline migration `20261205024733_provider_control_ledger`.
   - `openfootball` has `TRUST = SUSPENDED` vs `INTENT = ENABLED`.
   - `soccervital` has `TRUST = CONDITIONAL` vs `INTENT = NULL`.
   - `predictz` has `5,995` rows in `football.external_predictions` despite `external_prediction_sources.adapter_status = NOT_IMPLEMENTED`.

---

## 1. Complete Provider Inventory (Deliverable 1)

`football.providers` contains **47 total rows**: **17 real providers** and **30 orphaned test-artifact rows**.

### 1.1 Real Providers (17)

| Provider Code | Source Type | Created | Trust State | Canonical / Model Input | Intent | PIC Assessments | Snapshots | Match Obs | Match Maps | Prod Fix Obs | Prod Res Obs | Classification | Registration / PIC Conflict |
| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `soccervital` | `http_api` | 2026-12-10 | `CONDITIONAL` (`OPERATIONAL`, 2026-12-15) | `FULL` / `FULL` | `NULL` | 3 (`FULL`) | 8,352 | 0 | 1,074 | 26,457 | 9,162 | Active and approved (`CONDITIONAL`, not `TRUSTED`) | **`INTENT = NULL`** while `TRUST = CONDITIONAL`; 2 open `SUSPECTED` findings; 0 competition alignments |
| `api_football` | `http_api` | 2026-09-29 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 1,005 | 0 | 138,283 | 11,917 | 0 | Active, awaiting initial assessment | Baseline trust; never PIC-assessed |
| `espn` | `file_download` | 2026-11-01 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 3 | 0 | 0 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 0 product fixture obs (Stage 23 gap) |
| `flashscore` | `file_download` | 2026-11-01 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 7 | 0 | 0 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 0 product fixture obs (Stage 23 gap) |
| `football_data_org` | `http_api` | 2026-09-30 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 290 | 0 | 6,281 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 6,281 match maps invisible to Stage 23 |
| `football_data_uk` | `file_download` | 2026-09-04 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 122 | 10 | 245,022 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 245,022 match maps & 10 match obs invisible to Stage 23; only provider with `provider_sync_runs` (1 run, 2026-09-04) |
| `fotmob` | `http_api` | 2026-10-09 | `CONDITIONAL` (`OPERATIONAL`, 2026-12-08) | `FULL` / `FULL` | `ENABLED` | 0 | 87,567 | 0 | 113,759 | 295,639 | 481,251 | Active, awaiting initial assessment | Previously suspended 2026-12-06, reactivated 2026-12-08 without PIC assessment |
| `official_a_leagues` | `http_api` | 2026-11-27 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 1 | 0 | 1 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 1 match map invisible to Stage 23 |
| `pitchapi` | `http_api` | 2026-10-09 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 69,910 | 0 | 5,723 | 16,786 | 85,307 | Active, awaiting initial assessment | Baseline trust; never PIC-assessed |
| `soccerway` | `file_download` | 2026-11-01 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 56,751 | 0 | 84,971 | 404,997 | 6,462 | Active, awaiting initial assessment | Baseline trust; 7,905 open coverage gaps; never PIC-assessed |
| `statsbomb_open_data` | `git_repository` | 2026-08-30 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 8 | 1,034 | 1,034 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 1,034 match obs/maps invisible to Stage 23 |
| `understat` | `file_download` | 2026-11-01 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 2 | 0 | 0 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 0 product fixture obs (Stage 23 gap) |
| `whoscored` | `file_download` | 2026-11-01 | `CONDITIONAL` (`BASELINE`, 2026-12-05) | `FULL` / `FULL` | `ENABLED` | 0 | 1 | 0 | 0 | 0 | 0 | Active, awaiting initial assessment | Baseline trust; 0 product fixture obs (Stage 23 gap) |
| `btfscores` | `http_api` | 2026-12-16 | `RESTRICTED` (`NEW_PROVIDER`, 2026-12-16) | `STAGING_ONLY` / `NONE` | `NULL` | 0 | 460 | 0 | 0 | 55,260 | 0 | Staging / pending admission | `DEPENDENT` on `btfstats` per `policy-v1.json`; 55,260 unlinked staging obs (430 matches) |
| `statsultra` | `http_api` | 2026-12-16 | `RESTRICTED` (`NEW_PROVIDER`, 2026-12-16) | `STAGING_ONLY` / `NONE` | `NULL` | 0 | 0 | 0 | 0 | 0 | 0 | Staging / pending admission | Zero data ingested |
| `opta_power_rankings` | `http_api` | 2026-12-18 | `RESTRICTED` (`NEW_PROVIDER`, 2026-12-18) | `STAGING_ONLY` / `NONE` | `NULL` | 0 | 0 | 0 | 0 | 0 | 0 | Staging / pending admission | Zero data ingested (`opta_men_club_rankings` = 0, `opta_women_club_rankings` = 0) |
| `openfootball` | `git_repository` | 2026-09-30 | `SUSPENDED` (`INTEGRITY`, 2026-12-02 / 2026-12-05) | `NONE` / `CONFIRMED_ONLY` | `ENABLED` | 0 | 1 | 0 | 90,036 | 24 | 0 | Suspended | **`TRUST = SUSPENDED` vs `INTENT = ENABLED`** conflict; 55,045 active `OPERATOR_HOLD` quarantines |

### 1.2 Orphaned Test-Artifact Rows (30)

- **Pattern:** `provider_<uuid>` (`28` rows) and `provider_sprint2_<uuid>` (`2` rows), all `source_type = git_repository`, created between `2026-08-29` and `2026-09-05`.
- **Data footprint:** `0` `match_provider_mappings`, `0` `match_observations`, `0` `product_provider_fixture_observations`, `33` test `source_snapshots`.
- **State / Conflict:** All 30 were erroneously assigned `CONDITIONAL / FULL / FULL / ENABLED` by baseline migration `20261205024733_provider_control_ledger`. Classification: **Unknown / inconsistent state** (cleanup / retirement candidate).

### 1.3 External Prediction Sources Note (`football.external_prediction_sources`, 16 rows)

`football.external_prediction_sources` is governed separately from `football.providers`, with `18,226` total rows in `football.external_predictions` across `13` sources:

- **`predictz` inconsistency:** `5,995` rows exist in `football.external_predictions`, while `external_prediction_sources.adapter_status = NOT_IMPLEMENTED` and `automated_access_status = REVIEW_REQUIRED`.
- **`btfstats` dependency:** `4,694` rows in `football.external_predictions` (`adapter_status = ENABLED`). Per `config/provider-integrity/policy-v1.json`, `btfscores` and `btfstats` are explicitly `DEPENDENT` and must never independently corroborate each other.
- **`forebet`:** `automated_access_status = TECHNICALLY_UNAVAILABLE`, `adapter_status = DISABLED` (anti-bot HTTP 403; no circumvention attempted).
- **`soccervital_ai`:** `automated_access_status = REVIEW_REQUIRED`, `adapter_status = NOT_IMPLEMENTED` (governed separately from `soccervital`).

### 1.4 Live Control-Plane Tables Snapshot

| Table | Row Count | Notes |
| --- | ---: | --- |
| `provider_integrity_policies` | 1 | Policy V1 |
| `provider_integrity_assessments` | 3 | `soccervital` only (`2026-12-13` x2, `2026-12-15` x1) |
| `provider_integrity_findings` | 3 | All `soccervital`, `RESULT_CONTRADICTED`, `SUSPECTED` |
| `provider_integrity_incidents` | 0 | Newly deployed from PR #1566; unpopulated |
| `provider_integrity_incident_events` | 0 | Newly deployed from PR #1566; unpopulated |
| `provider_integrity_recurrence_fingerprints` | 0 | Newly deployed from PR #1566; unpopulated |
| `provider_history_requalification` | 8 | All completed (`openfootball`: 1; `fotmob`: 2; `soccervital`: 2; `statsultra`: 1; `btfscores`: 1; `opta_power_rankings`: 1) |
| `provider_model_input_fence` | 1 | Active singleton (`2026-12-05 13:12:30+00`) |
| `owner_confirmations` | 0 | No owner confirmation records persisted in DB |

---

## 2. Suspended or Restricted Providers Investigation (Deliverable 2)

### 2.1 `openfootball` — **SUSPENDED**

- **Why suspended:** Integrity suspension decided `2026-12-02 15:34:04+00` (`actor=owner`), restated by migration `20261205024733_provider_control_ledger` (`control_seq=15`, `TRUST=SUSPENDED`, `canonical_level=NONE`, `model_input_level=CONFIRMED_ONLY`, `cause=INTEGRITY`) due to confirmed systematic defects across upstream files and historical parsing (result blocks in `2025-26/en.3.json` & `en.4.json`, restart dates in `2019-20`, nominal round dates in `2025-26/it.2.json`, `-1h` local kickoff offsets, duplicate `-full.json` / `ru.2.json` files, parser v1 UTC mistakes, missing country timezones, orphaned team IDs, and unstable position-based match IDs).
- **Whether original cause is resolved:** Repository root-cause fixes (Stages 10a–10f) are merged on `main`, and `config/provider-integrity/policy-v1.json` validates cleanly. Live data remediation has **not** been executed.
- **Required integrity assessment performed?** **No.** `0` live `FULL` or `VERIFICATION` assessments exist in `football.provider_integrity_assessments`.
- **Policy compliance:** Not met for reinstatement. `docs/evidence/pic-openfootball-audit-verification-2026-12-18.md` is strictly a **code/policy-wiring verification receipt**, not live data remediation or reinstatement.
- **Downstream damage / inconsistencies remaining:**
  - `90,034` distinct mapped matches (`90,036` mapping rows).
  - `55,045` active `OPERATOR_HOLD` quarantines (`openfootball-model-input-holds-v1` and `v2`, including `DUPLICATE_OF_ELIGIBLE_TWIN`: `24,643`; `DUPLICATE_OF_INELIGIBLE_TWIN`: `18,678`; `UNCORROBORATED`: `10,266`; `DUPLICATE_OF_INELIGIBLE_TWIN+KICKOFF_ERROR`: `529`; `DUPLICATE_OF_ELIGIBLE_TWIN+INTERNAL_DUPLICATE_FULL_FILE`: `341`; `CONFIRMED_CORRUPT_SCORE`: `179`; `KICKOFF_ERROR`: `179`; `INTERNAL_DUPLICATE_FULL_FILE`: `82`; `CONFIRMED_CORRUPT_DATE+DATED_BEFORE_SEASON_START`: `57`; `CONFIRMED_CORRUPT_DATE`: `44`; `DATED_BEFORE_SEASON_START`: `32`; `CONFIRMED_CORRUPT_SCORE_DATE`: `13`; `DISPUTED`: `2`).
  - `82,830` OpenFootball-only matches (`30,138` unquarantined).
  - `0` `high_probability_prediction_settlements` on OpenFootball-held fixtures.
  - `TRUST = SUSPENDED` conflicts with `INTENT = ENABLED` (`control_seq=16`).
- **Owner confirmation required?** **Yes.** `owner_confirmations` has `0` rows.
- **Reinstatement trial completed?** **No.**
- **Restored to active status?** **No.** Remains `SUSPENDED / NONE / CONFIRMED_ONLY`.

### 2.2 `fotmob` — **Previously Suspended, Reactivated Without PIC Assessment**

- **Why suspended:** Temporary operational suspension on `2026-12-06 22:29:20+00` (`control_seq=87`, `TRUST=SUSPENDED`, `canonical=NONE`, `model_input=FULL`, `cause=OPERATIONAL`, `AUTHORIZE_FOTMOB_TEMPORARY_SUSPENSION_V1`) and `INTENT=DISABLED` (`control_seq=88`) due to denied upstream access.
- **Whether original cause is resolved:** Access was restored prior to reactivation.
- **Required integrity assessment performed?** **No.** `0` rows in `provider_integrity_assessments` (only `provider_history_requalification` work IDs 2 & 3 completed, `89,737` and `89,048` fixtures processed).
- **Policy compliance:** Reactivated via owner directive `AUTHORIZE_FOTMOB_FULL_REACTIVATION_V1` on `2026-12-08 04:44:14+00` (`control_seq=89` `CONDITIONAL / FULL / FULL`, `control_seq=90` `INTENT=ENABLED`), **without** a completed PIC assessment.
- **Downstream damage / inconsistencies remaining:** `1,878` `fotmob/fotmob` self-conflicts in `product_source_result_conflicts` (`2026-10-12` to `2026-11-22`), `2,301` `TEAM_TIMESTAMP_CONFLICT` rows in `fixture_identity_ingestion_conflicts`, and `109,044` unlinked observations (`20,389` distinct matches out of `295,639` total).
- **Owner confirmation / trial:** Operational reactivation directive preceded PIC Stage 22. No `owner_confirmations` row or PIC `TRIAL` exists.
- **Current status:** Active (`CONDITIONAL / FULL / FULL / ENABLED`), awaiting initial PIC assessment.

### 2.3 `btfscores` — **RESTRICTED (Staging)**

- **Cause:** New provider registration (`2026-12-16 18:31:47+00`, `control_seq=94`, `cause=NEW_PROVIDER`).
- **Resolution / assessment / policy:** `0` PIC assessments; `55,260` staging observations (`430` distinct matches, `0` linked). Marked `DEPENDENT` on `btfstats` in `config/provider-integrity/policy-v1.json`.
- **Downstream damage:** None (`canonical_level=STAGING_ONLY`, `model_input_level=NONE`).
- **Owner confirmation / trial / activation:** None. Remains `RESTRICTED / STAGING_ONLY / NONE`.

### 2.4 `statsultra` — **RESTRICTED (Staging)**

- **Cause:** New provider registration (`2026-12-16 17:37:53+00`, `control_seq=93`, `cause=NEW_PROVIDER`).
- **Data / assessment:** `0` snapshots, `0` observations, `0` assessments.
- **Owner confirmation / trial / activation:** None. Remains `RESTRICTED / STAGING_ONLY / NONE`.

### 2.5 `opta_power_rankings` — **RESTRICTED (Staging)**

- **Cause:** New provider registration (`2026-12-18 02:03:38+00`, `control_seq=95`, `cause=NEW_PROVIDER`).
- **Data / assessment:** `0` snapshots, `0` observations, `0` club ranking rows (`opta_men_club_rankings=0`, `opta_women_club_rankings=0`), `0` assessments.
- **Owner confirmation / trial / activation:** None. Remains `RESTRICTED / STAGING_ONLY / NONE`.

---

## 3. Staging and Unapproved Providers (Deliverable 3)

| Provider | Trust State | Levels | Intent | Data Volume | Assessment | Admission Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| `btfscores` | `RESTRICTED` (`NEW_PROVIDER`) | `STAGING_ONLY` / `NONE` | `NULL` | 55,260 unlinked obs / 430 matches | None | Needs initial PIC assessment, fixture linking, independent corroboration (cannot use `btfstats`), and owner confirmation |
| `statsultra` | `RESTRICTED` (`NEW_PROVIDER`) | `STAGING_ONLY` / `NONE` | `NULL` | 0 | None | No ingested data; requires ingestion before PIC assessment and owner confirmation |
| `opta_power_rankings` | `RESTRICTED` (`NEW_PROVIDER`) | `STAGING_ONLY` / `NONE` | `NULL` | 0 | None | No ingested data; requires ingestion and rankings-aware assessment (Stage 23 `_load_generic_records` only reads fixture obs) |

*Note on `soccervital`:* `soccervital` was already promoted from `RESTRICTED / STAGING_ONLY / NONE` (`control_seq=91`, 2026-12-10) to `CONDITIONAL / FULL / FULL` (`control_seq=92`, 2026-12-15, `operation:admit-soccervital-v1`). It is **not** in staging and **not** `TRUSTED`; it remains `CONDITIONAL` with missing `INTENT` and open reconciliation/finding items (see Section 4).

---

## 4. SoccerVital Deep-Dive (Deliverable 4)

- **Actual Admission Status:** `CONDITIONAL / FULL / FULL` (`control_seq=92`, `2026-12-15 07:39:21+00`, `actor=operation:admit-soccervital-v1`, per `config/provider-integrity/admit-soccervital-v1.json`). **Intent conflict:** `INTENT = NULL`.
- **Completed Assessments:** 3 `FULL` assessments (`01a27049...` 2026-12-13, `population=803`, `verified=647`; `01a2719d...` 2026-12-13, `population=964`, `verified=761`; `01a278a4...` 2026-12-15, `population=1112`, `verified=904`, `agreement_by_provider: {soccerway: 864, pitchapi: 92, fotmob: 76}`, `excluded_same_feed: [api_football, soccervital]`).
- **Unlinked Observations Backlog (vs previously reported ~3,102):**
  - Total `product_provider_fixture_observations` for `soccervital`: **`26,453`** (`14,516` linked, **`11,937` unlinked** across `1,652` distinct matches and `226` competitions; kickoff window `2026-12-11` to `2026-12-19`).
  - **Breakdown by mapping and link status:**
    - **`9,469` observations (79.3%) / `722` distinct matches** (`9,305` pre-admission across `703` matches + `164` post-admission across `19` matches) **already have `match_provider_mappings` and later linked observations** → safely reconcilable via historical observation backfill/re-linking.
    - **`2,468` observations (20.7%) / `940` distinct matches** (`2,185` pre-admission across `789` matches + `283` post-admission across `151` matches; `545` `FINISHED`) have **never been linked** and have **no `match_provider_mappings`**.
- **Competition Alignment Gap:** **`0`** rows in `football.product_provider_competition_alignments` and **`0`** rows in `football.competition_provider_mappings` for `soccervital`.
- **Canonical Fixture Matchability (940 never-linked matches):**
  - **`380` (40.4%)** match an existing linked canonical fixture from another provider on **both exact team names + kickoff within ±3 hours**.
  - **`410` (43.6%)** match on at least one team name + kickoff within ±3 hours.
  - Remaining **~530–560** represent either missing canonical fixtures or team-name/identity resolution mismatches.
- **Open Integrity Findings & Conflicts:**
  - `3` `RESULT_CONTRADICTED` / `SUSPECTED_INVALID` findings in `provider_integrity_findings` covering `2` matches (`1641378`, `ethiopia_premier_league`, `[0,0]` vs `soccerway [0,1]`; `1602224`, `ghana_premier_league`, `[1,0]` vs `soccerway [1,1]`).
  - `1` `soccerway/soccervital` row in `product_source_result_conflicts` (`2026-12-16`).
  - `24` `TEAM_TIMESTAMP_CONFLICT` rows in `fixture_identity_ingestion_conflicts` (`2026-12-13` to `2026-12-18`).
- **Recommendation:** **Do NOT promote `soccervital` to `TRUSTED`.** Keep `CONDITIONAL` until: (1) explicit `INTENT` decision is recorded, (2) competition alignments are populated, (3) the `9,469` later-linked observations are reconciled and the `380` identifiable never-linked matches are investigated, and (4) the open `SUSPECTED` findings and `2026-12-16` conflict are adjudicated.

---

## 5. Providers Awaiting Reinstatement (Deliverable 5)

- **`openfootball` (only currently suspended provider):** Blocked sequentially on:
  1. Completion of PR #1566 live deployment (migrations `20261218200003` and `20261218200004`).
  2. Live `FULL` and `VERIFICATION` PIC assessments against `football.providers`.
  3. Governed Stage 16 / Stage 21 remediation of the `55,045` active `OPERATOR_HOLD` quarantines and reconciliation of the `TRUST=SUSPENDED` / `INTENT=ENABLED` conflict.
  4. Persisted owner confirmation in `owner_confirmations`.
  5. Completed Stage 22 reinstatement `TRIAL` assessment before any transition out of `SUSPENDED`.

---

## 6. Outstanding Historical Remediation Work (Deliverable 6)

### 6.1 Items Requiring Active Remediation

| Category | Provider(s) | Volume | Evidence / Breakdown |
| --- | --- | ---: | --- |
| Active `OPERATOR_HOLD` quarantines | `openfootball` | 55,045 | `openfootball-model-input-holds-v1` & `v2` (`24,643` dup of eligible twin, `18,678` dup of ineligible twin, `10,266` uncorroborated, `529` dup+kickoff, `341` dup+full-file, `179` corrupt score, `179` kickoff error, `82` internal dup, `57` corrupt date+pre-season, `44` corrupt date, `32` pre-season, `13` corrupt score+date, `2` disputed) |
| Active `PROVIDER_FINAL_DISAGREEMENT` quarantines | Cross-provider | 107 | Unreleased (`60` already released); **`99` downstream `high_probability_prediction_settlements`** reference actively disputed fixtures |
| Result review cases needing admin review | Cross-provider | 923 | `product_result_review_status = NEEDS_ADMIN_REVIEW` |
| Source result conflicts | `fotmob`, `api_football`, `soccerway`, `openfootball`, `football_data_uk`, `pitchapi`, `soccervital` | 2,030 | `fotmob/fotmob` (1,878), `api_football/soccerway` (112), `soccerway/soccerway` (20), `api_football/fotmob` (6), `openfootball/football_data_uk` (6), `soccerway/fotmob` (3), `football_data_uk/football_data_uk` (2), `soccerway/soccervital` (1), `api_football/pitchapi` (1), `fotmob/soccerway` (1) |
| Fixture identity ingestion conflicts | `football_data_uk`, `fotmob`, `api_football`, `soccerway`, `pitchapi`, `soccervital` | 15,469 | `KICKOFF_REVISED` (4,528), `PROVIDER_MATCH_ID_REUSED` (3,205), `TEAM_TIMESTAMP_CONFLICT` across 6 providers (6,661), `UNREVIEWED_CROSS_PROVIDER_FIXTURE` (1,075) |
| Open coverage gaps | `soccerway` | 7,905 | `QUEUED` (5,260), `AWAITING_EVIDENCE` (2,641), `COVERAGE_UNKNOWN` (4) |
| Open PIC `SUSPECTED` findings | `soccervital` | 3 (2 matches) | `1641378` (`ethiopia_premier_league`), `1602224` (`ghana_premier_league`) |
| Unlinked fixture observations | `soccervital` | 11,937 | `9,469` later-linked (reconcilable) + `2,468` never-linked across `940` matches (`380` exact team+kickoff candidates) |
| Unlinked staging observations | `btfscores` | 55,260 | `430` distinct matches (`STAGING_ONLY`) |
| Orphaned test-artifact providers | `provider_*` (30 rows) | 30 | `CONDITIONAL / FULL / FULL / ENABLED` baseline trust with `0` mappings/obs and `33` test snapshots |

### 6.2 Items Legitimately Closeable with Evidence

| Category | Volume | Rationale |
| --- | ---: | --- |
| `product_result_review_status = NO_LONGER_CONFLICTING` | 58 | Underlying disagreement no longer active; verify and close with audit receipt |
| Synthetic `reconciliation_conflicts` + `quarantine_records` pair | 1 + 1 | `2026-09-04` synthetic test artifact (`synthetic/statsbomb`, `synthetic/football-data`, `football-data-uk-p1-synthetic-score-conflict-v1`) |
| Non-OpenFootball interrupted-play `OPERATOR_HOLD` quarantines | 2 | `2026-11-27` organizer-evidence holds ("Original organizer evidence establishes interrupted play"); retain or close once organizer confirmation recorded |

---

## 7. Providers Awaiting Initial PIC Assessment & Stage 23 Coverage Gaps (Deliverable 7)

### 7.1 Real Providers Awaiting Initial PIC Assessment (16 of 17)

- **Have `product_provider_fixture_observations` (6 — ready for Stage 23 once PR #1566 deploy finishes):**
  `api_football` (11,917), `btfscores` (55,260 — staging), `fotmob` (295,639), `openfootball` (24 — use dedicated `openfootball` adapter), `pitchapi` (16,786), `soccerway` (404,997).
- **Zero `product_provider_fixture_observations` (10 — blocked on Stage 23 `_load_generic_records` gap or missing data):**
  - Data exists in legacy tables (`match_observations` / `match_provider_mappings`): `football_data_uk` (245,022 maps, 10 match obs), `football_data_org` (6,281 maps), `statsbomb_open_data` (1,034 maps, 1,034 match obs), `official_a_leagues` (1 map).
  - Snapshots only (`0` maps, `0` obs): `espn` (3), `flashscore` (7), `understat` (2), `whoscored` (1).
  - Zero data ingested: `statsultra` (0), `opta_power_rankings` (0).

### 7.2 Orphaned Test Providers (30)

All 30 `provider_*` / `provider_sprint2_*` rows have `0` assessments and should be **excluded from Stage 23 bulk assessment or retired** before running bulk assessments.

---

## 8. Prioritized Operational Action Register (Deliverable 8)

| Priority | Provider | Current status | Original issue | Required action | Dependency | Risk | Classification | Completion evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P0 | All (PIC Platform) | PR #1566 merged (`93fb7c45`), partially deployed | Migrations `20261218200003` and `20261218200004` not yet live at snapshot | Confirm full PR #1566 deployment and verify all PIC tables/API routes live | Deployment pipeline | Reinstatement and impact workflows unavailable in production | Operational task | `information_schema.tables` shows impact & reinstatement tables; admin API health checks pass |
| P0 | `openfootball` | `SUSPENDED / NONE / CONFIRMED_ONLY` (`INTENT=ENABLED` conflict) | Historical upstream/parser/identity defects; 55,045 active `OPERATOR_HOLD` quarantines | Run live `FULL` + `VERIFICATION` assessment, execute Stage 16/21 governed remediation, reconcile `INTENT`, obtain owner confirmation, run Stage 22 `TRIAL` | PR #1566 full deployment + owner approval | Corrupted/uncorroborated history or stale suspension conflict persists | Data remediation / Approval | Completed `FULL`, `VERIFICATION`, and `TRIAL` assessments; `owner_confirmations` row; resolved holds |
| P0 | Cross-provider (107 disputed) | Active `PROVIDER_FINAL_DISAGREEMENT` quarantines | 107 unreleased disputes affecting 99 `high_probability_prediction_settlements` | Adjudicate active disputes and verify/re-settle affected prediction settlements | PR #1566 incident/impact workflow | Wrongful or disputed prediction settlements remain live | Data remediation | 0 unreviewed disputed settlements; quarantine release receipts |
| P1 | `fotmob`, `api_football`, `pitchapi`, `soccerway` | `CONDITIONAL / FULL / FULL / ENABLED` (0 PIC assessments) | Never assessed under PIC; `fotmob` reactivated 2026-12-08 without assessment | Run Stage 23 assessments (do NOT auto-approve/reinstate) and triage any generated incidents | PR #1566 full deployment | Unassessed active providers continue feeding canonical & model inputs | Operational task | Completed `provider_integrity_assessments` rows for each provider |
| P1 | `football_data_uk`, `football_data_org`, `statsbomb_open_data`, `official_a_leagues` | `CONDITIONAL / FULL / FULL / ENABLED` (0 PIC assessments) | Stage 23 `_load_generic_records` only queries `product_provider_fixture_observations` (0 rows for these) | Extend Stage 23 loader to cover `match_provider_mappings`/`match_observations` (or dedicated adapters), then run initial assessments | Small focused code change | 252,338+ historical match mappings remain invisible to PIC | Code change | Unit tests + non-zero `population_count` assessments in DB |
| P1 | `soccervital` | `CONDITIONAL / FULL / FULL` (`INTENT=NULL`) | 11,937 unlinked obs (9,469 later-linked; 2,468 never-linked / 940 matches), 0 competition alignments, 3 open `SUSPECTED` findings, 1 result conflict | Record explicit `INTENT`, populate competition alignments, reconcile 9,469 later-linked obs, resolve 380 exact team+kickoff matches, adjudicate `1641378` & `1602224` | Owner/operator decision | Incomplete coverage & unresolved score contradictions under `CONDITIONAL` full model use | Data remediation / Approval | Non-null `INTENT`, aligned competitions, reduced unlinked backlog, adjudicated findings |
| P1 | `btfscores` | `RESTRICTED / STAGING_ONLY / NONE` | 55,260 unlinked staging obs (430 matches); 0 assessments; `DEPENDENT` on `btfstats` | Run initial PIC assessment against staging obs, link canonical fixtures, verify non-BTF independent corroboration before owner admission review | PR #1566 full deployment | Staging backlog stagnates without integrity evaluation | Operational task | Completed staging assessment; owner decision before promotion |
| P2 | Cross-provider (review/conflicts) | 923 `NEEDS_ADMIN_REVIEW`, 2,030 result conflicts, 15,469 ingestion conflicts, 7,905 `soccerway` coverage gaps | Historical unresolved backlogs across review, conflict, and coverage tables | Triage via PIC incidents/worklists; close 58 `NO_LONGER_CONFLICTING` cases + 1 synthetic 2026-09-04 pair with evidence | PR #1566 admin UI/API | Persistent noise obscures new integrity regressions | Data remediation | Declining open counts with linked incident/closure receipts |
| P2 | `provider_*` (30 orphaned rows) | `CONDITIONAL / FULL / FULL / ENABLED` | Aug–Sep 2026 test artifacts granted baseline trust by migration `20261205024733` | Confirm non-use and retire/disable (or filter out of Stage 23 bulk assessment) | Owner/operator confirmation | Pollutes registry and Stage 23 assessment sweeps | Data remediation | Retired/excluded records; 0 orphaned active providers |
| P2 | `predictz` (`external_prediction_sources`) | `NOT_IMPLEMENTED` / `REVIEW_REQUIRED` | 5,995 rows in `external_predictions` conflict with `adapter_status = NOT_IMPLEMENTED` | Reconcile registry metadata with actual ingestion state | Owner/engineering confirmation | Governance drift between source registry and live data | Operational task | Aligned `external_prediction_sources` status |
| P3 | `espn`, `flashscore`, `understat`, `whoscored`, `statsultra`, `opta_power_rankings` | `CONDITIONAL` (4 baseline, snapshots only) / `RESTRICTED` (2 staging, 0 data) | No fixture observation rows ingested | Confirm active roadmap status; ingest data (or formally deactivate unused providers) before running assessments | Product/owner decision | Empty `INSUFFICIENT_EVIDENCE` assessments | Monitoring / Operational task | Documented active/inactive disposition per provider |

---

## 9. Environment Reporting

| Item | Status |
| --- | --- |
| Development environment | Existing `mf-dev` containers reused; no new containers created |
| Container status | `mf-dev-postgres-1` (Up, healthy) and `mf-dev-redis-1` (Up, healthy) |
| Shared services | `postgres`, `redis` (worktree isolated DB `mf_dev_pic_provider_operational_87cd2824479a`, Redis namespace `mf:87cd2824479a:*`) |
| Operating DB audit access | Strictly read-only (`PGOPTIONS="-c default_transaction_read_only=on"`) against `football-forecasting-postgres-1` (`football`) |
| New containers | None created |
| Cleanup | No live DB records mutated; worktree isolated for docs/evidence PR |
