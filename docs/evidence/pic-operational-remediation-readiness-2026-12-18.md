# MatchForge — PIC Operational Remediation Readiness Report

- **Date:** 2026-12-18 (fresh read-only baseline captured after `2026-12-18T20:16:45Z`)
- **Follow-up to:** Mother PR #1566 (`93fb7c45`, merged `2026-12-18T20:12:40Z`) and Audit PR #1581 (`docs/evidence/pic-provider-operational-audit-2026-12-18.md`, preserved as historical evidence)
- **Operating DB Access:** Strictly read-only (`PGOPTIONS="-c default_transaction_read_only=on"`) against `football-forecasting-postgres-1` (`football`)
- **Programme Rule:** No provider was automatically approved, reinstated, suspended, or deleted.

---

## 1. Fresh Production Baseline vs Original Audit (PR #1581)

All four PR #1566 migrations are now **confirmed applied** in `public.goose_db_version`:

| Version | Applied | Timestamp (UTC) | Purpose |
| --- | --- | --- | --- |
| `20261218200001` | `t` | `2026-12-18 20:16:45` | Provider integrity incidents & events |
| `20261218200002` | `t` | `2026-12-18 20:16:45` | Recurrence prevention & fingerprints |
| `20261218200003` | `t` | `2026-12-18 20:16:45` | Downstream impact findings |
| `20261218200004` | `t` | `2026-12-18 20:16:45` | Evidence-driven provider reinstatement |

Baseline count comparison:

