# Data Provider Control and Integrity Center

Status: **design for a mandatory V3 deliverable; not implemented beyond PR #721
(provider admission gate, OpenFootball suspended), PR #723 (OpenFootball
model-input holds), PR 3 below (holds for the remaining unverified OpenFootball
rows) and PR 4 (control ledger, effective permission, scoped guards on the three
PR #721 tables).** The requirement is section 20 of the owner's 2 December
2026 master directive `AUTHORIZE_COMPREHENSIVE_PROVIDER_DATA_INTEGRITY_REMEDIATION_AND_PREVENTION_V1`.
PR 2 of the [sequence below](#9-pr-sequence) records it as an
[owner decision](../evidence/owner-decision-provider-data-integrity-2026-12-02.json).

This document sets the state model, enforcement, integrity assessment, incidents,
remediation, downstream impact, Admin API and pages, V3 ownership and PR order.
It changes no status: [project status](../project-status.json) and the
[V3 graph](../../config/v3-programme.json) remain the authority for gate and row
state. When the work is finished, its lasting rules move into
[provider admission](../source-acquisition.md#provider-admission) and the plan
sections here (8 and 9) are retired, following the
[documentation lifecycle](../README.md#documentation-lifecycle).

Paths below are repository-relative; Python modules are under
`python/football/src/football/` and Go files under `go/api/internal/app/` unless a
full path is given. Line numbers are at `194b2c36`.

## Starting point

Reuse these; do not build parallel versions.

| Need | Existing mechanism | Where |
| --- | --- | --- |
| Provider registry | `football.providers` (id, code, name, source_type). Writers register a provider on first use | `product/historical_backfill.py:919`, `product/official_results.py:625` (`official_<publisher>`), six other insert sites |
| Trust decisions | Append-only `football.provider_admission_decisions` and the `provider_admission_current` view | `infrastructure/migrations/20261202122241_provider_admission_decisions.sql` |
| Database refusal | `reject_suspended_provider_write()` on `source_snapshots`, `match_provider_mappings` and `product_team_match_history`; PROVIDER-scope `SUSPENDED` only | same migration, lines 45–75 |
| Entry refusal | `require_provider_admitted()`; OpenFootball import, composite syncs, history-derived fixtures | `product/provider_admission.py:25`, `product/openfootball.py:224`, `product/cli.py:1346`, `product/sync_history.py:632` |
| Model-input holds | `product_result_quarantines` (`OPERATOR_HOLD`, `PROVIDER_FINAL_DISAGREEMENT`) → `record_product_history_decisions()` → `product_eligible_history_at()` | migrations `202611200100`, `20261127104415` (line 195), `202610121100` (line 255); PR #723 handler `provider-integrity-holds@1` (25,393 OpenFootball holds); PR 3 handler `provider-integrity-holds@2`, which reads `config/provider-integrity/<operation id>.json` (29,652 more) |
| Cross-provider conflicts | `product_result_disputes`, `product_source_result_conflicts`, `product_live_score_discrepancies`, official result decisions and refusals, `fixture_identity_resolutions` | migrations `202611200100`, `202609300400`, `20261123070013`, `20261122024430` |
| Scoped authority and coverage | `provider_resource_authority`, `provider_resource_capabilities`, `provider_resource_coverage` | migrations `202610180300`–`202610180500` |
| Lineage | `dependency_edges`, `derived_state_events` (canonical path); `product_match_history_decisions` (when each history row was eligible); cutoffs and input digests on `product_forecasts`, `product_model_forecasts`, `product_model_artifacts`; `product_fixture_effects` (effect journal); `product_read_reports` | migrations `202609020900`, `202609290100`, `202610070100`, `20261128091304`, `202610200100` |
| Terminal dispositions | `resolution_disposition_rules`, `resolution_case_dispositions`; `DELETED` only after `TERMINAL_IRRECOVERABLE` | migration `20261202011526`, `product/resolution_dispositions.py:98` |
| Work and fencing | `work_items` leases, generations, `BLOCKED`, publication fence | migration `202610180700`, `work/storage.py` |
| Sync dispatch | `CommandSyncRunner.Start` (every scheduled and manual sync), `Stop`, `Eligibility` | `admin_sync.go:314`, `admin_sync.go:976`, `admin_sync_eligibility.go:35` |
| Admin authorization | Loopback with trusted Origin or bearer token (`adminAccess`); owner credential or session (`ownerApproved`, which also accepts the `MATCHFORGE_ADMIN_CLI_TOKEN` bearer) | `admin_access.go:14`, `owner_session.go:107`–`110` |
| Post-deployment work | Declarations, handlers, release ledger, pause and resume | `scripts/release_operations.py`, `scripts/release_operation_worker.py` |
| Committed events | `product_events`; entity types `fixture`, `sync_run`, `report`, `prediction` | migration `202611180100`, line 20 |

Gaps this design closes, from the 2 December OpenFootball audit and the code:

- Only a PROVIDER-scope `SUSPENDED` decision is enforced; the other scope kinds
  are stored but ignored.
- Several writers bypass the three triggers ([inventory](#pathway-inventory)).
  `product_fixtures` writes do not record which provider caused them.
- Routine enablement lives in environment flags that need a restart
  (`MATCHFORGE_FOTMOB_ENABLED`, `MATCHFORGE_PITCHAPI_ENABLED`,
  `MATCHFORGE_PITCHAPI_LIVE_ENABLED`, `MATCHFORGE_SOCCERWAY_ENABLED`,
  `MATCHFORGE_SOCCERWAY_LIVE_ENABLED`, `MATCHFORGE_HISTORY_SYNC_ENABLED`;
  `config.go:137`–`244`).
- No assessment is persisted. There is no score or kickoff plausibility check and
  no cross-source check before a first final. Identity admission runs after writes.
- The disposition ledger cannot delete a record proven invalid, only an
  irrecoverable one.

## 1. State model

### Five separate things

| Concept | Meaning | Stored in | Changed by | Effect on admission |
| --- | --- | --- | --- | --- |
| Administrative intent | Should MatchForge fetch from this provider now, per channel (`SCHEDULED`, `MANUAL`, `BACKFILL`) | Ledger rows with `kind = 'INTENT'`: `ENABLED` or `DISABLED` | Admin, with owner approval | None. Disabling stops fetching; it never changes trust or what is already admitted |
| Trust | What the provider may admit, per scope: `TRUSTED`, `CONDITIONAL`, `RESTRICTED`, `SUSPENDED`, with admission levels | Ledger rows with `kind = 'TRUST'` | Admin, release operations, migrations | Sets the ceiling |
| Automated restriction | A trust decision written by the integrity policy | Ledger rows with `origin = 'AUTOMATED'`, `cause = 'INTEGRITY'`, policy version and incident | Policy evaluator only | Only lowers |
| Health | `HEALTHY`, `DEGRADED`, `WARNING`, `CRITICAL` or `INSUFFICIENT_EVIDENCE` per scope, from evidence | Recorded on each assessment run; current value computed on read | Assessment runs | None by itself. Only a recorded restriction changes permission |
| Effective permission | What a given fetch or write may do now | Computed by `football.provider_permission()`; never stored as state | Nothing writes it | The answer every check uses |

The environment flags stay as a runtime ceiling (credentials and capability are
present). The Admin shows "runtime switch off" separately from "disabled by an
administrator". Routine enable and disable become `INTENT` decisions, so they
need no restart.

### Ledger extension

`football.provider_admission_decisions` stays the one append-only ledger for
intent, trust and automated restrictions. Add:

| Column | Values | Purpose |
| --- | --- | --- |
| `kind` | `TRUST` (default; the existing row), `INTENT` | Separates intent from trust |
| `channel` | `ALL`, `SCHEDULED`, `MANUAL`, `BACKFILL` | `INTENT` rows only; `TRUST` rows use `ALL` |
| `scope_kind` | adds `SOURCE_REVISION` | Restriction by upstream revision |
| `state` | `TRUST`: the four existing values; `INTENT`: `ENABLED`, `DISABLED` | Checked per kind |
| `canonical_level`, `model_input_level` | `FULL`, `CONFIRMED_ONLY`, `STAGING_ONLY`, `NONE` | See [levels](#levels-and-ceilings) |
| `cause` | `BASELINE`, `NEW_PROVIDER`, `INTEGRITY`, `LICENSING`, `OPERATIONAL` | An `INTEGRITY` hold is lifted only by [reinstatement](#re-enabling-versus-reinstatement) |
| `origin` | `MANUAL`, `AUTOMATED`, `MIGRATION`, `OPERATION` | Who made the decision |
| `policy_version`, `incident_id`, `assessment_id`, `owner_confirmation_id` | References; `owner_confirmation_id` is `UNIQUE` | Required by the origin and transition rules |
| `previous_decision_id` | Decision it replaces at the same key | Previous and new state in the audit |
| `control_seq` | From sequence `football.provider_control_seq` | Decision version |
| `effective_before`, `effective_after` | JSON summary from `provider_permission()` at write time | The effective operational result, in the audit |

The current-state view becomes the latest row per (provider, `kind`, `channel`,
`scope_kind`, `scope_value`). `INTENT` rows use PROVIDER scope only. Scope values
are MatchForge IDs (`competition_id`, `season_id`), ISO country codes, one of six
data types (`SCHEDULE`, `RESULT`, `IDENTITY`, `STATISTICS`, `LINEUPS`, `EVENTS`)
or an upstream revision. Names are never scope values.

`football.providers` gains `control_seq`, the provider's latest decision version.
Each decision updates it in the same transaction; writers lock that row
([concurrency](#concurrency-and-stale-permissions)).

### Levels and ceilings

| State | Fetch | `canonical_level` | `model_input_level` |
| --- | --- | --- | --- |
| `TRUSTED` | Per intent | `FULL` | `FULL` |
| `CONDITIONAL` | Per intent | `FULL` | `FULL` or `CONFIRMED_ONLY` |
| `RESTRICTED` | Per intent; kept as evidence | `CONFIRMED_ONLY` or `STAGING_ONLY` | `FULL`, `CONFIRMED_ONLY` or `NONE` |
| `SUSPENDED` | None in the operating database; investigations read file mirrors or use an isolated database | `NONE` | `FULL`, `CONFIRMED_ONLY` or `NONE` |

- `FULL`: the normal qualification rules decide (identity trust, quarantines,
  official-result authority).
- `CONFIRMED_ONLY`: a record is admitted only when an independent permitted
  provider, or an accepted official result, reports the same value for the same
  MatchForge fixture through the accepted representative in
  `fixture_identity_resolutions`, or (from PR 13) a verification run recorded the
  record `VERIFIED` against an independent source. Unresolved identity means not
  confirmed.
- `STAGING_ONLY`: raw bytes and typed observations are kept; nothing canonical is
  written.
- `NONE`: nothing.

A model-input level above `NONE` under `RESTRICTED` or `SUSPENDED` applies to rows
admitted before the decision. The decision states it, and the Admin shows how
many rows it keeps in model input.

### Effective permission

`football.provider_permission(provider, operation, channel, scope)` returns
`(level, reasons, control_seq)` for operation `FETCH`, `CANONICAL` or
`MODEL_INPUT`:

1. An unknown provider, or one without a PROVIDER-scope `TRUST` decision, gets
   `NONE`.
2. `FETCH` is `NONE` if any applicable `INTENT` row (the channel or `ALL`) is
   `DISABLED`, or an applicable `TRUST` decision is `SUSPENDED`. Investigations
   and trials of a suspended provider read file mirrors or write to an isolated
   database. The operating database has no investigation channel, and
   `experimental_connection()` (`storage/experimental.py:74`) refuses the
   operating target.
3. Every current `TRUST` decision whose scope matches the record (provider,
   country, competition, season, data types, revision) applies, and the most
   restrictive level wins. A narrower decision can only lower what the provider
   decision allows. "Suspended except competition X" is written as a
   provider-level reinstatement plus narrower holds. A stale narrow `TRUSTED` row
   therefore never bypasses a later provider-wide suspension.
4. With `approved_revision` set on the provider decision, a record from another
   or unknown revision gets at most `STAGING_ONLY`.
5. If the record's scope value is unknown (for example a competition not yet
   mapped) and the provider has a current decision of that scope kind below
   `FULL`, the lowest such level applies.
6. Any error is `NONE` for callers; the database guard raises.

`reasons` lists each decision that limited the result (ID, state, cause, scope,
origin), so every refusal can be explained.

### Transitions

A BEFORE INSERT trigger on the ledger enforces these rules, so they also bind the
release agent's bootstrap login and migrations (G1 left the admin plane on that
login). The only runtime write path is the SECURITY DEFINER routine
`football.record_provider_decision()`; in `config/v3-ownership-matrix.json` the
ledger's writer becomes `routine`. Agents and release operations call the same
routine through a CLI command, which cannot reinstate.

A decision is a **raise** when it raises the state or either level, or when it
clears or changes `approved_revision`.

| From (current row at the key) | To | Allowed when |
| --- | --- | --- |
| None: a provider registered after rollout | `RESTRICTED`, cause `NEW_PROVIDER`, canonical `STAGING_ONLY`, model input `NONE` | Written by a trigger on `football.providers` insert, whichever code registers the provider |
| `RESTRICTED` with cause `NEW_PROVIDER` | A raise | For `official_<publisher>`: the first owner-approved activation of one of its official-source scopes. For any other provider: `CONDITIONAL` with canonical `FULL`, cause `OPERATIONAL`, the owner's decision in `evidence.owner_decision`, and the `assessment_id` of a completed `FULL` assessment of it: under the current policy, at most 7 days old, at least 100 records verified by independent providers, and no `CONFIRMED`, `SUSPECTED` or `DISPUTED` finding (`football.new_provider_assessed()`) |
| Any | A lower level, `RESTRICTED` or `SUSPENDED` | Reason and evidence. `AUTOMATED` also needs `policy_version` and `incident_id`. From PR 13, cause `INTEGRITY` needs an incident |
| `CONDITIONAL`; `RESTRICTED` or `SUSPENDED` with cause `BASELINE`, `LICENSING` or `OPERATIONAL` | A raise | Reason and evidence. `TRUSTED` needs the `assessment_id` of a completed assessment under the current policy that covers the scope and classified it `HEALTHY` |
| Any with `approved_revision` set | `approved_revision` cleared or changed | A completed `TRIAL` assessment of the new revision with no `CONFIRMED` or `SUSPECTED` finding. Under an `INTEGRITY` hold it is a reinstatement |
| `RESTRICTED` or `SUSPENDED` with cause `INTEGRITY` (or a legacy row without cause) | A raise at that key | [Reinstatement](#re-enabling-versus-reinstatement) only |
| `ENABLED` / `DISABLED` (`INTENT`) | The other | Reason; never changes trust |
| Any | Any | Refused when `expected_control_seq` differs from `providers.control_seq` (stale decision) |

Where a transition needs evidence, it cites persisted rows (assessment, incident,
owner confirmation, receipt). The trigger checks that they exist and are in the
required state, so free text cannot lift a hold.

PR 4 ships these rules before assessments and incidents exist. Until PRs 5 and 13
land, it refuses every raise that needs them: `TRUSTED` and any revision change. A
`NEW_PROVIDER` raise citing an assessment is accepted since migration `20261213114007`. It refuses every
lift of an `INTEGRITY` hold until PR 22. The missing pieces only cause refusals,
so R14 never waits on R15.

A hold outlasts later lowerings at its key. While the current decision has cause
`INTEGRITY` (or is a legacy restriction without cause), every decision at that key
keeps cause `INTEGRITY` until reinstatement; while it has cause `NEW_PROVIDER`, it
keeps `NEW_PROVIDER` (or becomes `INTEGRITY`) until the provider is admitted. A hold
therefore cannot be relabelled `OPERATIONAL` by a lowering and then raised with a
reason alone. PR 4 also refuses `AUTOMATED` decisions and any `policy_version`,
`incident_id`, `assessment_id` or `owner_confirmation_id`, because none can be
verified before PRs 5, 9 and 13. Its canonical guard admits only `FULL`, so a
`CONFIRMED_ONLY` canonical level refuses until confirmation is checked, and a
`COUNTRY` restriction applies to every record of the provider, because no
competition has an ISO country yet (rule 5).

### Re-enabling versus reinstatement

**Re-enabling** changes intent after a manual disable. It needs owner approval and
a reason, and leaves trust unchanged. It cannot lift a restriction, because
effective permission is the minimum of intent and trust.

**Reinstatement** lifts an `INTEGRITY` hold at any scope. The trigger refuses it
unless:

- the hold has at least one linked incident, and every linked incident is
  `RESOLVED`, which already requires remediation receipts, recurrence prevention
  and a verification run ([section 4](#4-incidents-and-alerts)). A hold with no
  linked incident cannot be lifted;
- a controlled trial ingestion of the approved revision into an isolated
  database, followed by a `TRIAL` assessment, found no `CONFIRMED` or `SUSPECTED`
  finding;
- the provider decision pins `approved_revision` when the provider is versioned
  (`git_repository` or `file_download` source types). Changing the pin is itself
  a raise;
- the target is `RESTRICTED` with `CONFIRMED_ONLY`, or `CONDITIONAL` with model
  input `CONFIRMED_ONLY`. `TRUSTED` comes later through the assessment rule above;
- the decision cites an unused [owner confirmation](#owner-confirmations) of this
  exact decision at the provider's current `control_seq`.

The Admin lists each unmet requirement with the row that decides it. The same
rules apply to every suspended provider.

### Owner confirmations

Reinstatement and physical deletion need the owner's yes on the exact change.
`ownerApproved` is not enough for that, because it also accepts the
`MATCHFORGE_ADMIN_CLI_TOKEN` bearer that automation holds
(`owner_session.go:107`–`110`). PR 9 adds `football.owner_confirmations`, an
append-only table with one row per confirmation:

| Column | Holds |
| --- | --- |
| `confirmation_id` | Primary key |
| `subject_kind` | `DELETION_MANIFEST` or `REINSTATEMENT` |
| `subject_sha256` | The manifest's `manifest_sha256`, or the digest of the reinstatement decision |
| `control_seq` | For a reinstatement, the provider's `control_seq` the owner saw |
| `shown` | What the owner confirmed: tables, row counts, backup ID and rehearsal result; or the decision and its checklist |
| `session_expires_at`, `confirmed_at` | From the owner session |

- **Writer.** Only `POST /v1/admin/owner-confirmations` writes it, through the
  SECURITY DEFINER routine `football.record_owner_confirmation()`, which only
  `matchforge_api` may execute. The endpoint accepts an owner session
  (`X-MatchForge-Owner-Session`) from the Admin origin and refuses the bearer
  credential. `POST /v1/admin/owner-session` stops issuing sessions to requests
  without the Admin origin, and each issuance is logged.
- **Single use.** A reinstatement decision cites its confirmation in the
  `UNIQUE` ledger column `owner_confirmation_id`. A deletion run claims its
  confirmation once with a `REMEDIATION_STARTED` incident event (unique per
  confirmation), and every `DELETED` disposition of that run cites the same
  confirmation.
- **Checks.** The ledger trigger and the disposition validator both check that
  the confirmation exists, matches `subject_sha256`, and was given after the
  rehearsal it shows. For a reinstatement it must also match `control_seq`, so any
  later decision invalidates it. It must be unclaimed, or claimed by this run.
- **PR 9 delivery.** PR 9 ships the table, `record_owner_confirmation()`,
  `provider_decision_digest()`, the endpoint and the Admin-origin issuance limit.
  The ledger trigger and the disposition validator start requiring a confirmation
  in the PRs that allow reinstatement (22) and governed deletion. The Admin
  confirmation dialog ships with its first caller, the reinstatement checklist or
  a deletion manifest review, because no Admin page can request a confirmation
  before then.
- **Limit.** A session is still derived from the owner credential, so a process
  holding that credential could mint one. Agents and release operations never
  request owner sessions: they prepare and rehearse manifests, then wait for the
  confirmation.

### Baseline at rollout

The migration appends, for each existing provider, a `MIGRATION`-origin `TRUST`
decision (`CONDITIONAL`, cause `BASELINE`, both levels `FULL`, evidence
`{"basis": "admitted before governed admission"}`) and an `INTENT` row
(`ENABLED`, channel `ALL`). Behavior does not change, and nothing is labelled
`TRUSTED` without an assessment.

Providers registered later start `RESTRICTED` with cause `NEW_PROVIDER`,
canonical `STAGING_ONLY` and model input `NONE`, whichever of the eight insert
sites registers them (including `product/historical_backfill.py:919` and
`product/official_results.py:625`). An `official_<publisher>` provider is raised
by the first owner-approved activation of one of its official-source scopes, which
records `CONDITIONAL` with levels `FULL` in the same transaction (PR 8, through the
owner routine `official_source_admin_admit_provider()`, which also registers the
provider when no import has yet; a later activation leaves the provider's decision
unchanged). The
official-source registry still gates each scope. Any other new provider needs an
owner-approved decision citing an assessment of its staged data.

The OpenFootball row from PR #721 is restated with `previous_decision_id`:
`SUSPENDED`, cause `INTEGRITY`, canonical `NONE`, model input `CONFIRMED_ONLY`.
Directive section 2 requires unverified OpenFootball data to stay out of model
input and independently verified rows to be kept. PR 3 applies that now with a
second hold manifest (`openfootball-model-input-holds-v2`) for the hold handler,
whose version 2 takes the manifest named by the declaration; PR 7 enforces the
level and its [read fence](#where-permission-is-checked).

## 2. Enforcement

### Where permission is checked

1. **Database guards** are the final check. One guard function covers every
   write path, by stage: evidence (`FETCH` at least `STAGING_ONLY`), canonical
   (`CANONICAL`), and model input (`MODEL_INPUT` inside
   `record_product_history_decisions()`). They apply to every entry point, role,
   retry and resumed run.
2. **Python entry and batch checks.** `require_provider_permission()` runs before
   any fetch and again at each batch boundary (file, page, date window). An
   operation stops cleanly at a checkpoint instead of failing mid-batch, and does
   not spend request quota on data it cannot keep.
   PR 8 starts with OpenFootball, Football-Data.co.uk, FotMob and PitchAPI date
   windows and the API-Football product sync, and every composite step now skips a
   provider that is not permitted (`PROVIDER_NOT_PERMITTED`). Soccerway checks at
   entry and before every request, ending its session as `PROVIDER_NOT_PERMITTED`;
   each official-source fetch checks its `official_<publisher>` provider. Claims
   and Go dispatch follow.
3. **Go dispatch.** `CommandSyncRunner.Start` checks single-provider sync types
   before starting. Composite types run, and their steps skip with
   `PROVIDER_NOT_PERMITTED` (generalizing `_unless_suspended`, `cli.py:1346`).
   `Eligibility` returns the same reasons, so Data Sync shows why an operation is
   unavailable.
   PR 8 refuses `OPENFOOTBALL`, `FOOTBALL_DATA_UK`, `FOTMOB_SYNC`, `PITCHAPI_SYNC`,
   both Soccerway types and a provider-scoped `HISTORY_BACKFILL` with HTTP 409
   `PROVIDER_NOT_PERMITTED` while the provider's `FETCH` level is `NONE`, including
   retries and scheduled starts (which wait for the next tick). Queued manual
   Soccerway requests stay queued until fetching is permitted again.
4. **Work claims.** Claims of provider work check permission. Refused items move
   to `BLOCKED` with `PROVIDER_NOT_PERMITTED` and keep their cursors. When
   permission rises they are released in bounded batches; none is released while
   an `INTEGRITY` hold remains.
   PR 8 refuses the claim itself: the API-Football history worker and the
   FotMob and PitchAPI scope workers claim nothing while their provider may not
   fetch, so queued items keep their cursors and are claimed again once a
   decision permits fetching. Data Sync shows the provider's reason through
   `Eligibility` instead of a separate `BLOCKED` state.

**Read fence.** Requalifying every affected history decision after a decision
takes time. Until it finishes, `product_eligible_history_at(knowledge_time)`
applies the provider levels in force at `knowledge_time` itself. It excludes a row
whose scope is at `NONE`, or at `CONFIRMED_ONLY` while the row's latest decision
predates that level. Requalification then appends decisions made under the new
level, and confirmed rows pass the fence again. Earlier knowledge times see the
levels in force then, so reproducing an old forecast is unchanged. Every
model-input read goes through that function or its two scoped variants: forecast
refresh (`product/sync_forecasts.py`), the forecasting family views
(`forecasting/family_views.py:235`, `:307`), derived standings
(`product/derived_standings.py`) and statistics coverage
(`product/statistics_coverage.py:42`). PR 7 ships the fence in the same migration
as the model-input level, so it applies before requalification starts. The fence also
covers `product_eligible_team_history_at()` and
`product_eligible_fixture_history_at()`, which read the same decisions. The
whole-history function and the `product_eligible_match_history` view rebuild every
decision before a caller's `WHERE` applies, so a job that knows its teams or fixtures
uses the scoped variant, above all while it holds the identity lock. Each
`TRUST` decision queues its provider in `provider_history_requalification`, and the
scheduled report worker re-decides that provider's history in bounded batches
(`product/provider_requalification.py`). PR 7 landed in two parts: the migration,
fence and requalification, then the evaluation scripts and the architecture check
below.

Some evaluation scripts skip that function. They read the raw history table
without decisions, quarantines or provider levels, for inputs, targets and
labels: `scripts/run_full_coverage_v2_reevaluation.py:219`,
`scripts/run_full_coverage_v2_replacement_holdout.py:266`,
`scripts/run_full_coverage_v2_final.py:330`, `:729`,
`scripts/run_context_feature_evaluation_rerun.py:245`,
`scripts/qualify_full_coverage_v2_fresh_corpus.py:343`, `:549`, `:574`, `:604`
and `scripts/prepare_full_coverage_v2_replacement_holdout.py:278`, `:312`, `:486`.
PR 7 moves them onto `product_eligible_history_at()` at each run's knowledge
time (`product/eligible_history.py`), except two audits that stay raw: the
resolution-completeness precondition (`run_full_coverage_v2_final.py`) and the
retained inventory (`qualify_full_coverage_v2_fresh_corpus.py`). Results they already recorded stay as evidence and are not rerun. The
architecture check (`scripts/check_architecture_boundaries.py`) then refuses any
read of `product_team_match_history` outside an allowlist of writers, identity
maintenance and audits (`RAW_HISTORY_READS`, exact counts per file).

**Attribution.** `product_fixtures` has no provider column. Writers set
`matchforge.source_provider` and `matchforge.source_snapshot_id` with `SET LOCAL`
through one Python helper. Any session can set those values, so the guard does
not trust them alone. It refuses the write unless the named snapshot belongs to
the named provider and holds the written value for this fixture, as a provider
observation or history row from that snapshot. A forged attribution would need
another provider to have reported the same value. The channel is never taken
from a setting. The guard reads it from the run named by `matchforge.sync_run_id`
(`product_sync_runs.parameters.initiator`, written by the Go runner); a write
without a run counts as `MANUAL`, and Go dispatch remains the first intent check.
The effect journal trigger (`20261128091304_fixture_effect_journal.sql:28`)
records provider and snapshot in new columns. The guard first records
unattributed writes; once every writer in the inventory sets them, it refuses
unattributed changes to status, scores and kickoff.

PR 6 (`20261205071015`) stages the value check the same way. It refuses a partial
attribution, a snapshot of another provider, and a provider below `CANONICAL`
`FULL` for the fixture's scope. The journal's `attribution` column records
`OBSERVED` when a provider fixture observation, history row or match observation
from the snapshot holds every changed value. It records `UNMATCHED` when such rows
exist but none holds the values, and `SNAPSHOT` when the snapshot stored no such
row: API-Football and football-data.org keep the value only in the raw resource.
**Enforcement (PR 11, `20261214082708`).** The database refuses a creation or change
of a fixture's status, kickoff, scores or score basis unless it names exactly one
source. The rule sits in table triggers, so it also binds direct SQL, routines,
release operations and the superuser:

| Source named | Setting | Accepted when | Journaled as |
| --- | --- | --- | --- |
| Provider snapshot | `source_provider`, `source_snapshot_id` | The snapshot is that provider's, the provider is at `CANONICAL` `FULL`, and no row from the snapshot contradicts the values | `OBSERVED`, or `SNAPSHOT` when the snapshot has no row for the fixture |
| Kickoff correction | `source_correction_id` | The `fixture_kickoff_corrections` row records exactly this change for this fixture | `CORRECTION` |
| Reversed decision | `undoes_effect_id` | The change restores exactly the status and result that the named journal entry replaced, and the fixture still shows what that entry wrote | `UNDO` |

Rows journaled before the migration stay `UNATTRIBUTED`: their source is unknown and
is never filled in. A static check (`python/football/tests/test_fixture_attribution.py`)
refuses a writer that names no source, including rare paths that no test reaches.

A kickoff correction never supplies a score or a played status, and its evidence comes
only from providers at `CANONICAL` `FULL`.

Kept evidence:

- A provider observation's reported values never change and the row is never deleted.
  Freshness, the canonical fixture link and missing names may be filled in.
- A history row's score, kickoff and snapshot are guarded like its provider (pathway
  15), except a row that takes its canonical fixture's own kickoff. Every change
  appends a `product_match_history_decisions` row with the values, provider, snapshot
  and writer. Decisions older than the migration have no writer recorded.
- A fixture or history row is deleted only after its `deleted_fixtures` tombstone.
- Observations, history and fixtures cannot be truncated.
- Accepted external predictions and their bindings were already immutable, and
  `provider_mapping_history` already records every mapping change.

The previous build has writers that name no source, so the migration is not compatible
with it: the release fences writers, requires a verified backup and recovers forward.

Two limits remain. `SNAPSHOT` proves the provider and its permission, not the value. A
superuser can still disable a trigger; the runtime roles cannot.

### Pathway inventory

"Today" is the check in place at `194b2c36`. "DB" means the PR #721 trigger
(PROVIDER-scope `SUSPENDED` only).

| # | Pathway | Entry | Writes | Today | Planned |
| --- | --- | --- | --- | --- | --- |
| 1 | OpenFootball import | `product/openfootball.py:212` → `product/historical_backfill.py:105`, `:275`, `:782` | snapshots, matches, history, mappings | Entry check `:224`; DB | Permission at entry and per file; approved revision; scoped guards |
| 2 | Football-Data.co.uk import | `product/football_data_uk.py:382` → same store | same | DB | Same as 1 |
| 3 | History backfill and `sync-all` composites | `product/cli.py:1369`, `:1503` | via 1, 2, 5 | OpenFootball step skipped (`:1346`) | Per-provider step skip with reasons |
| 4 | API-Football product sync | `product/sync_storage.py:180`, `:291`, `:616`, `:770`; `product/sync_identity.py:276`, `:325`; `product/sync_responses.py:52`, `:106` | snapshots, mappings, history, `product_fixtures` | DB (not `product_fixtures`) | Attribution; canonical guard |
| 5 | FotMob and PitchAPI operational sync | `product/operational_provider_sync.py:30`, `:51` → `product/operational_store.py:51`, `:141`, `:217`, `:338`, `:633`; `product/operational_identity.py:232`, `:365`, `:673`, `:1184`, `:1549` | snapshots, observations, mappings, history, `product_fixtures` | DB (not observations, not `product_fixtures`) | Observation and canonical guards |
| 6 | Soccerway live, backfill and recovery | `product/cli.py:1111`, `:1147`, `:1202`; `product/soccerway_live.py:814` | observations, `product_fixtures` | Partly DB | Same as 5; Soccerway queue claim check (`soccerway_queue.go:142`) |
| 7 | Official results | `product/official_results.py:617`, `:657`, `:712`, `:761`, `:825` (`official_<publisher>`) | snapshots, mappings, observations, history, `product_fixtures`, applications | DB (not observations, not `product_fixtures`) | Guards; a new publisher starts at `STAGING_ONLY` until its first owner-approved scope activation; official-source scope admission still applies too |
| 8 | Statistics recovery | `product/statistics_recovery.py:181` → `publish_fixture_statistic_observations()` (`20261129124243`, line 49) | statistic observations | None | Guard in the routine; claim check (`:190`) |
| 9 | Lineups and context | `product/context_ingestion.py:181`, `:350` | `product_lineup_observations` | None | Guard (`LINEUPS`) |
| 10 | StatsBomb canonical | `ingestion/registration.py:198`; `ingestion/canonical.py:326`, `:516`, `:1503`; `ingestion/fixture_persistence.py:160` | snapshots, match and event observations | DB on snapshots only | Guards (`EVENTS`) |
| 11 | Football-Data.co.uk Phase 1B path | `providers/football_data_uk_registration.py:64`; `providers/football_data_uk_publication.py:170` | snapshots, match observations | DB on snapshots only | Guards |
| 12 | Retained-observation replays | `product/history_requalification.py:211`; `product/fixture_schedule.py:51`, `:105`; `product/identity_admission.py:601`; `product/operational_observations.py:428`; `product/official_sources.py:1251` | history, observations, `product_fixtures` from stored snapshots | None at entry | Permission at replay start; guards on value updates |
| 13 | Schedule corroboration | `product/schedule_corroboration.py:731` (update at `:782`) | `product_fixtures` kickoff | None | Attribution; `CANONICAL` (`SCHEDULE`) |
| 14 | Result supersession | `product/result_supersession.py:107` (`:134`) | `product_fixtures` scores | None | Attribution; `CANONICAL` (`RESULT`) |
| 15 | History corrections | `product/history_corrections.py:28` (`:62`) | history scores, snapshot | None (only `UPDATE OF source_provider_code` is guarded) | Guard `UPDATE OF home_goals, away_goals, kickoff_at, source_snapshot_id` |
| 16 | History-derived fixtures | `product/sync_history.py:613` (`:640`, `:659`) | `product_fixtures` | PROVIDER `SUSPENDED` predicate (`:632`, `:670`) | `provider_may_write_fixture()` predicate (full scope, from `provider_permission()`) and attribution per history snapshot |
| 17 | Fixture requalification | `product/fixture_requalification.py:133` (`:154`) | `product_fixtures` | None | Attribution |
| 18 | Reviewed kickoff script | `scripts/reviewed_fixture_kickoffs.py:107` (`:132`) | `product_fixtures` kickoff | None | Attribution to its `fixture_kickoff_corrections` row |
| 19 | Model-input admission | `record_product_history_decisions()` (`20261127104415`, line 195) | `product_match_history_decisions` | Quarantines, identity trust | `MODEL_INPUT` level |
| 20 | Go dispatch and schedules | `admin_sync.go:314`, `:1839`; `app.go:262`, `:314`, `:344`, `:374`, `:454`; routes `app.go:127`–`167` | Starts Python CLI jobs | None | Pre-start check, `Eligibility` reasons, stop on control events |
| 21 | Work claims | `work/storage.py:67`; `product/history_worker.py:39` | Claims | None | `BLOCKED` with `PROVIDER_NOT_PERMITTED` |
| 22 | Release operations | `scripts/release_operation_worker.py:1530` and other handlers | Holds, corrections, backfills | Handler checks | Holds are [exceptions](#documented-exceptions); a deletion waits for an [owner confirmation](#owner-confirmations) of its manifest; admitting writes pass the guards |

Forecast publication (`product/sync_forecasts.py:200`) writes only
`forecast_availability` on `product_fixtures`, which is not provider data and is
not guarded. Identity admission (`product/identity_admission.py`,
`product/team_admission.py`) still runs after writes; that is R08_ID's area, and
eligibility still passes row 19.

### Scope per write path

| Write path | Scope the guard reads |
| --- | --- |
| `source_snapshots`, `acquired_resources` | Provider, `source_revision`, channel from the run row named by `matchforge.sync_run_id` |
| `match_provider_mappings` | Provider; `matches.competition_id`, `season_id` |
| `product_team_match_history` | `source_provider_code`, `competition_id`, the fixture's season, the snapshot's revision; data types `RESULT` and `SCHEDULE` |
| `product_fixtures` | `matchforge.source_provider`; competition and season through `matches` |
| Provider observations, statistics, lineups, events | The row's provider and canonical fixture; data type from the table |
| `record_product_history_decisions()` | The history row's provider, competition, season and snapshot revision |

### Concurrency and stale permissions

- A decision checks `expected_control_seq` and updates
  `football.providers.control_seq` for its provider, holding the row lock until
  commit.
- A guarded write reads that provider row `FOR SHARE` once per transaction and
  provider, then evaluates permission.
  - Under READ COMMITTED a writer waits for an in-flight decision and then sees
    it, and a decision waits for writers that already hold the share lock. Each
    write is ordered wholly before or after each decision, so no write commits
    under a permission revoked before it.
  - Under REPEATABLE READ (team merges and resolution stages use it), if the
    provider row changed after the snapshot, PostgreSQL raises a serialization
    failure (40001). The caller's retry runs in a new transaction against the new
    decision.
- The guard caches the evaluated permission per transaction and scope. The
  implementing PR measures its insert overhead on a restored production copy and
  reports it against R12's workload budget.
- Admin actions send the `control_seq` they displayed; a mismatch returns 409
  with the current state, which also prevents two conflicting actions.

### Running, queued, retried and resumed operations

- **Running:** the next guarded write after a decision is refused. Python batch
  checks stop at the next boundary and record `PROVIDER_NOT_PERMITTED` with the
  cursor. The Go runner listens for provider control events and calls `Stop` for
  runs whose provider lost `FETCH` permission.
- **Queued:** the claim check moves the item to `BLOCKED`.
- **Retried:** a retry is a new claim and transaction, so all checks run again.
- **Resumed:** resuming from a cursor starts a new run: Start check, entry check,
  guards.
- **Restarts and deployments:** all state is in PostgreSQL.

### Documented exceptions

| Exception | Reason | Limit |
| --- | --- | --- |
| Identity maintenance on existing rows (team merges, competition rehoming, R08_ID corrections) | Must also apply to held rows, or a later reinstatement would revive stale identities. They never admit provider data | Eligibility is re-decided through the guarded `record_product_history_decisions()` |
| Containment writes: quarantine holds, ineligible decisions, deletions | They only reduce admission | Attributed to an incident |
| Investigations and trials of suspended providers | Assessments and trials need upstream data | Only read-only file mirrors or an isolated database. The operating database never accepts them: it has no investigation channel, and `experimental_connection()` (`storage/experimental.py:74`) refuses the operating target |
| Read-only audits and assessments | They admit nothing | REPEATABLE READ READ ONLY transactions |
| External prediction sources (`external_source_settings`) | Opinions, not football facts; never canonical data or model input; own lifecycle on the External Sources page | Listed as not applicable, with a link; settlement exposure is traced through R11 |
| Migrations that correct provider data | Reviewed SQL under migration safety | Guards still fire; the migration sets attribution |

## 3. Integrity assessment

### Tables

| Table | Holds |
| --- | --- |
| `football.provider_integrity_policies` | Append-only `(version, sha256, body, registered_at)`, loaded from `config/provider-integrity/policy-v<N>.json`. A change is a new version |
| `football.provider_integrity_assessments` | One run: provider, kind (`FULL`, `INCREMENTAL`, `VERIFICATION`, `TRIAL`, `IMPACT`), policy and method versions, knowledge-time watermark, population definition, `population_count`, `population_sha256`, outcome counts and health per scope, coverage, status, timings, evidence digest |
| `football.provider_integrity_findings` | One subject with a problem in one run: subject kind and ID, provider record (native ID, snapshot, revision), scope, outcome, flags, field, stored, raw and independent values, status, root-cause layer and key, recurrence fingerprint, evidence |

Clean records are counted in the run's per-scope counts and covered by
`population_sha256`, so findings stay proportional to problems.
`validation_runs` and `validation_findings` are not reused: they are bound to one
dataset version and snapshot, their scope stops at dataset, file, match, event
and lineup, and they carry no population or coverage. Findings cite them when
relevant.

### Method: stored, raw and independent values

For each record the engine compares:

1. the stored value (the database row);
2. the raw value, re-read from retained bytes with the parser at its recorded
   version and with the current parser;
3. independent values: other providers' values for the same match, matched by
   oriented MatchForge teams through accepted identity, competition and date
   within one day. Names never prove identity.

This separates upstream defects from MatchForge defects:

- stored differs from raw: internal. `PARSER` when a re-parse differs,
  `NORMALIZATION` for time or timezone conversion, or stale rows never re-parsed;
- stored equals raw and an independent source contradicts it: `UPSTREAM`;
- the same match twice in model input, or a provider team not linked to its
  club: `IDENTITY` or `ADMISSION`.

### Outcomes and flags

Each record in the population gets one outcome, in this precedence:
`CONFIRMED_INVALID`, `SUSPECTED_INVALID`, `DISPUTED`, `DUPLICATE`, `VERIFIED`,
`UNVERIFIABLE`, and `NOT_ASSESSED` for records the run did not reach. Outcomes sum
to the population. `CONFIRMED_INVALID` and `SUSPECTED_INVALID` mean the record's
worst finding has status `CONFIRMED` or `SUSPECTED` ([below](#confirmed-versus-suspected));
a `REFUTED` finding does not count against the record.

Flags can overlap: `SCORE`, `DATE`, `KICKOFF`, `STATUS`, `DUPLICATE_INTERNAL`,
`DUPLICATE_CROSS_PROVIDER`, `SEASON_ASSIGNMENT`, `IDENTITY_MISMATCH`,
`INCOMPLETE`, `DATE_ONLY`, `PROVIDER_ID_UNSTABLE`, `OUT_OF_SEASON`,
`HISTORICAL_REVISION`, `RECURRENCE`. Reports label flag counts as overlapping and
never add them to outcome counts.

Plausibility checks use rules, not statistical thresholds: a kickoff before the
season's first round or after its last, `FINISHED` before kickoff, a score that
contradicts the status, the same provider match twice, a provider ID that resolves
to a different entry at a later revision. Systematic time offsets against
independent sources are reported as a pattern with its modal offset, as the audit
did.

### Confirmed versus suspected

- **`CONFIRMED`**: contradicted by an accepted official result (R04, R08), or by a
  provider that the policy's independence register lists as `INDEPENDENT` of the
  flagged provider and whose own value no other independent source disputes. A
  `VERIFICATION` run must re-derive it from retained raw bytes, not database rows.
  A structural impossibility can confirm without another source, for example a
  2019-20 restart match dated before matchday 1 by the file's own round order.
- **`SUSPECTED`**: only dependent sources or sources of unknown independence
  disagree, a single structural signal fired, or no verification run has
  re-derived it yet.
- **`DISPUTED`**: independent sources disagree with each other. No provider is
  blamed; the existing quarantine keeps the fixture out of model input.
- **`REFUTED`**: re-assessment shows the value is right, for example an awarded
  result or an extra-time basis.

The independence register is part of the versioned policy. Each provider pair is
`SAME_UPSTREAM`, `DERIVED`, `INDEPENDENT` or `UNKNOWN`, with its evidence.
`UNKNOWN` counts as dependent, and majority agreement never confirms anything.

### Metrics, denominators and coverage

| Metric | Counted from | Denominator |
| --- | --- | --- |
| Acquired | Current provider records in scope (mappings, history rows, observations) | — |
| Assessed | Population records with an outcome other than `NOT_ASSESSED` | Acquired (this ratio is coverage) |
| Verified, confirmed corrupted, suspected, conflicting (`DISPUTED`), duplicate, unverified (`UNVERIFIABLE`) | Exclusive outcomes of the latest run covering the scope | Assessed |
| Incomplete | `INCOMPLETE` and `DATE_ONLY` flags (overlapping) | Assessed |
| Rejected | Writes refused by validation or admission: `quarantine_records`, `official_result_refusals`, refusals recorded in sync run results | Records offered in the period |
| Quarantined | Open `product_result_quarantines` by reason; `*_QUARANTINED` identity resolutions | Acquired |
| Corrected, physically deleted, recovered | Remediation receipts only ([section 5](#5-remediation-tracking)) | Findings in scope |

Each metric carries its scope, period (by acquisition time and by season), the
run watermark and the policy version. Rates use only the assessed population of
that scope and are never projected to other scopes. Unassessed records show as
`NOT_ASSESSED`, never as valid.

### Health classification

Rules in policy v1, checked in order. They use facts, not a composite score.

| Health | When |
| --- | --- |
| `CRITICAL` | An open `CONFIRMED` systematic finding (two or more records sharing a `root_cause_key`) whose records are still admitted to canonical data or model input; or a recurrence; or confirmed downstream damage from the scope |
| `WARNING` | Open `CONFIRMED` isolated findings; `SUSPECTED` systematic patterns; `DISPUTED` cases past the policy's review window |
| `DEGRADED` | No integrity finding, but operational failures in the period: acquisition, parsing or normalization errors, stale data, coverage below `provider_resource_coverage` expectations |
| `HEALTHY` | A fresh assessment covers the scope's whole acquired population, with no open `CONFIRMED`, `SUSPECTED` or `DISPUTED` finding |
| `INSUFFICIENT_EVIDENCE` | Anything else: partial or stale coverage, or no independent source |

Each run records the classification per scope with the rule that fired. The page
shows that rule, the counts, coverage and policy version. Timing parameters (the
freshness and review windows) are fixed in the policy before its first use and
never tuned after seeing results.

### The OpenFootball audit as the first assessment

1. Record the 2 December read-only audit as `REPORTED` evidence: method, script
   digests, counts and root causes. Of 90,036 mappings it classified 70,088
   `DUPLICATE`, 15,452 `UNCORROBORATED`, 3,932 `VERIFIED`, 380
   `CONFIRMED_CORRUPT`, 181 `KICKOFF_ERROR` and 3 `DISPUTED`. Reported counts are
   never shown as confirmed metrics.
2. Port its checks into the engine with tests, and run a `FULL` assessment of
   OpenFootball at the audited revision `e6744429` through a release operation.
3. Run a `VERIFICATION` assessment that re-derives every reported corrupt and
   kickoff record from retained raw bytes (the mirror at that revision,
   Football-Data.co.uk CSVs, retained Soccerway pages) using the independence
   register. Only records it confirms become `CONFIRMED`; the rest stay
   `SUSPECTED` or become `REFUTED`, each with its reason. A receipt reconciles
   reported and re-derived counts per category.
4. The audit's twelve root causes become `root_cause_key` values:
   - upstream: the 2025-26 `en.3`/`en.4` result block, 2019-20 restart matches
     dated a year early, 2025-26 kickoffs one hour early, 2025-26 `it.2` round
     dates, `ru.2` 2019-20 copied from `ru.1`;
   - upstream and parser: the `-full` files duplicating base files with an
     unparsed `HH:MM UTC+N` time format;
   - parser: missing country timezones, UEFA kickoffs never re-parsed by the v2
     parser, position-based provider match IDs;
   - identity: name-based team IDs left unmerged, team IDs orphaned after a
     crosswalk change;
   - single-provider score contradictions stay `SUSPECTED` until a second
     independent source.
   The 12 December 2026 check against Football-Data.co.uk's raw 2025-26 CSVs found
   the ten registered one-hour files early and eight other files right; `at.1` is
   early against its own `-full` file and joined the root cause. `at.2` has no
   reference yet and stays exact. The parser reads the registered files date-only
   (`SHIFTED_TIME_FILES`), and `provider-kickoff-corrections@1` repairs the stored
   rows from `config/provider-integrity/<operation id>.json`: a time with evidence
   moves to the real kickoff, any other keeps its date only, both through
   `football.fixture_kickoff_corrections`.
5. PR #723's holds link to findings. A hold whose finding is `REFUTED` is
   released through its incident, with a receipt.
6. Model input follows directive section 2, not a corruption rate: the restated
   suspension keeps OpenFootball at `CONFIRMED_ONLY` for every data type, so
   unverified rows stay out and independently verified rows stay in. PR 3 holds
   the remaining unverified eligible rows now and skips the rows the audit
   reported as verified. Once PR 7 enforces `CONFIRMED_ONLY`, a row stays
   eligible only with a confirmation PR 7 can see (an official result or an
   independent value on the same fixture) until PR 13 adds the verification
   run's `VERIFIED` records. A reported-verified row may leave model input for
   that interval; the error is toward exclusion. Unverified rows are counted as
   `UNVERIFIABLE`, never as corrupt or valid, so section 20.5's rule against
   extending a local corruption rate to the whole provider still holds for the
   metrics.

### Recurrence

Each `CONFIRMED` finding stores a fingerprint: provider, natural key (date and
oriented MatchForge teams, or native ID), field and wrong value.

- The history and mapping guards refuse a write matching a fingerprint
  remediated as corrected or deleted, with a distinct SQLSTATE. The importer
  records a `RECURRENCE_DETECTED` incident event.
- Every `FULL` run re-checks upstream raw data against remediated fingerprints,
  so recurrence is caught even while a provider is suspended.

Either path opens or escalates an incident and applies the policy's automatic
restriction.

### Schedule

`INCREMENTAL` runs follow new history and result decisions as bounded work.
`FULL` runs happen per provider on a fixed schedule and on every new upstream
revision. A `VERIFICATION` run precedes any finding shown as confirmed. Each run is
a `CommandSyncRunner` type (`PROVIDER_INTEGRITY`), so it gets run history, stop and
the Data Sync audit log.

## 4. Incidents and alerts

### Tables and lifecycle

`football.provider_integrity_incidents` holds each incident's identity: provider,
dedup key (provider, `root_cause_key`, scope), scope, severity, policy version,
opened time. `football.provider_integrity_incident_events` is append-only: kind,
actor, reason, evidence and digest, previous event. The current state comes from
the event chain, which a trigger serializes per incident.

States: `DETECTED` → `INVESTIGATING` → `CONTAINED` → `REMEDIATING` → `VERIFYING`
→ `RESOLVED`; `REOPENED` returns to `INVESTIGATING`. Events that do not change
state: `ACKNOWLEDGED`, `ESCALATED`, `SEVERITY_RAISED`, `FINDINGS_ADDED`, `NOTE`,
`HOLD_LINKED`, `AUTO_RESTRICTED`, `REMEDIATION_PLANNED`, `REMEDIATION_STARTED`,
`REMEDIATION_EXECUTED`, `RECURRENCE_DETECTED`.

Every `INTEGRITY` decision is linked to at least one incident through a
`HOLD_LINKED` event naming the decision. From PR 13 the ledger trigger refuses an
`INTEGRITY` decision without one; the Admin action opens an incident when none
is named. PR 13 also links the restated OpenFootball suspension to the incidents
opened from its first assessment. Reinstatement needs every linked incident
`RESOLVED`, and a hold with no linked incident cannot be lifted, so "all linked
incidents resolved" is never true by default.

The trigger enforces:

- `CONTAINED`: no affected record is eligible for model input, and the scope's
  effective permission is lowered as the policy requires, so no new affected
  record can be admitted. Wrong values still served are corrected during
  remediation.
- `VERIFYING`: a `REMEDIATION_EXECUTED` receipt exists for every item of the plan.
- `RESOLVED`: a `VERIFICATION` run that started after the last receipt shows no
  open `CONFIRMED` finding in scope, and the recurrence guard holds every
  remediated fingerprint. For root causes fixed in code, the receipt names the
  merged PR, its regression tests and the deployed SHA.
- `ACKNOWLEDGED` never changes state. An acknowledged incident is still open.

### Deduplication, acknowledgment and escalation

- One open incident per dedup key. New findings append `FINDINGS_ADDED`.
- Notifications go out only on `DETECTED`, `SEVERITY_RAISED`,
  `RECURRENCE_DETECTED`, `AUTO_RESTRICTED` and `ESCALATED`: a committed product
  event (entity type `provider`, added by PR 4) drives the Admin navigation badge
  and the overview banner; `GET /v1/admin/provider-integrity/alerts` serves agents
  (`mf-ops-monitor`); the release agent's status summary lists open `CRITICAL`
  incidents.
- A `CRITICAL` incident not acknowledged within the policy window, or any
  incident past its stage window, gets `ESCALATED`.

### Automatic protection

When a material failure is found, the policy evaluator:

1. records the incident and its evidence (`DETECTED`);
2. sets scope and severity by policy;
3. queues an `IMPACT` assessment;
4. notifies through the committed event;
5. stops unsafe admission with `PROVIDER_INTEGRITY_HOLD` quarantines (new reason,
   carrying the incident ID, released only by an incident event) and lower levels;
6. records the automatic restriction below;
7. contains running operations: the control event stops affected runs and the
   guards refuse their writes;
8. queues a `VERIFICATION` run and a remediation plan (`REMEDIATION_PLANNED`).

| Trigger (policy v1) | Automatic action |
| --- | --- |
| `CONFIRMED` systematic finding whose records are admitted | `RESTRICTED` at the narrowest scope covering the root cause (season, competition or revision), only for the data types it corrupts, with canonical and model input `CONFIRMED_ONLY` so independently confirmed records stay; record holds for confirmed records in scopes that stay `FULL` |
| Recurrence of a remediated fingerprint | `SUSPENDED` at the recurrence scope |
| Root cause in shared code (a parser or identity defect affecting every file) | Provider-level `RESTRICTED` for the affected data types only; `SUSPENDED` only where the policy says so |
| `DISPUTED` | Nothing beyond the existing `PROVIDER_FINAL_DISAGREEMENT` quarantine |

Restrictions are per data type. A wrong score block restricts `RESULT`; wrong
dates, kickoffs or timezones restrict `SCHEDULE`; unstable IDs and unlinked
teams restrict `IDENTITY`. A history row carries `RESULT` and `SCHEDULE`, so
model input admits it at the lower of the two. `IDENTITY` restrictions govern
mapping writes and reach model input only through identity trust. OpenFootball's
provider-wide root cause (position-based match IDs) therefore restricts
`IDENTITY` and does not by itself remove its history from model input. Its
`CONFIRMED_ONLY` model-input level comes from directive section 2
([baseline](#baseline-at-rollout)), not from this table.

Every automatic restriction records the policy version and rule, its evidence
(finding IDs and counts), its consequence (effective permission before and after,
records leaving model input) and its reinstatement requirements. Only
reinstatement lifts it. Alerts disappearing, or a clean later run, never do.

### Resolution Center

Each incident is one case, `provider_incident:<incident_id>`, in a new
Resolution Center view `integrity`. Record-level cases keep the existing
`fixture:<provider>:<native id>` keys and the existing disposition ledger, which
stays where record dispositions are recorded. The incident page links to them.

## 5. Remediation tracking

### Kinds and receipts

Each executed step appends a `REMEDIATION_EXECUTED` event with a typed receipt
naming the incident, the finding IDs, the executor (operation ID or Admin request
ID), the commit SHA, and before and after counts measured by query, never copied
from the plan.

| Kind | Executed through | Receipt adds |
| --- | --- | --- |
| Hold or release | Quarantine writes | Eligibility check before and after |
| Correction | The owning writer (official result writer, R05 result writers, identity corrections) | `product_fixture_effects` IDs, values before and after |
| Recovery backfill | The independent provider's importer, through its own guards | Rows written, post-backfill reconciliation result |
| Consolidation | Identity writers | Survivor IDs, reference counts before and after |
| Physical deletion | [Deletion rule](#governed-deletion) | Manifest digest, backup ID, rehearsal receipt, rows deleted per table, reconstruction receipts |
| Rebuild | Requalification, standings, read caches, refresh of future forecasts | Work IDs, generations, counts before and after |
| Recurrence guard | Fingerprint registration | Active fingerprints |

Remediation can start from the Admin (owner approval) or from a release
operation. Both use the same job and write the same receipts, as Storage
Management already does for Admin-started deletions. A release operation can
build and rehearse a deletion manifest, but the deletion itself stays paused
until an [owner confirmation](#owner-confirmations) of that manifest exists.

### Governed deletion

The #715 ledger allows `DELETED` only after `TERMINAL_IRRECOVERABLE`. Its
validator binds each rule to a disposition
(`20261202011526_resolution_case_dispositions.sql:78`) and each transition to a
pair of dispositions (`:109`); it never looks at the rule that came before. Add
two rules:

| Rule | Disposition | Required evidence |
| --- | --- | --- |
| `CONSOLIDATED_DUPLICATE_V1` | `TERMINAL_REJECTED` | `survivor_id`, `identity_proof`, `references_migrated_sha256` |
| `PROVIDER_INTEGRITY_DELETION_V1` | `DELETED` | `manifest_sha256`, `backup_id`, `rehearsal_receipt_sha256`, `verification_assessment_id`, `dependency_check_sha256`, `incident_id`, `standing_authorization`, `owner_manifest_confirmation` |

Then `validate_resolution_case_disposition()` checks the pair (previous rule,
new rule) against a new append-only table
`football.resolution_disposition_transitions (from_rule, to_rule)`, with an
empty `from_rule` for a case's first disposition. Seeded pairs:

| Previous rule | Allowed next rules |
| --- | --- |
| None (first disposition) | `REVIEWED_INVALID_RECORD_V1`, `REASSESSMENT_EXHAUSTED_V1`, `CONSOLIDATED_DUPLICATE_V1` |
| `REVIEWED_INVALID_RECORD_V1` | `NEW_EVIDENCE_REOPEN_V1`, `PROVIDER_INTEGRITY_DELETION_V1` |
| `CONSOLIDATED_DUPLICATE_V1` | `NEW_EVIDENCE_REOPEN_V1`, `PROVIDER_INTEGRITY_DELETION_V1` |
| `REASSESSMENT_EXHAUSTED_V1` | `NEW_EVIDENCE_REOPEN_V1`, `APPROVED_DELETION_MANIFEST_V1` |
| `APPROVED_DELETION_MANIFEST_V1`, `PROVIDER_INTEGRITY_DELETION_V1` | `NEW_EVIDENCE_REOPEN_V1` |
| `NEW_EVIDENCE_REOPEN_V1` | `REVIEWED_INVALID_RECORD_V1`, `REASSESSMENT_EXHAUSTED_V1`, `CONSOLIDATED_DUPLICATE_V1` |

`CONSOLIDATED_DUPLICATE_V1` is installed (migration `20261206120000`) and
recorded by owner Mark as Duplicate for each hidden record, with its `retention`
at that moment (`fixture_duplicate_reports.retention`; reassessed by the governed
cleanup, #883): `RETAINED_EVIDENCE` when an append-only
table, a forecast or match history refers to the record, `RETAINED_UNVERIFIED_REFERENCES`
when a reference cannot be checked through an index, otherwise `DELETION_ELIGIBLE`.
Reversal reopens the case with `NEW_EVIDENCE_REOPEN_V1`. Until the transitions
table and `PROVIDER_INTEGRITY_DELETION_V1` exist, the validator allows such a case
only to reopen, so no consolidated record can be deleted. On 6 December 2026, 58,396
of the 58,736 hidden duplicate records in production held such evidence, and two
fixture references (`product_provider_mapping_decisions.candidate_fixture_id`,
`event_catalog.match_id`) have no index, so deleting any fixture row would scan
those tables.

The pairs that use only the existing rules reproduce today's disposition
transitions, so existing chains still validate. `PROVIDER_INTEGRITY_DELETION_V1`
can follow only a proven-invalid or consolidated-duplicate case, and
`APPROVED_DELETION_MANIFEST_V1` still follows only an irrecoverable one. Both
keep the existing check that a deletion carries the reconstruction receipt it
removes. For `PROVIDER_INTEGRITY_DELETION_V1` the validator also checks that
`owner_manifest_confirmation` names a `DELETION_MANIFEST`
[owner confirmation](#owner-confirmations) for this `manifest_sha256`, claimed by
this run.

`standing_authorization` names sections 5 and 20.11 of the master directive and
`AUTHORIZE_COMPREHENSIVE_DATA_RECONCILIATION_AND_CLEANUP_V1`. Those decisions
authorize the scope: deletion of confirmed invalid and redundant records under
the safeguards, which include "applicable owner-confirmation requirements"
(section 5B). They do not replace per-manifest confirmation. The owner's 2
December 2026 Resolution Center clarification says the standing authorization
covers scope, and each permanent deletion still needs the owner's yes on the
exact manifest (tables, row counts, backup ID, rehearsal result). PR 2 records
that clarification as owner-decision evidence next to the directive. Before each
physical deletion the owner sees the exact manifest: tables, row counts,
`manifest_sha256`, backup ID and rehearsal result. The owner's one-time
confirmation of those specific rows is recorded as `owner_manifest_confirmation`
next to `standing_authorization`. The backup, rehearsal and verification
receipts remain mandatory.

Procedure:

1. Build the manifest from `CONFIRMED` findings of a verification run, or from
   consolidated duplicates: exact rows per table and key, each with a
   reconstruction receipt (`fixture_reconstruction()`,
   `product/resolution_dispositions.py:152`, extended to history rows and
   mappings).
2. Check dependencies: every foreign key and every known non-key reference (the
   audit found OpenFootball fixtures referenced from 28 columns) is migrated,
   retained by rule, or blocking. Rows referenced by immutable forecasts,
   accepted settlements, scientific datasets or append-only ledgers are not
   deleted; the manifest lists them as `RETAINED_REFERENCED`.
3. Take a verified backup and rehearse the same manifest on a restored copy; the
   counts must match.
4. Show the owner the manifest summary and wait for the confirmation. The run
   claims it with a `REMEDIATION_STARTED` incident event.
5. Execute in bounded batches through the operation worker (pause and resume
   apply). Each batch is one transaction that, in order, records the `DELETED`
   disposition per case, appends an ineligible history decision whose reason
   names that disposition (`deleted:<disposition_id>`), and deletes the rows.
   Earlier knowledge cutoffs still resolve, and current eligibility cannot keep
   a deleted row.
6. After each commit, count the rows deleted per table and append the receipt to
   the incident (`REMEDIATION_EXECUTED`).

Implemented for consolidated duplicate fixtures (#883,
`football.product.fixture_deletion`, migration `20261206150000`):
`python -m football.product.cli fixture-deletion` reports the assessment,
`--prepare` stores the backed-up and rehearsed manifest in
`football.fixture_deletion_manifests`, and `--execute <manifest_sha256>` deletes in
batches of 50, each one short transaction holding the identity fence; rehearsal and
execution receipts record the longest batch and per-step milliseconds. Under the owner's standing, revocable authorization
(`AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1`,
[owner decision](../evidence/owner-decision-automated-duplicate-deletion-2026-12-06.json))
a manifest is `READY` and `--cycle` prepares and executes manifests until nothing more
is eligible, a round deletes nothing or its budget is spent; the nightly duplicate sweep
runs it. The grant lives in the append-only `football.standing_deletion_authorizations`;
only the owner runs `football.revoke_standing_deletion_authorization(reason)` or
`grant_standing_deletion_authorization(decision, reason)`, and the disposition
validator checks the grant at every batch's commit, so no batch commits after a
revocation. Without a grant a manifest is `AWAITING_OWNER` and the owner confirms it in
the Resolution Center (Duplicate deletion manifests). A failed backup, rehearsal or
batch check marks the manifest `FAILED` with its error, the only escalation; lock
contention leaves it `EXECUTING` and the next cycle resumes it.

A copy qualifies only when every reference to it is a provider mapping, fixture or
resource observation (moved to the survivor), an operational queue or discovery state,
its own lineage rows, a team-history row whose result the survivor already holds, or
append-only evidence kept by archival identity retention (below). Its survivor is the
final served fixture of its successor chain. Each round first consolidates statistics:
`football.consolidated_fixture()` (migration `20261206150003`) maps a copy to its
survivor, and the statistics reconciliation decides the survivor from its own and its
copies' FINAL observations, citing each by ID. A survivor that is not yet qualified
history (a result quarantine, an identity trust hold) is decided as soon as it is,
through the tombstone, so statistics never keep a copy. A copy whose final or history
the survivor still lacks is kept (`RESULT_NOT_ON_SURVIVOR`, `HISTORY_NOT_ON_SURVIVOR`),
as is a copy whose published
forecast has no counterpart on the survivor (`FORECAST_NOT_ON_SURVIVOR`), whose external
prediction is unsettled (`UNSETTLED_EXTERNAL_PREDICTION`) or with any other reference,
each with its exact reason.
Execution re-plans each fixture and skips any whose rows changed since the rehearsal;
each round reassesses the retained copies, so a representative is deleted once its own
members are.

Archival identity retention (migration `20261206150002`): ten evidence and publication
references (provider mapping decisions' candidate fixture, statistic observations and
decisions, official result decisions, result review cases, context snapshots, product
forecasts, external predictions, their bindings and context matches) no longer use
foreign keys. Guards keep the keys' rule for new rows, and refuse to delete a fixture
row with such evidence unless its tombstone exists, so the evidence stays whole and
resolves through `live_fixture_id()` to the survivor. `football.deleted_fixtures` records where each deleted identity lives;
`live_fixture_id()` resolves it, sync writers follow it, and a trigger refuses to
recreate a deleted fixture. Migration `20261206150001` adds the four missing fixture
reference indexes inside its transaction, so the release rehearsal can time it
(writers are fenced while migrations run).

Never deleted: raw bytes, `source_snapshots`, and the append-only ledgers
(history decisions, effect journal, mapping history, quarantines, dispositions,
assessments, incident events).

Holds, terminal dispositions, ineligible decisions, duplicate redirection and
absence from dashboards are not physical deletion. Each has its own count;
"physically deleted" counts only rows in deletion receipts.

## 6. Downstream impact

### Lineage used

| Downstream object | Link | Exposed when |
| --- | --- | --- |
| Model input | `product_match_history_decisions`, `product_eligible_history_at(t)` | The record was eligible at time t |
| Product forecasts | `product_forecasts` (knowledge and football cutoffs, artifact digest); `product_model_forecasts` (`input_snapshot_sha256`) | The record is in `product_eligible_history_at(knowledge_cutoff)` for that forecast, kicked off before the forecast fixture's football cutoff, and involves one of its teams: the same join the forecast reads use (`forecasting/family_views.py:235`). `affected_forecasts()` (`product/integrity_audit.py:434`) answers the opposite question, results that were missing, and is not used |
| Model artifacts | `product_model_artifacts` (training window, `dataset_sha256`, manifest); `model_artifact_inputs` | In `product_eligible_history_at(training_cutoff)` and inside the training window |
| Ratings and form | `team_elo_history`, form inputs, `product_read_reports` (`CONTEXT`, `source_fingerprint`) | Team and window |
| Standings | `product_standings`, derived standings | Competition season |
| Statistics | `fixture_statistic_observations`, `fixture_statistic_decisions` | Fixture |
| Settlements | `external_prediction_results` and revisions (R11) | Settled against an affected served result |
| Canonical datasets | `dataset_versions`, `dataset_inputs`, `dependency_edges`, `derived_state_events` | Edge to an affected source |
| Caches | `product_read_reports`, Admin read cache | Scope |
| Protected scientific data | `science_access_boundaries`, evaluation reservations | Flag only; never opened |

### Exposure versus confirmed damage

`IMPACT` runs record findings with downstream subject kinds (`FORECAST`,
`MODEL_ARTIFACT`, `DATASET`, `STANDINGS`, `READ_REPORT`, `SETTLEMENT`,
`STATISTIC`) and one impact status each:

- `NOT_AFFECTED`: proved outside, for example the cutoff precedes eligibility.
- `EXPOSED`: reachable by the rule above, not proved used.
- `INPUT_CONFIRMED`: membership proved by recomputing the input set at the cutoff
  and matching the recorded digest. If the digest cannot be reproduced, the status
  stays `EXPOSED` with that reason.
- `DAMAGE_CONFIRMED`: recomputing without, or with corrected, inputs changes the
  output beyond the object's documented tolerance.
- `REMEDIATED` or `ISOLATED`.

Second-order effects, such as an opponent's rating, stay `EXPOSED` unless
recomputed. Nothing is marked damaged without that evidence.

Remediation by kind: future forecasts are refreshed after correction as new
versions; issued forecasts are immutable and keep an impact record; settlements
change only through R11's revision process, and only when the served result used
was wrong; models get new artifacts; canonical datasets get
`derived_state_events` `REBUILD_REQUIRED`; frozen evaluations and protected data
record contamination and are never edited; caches are rebuilt. Each finding and
affected record shows, computed on read: still served, still eligible, held,
remediated, verified.

## 7. API and UI

### Go endpoints

New handlers in `admin_provider_*.go`. Reads use REPEATABLE READ READ ONLY
transactions over views, as `admin_external_sources.go` does.

| Method and path | Purpose |
| --- | --- |
| `GET /v1/admin/providers` | Every `football.providers` row: intent, trust, health, effective permission per stage and channel, open incidents, assessment freshness and coverage |
| `GET /v1/admin/providers/{code}` | Detail: decisions per scope with reasons, runtime switches, approved revision, running and blocked work |
| `GET /v1/admin/providers/{code}/metrics` | Metrics with denominators, coverage, period and policy version; filters for country, competition, season, data type, revision, assessment status and period |
| `GET /v1/admin/providers/{code}/findings` | Paginated findings, drill-down to records and evidence |
| `GET /v1/admin/providers/{code}/history` | Ledger rows, incident events and receipts in one timeline |
| `GET /v1/admin/providers/{code}/reinstatement` | Each requirement with its status and deciding row |
| `GET /v1/admin/provider-conflicts` | Cross-provider conflicts with each provider's value, snapshot, revision, times, authority tier, independence, served and model-input values, status, missing evidence and Resolution Center case |
| `GET /v1/admin/provider-incidents`, `GET /v1/admin/provider-incidents/{id}` | Incidents, events and receipts |
| `GET /v1/admin/provider-incidents/{id}/impact` | Impact findings |
| `GET /v1/admin/provider-remediation` | Remediation plans, receipts, before and after counts |
| `GET /v1/admin/provider-integrity/alerts` | Open alerts for agents and the release agent |
| `POST /v1/admin/providers/{code}/actions/preview` | Effective permission before and after, records leaving or entering model input, running and queued work affected |
| `POST /v1/admin/providers/{code}/actions` | Enable or disable a channel, restrict, suspend, lift, set levels, approve a revision, reinstate, start an assessment |
| `POST /v1/admin/provider-incidents/{id}/actions` | Acknowledge, note, investigate, plan or start remediation, request verification |
| `POST /v1/admin/owner-confirmations` | Record the owner's yes on one deletion manifest or one reinstatement decision ([owner confirmations](#owner-confirmations)); owner session only |

Every route sits behind `adminAccess`. Mutations also need `ownerApproved`
(owner credential or session, as for external sources), explicit confirmation for
suspend, restrict, reinstate and remediation, a reason, and `expected_control_seq`.
Reinstatement and physical deletion additionally need an unused owner
confirmation, which the bearer credential cannot create. Decisions are written
only through `record_provider_decision()`. Actors are `owner` with the request
ID, `policy:<version>`, `operation:<id>` or `agent:<name>` (the CLI). The Next
bridge (`web/app/admin/api/[...path]/route.ts`) adds these routes to its
allowlist and forwards the owner session as it does for source actions.

### Pages

Follow [Admin page conventions](../frontend-engineering.md#7-admin-pages): server
first, client islands only for actions and filters, state in the URL, a
`Suspense` boundary per section, committed events instead of polling. Add one
"Providers" link to `components/admin-navigation.tsx`.

| Route | Content |
| --- | --- |
| `/admin/providers` | Overview: provider comparison, integrity trends, active incidents, corruption rates with denominators, conflicts, impact, remediation progress, reinstatement eligibility, recommendations; filters by provider, country, competition, season, data type, severity, revision, assessment status, period |
| `/admin/providers/[code]` | Tabs (`tab=`): overview (states, reasons, timestamps, evidence), scope controls, health, findings, conflicts, impact, incidents, remediation, reinstatement, history. PR 22 alone owns the reinstatement tab |
| `/admin/providers/conflicts` | Side-by-side cross-provider investigation |
| `/admin/providers/incidents` | All incidents with lifecycle, acknowledgment and escalation |
| `/admin/providers/remediation` | Plans, receipts, physical deletion and recovery results |
| `/admin/providers/history` | All administrative and automated actions |

Reuse `components/resolution/section-state.tsx`, the case review pattern
(`components/resolution/case-review.tsx`), `components/external-sources/owner-actions.tsx`
and `source-audit.tsx`, `components/sync-audit-log.tsx` and
`components/resource-state.tsx`. Live Sync keeps live operations (budgets,
cooldowns, manual fetches) and links to the provider page.

Every displayed value carries one information state: `VERIFIED` (from a fresh
assessment covering it), `REPORTED` (imported, not re-derived), `UNASSESSED`,
`STALE` (older than the policy freshness window) or `UNAVAILABLE` (the source
read failed), along with its denominator, period and policy version. The browser
never infers eligibility; it renders the backend's reasons.

### Recommendations

Policy rules compute recommendations per scope on read: continue, increase
validation, investigate, restrict, disable, suspend, remediate, backfill or
reinstate. Each shows severity, scope, the rule and its evidence, uncertainty
(coverage, suspected counts), consequences from the same preview the action uses
(records leaving model input, operations stopped, fixtures losing forecast
history), alternative providers with coverage for the scope
(`provider_resource_coverage`, history counts) and the coverage gaps. Narrow
restrictions come first; provider-wide suspension appears only when the root cause
is provider-wide. Applying one is an ordinary action whose evidence includes the
recommendation's digest.

## 8. V3 plan integration

No new phase. Following the precedent of
[AUTHORIZE_COMPREHENSIVE_DATA_RECONCILIATION_AND_CLEANUP_V1](../evidence/owner-decision-data-integrity-programme-2026-11-29.json),
which folded its acceptance into R15, R16 and G4, PR 2 records the directive and
the owner's 2 December deletion-confirmation clarification, adds a
`provider_integrity` authority to the graph and extends the exit evidence of open
rows:

| Row | Status | Owns here |
| --- | --- | --- |
| R14 | `NOT_STARTED` | Enforcement and privilege fencing: ledger, effective permission, guards on every write path, attribution, read fence, bypass closure, Go, Python and worker checks, routine-only ledger writes, owner confirmations |
| R15 | `NOT_STARTED` | Containment, assessment, health, incidents, alerts, automatic restriction, recurrence guard, conflicts, impact, OpenFootball remediation and the reinstatement workflow, with their Admin pages |
| R16 | `NOT_STARTED` | Governed deletion and its executions, continuous observation, proof that every applicable provider is integrated, including onboarding a new provider |
| G4 | `NOT_STARTED` | Acceptance rows PIC-01 to PIC-23 below, each with production evidence |

Completed rows are reused, not reopened: R04 (observations, evidence authority),
R05 (result writers), R06 (work and events), R08 (official coverage), R10 (derived
history), R11 (settlement) and R13 (Admin read and repair, roles). M17 consumes
impact findings for model monitoring and suspension; no PIC row depends on an M
row, consistent with the rule that R16 never depends on model promotion. Under
the graph's first rule (dependencies apply per bounded scope), R14 and R15
provider work can start now, but R15 cannot be `DONE` before R14.

### Acceptance matrix

PIC-01 to PIC-17 follow section 20.14 one for one. PIC-18 to PIC-23 cover
testable requirements of sections 20.2 to 20.11 that 20.14 does not name
separately. A row passes only with its tests and its production evidence;
designs, merged PRs and scheduled operations do not count.

| ID | Requirement | Row | Verification | Production evidence |
| --- | --- | --- | --- | --- |
| PIC-01 | Administrators manage every applicable provider without engineering intervention | R14 | Playwright on a disposable stack: every action, every scope kind; the overview lists a provider registered during the test | An owner-session channel disable and enable, with ledger rows and effective permission before and after |
| PIC-02 | Unauthorized changes are rejected | R14 | Go: missing Origin or token, missing owner session, wrong content type, stale `control_seq`, invalid transition, an owner confirmation attempted with the bearer credential; database: runtime roles cannot insert into the ledger or `owner_confirmations`, and the triggers reject invalid rows from the bootstrap login | Unauthenticated POST refused with no ledger row |
| PIC-03 | Restrictions persist and cannot be bypassed | R14 | Table-driven over the [pathway inventory](#pathway-inventory): each path refused under each scope kind, also after restarting API and workers; the read fence excludes restricted rows before requalification runs; the architecture check fails on a new raw history read | Rolled-back probe writes refused on each write path for OpenFootball; forecast and training reads exclude unconfirmed OpenFootball rows |
| PIC-04 | Active, queued, retried and resumed operations respect restrictions | R14 | Concurrency tests under READ COMMITTED and REPEATABLE READ; queued work `BLOCKED`; retry and resume refused; running sync stopped | Restriction applied during a scheduled run, with the run stopped at a checkpoint |
| PIC-05 | Known corruption patterns and conflicts are detected automatically | R15 | Engine tests reproducing all twelve audit root causes and cross-provider conflicts; a scheduled run opens incidents without manual steps | OpenFootball `FULL` and `VERIFICATION` runs; incidents opened by policy |
| PIC-06 | Metrics, health and coverage are accurate | R15 | Outcomes sum to the population; rollups equal a recount from findings; one test per health rule; unassessed never `VERIFIED` | Rollup and recount receipt per provider |
| PIC-07 | Confirmed and suspected corruption stay distinct | R15 | Dependent or unknown sources leave `SUSPECTED`; official or independent sources confirm only after verification; `REPORTED` never shown as confirmed | OpenFootball reported versus re-derived receipt |
| PIC-08 | Contamination is traceable without implicating unaffected components | R15 | Synthetic lineage covering each impact status, including cutoff-before-eligibility negatives | OpenFootball `IMPACT` run with independently checked samples |
| PIC-09 | Alerts, restrictions and suspensions work automatically | R15 | Dedup, acknowledgment is not resolution, escalation, narrowest scope, no automatic lifting | Policy evaluation on OpenFootball with explained restrictions |
| PIC-10 | Valid historical data is preserved | R15, R16 | A suspension changes no row; remediation leaves `VERIFIED` rows untouched; `product_eligible_history_at()` at earlier times unchanged | Counts of `VERIFIED` rows and earlier-cutoff eligibility digests unchanged |
| PIC-11 | Deletion, backfill and remediation metrics come from execution evidence | R16 | Metrics read only receipts; a planned but unexecuted manifest counts zero | OpenFootball remediation receipts matching a recount |
| PIC-12 | Corrected or deleted corruption cannot silently recur | R15 (PR 14) | Guard refusal on fingerprint match on every write path; a `FULL` run detects upstream reintroduction; incident and automatic suspension follow | Active fingerprint count; rolled-back recurrence probe |
| PIC-13 | Reinstatement cannot bypass safeguards | R15 | One negative test per unmet requirement, including a hold with no linked incident, a reused or stale owner confirmation, and a revision change without a trial; enabling cannot lift a hold; `TRUSTED` is not reachable directly | OpenFootball checklist shows its blockers; a rolled-back reinstatement attempt is refused |
| PIC-14 | Administrative actions are audited accurately | R14 | Each action writes actor, scope, previous and new state, reason, evidence, policy and effective result | History page matches ledger and event rows |
| PIC-15 | Every applicable provider is integrated | R16 | Per provider: guards, assessment, health, incidents; onboarding test with a new provider code | Every provider has a baseline decision, an assessment and a health value |
| PIC-16 | Migrations, deployment checks and post-deployment operations are complete | R16, G4 | `make migration-safety-check` per PR | Release ledger shows every declared operation `COMPLETED` |
| PIC-17 | The Admin Panel and backend are verified in production | G4 | Real-configuration Playwright run against the production Admin (reads and one reversible action) | Verification receipt from a separate agent |
| PIC-18 | Permission fails closed, and investigations never write the operating database (20.4) | R14 | Unknown provider, missing decision, unknown scope under a narrower restriction, function error, unattributed or forged attribution, and an isolated-database target pointed at the operating database are each refused | Rolled-back probes for each case refused in production |
| PIC-19 | Action previews match the actual result (20.3) | R14 | For each action kind, the preview's records leaving or entering model input and affected work equal the counts measured after applying it on a disposable database | Preview and after-counts receipt for the production channel action in PIC-01 |
| PIC-20 | Recommendations carry severity, scope, rationale, evidence, uncertainty and consequences, prefer narrow restrictions, and never recommend from unassessed data (20.9) | R15 | One test per recommendation rule, including a provider-wide root cause and an unassessed scope | Recommendations for OpenFootball checked against its findings |
| PIC-21 | The Admin shows `UNAVAILABLE`, `STALE`, `UNASSESSED`, `REPORTED` and `VERIFIED` distinctly and uses no hard-coded provider list (20.2) | R15 | Vitest and Playwright for each state, including a failed source read and an assessment past its freshness window; a provider added during the test appears | Production screenshots of each state |
| PIC-22 | The conflict page shows every 20.7 field: records, fields, each provider's value with source evidence, revision and times, authority and independence, served and model-input values, suspected or confirmed provider, status, missing evidence, remediation and Resolution Center case | R15 | API contract test for each field; dependent sources never blamed | A production conflict checked field by field |
| PIC-23 | An incident reaches `RESOLVED` only after remediation, recurrence prevention and independent verification (20.11) | R15 | Trigger tests refusing `RESOLVED` without receipts, an active recurrence guard, or a later verification run; acknowledgment leaves the incident open | A resolved OpenFootball incident with its receipts and verification run |

## 9. PR sequence

Each PR is small, adds its release operation declaration, runs the checks for the
files it changes, and starts in its own worktree from `origin/main`. "Wave" marks
PRs that can run in parallel once their dependencies merge.

| # | PR | Main files | Tests | Declaration | Depends on | Wave |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | This design (#724) and its review follow-up | this document, `docs/README.md`, links | `make docs-check` | `NONE` | — | 0 |
| 2 | Record the master directive (sections 1–20) and the owner's 2 December deletion-confirmation clarification as owner-decision evidence; extend R14, R15, R16 and G4; tracking issue under #575 | `docs/evidence/owner-decision-…json`, `config/v3-programme.json`, `docs/README.md`, `docs/status/current-state.md` | `tests/test_v3_programme.py`, `make docs-check` | `NONE` | 1 | A |
| 3 | OpenFootball containment (directive section 2): hold the remaining eligible rows the audit did not report as verified | `config/provider-integrity/`, `product/provider_integrity_holds.py` | Manifest test; disposable-database integration | `provider-integrity-holds@2` (manifest path from the declaration) | — | A |
| 4 | Control ledger, effective permission, scoped guards on the three existing tables, baseline and new-provider decisions, `provider` event entity type, routine-only ledger and its CLI | migration, `product/provider_admission.py`, `product/cli.py`, `config/v3-ownership-matrix.json` | `test_migration_<v>.py`: previous-build writes, scoped refusal, new provider at `STAGING_ONLY`, stale decision, REPEATABLE READ 40001, decision racing a writer, raises refused until PRs 5 and 13; unit tests | `NONE` | 2 | B |
| 5 | Assessment tables, policy v1, OpenFootball checks, `TRIAL` assessment of a raw revision, Go run type | migration, `config/provider-integrity/policy-v1.json`, `product/provider_integrity/`, `product/cli.py`, `admin_sync.go` | One test per check on mirror fixtures; disposable-database integration | `provider-integrity-assessment@1`: register the policy, run OpenFootball `FULL` and `VERIFICATION` | 2 | B |
| 6 | Guards on observations, statistics, StatsBomb, Football-Data.co.uk observations and lineups; `product_fixtures` attribution recorded with the snapshot check | migration, write helper | Migration test, including a forged attribution | `NONE` | 4 | C |
| 7 | Model-input level and read fence in `product_eligible_history_at()`; requalification work; evaluation scripts moved off the raw table; architecture check | migration, the listed scripts, `scripts/check_architecture_boundaries.py` | Migration test: fence active before requalification, earlier knowledge times unchanged | `NONE` | 4 | C |
| 8 | Entry, batch, claim and dispatch checks; stop on control events; official-source activation records the `TRUST` decision | `product/cli.py`, claim sites, `admin_sync.go`, `admin_sync_eligibility.go`, `soccerway_queue.go`, `admin_official_sources.go` | Unit, Go and integration tests for running, queued, retried and resumed work | `NONE` | 4 | C |
| 9 | Owner confirmations: table, routine, owner-session-only endpoint, session issuance limit, Admin confirmation dialog | migration, `owner_session.go`, new `admin_owner_confirmations.go`, web | Bearer refused, single use, digest and `control_seq` binding, expiry | `NONE` | 4 | C |
| 10 | OpenFootball root-cause fixes, one small PR each: country timezones, `-full` time format, UEFA re-parse, stable match IDs, team identity links | `product/openfootball.py`, `product/historical_backfill.py` | Regression test per root cause | `NONE` | 5 | C |
| 11 | Close bypass paths 12–18; enforce attributed `product_fixtures` writes | the listed modules, migration | Regression test per path | `NONE` | 6, 8 | D |
| 12 | OpenFootball `REPORTED` audit evidence and verification receipt | `docs/evidence/` | `make docs-check` | `NONE` | 5 deployed | C |
| 13 | Incidents, events, alerts, automatic restriction per data type, `PROVIDER_INTEGRITY_HOLD`, Resolution Center view; `INTEGRITY` decisions need an incident; OpenFootball hold linked; verified records count as confirmed | migration, `product/provider_integrity/policy.py`, Go schedule | Migration test; dedup, acknowledgment, escalation and restriction tests | `provider-integrity-policy@1`: evaluate the OpenFootball findings | 5, 6, 7, 8 | D |
| 14 | Recurrence guard: fingerprints, refusal on every write path, `FULL`-run re-check (PIC-12) | migration, `product/provider_integrity/recurrence.py` | Simulated recurrence of each audit root cause | `NONE` | 6, 13 | E |
| 15 | Impact assessment | `product/provider_integrity/impact.py` | Synthetic lineage, including negatives | `provider-integrity-impact@1` | 5, 13 | E |
| 16 | Deletion rules with the transition table, manifest, rehearsal and executor | migration, `product/provider_integrity/deletion.py`, handler | Every allowed and refused rule pair; owner-confirmation checks; rehearsal; earlier-cutoff tests | `NONE` | 9, 13 | E |
| 17 | Admin API reads | `admin_provider_*.go`, views | Go unit and database tests | `NONE` | 4, 5, 13, 15, 16 | F |
| 18 | Admin API actions with previews | `admin_provider_*.go` | Authorization negatives, stale 409, confirmation, preview accuracy (PIC-19) | `NONE` | 4, 9, 13 | E |
| 19 | Web: overview, provider detail, controls, history | `web/app/admin/providers/`, `web/components/providers/`, navigation, bridge | Vitest, `web/lib/admin-rendering.test.ts`, Playwright | `NONE` | 17, 18 | G |
| 20 | Web: findings, conflicts, impact, incidents, remediation (not reinstatement) | same | Vitest, Playwright | `NONE` | 17, 18 | G |
| 21 | OpenFootball remediation: recovery backfills from independent providers, duplicate consolidation, confirmed deletion batches, rebuilds | manifests, handler | Rehearsal on a restored copy | `provider-integrity-remediation@1`; each deletion waits for its owner confirmation | 7, 11, 14, 15, 16 | G |
| 22 | Reinstatement: ledger checks, isolated trial ingestion, API and the reinstatement page (its only owner) | migration, `product/provider_integrity/trial.py`, web | One negative test per requirement | `NONE` | 9, 13, 16, 19 | H |
| 23 | All other providers, one PR each: Football-Data.co.uk first (position-based IDs, name-based team IDs), then API-Football, FotMob, PitchAPI, Soccerway, football-data.org, StatsBomb and official publishers; new-provider onboarding proof | `product/provider_integrity/providers/` | Per-provider fixtures and integration | `provider-integrity-assessment@1` per provider | 5, 13 | E |
| 24 | Production verification of PIC-01 to PIC-23; lasting rules moved to [provider admission](../source-acquisition.md#provider-admission); sections 8 and 9 retired | `docs/evidence/`, docs | `make docs-check` | `NONE` | all | I |

OpenFootball comes first: PRs 3, 5, 10, 12, 13, 21 and 22 cover its containment,
assessment, root causes, incidents, cleanup and reinstatement path. The guards in
PRs 4, 6, 7 and 11 apply to every provider from the start, and PR 23 extends
assessment and monitoring to each remaining provider. A wave only groups start
times: a PR may start as soon as its dependencies merge, and PR 23's per-provider
PRs run in parallel worktrees alongside waves E to G.

## Owner decisions

None is needed to build this design; it works inside section 20, the standing V3
authorization (#575) and `AUTHORIZE_COMPREHENSIVE_DATA_RECONCILIATION_AND_CLEANUP_V1`.
Two existing owner rules shape it: directive section 2 keeps unverified
OpenFootball data out of model input, and the 2 December clarification keeps the
owner's yes on every physical deletion manifest. PR 2 records both, with the full
directive.

## Shared Provider Coverage Integrity Foundation (Handoff)

Under `AUTHORIZE_SOCCERWAY_CONTINUOUS_COVERAGE_REMEDIATION_V1` (Task #1090), the
following provider-independent coverage audit, gap tracking, recovery, and UI
components were delivered ahead of PIC PRs 17–20 and 23. When the PIC programme
resumes, reuse and extend these contracts rather than rebuilding parallel ones:

- **Database tables** (`20261210140000_provider_coverage_integrity.sql`):
  - `football.product_provider_coverage_audits`
  - `football.product_provider_coverage_gaps`
  - `football.product_provider_discovery_knowledge`
- **Python audit & recovery modules**:
  - `product/provider_coverage_audit.py` (`CoverageAuditScope`, `run_coverage_audit`)
  - `product/provider_coverage_recovery.py` (`repair_provider_coverage_gaps`)
  - CLI subcommands: `coverage-audit`, `repair-coverage-gaps`, `retry-recoverable-mappings`
- **Go Admin API** (`admin_provider_coverage.go`, `20261210150000_provider_coverage_sync_types.sql`):
  - `GET /v1/admin/provider-coverage` (`REPEATABLE READ READ ONLY`)
  - `POST /v1/admin/sync/coverage-audit`, `POST /v1/admin/sync/repair-coverage-gaps`, `POST /v1/admin/sync/retry-recoverable-mappings` (lane `PROVIDER_COVERAGE`, permission-checked via `football.provider_permission()`)
- **Shared Admin UI** (`web/components/provider-coverage/provider-coverage-center.tsx`):
  - `ProviderCoverageCenter` (Views A–D: Overview, Coverage Gaps, Live Activity, Improvements & Diagnostics; dynamic provider selector from `football.providers`; `admin:sync` SSE updates), currently embedded in Live Sync (`web/components/live-sync-admin.tsx`) and ready to be embedded in `/admin/providers`.
