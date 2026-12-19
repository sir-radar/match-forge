# MatchForge documentation index

**Root [PLAN.md](../PLAN.md) is the compact proposed execution roadmap.** It sequences work and sets release gates; it does not authorize anything by itself. Supporting docs preserve the original technical research and separate immutable forecasts, mandatory Rust evidence, optional enrichment, evaluation authority and public delivery. Repository evidence and owner decisions are higher authority than any roadmap.

## Start here

- [AGENTS.md](../AGENTS.md) and [CLAUDE.md](../CLAUDE.md): engineering rules and the order in which sources win a conflict.
- [Current project status](project-status.json) (machine-readable, checked by `make project-status-check`; contract in [ADR 0004](adr/0004-project-status-v2-owner-decisions.md)) and the [readable summary](status/current-state.md).
- [Documentation lifecycle](#documentation-lifecycle) before adding, finishing or retiring documentation.

## Authority order

1. Current repository-owner requirements; applicable `AGENTS.md` files.
2. Resolved owner decisions and append-only decision events; `project-status.json` and immutable evidence.
3. Approved ADRs, policies, schemas, migrations and versioned contracts.
4. [PLAN.md](../PLAN.md) and its follow-on roadmaps (below).
5. Repository documentation, then research proposals.

Every file marked *proposed* under `docs/` is a proposal, not an approval. A stale roadmap statement never overrides a newer owner decision.

## Roadmaps

- [PLAN.md](../PLAN.md): the control-plane roadmap and gate sequence.
- [Post-redesign product roadmap (F0–F11)](../MatchForge_Post_Redesign_Extensible_Football_Product_Implementation_Plan_v2_2026-11-09.md): follow-on product work. It sits under PLAN.md's gates and needs its own task authorization.
- [Product experience redesign pack](product/experience-redesign/README.md): owner-directed product redesign specification and seven-batch Claude Design brief.
- [Unified architecture investigation](architecture/unified-redesign-2026-11-10/README.md): planning recommendations from 10 November, with its [roadmap](architecture/unified-redesign-2026-11-10/roadmap.md), the proposed [P09-01 historical-completeness plan](architecture/unified-redesign-2026-11-10/p09-01-historical-completeness-plan.md), the proposed [P03 follow-up and rollout gate](architecture/unified-redesign-2026-11-10/p03-follow-up.md), the [P06 Admin tables and markets record](architecture/unified-redesign-2026-11-10/p06-admin-tables-and-markets.md) and [ADR 0005](adr/0005-unified-architecture-evolution.md).
- [Provider capability and recovery investigation](architecture/unified-redesign-2026-11-10/provider-capability-and-recovery.md) records the post-PR #268 census, observed provider entitlements and proposed qualification and rollout gates.
- The original 21 September plan, including its phase deliverables, is archived in [supplied-plan-2026-09-21.md](references/supplied-plan-2026-09-21.md). Comparison material only.

## Architecture / data

- [Architecture](architecture.md), [data platform architecture](data-platform-architecture.md), [data model](data-model.md), [temporal model](temporal-model.md)
- [Artifact and publication boundaries](architecture/artifact-boundaries.md)
- [External Prediction Resolver: Market Intelligence & Architecture Audit](architecture/market-intelligence-audit.md): application-wide market architecture audit and comprehensive betting market inventory
- [Data Provider Control and Integrity Center](architecture/provider-integrity-center.md): design for the mandatory V3 deliverable (provider controls, enforcement, integrity assessment, incidents, remediation, Admin pages, acceptance rows and PR order)
- [SportyBet Direct odds](architecture/sportybet-direct-odds.md): the SportyBet Direct odds provider and the retirement of OddsRelay and OddFeeds, with its [discovery research](research/sportybet-direct-discovery.md)
- [Explicit owner and dependency register](governance/ownership-and-dependencies.md)
- [Source acquisition](source-acquisition.md) (including the [hybrid provider acquisition standard](source-acquisition.md#hybrid-provider-acquisition-standard)), [competition rules](competition-rules.md)
- Ingestion and storage: [canonical ingestion](canonical-ingestion.md), [event datasets](event-datasets.md), [data validation](data-validation.md), [ingestion reports](ingestion-reports.md), [kickoff claims](kickoff-claims.md), [lifecycle claims](lifecycle-claims.md), [recovery](recovery.md), [CLI](cli.md)
- [Entity crosswalk summary](entity-crosswalk-summary.md)

## Contracts

- [Immutable forecast](contracts/forecast-artifact-v1.md), [canonical hashes](contracts/canonical-hashing-v1.md), [Rust evidence](contracts/simulation-validation-v1.md)
- [Optional enrichment](contracts/forecast-enrichment-v1.md), [parity checks](contracts/forecast-enrichment-parity-v1.md)
- [Live match context](contracts/live-match-context-v1.md), [contextual goal model](contracts/contextual-goal-model-v1.md)
- [Rivalry registry](contracts/rivalry-definition-v1.md#implementation) (implemented, display-only), [Phase 2 uncertainty study](evidence/rivalry-uncertainty-study-2026-11-15.json)
- [Source-derived feature contracts](contracts/): rivalry, expected performance, H2H, cutoff availability, matchup, travel/load, lineup, revision, squad transition, goalkeeper and pre-shot threat. Inspect individual files in the directory.

## Models, evaluation and experimentation

- [Backtesting](backtesting.md), [Sprint 2 walk-forward and scoring](backtesting.md#sprint-2-walk-forward-and-scoring), [Sprint 2 phase gate](sprint2-phase-gate.md)
- [Model governance](model-governance.md), [Sprint 2 baseline contracts](model-governance.md#sprint-2-baseline-contracts)
- [Evaluation V2 freeze/metrics and authorization](evaluation/evaluation-v2-policy.md)
- [Phase 3A minimal xG draft pre-registration](governance/phase3a-minimal-xg-preregistration.md)
- [Portfolio dependency table](governance/feature-portfolio.md), [experiment ledger template](governance/experiment-register.md)
- [Decision record template](governance/decision-record-template.md), [decision events directory](governance/decision-events/README.md), [minimal Rust authorization proposal](governance/simulation-authorization-proposal.md), [P02 forecast re-evaluation proposal](governance/p02-forecast-reevaluation-proposal.md), [Phase 3A xG-for and Evaluation V2 freeze proposal](governance/phase3a-xg-for-evaluation-v2-freeze-proposal.md), [PitchAPI V5 calibration successor package](governance/pitchapi-v5-calibration-successor-decision-package.md) (superseded)
- PitchAPI protocol policies: [retrospective V1](evaluation/pitchapi-retrospective-evaluation-v1-policy.md), [domain-stratified V2 metrics](evaluation/pitchapi-domain-stratified-evaluation-v2-metrics.md), Rust policies for [V2](simulation/pitchapi-domain-stratified-v2-rust-policy-proposal.md), [V3](simulation/pitchapi-domain-stratified-v3-rust-policy.md) and [V4](simulation/pitchapi-domain-stratified-v4-rust-policy.md)

## Simulation, delivery and operations

- [Publication state machine](simulation/publication-state-machine.md), [failure runbook](operations/runbooks/simulation-failure.md), [P02 history re-qualification runbook](operations/runbooks/p02-history-requalification.md), [P04 event delivery rollout runbook](operations/runbooks/p04-event-delivery-rollout.md)
- [Forecast interpretation and market coverage](forecast-interpretation.md): current-state audit, market inventory, projection and interpretation design
- [OpenAPI for the MVP API](api/openapi.yaml), [compatibility/privacy](api/compatibility-policy.md), [frontend API requirements](frontend/api-requirements.md)
- [International break reminder](operations/international-break-reminder.md): senior men's post-break Goals Markets reminder on the Matches page, FIFA calendar and league evidence
- [Capabilities and enablement](operations/capability-registry.md), [rollback and automated releases](operations/rollback-policy.md), [monitoring](operations/forecast-monitoring.md)
- [P0 storage protection and recovery evidence](operations/storage-protection-2026-11-11.md)
- [Replica-backed recovery investigation, 14 December 2026](operations/replica-backed-recovery-investigation-2026-12-14.md): release backup-gate bottleneck, standby, reflink snapshots, PITR from a standby and incremental backups (proposal, not enabled), [evidence](evidence/replica-recovery-benchmark-2026-12-14.json); implemented as [standby physical release points](recovery.md#standby-physical-release-points) ([acceptance evidence, 15 December 2026](evidence/replica-standby-acceptance-2026-12-15.json))
- [Score integrity remediation plans, 17 November 2026](operations/score-integrity-remediation-plans-2026-11-17.md): canonical-team duplication, stuck LIVE fixtures, PitchAPI Gate E (proposals)
- [Storage cleanup proposal](recovery-cleanup-proposal.md) (P0 proposal; the storage lifecycle below is what was built)
- [Storage lifecycle operations, capacity policy and approval-only resource manifest](operations/storage-lifecycle.md)
- Fixture schedule repair, 15 November 2026 ([procedure](recovery.md#inventory-and-reviewed-rollout)): [restored-copy rehearsal](evidence/fixture-schedule-repair-2026-11-15.json) (six cases); [operating rollout](evidence/fixture-schedule-repair-rollout-2026-11-15.json) (five Portugal and Ghana cases applied, `97657ee9`)
- Official source federation G1, 20 November 2026 ([guide](source-acquisition.md#official-publisher-discovery)): [read-only foundation baseline](evidence/official-source-federation-foundation-2026-11-20.json) (census, recovery audit, catalogue coverage) and the [G1 investigation](evidence/official-source-federation-g1-investigation-2026-11-20.json) of the three disputed results; no source activated, nothing written
- Fixtures split by an unlinked team, 21 November 2026 ([procedure](recovery.md#fixtures-split-by-an-unlinked-team)): [read-only census and root causes](evidence/fixture-same-event-census-2026-11-21.json) of the three UEFA Women's Champions League pairs
- Migration supersession, 30 November 2026: [20261129155821 superseded by the set-based 20261130041139](evidence/migration-supersession-20261129155821-2026-11-30.json) (49-minute API outage, governed ledger procedure, production-copy benchmark 62.7 s)
- Comprehensive data reconciliation, cleanup and V3 issue closure, 29 November 2026: [owner decision](evidence/owner-decision-data-integrity-programme-2026-11-29.json) (acceptance in rows R15, R16 and G4 of [config/v3-programme.json](../config/v3-programme.json))
- Provider data integrity remediation and prevention, 2 December 2026: [owner decision](evidence/owner-decision-provider-data-integrity-2026-12-02.json) (master directive sections 1–20, including the [Data Provider Control and Integrity Center](architecture/provider-integrity-center.md), and the clarification that each permanent deletion needs owner confirmation of its exact manifest; acceptance rows PIC-01 to PIC-23 in rows R14, R15, R16 and G4 of [config/v3-programme.json](../config/v3-programme.json))
- Unified fixture and team reconciliation and semantic normalization, 3 December 2026: see the delivery and acceptance mapping in the [existing V3 register](../config/v3-programme.json) under `reconciliation_delivery`. Admin Releases owns comprehensive reconciliation management. Data Sync owns provider acquisition, historical recovery and backfills. [V3 acceptance index](https://github.com/sir-radar/match-forge/issues/575) · [Provider Integrity Center](architecture/provider-integrity-center.md).
- Continuous statistics recovery, 29 November 2026: [owner decision](evidence/owner-decision-continuous-statistics-recovery-2026-11-29.json) (rows R09_STATS and M07_M08_V2 in [config/v3-programme.json](../config/v3-programme.json)) and the [verified availability inventory](evidence/v3-r09-stats-availability-2026-11-29.json) (retained Football-Data.co.uk: corners for 166,742 matches in 22 divisions since 2000/01); [Football-Data statistics as typed observations](evidence/v3-r09-stats-football-data-observations-2026-11-29.json), [definition reconciliation](evidence/v3-r09-stats-reconciliation-2026-11-29.json), [measured provider depth](evidence/v3-r09-stats-provider-depth-2026-11-29.json), [R09_STATS operating receipt](evidence/v3-r09-stats-receipt-2026-11-29.json) (R09_STATS DONE)
- V3 runtime write grants after G1, 29 November 2026 ([roles tooling](architecture.md)): [reconciliation receipt](evidence/v3-post-g1-runtime-grants-2026-11-29.json) (six post-G1 tables matched to their real writers; full `grants --operating` applied; `grants-check` clean; no runtime write on the M10_PRE science boundary)
- Name-bound competition mappings, 13 December 2026: [read-only census](evidence/identity-competition-bindings-2026-12-13.json) of the 170 unadmitted bindings to another competition, their team and club-name evidence and the five held for review ([shared identity resolver](data-model.md#shared-identity-resolver))
- Masked identity contradictions, 28 November 2026 ([V3 R08_ID design](architecture/unified-redesign-2026-11-10/design.md#autonomous-identity-reconciliation-r08_id)): [read-only census](evidence/masked-contradiction-restore-2026-11-28.json) (3,295 open contradictions, 2,468 hidden by a later review) and the [owner decision](evidence/owner-decision-autonomous-identity-reconciliation-2026-11-28.json)
- Gate 5 identity recovery, 16 November 2026: [evidence](evidence/gate5-identity-recovery-2026-11-16.json) (read-only census, season inference, PitchAPI coverage) and the [Resolution Center review packet](evidence/gate5-identity-2026-11-16/packet.md) with its `RESOLVE_DUPLICATE` requests; no request applied
- Automated release backups, 17 November 2026 ([policy](operations/rollback-policy.md#backups-and-recovery-readiness)): [internal-SSD Restic activation](evidence/release-backup-activation-2026-11-17.json) (verified point, restore rehearsal, NTC copy) and the [provenance of applied-only migration `202610220100`](evidence/applied-only-migration-202610220100-2026-11-17.json); [release agent installation](evidence/release-agent-installation-2026-11-17.json) (workspace move, baseline `9f9c8db5`, launchd cutover); [release rehearsal benchmark](evidence/release-rehearsal-benchmark-2026-11-17.json) (serial against staged parallel restore, disposable 32.5 GB database)
- Gates A–D operating execution, 17 November 2026: [backup, duplicate resolution, provider associations, season inference and result recovery](evidence/gate-ae-operating-2026-11-17/README.md)
- [Storage lifecycle rollout, 13 November 2026](evidence/storage-lifecycle-rollout-2026-11-13.json): release `878cd0d`, migrations through `202611130300`, policy active
- [Worktree storage cleanup, 17 November 2026](operations/storage-cleanup-2026-11-17.md): 16 worktrees deleted (60.0 GB), 14 archived and verified first, [evidence](evidence/storage-cleanup-2026-11-17.json)
- [Local storage cleanup, 13 November 2026](operations/local-storage-cleanup-2026-11-13.md): 134.1 GB deleted, 148.2 GB reclaimed, [evidence](evidence/local-storage-cleanup-2026-11-13.json)
- [Storage audit and dispositions, 13 November 2026](operations/storage-audit-2026-11-13.md): remaining databases, host resources and open owner decisions, [evidence](evidence/storage-audit-2026-11-13.json)
- [Remaining non-operating databases: review, 12 November 2026](operations/remaining-database-review-2026-11-12.md): 23 compared, 18 reviewed, [evidence](evidence/remaining-database-unique-rows-2026-11-12.json)
- [Storage consolidation and Admin-controlled cleanup, 12 November 2026](operations/storage-consolidation-2026-11-12.md)
- [Rehearsal databases with unique rows: review, 12 November 2026](operations/rehearsal-database-review-2026-11-12.md)
- [Football-Data.co.uk manifest path digests, 12 November 2026](operations/fduk-manifest-path-digests-2026-11-12.md): 47 legacy snapshots, [evidence](evidence/fduk-manifest-path-digests-2026-11-12.json), proposed raw-file bindings and guard
- Storage operating rollout, 12 November 2026: [owner decision](evidence/owner-decision-authorize-storage-operating-rollout-2026-11-12.json), [evidence](evidence/storage-operating-rollout-2026-11-12.json); candidate database deletion: [owner decision](evidence/owner-decision-approve-storage-candidate-deletion-2026-11-12.json), [evidence](evidence/storage-candidate-deletion-2026-11-12.json); recovery-scope migration `202611120200` ratified as applied: [owner decision](evidence/owner-decision-ratify-recovery-scope-migration-2026-11-12.json); 161 recovery-scope dispositions applied: [owner decision](evidence/owner-decision-apply-recovery-scope-dispositions-2026-11-12.json), [evidence](evidence/recovery-disposition-application-2026-11-12.json); recoverable backup after dispositions: [owner decision](evidence/owner-decision-authorize-recoverable-cli-backup-2026-11-12.json), [evidence](evidence/recoverable-backup-verification-2026-11-12.json); governed recovery activation and `VERIFIED_GOVERNED_SCOPE` backup: [owner decision](evidence/owner-decision-authorize-governed-scope-activation-2026-11-12.json), [evidence](evidence/governed-backup-verification-2026-11-12.json); source manifest binding migration `202611120300` applied: [owner decision](evidence/owner-decision-apply-source-manifest-binding-migration-2026-11-12.json); 47 Football-Data.co.uk raw-file bindings applied: [owner decision](evidence/owner-decision-apply-fduk-raw-file-bindings-2026-11-12.json); path-digest guard migration `202611120400` applied: [owner decision](evidence/owner-decision-apply-path-digest-guard-migration-2026-11-12.json)
- Recovery-scope disposition rehearsal on a restored copy, 12 November 2026 (not an owner decision): [evidence](evidence/recovery-disposition-rehearsal-2026-11-12.json)
- Football-Data.co.uk raw-file binding and path-digest guard rehearsal on a restored copy, 12 November 2026 (not an owner decision): [evidence](evidence/fduk-binding-rehearsal-2026-11-12.json)

- [Pre-P03 acquisition audit](evidence/pre-p03-acquisition-audit-2026-11-13.md), [recovery verification](evidence/pre-p03-recovery-verification-2026-11-14.md), [PR #230 integration](evidence/pre-p03-pr230-integration-2026-11-14.md), [operating rollout](evidence/pre-p03-operating-rollout-2026-11-14.json), [recovery batches and identity](evidence/pre-p03-recovery-batches-and-identity-2026-11-14.json), [identity remediation](evidence/pre-p03-identity-remediation-2026-11-14.json), [identity-mapping evidence rehearsal](evidence/identity-mapping-evidence-rehearsal-2026-11-14.md), [scheduled recovery](evidence/pre-p03-scheduled-recovery-2026-11-14.json), [identity-mapping admission decision](evidence/owner-decision-authorize-pre-p03-identity-mapping-admission-2026-11-14.json), [historical result recovery investigation](evidence/historical-result-recovery-investigation-2026-11-15.md) with its [before-state](evidence/historical-result-recovery-before-2026-11-15.json), [rollout plan](evidence/historical-result-recovery-rollout-plan-2026-11-15.md) and [result recovery handoff](architecture/unified-redesign-2026-11-10/PRE_P03_PROVIDER_AND_RESULT_RECOVERY_HANDOFF.md)
- [Global identity and result recovery investigation, 16 November 2026](evidence/global-identity-recovery-investigation-2026-11-16.md): operating state, provider-link census ([script](../scripts/identity/provider-link-census.sql)), stale-link, external V3 and coverage root causes; [Phase 3–4 rehearsal](evidence/global-identity-recovery-phase3-4-rehearsal-2026-11-16.json); [release](evidence/global-identity-recovery-release-2026-11-16.json) with its [owner decision](evidence/owner-decision-authorize-global-identity-recovery-release-2026-11-16.json); [discovery apply and contextual backfill](evidence/global-identity-discovery-apply-and-backfill-2026-11-16.json) with its [owner decision](evidence/owner-decision-authorize-global-identity-discovery-apply-and-contextual-backfill-2026-11-16.json)
- [Global football data integrity audit, 16 November 2026](evidence/global-data-integrity-audit-2026-11-16.md) and [remediation prompts](architecture/unified-redesign-2026-11-10/data-integrity-remediation.md).
- [P03 backend synchronization evidence](evidence/p03-backend-synchronization-2026-11-15.json) and [owner decision](evidence/owner-decision-authorize-p03-backend-synchronization-2026-11-15.json), and the [operating rollout](evidence/p03-operating-rollout-2026-11-15.json) with its [owner decision](evidence/owner-decision-authorize-p03-operating-rollout-2026-11-15.json)
- [P04 committed events and browser delivery evidence](evidence/p04-event-delivery-2026-11-15.json) (disposable databases only) the [operating rollout runbook](operations/runbooks/p04-event-delivery-rollout.md), and the [operating rollout](evidence/p04-operating-rollout-2026-11-15.json) with its [owner decision](evidence/owner-decision-authorize-p04-operating-rollout-2026-11-15.json)
- [P05 live-score reliability, settlement and Live Sync evidence](evidence/p05-live-sync-settlement-2026-11-16.json): read-only operating baseline, root causes and before/after measurements; the [operating release](evidence/p05-operating-release-2026-11-16.json) with its [owner decision](evidence/owner-decision-authorize-p05-release-and-gates-2026-11-16.json)

## Engineering standards

- [Backend](backend-engineering.md) and [frontend](frontend-engineering.md) standards, [testing](testing.md), [test fixtures](test-fixtures.md), [CI](ci.md)
- [Agent workflow index](agents/README.md), [governed commit invariants](engineering/governed-commit-invariants.md), [foundation hardening](foundation-hardening.md)
- [Autonomous PR delivery and pause controls](ci.md#autonomous-pr-delivery)
- [Git delivery](git-delivery.md), [PR template](pr-template.md), [review checklist](review-checklist.md), [writing style](writing-style.md), [model routing](engineering/model-routing.md), [optional code intelligence](engineering/code-intelligence.md)
- [ADRs](adr/0001-python-managed-runtime-pin.md): [0002](adr/0002-go-127-golangci-analysis-scope.md), [0003](adr/0003-use-commit-pinned-source-acquisition.md), [0004](adr/0004-project-status-v2-owner-decisions.md), [0005](adr/0005-unified-architecture-evolution.md), [0006](adr/0006-v3-ownership-and-roles.md)

## Current status and retained reports

See [current state](status/current-state.md) for MVP, identity resolution and V4
status. Three dated reports still support open findings or direct historical
references: [codebase remediation](CODEBASE_REMEDIATION_REPORT.md),
[V4 implementation](V4_IMPLEMENTATION_REPORT.md) and
[V4 Issue 2 qualification](V4_ISSUE_02_QUALIFICATION_REPORT.md).
The [retirement decision](evidence/owner-decision-retire-dated-reports-2026-11-13.json)
identifies the Git revisions for the removed reports.

## Source archives

- [Research bibliography](references/research-basis.md)
- [Exact supplied PLAN archive](references/supplied-plan-2026-09-21.md), [exact Astra feedback archive](references/astra-feedback-2026-09-21.md)

Sections of the original plan that were once copied into separate files (module boundaries, data programme, feature research, calibration, promotion gates, mandatory Rust validation, test matrix, operational controls, definitions of done, feasibility, exclusions, phase list and backlog) were retired on 13 November 2026. They were word-for-word copies of the archive above and authorized nothing. Read the archive section when you need that design history.

## Documentation lifecycle

Keep the documentation small and current. Every rule here is checked by `make docs-check` where a machine can check it; the rest is a PR review item in the [PR template](pr-template.md#documentation).

1. **Plan.** Update the canonical document for the area (this index names it). Put scratch notes, agent output and generated reports in `.local/tmp/` (git-ignored). The [storage runbook](operations/storage-lifecycle.md#build-outputs-caches-and-temporary-directories) records the safeguards required before enabling five-hour cleanup for that directory. Do not add root Markdown files, dated progress notes or a second copy of a plan.
2. **Build.** Record progress in the PR description, not in new files. Edit the existing plan in place.
3. **Verify and roll out.** Keep validation, rollback and recovery evidence that an owner decision or `project-status.json` needs, as new files under `docs/evidence/`. Do not retire documents for work that is still rolling out.
4. **Finish.** In the PR that completes a feature: confirm it is merged, tested and (where applicable) deployed; move the lasting facts (what, why, where in the code, configuration, limits, PR links) into the canonical document as a short section; delete the feature's plans, checklists and reports; fix every link; and list the retired files in the PR description.
5. **Maintain.** When a finished feature changes, edit its section and remove the superseded text in the same PR.

Keep immutable evidence, decision events, source archives, contracts, schemas, migrations and test fixtures. Before retiring a report referenced by project status or evidence, verify each dependency and record the owner decision. Point current guidance at the owning document. Preserve historical citations at a verified Git revision when the evidence already identifies that revision. Keep any path that an immutable record still needs to resolve directly.

**Ownership:** Each specialized contract owns field-level rules; root plan owns intent, sequence and release gates; registered evidence/events govern whether a capability is actually authorized/active.