| Metric | Original Audit (PR #1581) | Fresh Baseline | Delta | Status |
| --- | ---: | ---: | ---: | --- |
| Total `football.providers` rows | 47 | 47 | 0 | 17 real + 30 orphaned UUID test artifacts |
| Real registered providers | 17 | 17 | 0 | Unchanged |
| `provider_integrity_assessments` | 3 | 3 | 0 | `soccervital` only (1/17 real providers) |
| `provider_integrity_findings` | 3 | 3 | 0 | `soccervital` `SUSPECTED` (2 matches) |
| `provider_integrity_incidents` | 0 | 0 | 0 | Schema live, unpopulated |
| `provider_integrity_recurrence_fingerprints` | 0 | 0 | 0 | Schema live, unpopulated |
| `owner_confirmations` | 0 | 0 | 0 | No owner confirmations persisted |
| Active OpenFootball `OPERATOR_HOLD` quarantines | 55,045 | 55,045 | 0 | Unchanged |
| Active `PROVIDER_FINAL_DISAGREEMENT` quarantines | 107 | 107 | 0 | Unchanged |
| `NEEDS_ADMIN_REVIEW` result review cases | 923 | 923 | 0 | Unchanged |
| `soccervital` unlinked fixture observations | 11,937 | 11,937 | 0 | Unchanged |

---

## 2. Stage 23 Assessment Coverage Defect — Fixed & Verified

### Root Causes Found and Fixed in This PR

1. **Single-table input blind spot (`python/football/src/football/product/provider_integrity/providers.py`):**
   - Previously, `_load_generic_records()` only queried `football.product_provider_fixture_observations`, returning `0` rows for 10 real providers — including data-bearing providers with verified normalized records:
     - `football_data_uk`: `245,022` `match_provider_mappings` → `51,491` scored `product_fixtures` (`10` `match_observations`).
     - `football_data_org`: `6,281` `match_provider_mappings` → `1,129` `product_fixtures` (`1,103` scored).
     - `statsbomb_open_data`: `1,034` `match_observations` (`1,034` mappings, `0` `product_fixtures`).
     - `official_a_leagues`: `1` `match_provider_mappings` → `1` scored `product_fixtures`.
   - **Fix:** Extended `_load_generic_records_with_sources()` to fall back cleanly to `football.match_observations` and `football.match_provider_mappings` joined with `football.product_fixtures`, recording exact `data_sources` and `input_status` (`ASSESSABLE` vs `NO_ASSESSABLE_RECORDS`). Extended `_attach_independent_scores()` to also read independent `FINISHED` scores from `match_provider_mappings` + `product_fixtures`.
2. **Empty-dataset health blind spot (`python/football/src/football/product/provider_integrity/engine.py`):**
   - Previously, `engine.complete()` returned empty `coverage = {}` and `health = {}` when `records == []`.
   - **Fix:** Explicitly emits `health = "INSUFFICIENT_EVIDENCE"` with `rule = "NO_ASSESSABLE_RECORDS"`, `acquired = 0`, `assessed = 0`, `ratio = 0.0`. An empty dataset can never be treated as clean integrity.
3. **Orphaned UUID test-artifact filtering (`providers.py`):**
   - Added `is_test_artifact_provider()` matching `^provider_(?:sprint2_)?[0-9a-f]{32}$` and excluded them by default from `list_registered_providers()` and `assess_all_providers()` (opt-in via `include_test_artifacts=True`).
4. **Duplicate/stale handler definitions (`scripts/release_operations.py`):**
   - Removed duplicate dictionary entries for `PROVIDER_POLICY_HANDLER`, `PROVIDER_IMPACT_HANDLER`, and `PROVIDER_REMEDIATION_HANDLER` and updated migration prerequisites from stale `20261218163001`/`20261218163003` to the applied versions `20261218200001`/`20261218200003`.

---

## 3. Programme Disposition Across All 10 Completion Criteria

| # | Area | Current Live Evidence | Status Classification | Next Required Action |
| --- | --- | --- | --- | --- |
| 1 | Real provider assessment & disposition | Stage 23 fix implemented in code; live DB still has `1/17` real providers assessed (`soccervital` only) | **Implemented** / **Pending governed live execution** | Deploy PR, then execute Stage 23 assessments across all 16 remaining real providers |
| 2 | Never treat missing input as clean | `engine.complete()` now persists `INSUFFICIENT_EVIDENCE` (`NO_ASSESSABLE_RECORDS`) | **Implemented & verified** | None beyond deployment |
| 3 | OpenFootball remediation & reinstatement | `SUSPENDED / NONE / CONFIRMED_ONLY` (`INTENT=ENABLED` conflict), `55,045` active `OPERATOR_HOLD`, `82,830` OF-only matches (`30,138` unquarantined), `0` live assessments, `0` owner confirmations | **Legitimately retained restriction** / **Pending governed operation & owner approval** | Run `FULL` + `VERIFICATION` assessments, Stage 16/21 remediation, persist `owner_confirmations`, run Stage 22 `TRIAL` |
| 4 | SoccerVital reconciliation | `CONDITIONAL / FULL / FULL` (`INTENT=NULL`), `11,937` unlinked obs (`9,469` later-linked across `722` matches; `2,468` never-linked across `940` matches with `380` exact team+kickoff candidates), `0` competition alignments, `3` `SUSPECTED` findings (`1641378`, `1602224`), `1` `soccerway/soccervital` conflict | **Legitimately retained `CONDITIONAL`** / **Pending governed remediation** | Reconcile `9,469` later-linked obs, populate competition alignments, adjudicate `1641378`/`1602224`, record explicit `INTENT` |
| 5 | FotMob reactivation evaluation | Reactivated `2026-12-08` without PIC assessment; `1,878` self-conflicts, `2,301` `TEAM_TIMESTAMP_CONFLICT`, `109,044` unlinked obs | **Pending governed live assessment** | Run initial Stage 23 `FULL` assessment and evaluate incidents before changing trust |
| 6 | Downstream prediction & settlement impact | `107` active `PROVIDER_FINAL_DISAGREEMENT` quarantines affecting `99` HP settlements (`api_football`/`soccerway`: `98` fixtures, `87` HP settlements; `soccerway`/`soccerway`: `5` fixtures, `12` HP settlements; `api_football`/`fotmob`: `2`, `0`; `fotmob`/`soccerway`: `1`, `0`; `soccerway`/`soccervital`: `1`, `0`). Plus `923` `NEEDS_ADMIN_REVIEW` and `2,030` source result conflicts | **Investigated** / **Pending governed adjudication** | Adjudicate disputed fixtures with authoritative evidence before altering any settled outcome |
| 7 | Historical data-quality backlogs | `15,469` ingestion conflicts, `7,905` open `soccerway` coverage gaps, `55,260` `btfscores` staging obs (`STAGING_ONLY`), `58` `NO_LONGER_CONFLICTING` review cases, `1` synthetic `2026-09-04` pair | **Inventoried** / **Pending governed triage** | Close stale/synthetic items with evidence; triage active conflicts via PIC incidents |
| 8 | Orphaned test registrations | `30` Aug–Sep 2026 `provider_*` UUID rows (`0` mappings/obs, `33` test snapshots); now filtered out of Stage 23 by default | **Mitigated in code** / **Pending owner-approved cleanup** | Verify snapshot references and retire/disable rows |
| 9 | Production migrations & workflows | `20261218200001`–`20261218200004` confirmed applied at `2026-12-18T20:16:45Z`; duplicate/stale handler definitions in `release_operations.py` fixed | **Verified** | Deploy PR |
| 10 | External prediction source inconsistencies | `predictz`: `5,995` rows (`2026-12-10`..`2026-12-18`, `0` linked via `ep.fixture_id`), `adapter_status = NOT_IMPLEMENTED`. `btfstats`: `4,694` rows (`2026-12-16`..`2026-12-18`, `0` linked via `ep.fixture_id`), `DEPENDENT` on `btfscores`. `soccervital`: `2,577` rows (`2026-12-04`..`2026-12-18`, `0` linked via `ep.fixture_id`) | **Investigated** / **Pending governance alignment** | Reconcile `predictz` metadata; retain `DEPENDENT` exclusion between `btfstats` and `btfscores` |

---

## 4. Explicit Boundary Statement

**The operational remediation programme is NOT complete as of this PR.** This PR resolves the **Stage 23 code defects**, **empty-dataset safety guard**, **UUID test-artifact filtering**, and **stale release handler prerequisites**, and provides the verified fresh production baseline. Live provider assessments, OpenFootball remediation/reinstatement, SoccerVital reconciliation, disputed settlement adjudication, and orphaned provider retirement remain **post-deployment governed operational work requiring explicit evidence and (for reinstatement/retirement) owner approval**.

---

## 5. Environment Reporting

| Item | Status |
| --- | --- |
| Development environment | Existing `mf-dev` containers reused; no new containers created |
| Container status | `mf-dev-postgres-1` (Up, healthy) and `mf-dev-redis-1` (Up, healthy) |
| Shared services | `postgres`, `redis` (isolated worktree DB `mf_dev_pic_stage23_coverage_fix_150b144c314c`, Redis namespace `mf:150b144c314c:*`) |
| Operating DB audit access | Strictly read-only (`default_transaction_read_only=on`) against `football-forecasting-postgres-1` (`football`) |
| New containers | None created |
| Cleanup | No live production records mutated |
