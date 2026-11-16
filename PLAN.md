# MatchForge implementation plan

> Current acquisition policy, 3 November 2026: the standing provider-wide
> research decision in [Source acquisition](docs/source-acquisition.md#project-use-policy)
> supersedes this roadmap's older ordinary-acquisition approval restrictions.
> Provider terms and account limits remain recorded separately. Historical
> decisions below remain evidence; their evaluation and model-research gates
> have not been reopened.

> Revision: 10 November 2026 — status refreshed against `docs/project-status.json`. Sequencing, invariants and gates are unchanged from the 22 September revision of the 21 September reconciliation. The unabridged original is archived in [supplied-plan-2026-09-21.md](docs/references/supplied-plan-2026-09-21.md) (also kept locally as the git-ignored `PLAN.OLD.md`).
> Status: **TRACKED PROPOSED ROADMAP**. This plan records sequencing and constraints. It does not authorize application code, change a frozen result, or create an owner decision.
> Authority order: current repository-owner requirements and `AGENTS.md` → resolved owner decision events, `docs/project-status.json` and immutable evaluation evidence → versioned approved contracts, ADRs and migrations → this proposed plan → research proposals. This matches `AGENTS.md` section 1. Where sources conflict, stop and reconcile rather than overwriting evidence. A stale checkpoint in this plan never overrides a newer owner decision.

## 1. Mission and scope

MatchForge is a provider-neutral football forecasting and simulation platform that produces reproducible, coherent and calibrated probability distributions. This plan governs **sequence, ownership, dependencies, authorization and release gates**; detailed model research, contracts, API proposals and runbooks live in linked documents. No proposed feature is a production commitment.

The product aims to model changing attack/defence strength, qualified xG/xGA and other point-in-time context, uncertainty, coherent match/score/goal/BTTS/clean-sheet distributions and separately approved corner products. Residualized H2H is a challenger, not a shortcut. Derby and unpredictability remain **display-only**. All published forecast revisions preserve their predecessors.

## 2. Preserved evidence and permissions

### Where things stand (10 November 2026)

`docs/project-status.json` is the authority; [current state](docs/status/current-state.md) summarizes it. This section replaces the present-tense wording in the dated decision log below wherever the two differ.

- **Product.** The MVP is implemented (`MVP_PRODUCT_IMPLEMENTATION_COMPLETE`). Owner decision `MVP_PRODUCT_DELIVERY_ACTIVE` (29 September) paused model research. `MVP_FORECAST` is the retained rolling-goals Poisson reference, the champion has not changed, H2H has zero model weight, and V6 is not authorized. Live settlement evidence is pending.
- **PitchAPI route.** V1 `TERMINAL_FAIL_NO_EXECUTION`. V2 `BLOCKED_PRE_EXECUTION_MODEL_NON_TRANSFERABILITY`. V3 `TERMINAL_FAIL_RUST_PARITY` and V4 calibration-boundary failure are permanently closed. V5 is `COMPLETE` with `REFERENCE_RETAINED`: the transferable npxG challenger scored better but failed 14 frozen calibration gates, and its 712 targets are `SPENT_FOR_MODEL_SELECTION`.
- **Later research.** H2H incremental signal and context features were `COMPLETE_DEVELOPMENT_REJECTED`. The multimodel challenger evaluation ended `COMPLETE_RETAIN_CHAMPION`. Full-coverage V2 re-evaluation `V1_1` and `V1_2` failed closed on protocol violations, and `V1_3` stopped on a pre-execution data-integrity block with no logical executions. The next step there is an owner decision. StatsBomb Evaluation V2 is still `AWAITING_PROVIDER_RESPONSE` and independent.
- **Engineering programmes.** These run beside the research gates and change neither them nor the champion: Architecture V2 (`IN_PROGRESS`), identity resolution, the V4 programme (`BLOCKED_WITH_EVIDENCE`), codebase remediation and the unified architecture investigation (planning only, implementation not authorized by the investigation). Owner decision `AUTHORIZE_UNIFIED_P02_DATA_INTEGRITY_IMPLEMENTATION_V1` (11 November) authorizes unified-roadmap tickets P02-01 and P02-02 only; that work is `PASS_WITH_WARNINGS` with its PRs open. Owner decision `AUTHORIZE_P02_OPERATING_ROLLOUT_V1` (11 November) then authorized its re-qualification runbook on the operating database, applied on 12 November ([evidence](docs/evidence/p02-operating-rollout-2026-11-12.json)). Owner decision `AUTHORIZE_UNIFIED_P03_BACKEND_SYNCHRONIZATION_IMPLEMENTATION_V1` (15 November) authorized tickets P03-01 and P03-02, merged in PR #260 ([evidence](docs/evidence/p03-backend-synchronization-2026-11-15.json)). Owner decision `AUTHORIZE_UNIFIED_P03_OPERATING_ROLLOUT_V1` (15 November) authorized its operating rollout: migration `202611170200` is applied and 24-hour monitoring continues ([evidence](docs/evidence/p03-operating-rollout-2026-11-15.json)). Unified-roadmap P04 (committed events and browser delivery, tickets P04-01 and P04-02) merged in PR #265; owner decision `AUTHORIZE_UNIFIED_P04_OPERATING_ROLLOUT_V1` (15 November) authorized its rollout, and migration `202611180100` is applied with match-day observation pending ([evidence](docs/evidence/p04-operating-rollout-2026-11-15.json)). Unified-roadmap P05 (live-score reliability, scoped settlement, Data Sync and Live Sync) merged in PR #270 and was released on 16 November under owner decision `AUTHORIZE_UNIFIED_P05_RELEASE_AND_FOLLOW_UP_GATES_V1`, which also approves P06-01, PitchAPI live scheduling and verified identity admissions as separate deliveries ([evidence](docs/evidence/p05-operating-release-2026-11-16.json)).
- **Follow-on product roadmap.** The [post-redesign roadmap (F0–F11)](MatchForge_Post_Redesign_Extensible_Football_Product_Implementation_Plan_v2_2026-11-09.md) covers team/player pages, lineups, availability and readiness UX. It sits under this plan's invariants and gates, each phase needs its own task authorization, and it excludes the standalone percentage-based Probability Filter.
- **Source acquisition.** The standing provider-wide decision in [source acquisition](docs/source-acquisition.md#project-use-policy) applies, as in the banner above.

### Decision history through 24 September 2026

The entries below are dated records and describe the situation on those dates. Phrases such as "awaiting", "now awaits" and "remains unauthorized" are as of that date.

Repository status and retained evidence record: Phase 1B `PASS`; Phase 2B `PASS`; Sprint 2 baseline immutable `FAIL` / `RETAIN_FAIL_AND_STOP`; `DCV3_SHARED_MATCH_PACE_MIXTURE_V1` `TERMINAL_ROUTE_FAIL` at the `60/10` fold (`kappa = 0` boundary); the frozen **280 Sprint 2 targets remain inaccessible** to new routes; no promotion occurred. Do not rewrite or rerun that evidence. See [current status](docs/status/current-state.md).

Owner decision `RETAIN_SPRINT2_FAIL_CLOSE_SHARED_PACE_AND_AUTHORIZE_PHASE3_RESEARCH_V1`, recorded on **20 September 2026**, authorizes **only one bounded, minimal leakage-safe Phase 3A xG goal-model research hypothesis** using qualified approved Tier-A data and Evaluation V2 **policy/corpus design and pre-registration**. Overall Phase 3 remains blocked; broader xG/xGA feature families are **not** included. An authoritative Evaluation V2 run needs its **own** decision after all policy, corpus, references and thresholds are frozen. Rust implementation, simulation evaluation, production activation and expanded scenarios need distinct authorizations. Do not request the recorded narrow decision again or broaden its scope.

Owner decision `REVISE_PROVIDER_QUALIFICATION_CANCEL_INQUIRIES_V1`, recorded
on **23 September 2026**, cancels the five planned provider communications and
splits provider work into two lanes. Ordinary private R&D may rely on published
terms that explicitly permit the exact activity and on separately budgeted API
verification; ambiguous activities are excluded. Qualified Evaluation V2 still
requires the existing immutable retention, source/model identity, complete
coverage, correction lineage, corpus, firewall and freeze evidence. PitchAPI is
the first technical research priority. Understat and Football-Data.co.uk are
inactive fallbacks. Additional API calls require a documented request budget
and owner approval. Isolated simulations may use appropriately authorized data
only when labelled `EXPERIMENTAL_ONLY`; they are not Evaluation V2 evidence and
do not authorize xG-for implementation. See the [provider execution plan](docs/evidence/phase3a-provider-qualification-execution-plan-2026-09-23.md).

Owner decision
`ACCEPT_PITCHAPI_AUDIT_AUTHORIZE_EVALUATION_V2_READINESS_V1`, recorded on
**23 September 2026**, accepts the bounded PitchAPI audit as technical evidence
only. The audited Bundesliga 2023/24 and Ligue 1 2022/23 snapshots contain
686/686 available match-shot resources, 17,873 valid shots and 244 penalties,
with no observed resource, xG, period, situation, duplicate-ID or team-membership
error. PitchAPI is **not qualified for Evaluation V2**: upstream xG
model/version identity, one-series proof, retention rights, correction and
revision history, provider-ID migration, and historical point-in-time evidence
remain blocking. The ten unused attempts remain unavailable. See the
[readiness assessment](docs/evidence/evaluation-v2-readiness-assessment-2026-09-23.md).

Owner decision `APPROVE_EVALUATION_V2_SOURCE_ROUTE_ASSESSMENT_V1`, recorded on
**23 September 2026**, classifies the audited PitchAPI Bundesliga 2023/24 and
Ligue 1 2022/23 scopes as `TECHNICALLY_COMPLETE_RESEARCH_ONLY`. It authorizes
repository and public-documentation comparison of a licensed StatsBomb route
with a separately amended PitchAPI route. No PitchAPI scope is qualified; raw
retention, ingestion, corpus admission, provider contact, purchase, frozen
decision changes, model work and Evaluation V2 remain unauthorized. The ten
unused API attempts remain unavailable. See the [source-route assessment](docs/evidence/evaluation-v2-source-route-assessment-2026-09-23.md).

Owner decision `SELECT_STATSBOMB_PRIMARY_EVALUATION_V2_SOURCE_ROUTE_V1`,
recorded on **23 September 2026**, selects a licensed StatsBomb arrangement as
the primary Evaluation V2 qualification route. Only research and preparation
of a non-binding proposal/contract qualification request are authorized. The
spending limit is `$0`; no Order, SOW, subscription, trial, click-through,
payment, data delivery, acquisition, retention, ingestion, corpus admission,
frozen-decision change, model work or Evaluation V2 is authorized. The
provisional scope is qualified Serie A 2015/16 plus complete licensed
Bundesliga 2023/24 and Ligue 1 2022/23, subject to one fixed xG series,
contractual reproducibility rights and exact source qualification. PitchAPI
remains the unchanged research-only contingency. See the
[StatsBomb qualification package](docs/evidence/statsbomb-evaluation-v2-qualification-package-2026-09-23.md).

Owner decision
`AUTHORIZE_STATSBOMB_REQUEST_AND_PITCHAPI_CONTINGENCY_PREPARATION_V1`, recorded
on **23 September 2026**, authorizes one action-confirmed non-binding email to
`sales@statsbomb.com` and synthetic/offline PitchAPI contingency preparation.
Spend remains `$0`. No data delivery, agreement, trial, payment, API call, raw
retention, ingestion, corpus admission, qualification or Evaluation V2 is
authorized. PitchAPI remains `TECHNICALLY_COMPLETE_RESEARCH_ONLY`; all ten
unused attempts remain unavailable. Offline gates now require attested
same-series evidence, exact immutable snapshots, deterministic target/corpus
hashes, strict development/evaluation and protected-data separation, and
explicit point-in-time proof. See the [contingency preparation record](docs/evidence/pitchapi-contingency-qualification-preparation-2026-09-23.md).

The action-confirmed StatsBomb request was sent to `sales@statsbomb.com` at
`2026-09-23T23:13:06Z`; no agreement, trial, purchase, payment or data delivery
was accepted. The primary route is now awaiting the provider response. See the
[send record](docs/evidence/statsbomb-qualification-request-send-record-2026-09-24.md).

Parallel preparation now tracks `EVALUATION_V2 / STATSBOMB` and the separate
`PITCHAPI_RETROSPECTIVE_EVALUATION_V1` protocol. The former remains frozen and
awaits the provider response. The latter remains
`TECHNICALLY_COMPLETE_RESEARCH_ONLY`; its group policy, history rule, xG
compatibility thresholds, acquisition, and request budget require owner
decisions. The two protocols have separate identities, corpus/firewall hashes,
snapshots, and result metadata and must not be merged except as explicitly
labelled cross-evaluation robustness analysis. See the [parallel preparation
record](docs/evidence/parallel-evaluation-preparation-2026-09-24.md).

Owner decision
`ACCEPT_PITCHAPI_RETENTION_AND_PREPARE_RETROSPECTIVE_SNAPSHOT_EVALUATION_V1`,
recorded on **24 September 2026**, accepts PitchAPI retention and intended
private research/evaluation use as owner assumptions for the separate protocol.
Provider-issued legal-use or retention attestations are no longer engineering
admission gates for that protocol; this is not a provider guarantee. The
complete proposed protocol, observational compatibility thresholds,
append-only snapshot and alias design, group/history recommendation, and
1,329-attempt acquisition ceiling are prepared but not frozen or authorized
for execution. No API call, acquisition, fitting, simulation, evaluation, or
spend is authorized. Evaluation V2 remains unchanged. See the [PitchAPI owner
decision package](docs/evidence/pitchapi-retrospective-evaluation-v1-decision-package-2026-09-24.md).

Owner decision `APPROVE_PITCHAPI_HISTORY_AND_EVALUATION_ARCHITECTURE_V1`,
recorded on **24 September 2026**, freezes team-last-10 target eligibility with
no inherited 100-match competition threshold. It also freezes exactly one
development group, at least three evaluation groups, two competitions, two
seasons, 500 exact targets, isolation, immutable snapshots, and mandatory Rust
simulation. Exact roles, compatibility thresholds, and acquisition remain
unapproved. The final pre-acquisition proposal uses Bundesliga 2021/22 for
development and Bundesliga 2022/23, Bundesliga 2023/24, and Ligue 1 2022/23
for evaluation; it projects 712 targets and requires 1,302 base requests plus
27 reserved retries. The stronger Ligue 1 development alternative remains
documented rather than silently selected. See the [pre-acquisition owner
review](docs/evidence/pitchapi-pre-acquisition-owner-review-2026-09-24.md).

Owner decision `AUTHORIZE_PITCHAPI_SNAPSHOT_V1_CONTROLLED_ACQUISITION_V1`
authorized the frozen 1,302-request acquisition. It completed with zero retries
and created an immutable verified snapshot plus backup. Exact history eligibility
is 712 evaluation targets, but the preregistered observational compatibility
gate is `FAIL`: all four scopes fail calibration coefficient limits and several
distribution comparisons fail. No target is admitted, and evaluation execution
remains prohibited. See the [snapshot readiness evidence](docs/evidence/pitchapi-snapshot-v1-readiness-2026-09-24.md).

Owner decision
`ACCEPT_PITCHAPI_V1_FAIL_AND_DESIGN_DOMAIN_STRATIFIED_V2_V1`, recorded on
**24 September 2026**, permanently accepts the V1 compatibility failure and
authorizes design/offline implementation only for the separate
`PITCHAPI_DOMAIN_STRATIFIED_EVALUATION_V2`. The proposal retains the 712-target
three-domain evaluation, replaces cross-domain xG distribution equality with
technical/semantic admission, and reports source differences as heterogeneity.
A chronological development-only comparison selected raw PitchAPI xG because
logistic recalibration improved log loss but worsened Brier score. V2 is
`POST_SOURCE_DIAGNOSTIC_PRE_MODEL_RESULT_PREREGISTRATION` and now awaits an
owner freeze decision. Final fitting, evaluation, Rust, API use, provider
contact, spend, promotion and production remain unauthorized. V1 remains
failed and immutable; StatsBomb `EVALUATION_V2` remains unchanged. See the
[V2 decision package](docs/evidence/pitchapi-domain-stratified-evaluation-v2-decision-package-2026-09-24.md).

## 3. Hard invariants

1. Every training/replay/serving feature is versioned, sourced and demonstrably available at the historical knowledge cutoff. Preserve immutable observations, publication/correction times, missingness and quarantine. Batch equal-kickoff fixtures.
2. Replay, training and production share the same versioned feature implementation. Use chronological evaluation and independent out-of-sample calibration against **real outcomes**.
3. Generate a coherent joint distribution and validated parameters **before** Rust sampling. Never let a simulator infer team strength, repair calibration, train a model or change probabilities because of sampling noise.
4. Seal an immutable forecast candidate, compute reproducible probability/artifact hashes, then run separately authorized Rust validation. After separately approved activation, a **new production fixture forecast requires a linked `SimulationValidationArtifactV1` with `PASS` by default**. Only a separately owner-approved, explicitly labelled `ANALYTIC_ONLY` exception may bypass this production gate. Historical artifacts and the already authorized analytic Phase 3A research are not retroactively gated.
5. Simulation establishes parity, numerical integrity and Monte Carlo convergence—not predictive calibration. Calibrated predictive quality requires held-out real matches, proper scoring rules and reliability analysis.
6. Attach optional enrichment **after publication**. Derby, unpredictability, risk bands, model disagreement and other tags cannot influence feature matrices, model parameters, calibration, simulation inputs, revisions or probability post-processing. Enrichment failure cannot invalidate a valid forecast or alter its hashes.
7. Each research family requires pre-registration, independent authorization for its scope, leakage-safe ablation and an explicit decision. No frozen failure becomes a pass through retesting or threshold changes.
8. Research acceptance, simulation acceptance, predictive promotion and production enablement are distinct approvals. Never infer any from roadmap text. Versioned public APIs do not expose internal diagnostics or provenance by default.

## 4. Authoritative artifact and publication boundaries

```text
qualified providers → immutable raw → identity/quarantine → point-in-time snapshots
  → shared feature library → approved model → validated parameters
  → coherent out-of-sample calibrated distribution → SEALED candidate + hashes
  → [separately authorized] Rust sampler → validation evidence PASS
  → atomic/recoverable publish of unchanged ForecastArtifactV1 + linked validation
  → optional ForecastEnrichmentV1 sidecar → public API projection
  → monitoring, audit and post-match evaluation (separate artifacts)
```

The **analytic forecast candidate** can be scientifically complete internally before simulation; it is not necessarily **production publishable**. Once the mandatory Rust route is enabled, publishing requires validation `PASS` and eligible capability unless an approved analytic-only exception exists. The forecast and validation are separately immutable; optional enrichment cannot be a publication dependency. See [artifact boundaries](docs/architecture/artifact-boundaries.md), [forecast contract](docs/contracts/forecast-artifact-v1.md), [simulation contract](docs/contracts/simulation-validation-v1.md), [publication state machine](docs/simulation/publication-state-machine.md), and [enrichment parity](docs/contracts/forecast-enrichment-parity-v1.md).

## 5. Architectural and ownership policy

Start with a modular monolith and durable, independently scalable workers. Keep Python accountable for statistical modelling/calibration and the separately authorized Rust core accountable for deterministic sampling and numerical verification; reconcile actual Go/Python/Rust interfaces before change. Cross-module boundaries are typed and versioned. Additional deployables require documented scaling, fault isolation or ownership evidence. See [architecture](docs/architecture.md) and [owners and dependencies](docs/governance/ownership-and-dependencies.md).

Exactly one system owns each concern: adapters own provider semantics; resolver owns identities; frozen manifest owns evaluation membership; feature library owns transforms; registries own model/calibrator state; forecast artifact owns forecast probabilities; Rust validation artifact owns simulation evidence; enrichment sidecar owns tags; decisions/registers own authorization; capability registry owns enablement; OpenAPI owns public fields. The frontend does not invent provenance or simulation approval.

### Frontend-driven API requirements

The frontend design may identify additional public API capabilities
needed to deliver the approved MatchForge product experience.

Record these requirements in:
`docs/frontend/api-requirements.md`.

Requirements must be reconciled against the actual repository before
an endpoint or field is described as implemented or verified.

Approved API additions must:

- preserve immutable forecast and simulation artifact contracts;
- expose only authorized public data;
- respect capability and competition-tier availability;
- preserve access to previously published forecasts;
- distinguish unpublished candidates from published forecasts;
- remain backward-compatible or use an explicitly versioned migration;
- pass contract, authorization, publication-state and regression tests.

Frontend requirements may propose new API capabilities but cannot
authorize model research, simulation activation, predictive promotion
or production enablement.

The versioned OpenAPI contract remains the source of truth for public
response fields.

Implementation sequencing and acceptance criteria are maintained in
the roadmap and engineering documentation.

## 6. Research portfolio and evaluation

Maintain simple goals-only/dynamic attack-defence references. Test one independently authorized challenger family at a time: minimal Phase 3A xG first (scope already recorded); subsequently, only under new permissions, xG/xGA and opponent/game-state adjustments, travel/rest, dynamic strength, residual H2H/matchups, lineups/squad context, goalkeeper post-shot, pre-shot threat, horizons/revisions and ensembles. Derby and diagnostic tag validity are separate descriptive-only workstreams. H2H counterfactuals and complex simulation scenarios require their own gates. No candidate is automatically promoted for complexity or a favourable single slice.

Authoritative Evaluation V2 needs a **new, separately approved** frozen policy, independent corpus/target firewall, source and cutoff semantics, same-kickoff grouping, chronological folds, calibrator windows, primary proper scores, reliability metrics, segments, paired uncertainty, practical threshold, stopping rule and compute budget. Do not fill unset values with defaults. The 280 frozen targets are excluded. See [research portfolio](docs/governance/feature-portfolio.md), [Evaluation V2](docs/evaluation/evaluation-v2-policy.md), [model governance](docs/model-governance.md) and [experiment register](docs/governance/experiment-register.md). The original feature-research, calibration and promotion-gate proposals are sections 8–10 and 13 of the [archived plan](docs/references/supplied-plan-2026-09-21.md).

### Prediction-improvement candidates

This inventory makes existing research directions and further proposals visible in one place. It does **not** authorize implementation, data access, evaluation, promotion or production use. The priority order below is a proposal, not a frozen experiment order. Beyond the existing narrow xG research permission, each candidate needs qualified point-in-time data, a bounded pre-registered comparison against the same simple reference, chronological out-of-sample evidence, calibration and segment checks, and a separate owner decision. Do not combine untested candidates or reuse the frozen Sprint 2 targets.

**Already in the research portfolio or supporting specifications:**

1. Broaden qualified Tier-A data to multiple seasons and competitions before claiming generalizable xG gains; retain source lineage, publication times and missingness.
2. Test the already authorized **single minimal prior-only xG-for** hypothesis first, within its exact approved scope. Its remaining blocking fields must be resolved before implementation or fitting.
3. Under new scope approval, compare xG-for with xG-for plus xGA and opponent-adjusted xG/xGA; keep shot volume, chance quality and game-state adjustments as separately tested additions.
4. Test game-state-adjusted xG/xGA using prior matches' score state, red cards and reliable 11v11 intervals; no target-match events may enter a pre-match forecast.
5. Test dynamic attack/defence or state-space strength against the existing time-decayed goals-only reference.
6. Test objective rest, congestion, travel and manager-transition inputs with coverage and missingness reported.
7. Test predicted/confirmed lineups, player strength and squad turnover as distinct, point-in-time candidates; preserve uncertainty in unconfirmed lineups.
8. Test shrunk goalkeeper post-shot performance only where xGOT, keeper identity and historical coverage qualify.
9. Test pre-shot territory and possession progression—such as box entries, deep completions and field tilt—against the xG/xGA reference.
10. Test ensembles only after constituent models show independent out-of-sample value; fit weights on a separate prior calibration window.
11. Evaluate forecast horizons, information-driven revisions and horizon-specific calibration without overwriting earlier forecasts.
12. Test residualized, decayed and shrunk H2H from prior out-of-sample forecasts; raw H2H is not a production shortcut.

**Additional proposals requiring their own decisions:**

1. General hierarchical partial pooling across teams, competitions and seasons, including promoted teams and sparse early-season histories. Compare with existing team/competition priors; quantify whether borrowing strength helps rather than assuming it does.
2. Carry uncertainty in estimated attack, defence, xG and lineup inputs into the joint score distribution. Compare held-out calibration, proper scores and interval coverage with point-estimate forecasts.
3. Calibrate the **whole score distribution** or its generating parameters, not independently adjusted 1X2 and binary outputs. Derive all markets from the final coherent distribution and test both calibration and sharpness.
4. Qualify provider-specific xG semantics and, only if cross-provider training is needed, test a versioned harmonization with mapping uncertainty. Never merge raw xG values merely because providers use the same label.
5. Record timestamped bookmaker consensus as an **external benchmark** for evaluation and missing-information diagnostics only. Raw odds remain excluded from baseline model features; predictive use would require a separate policy and owner decision.
6. Test competition-format context separately for league, knockout and two-leg fixtures, including aggregate-score state where known before kickoff. Define 90-minute, extra-time and shootout targets separately; do not mix their outcomes.
7. Test competition- and time-varying home advantage using qualified neutral venue, attendance, behind-closed-doors, shared-stadium, surface or altitude history. Derby and rivalry tags remain display-only.
8. Test governed structural-break handling for manager, squad, tactical, promotion or relegation changes against fixed time decay; estimate change signals only from information available at the forecast cutoff.
9. If score-distribution diagnostics justify it, register one alternative dependence-aware score model, such as bivariate Poisson, against Dixon–Coles/NB2. This must not reopen the terminal failed shared-match-pace route under another name.
10. Run prospective shadow scoring and drift monitoring on untouched future forecasts. Drift triggers review and a newly authorized retraining or recalibration decision, never automatic promotion or live probability edits.

Suggested dependency order: independent qualified corpus and Evaluation V2 freeze → minimal xG-for → separately authorized hierarchical/dynamic strength and xGA/opponent adjustments → coherent full-score calibration and parameter uncertainty → qualified lineup/player context → ensemble. The other candidates enter only through their own evidence-backed proposals. Rust sampling and display tags may validate or explain a forecast but do not improve its underlying predictive probabilities by themselves.

## 7. Mandatory Rust policy (conditional on authorization and acceptance)

The minimum Rust implementation samples an **already approved coherent distribution** with independent recorded seeds and produces reproducible evidence for analytic parity, event-specific confidence intervals, convergence across batches, tails, normalization, precision and resource/cost budgets. Initial reference counts of 1,000/10,000/100,000 are engineering starting points, **not pass thresholds**. Record `PASS`, `FAIL` or `INCONCLUSIVE`; a timeout or unresolved tail must never be called `PASS`. For simulation-capable promotion candidates, require representative simulation evidence **plus separate real-outcome evaluation and owner approval**. Advanced timing, cards, lineups, corners and H2H scenarios are separately scoped.

**Recorded status.** `rust_simulation_authorized` is `false` in `docs/project-status.json`. The separate owner decision for the minimal simulator is still only a [proposal](docs/governance/simulation-authorization-proposal.md), and no capability registry or production publication path requires simulation `PASS` today. Separately, the PitchAPI V3, V4 and V5 execution decisions authorized frozen, protocol-scoped Rust builds (112,460 simulations per forecast) as evaluation evidence. V3 failed on Rust parity, V5 recorded parity `PASS`. That evidence supports the design but is not production authorization and does not count as predictive calibration.

See [simulation validation contract](docs/contracts/simulation-validation-v1.md), the original validation proposal in section 11 of the [archived plan](docs/references/supplied-plan-2026-09-21.md), [authorization proposal](docs/governance/simulation-authorization-proposal.md) and [simulation failure runbook](docs/operations/runbooks/simulation-failure.md). No section here authorizes implementation or activation.

## 8. Gated execution sequence

| Gate                         | Delivery                                                                                                                                                                                                                                                                 | Approval/exit condition                                                  |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------ |
| G0 — reconcile               | Compare supplied documentation with actual code, `docs/project-status.json`, owner events, current artifacts, interfaces and tests; preserve failures; draft separate simulation decision.                                                                               | Verified provenance and scope; no changed history.                       |
| G1 — foundation              | Provider/data qualification, identity, raw/correction lineage, point-in-time views, same-kickoff grouping, versioned feature parity, idempotent jobs, migration/replay/security and recovery controls.                                                                   | Reproducible fixtures and operating gates; no invented passed statuses.  |
| G2 — Evaluation V2 design    | Freeze independent corpus, firewall, policy, references, metrics, thresholds, tests; dry-run on non-authoritative samples.                                                                                                                                               | **Distinct owner authorization** before authoritative evaluation.        |
| G3 — bounded research        | Execute _only_ the already authorized narrow Phase 3A hypothesis; register ablation and evidence. Expand to any additional family only after new scope approval.                                                                                                         | Chronological evidence; accept/reject/defer event.                       |
| G4 — optional families       | Sequential, individually gated portfolio: H2H, tags, dynamic/context, lineup/squad, keeper/threat, revisions and ensembles.                                                                                                                                              | Data qualification, pre-registration, no regression and owner decisions. |
| G5 — minimal Rust validation | Once separately authorized, reconcile scaffold and implement accepted score sampler, parity suite, immutable sidecar, explicit failure states and publish linkage. Can run alongside foundational probability work; **not prerequisite for Phase 3A analytic research**. | Engine acceptance and **separate** production activation decision.       |
| G6 — release                 | Approved model/calibrator, coherent forecast, Rust `PASS` per newly published production fixture (or approved labelled fallback), API projection, observability, shadow, cost and rollback.                                                                              | Promotion and enablement recorded as separate events.                    |

The gates group the phases of the original plan (`docs/references/supplied-plan-2026-09-21.md`, section 14): G0 is Phase 0, G1 is Phase 1 plus the cross-phase engineering foundation, G2 is Phase 2, G3 is Phase 3, G4 covers Phases 4–7, G5 is Phase 8 and G6 is Phase 9. Current gate state is in [current state](docs/status/current-state.md), not in this table.

This is a **dependency graph, not a claim that phases are already completed**. The original per-phase deliverables are sections 14 and 20 of the [archived plan](docs/references/supplied-plan-2026-09-21.md).

## 9. Definition of done — five distinct objects

- **Sealed analytic candidate:** eligible feature snapshot, resolved identity, approved model/calibrator for intended tier, coherent distribution, missingness, provenance and reproducible hashes. Internal completion ≠ production release.
- **Simulation validation:** independently authorized engine and threshold policy, matching candidate hash, validated seeds/batches/parity/convergence/tails/resources, immutable evidence with `PASS` (otherwise `FAIL` or `INCONCLUSIVE`). Simulation never edits candidate bytes.
- **New production forecast:** eligible capability and release approval, sealed candidate plus linked simulation `PASS` published atomically/recoverably, or separately approved and visibly labelled analytic-only exception. Old published artifacts remain retrievable if new validation fails.
- **Optional enrichment:** computed only from already published forecast and cutoff-eligible side evidence; `forecast_effect=false`; unchanged forecast and validation hashes. Failure is nonblocking.
- **Predictive promotion:** authorized untouched historical evaluation against actual outcomes, passing statistical/segment/operational gates and owner decision. Numerical convergence alone is insufficient.

The original definition-of-done checklist is sections 21–22 of the [archived plan](docs/references/supplied-plan-2026-09-21.md).

## 10. Change and safety instructions

Apply this roadmap through scoped repository changes. Do not overwrite `docs/project-status.json`, decision events, approved API contracts, registries, Rust code, or tests without the required authorization and compatibility review. Compare existing names and interfaces, use additive migrations where required, and run the relevant diff and tests. Verify artifact hashes and protected-corpus access before and after applicable changes. Use the [documentation lifecycle](docs/README.md#documentation-lifecycle), [capability registry](docs/operations/capability-registry.md), [decision template](docs/governance/decision-record-template.md), [rollback policy](docs/operations/rollback-policy.md) and [API compatibility policy](docs/api/compatibility-policy.md). The proposed OpenAPI file does **not** assert that its endpoints currently exist.

## 11. Document map

Use [documentation index](docs/README.md) as the canonical map. Archived [supplied original plan](docs/references/supplied-plan-2026-09-21.md) remains available for line-by-line comparison; it is not a second authority. This compact plan deliberately does not repeat detailed schema fields or experiment recipes.

Related documents and how they rank against this plan:

- [`docs/project-status.json`](docs/project-status.json) and [current state](docs/status/current-state.md): current facts. They outrank this plan.
- [`AGENTS.md`](AGENTS.md) and [`CLAUDE.md`](CLAUDE.md): engineering rules and authority order.
- [Post-redesign roadmap](MatchForge_Post_Redesign_Extensible_Football_Product_Implementation_Plan_v2_2026-11-09.md) and the [unified architecture investigation](docs/architecture/unified-redesign-2026-11-10/README.md) with [ADR 0005](docs/adr/0005-unified-architecture-evolution.md): follow-on planning under this plan, not approvals.
- The original plan's recommended document split (section 25) is a target layout. The repository maps it as: ADRs in `docs/adr/`, engineering controls in `docs/engineering/`, runbooks in `docs/operations/runbooks/`, infrastructure in `infrastructure/`. Planned files that do not exist yet, such as `docs/operations/slos-and-alerts.md` or `docs/contracts/fixture-display-tags-v1.md`, are not written until the work that needs them is authorized.
