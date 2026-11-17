# Data integrity remediation programme

The [operating audit](../../evidence/global-data-integrity-audit-2026-11-16.md)
records measured baselines, the restore and observed errors. The
[roadmap](roadmap.md) still owns phase order and the
[P09 historical plan](p09-01-historical-completeness-plan.md) owns historical
cohorts. Use the prompts below for separately authorized engineering PRs. Coordinate coverage and Admin proposals with
[#275](https://github.com/sir-radar/match-forge/pull/275), dedicated live
scheduling with [#273](https://github.com/sir-radar/match-forge/pull/273),
and API timeout verification with [#272](https://github.com/sir-radar/match-forge/pull/272).

| Order | Initiative | Reuse and dependencies | Acceptance |
|---|---|---|---|
| 1 | A. Preserve contradictory replay decisions without a missing fixture FK | P08 and the existing mapping decision writer | Reproduce all four missing-parent candidate cases, preserve proof and report exact refusal events. |
| 2 | B. Resolve evidenced identity and duplicates | A for failed replays, P08 scoped mappings and duplicate decisions | Independent proof for each canonical change, with unchanged trusted bindings and a hard stop on conflict. |
| 3 | C. Recover results and establish actual provider coverage | A for replays, B for identity-blocked cases, P03 lanes | Match-qualified scores per permitted request, with unchanged live reserves and fairness. |
| 4 | D. Qualify history and settle open predictions | B/C only for dependent cases, P02/P09 and External V3 | Qualified history, correct form/H2H, future readiness and settlement measured separately. |
| 5 | E. Prevent recurrence and simplify daily review | A–D evidence, existing P03/P04 and P06 Admin work | Read-only weekly plans, affected-only jobs, measured cost and simple exception handling. |

Start with A. The six incidents share an exact constraint and four absent
candidate rows. Reproducing and repairing this path is smaller than changing
the reconciliation window, admission policy or source activation. Success is
an auditable, retry-safe conflict in place of SQLSTATE 23503 with no
unauthorized association. Count subsequent score or history recoveries only
after a separate successful replay.

## Prompt A — Fix the history-only candidate decision failure

A contradictory decision links to a product fixture only when that fixture
exists. A history-only candidate stays in the decision evidence with its
history source snapshot. The provider observation's snapshot remains a
required foreign key. Resolution Center shows the decision under Technical
details and does not offer the candidate as an operational duplicate target.
This repair does not require a migration.

To roll back, revert the code and retain the recorded decisions and original
observations. Before an operating replay, use a verified backup to rehearse
the same bounded native keys and check the candidate constraint, trusted
bindings and committed effects. Deployment and replay require separate owner
decisions.

> In `sir-radar/match-forge`, implement the FK correction from the current
> data-integrity operating audit on a fresh task branch. Read AGENTS.md,
> backend engineering, testing and Git delivery rules. The six apply failures
> reference four exact, eligible history IDs missing from
> `product_fixtures`. Match production traces with an isolated PostgreSQL 18
> restore using the recorded SHA-256, baseline SHA, migration ledger, window
> and stored observations. Reproduce `_resolve_fixture` with a direct binding
> to a different fixture and a unique history-only candidate.
>
> Trace `_resolve_conflicting_candidate`, `_reconcile_retained_members`,
> `_materialize_history_fixture`, `_reconcile_exact_fixture` and
> `_record_mapping_decision`. Add a failing integration test before changing
> the path. If unresolved, preserve the append-only contradictory decision
> with an accurate history reference in existing structured evidence and a
> null candidate FK when no product fixture exists. Check Admin/mapping
> review readers for parity. Use an FK only when the real parent exists in
> the same transaction. Check the existing correction revocation trigger
> and external native-key refresh trigger for preservation of their intended
> effects when the candidate ID moves to structured evidence. In a
> permitted materialization branch, handle a missing inserted or visible
> row explicitly. Preserve provider snapshot FK,
> canonical guard, publication fence, native bindings, replay idempotency
> and per-native commit boundaries. Keep online schema unchanged unless the
> tested readers prove an existing field cannot preserve required evidence.
>
> Exercise all four logged candidates, both providers, eligible and revoked
> history, direct and name-based candidate branches, same-day repeat
> meetings, no parent, real parent, missing source snapshot, concurrent
> binding change, retries and rollback. Ensure a failed native does not
> roll back another native's committed work or publish partial events.
> Where the supported Admin screen exposes the decision, verify the evidence
> and conflict state in the browser. Measure decision volume, query and
> transaction time on the same frozen corpus, count errors by constraint and
> distinct native/candidate key and check zero new wrong admissions or lost
> trusted bindings. Quota impact must be zero. Approval for an isolated
> repair PR does not authorize a provider call or operating replay.
>
> Run focused Python/DB tests and the repository's final applicable checks.
> Commit, push and open a detailed PR. Record migration determination,
> results, lock/storage impact, evidence location and rollback (revert
> code, keep previously recorded audit decisions and original observations).
> Propose a separate release gate with a restored backup and a bounded
> canary of the proven cohort. Require separate owner decisions for deploy,
> any migration and any replay into the operating database. Keep the repair
> local to mapping decisions and return control after the PR.

## Prompt B — Recover scoped identities and proven duplicates

> In a separate task branch from current main, verify A or reproduce its
> blocker in an isolated copy. Use `identity-discovery`,
> `identity-backlog`, `competition_scope`,
> `product_effective_team_mappings` and `DUPLICATE_RESOLVED`. Freeze an
> all-date fixture/mapping/observation snapshot. Reconcile PR #269's closure
> pairs to the pre-apply trust state and replacement proof. Track distinct
> native keys, old/new mapping IDs, source resources and canonical
> representatives. Compare 97 guard events and the saved stale cases by
> native and representative after reproducing them. Separate proven duplicate,
> real repeat meeting, schedule revision, scope conflict, incorrect
> observation, history on another representative and guard false positive.
>
> Audit API-Football, FotMob and PitchAPI equivalence across all retained
> dates. Compute concurrent flags for team, competition, category, season,
> stage and kickoff authority. Reuse the exact trusted scope resolver for
> FotMob 8947/8944/147 and inspect historical, Admin, duplicate-worklist and
> External V3 consumers for one-ID/one-competition assumptions. The
> history coverage report currently joins native-ID aggregates to each
> scoped mapping. Test and repair the attribution using the existing scope
> contract, keeping native inventory counts visibly separate from verified
> canonical results. Pin the
> original three-match/two-opponent route. Only propose alternatives whose
> unique canonical match is independently verified by trusted IDs, verified
> registration or official records with explicit provenance. Track insufficient
> matches, missing aliases, sparse tournaments, retained contradictions and
> genuine absence separately. Distinguish kickoff revision from replacement
> or reused native ID.
>
> Implement verified, authorized code changes only. Add positives for stable
> scope, preliminary fixture with a later proven twin and trusted revision.
> Add negatives for women's/youth/reserve/category mismatch, countries,
> shared scope, double-headers, repeat meetings, date-only ambiguity, Ghana
> ambiguities and two distinct candidates. Preserve the Belgrano–Barracas
> dual-native binding and all unrelated trusted bindings. Require zero known
> wrong associations in the frozen test sample. Use effective representatives
> in backend and browser worklists. Run selected database/concurrency,
> idempotency, authorization and browser regression tests. Record WAL/locks,
> throughput and storage. Run without provider quota. Reuse current schema
> and report any missing contract for owner review before migration work.
>
> Report raw observations, native IDs, distinct fixtures, scores/history
> separately and record manual-review next actions for blocked cases.
> Deliver a focused PR with before/after evidence and unchanged original
> history. Roll back the code independently. Any accepted identity change
> requires explicit dated reversal or correction under the existing contract.
> Require separate authorization for deployment, migrations, new evidence
> acquisition and bounded discovery apply. Never rerun the completed blanket
> apply or disable the guard.

## Prompt C — Recover retained scores and validate real coverage

> In a distinct task branch, take the existing
> `result-recovery-audit --all-reasons` baseline and P03 provider lane
> contracts. Freeze inputs and UTC cutoff. For every overdue and incomplete
> cohort, resolve the earliest failure and independent blockers. Start from
> the two retained replay examples in the audit (both have prior
> qualification failures), then check 36 alternate provider candidates,
> unknown score basis, closed windows, currently scheduled recovery and
> postponed records. Test A/B changes as dependencies only for cases they
> actually unblock. Audit 796 API-Football-only scheduled/live plus older
> populations and postponed separately. Preserve the primary versus
> independent-blocker counts (704 window expired, 71 active, 19 alternate
> candidates, two twins, with 721 outside-window and 75 live-reserve
> states). Treat the observed history-scope failure stages independently
> from advertised provider coverage. Join raw retained reconciliations,
> native scope, validated source snapshots, final score basis and current
> effective representative. Test any replay in the disposable copy first.
>
> Compare provider coverage by competition, season, category and resource
> from retained manifests and real capability evidence. Include the existing
> sources in the provider register and observed provenance for internal codes.
> Classify no retained data, unsupported resource, off-plan season,
> authorized-but-unused route, failed transport, identity and publication
> separately. Require independent equivalents before proposing route
> fallback. Follow existing access decisions, provider rights and persistent
> rate limits. Keep data acquisition off for this implementation rehearsal.
> Reuse the retained artifacts and independently verified candidates
> recorded by #275 without rerunning its provider probes. Check the final
> scope of #273 before any live changes. Keep PitchAPI dedicated live
> scheduling behind P06-01 and its separate owner gate.
>
> Measure API-Football requests per UTC reset, recovery versus live use,
> quota/cooldown evidence, duplicate date calls, premature requests,
> age and last-chance misses. Replay current and proposed priorities on the
> same frozen work/response trace. Report qualified unique results per call,
> deadline misses, oldest served age, protected live capacity and abstentions
> by class. Treat telemetry gaps as missing data, not wasted requests.
> Preserve P03 lanes, generation, lease ownership, checkpoint, first retry,
> fairness and backoff. Do not add another scheduler or browser poll.
>
> Implement only a demonstrated retained-evidence or scheduling correction.
> Test delayed result, 429, closed window, source conflict, expired lease,
> retry, abandoned/postponed, half-time status without a fresh feed, FT with
> missing basis, ET and shootout. Verify terminal-result fencing and API/UI
> parity across fresh, stale and absent sources. Measure count of actual
> qualified scores, requests and latency by provider, WAL and queue cost,
> and any remaining scope gaps. Run relevant unit, PostgreSQL and browser
> tests plus final repository checks. Default to existing schema and document
> migration impact. Open a focused PR. Roll back the code/config with lease
> and retry state recoverable under the old version. Separate release, replay,
> provider request, quota changes and activation decisions from merging code.

## Prompt D — Complete qualified history and external settlements

> In an isolated worktree, implement only an authorized cohort from P09-01
> or External V3 with reproducible evidence from the global audit. Freeze
> retained facts, prediction state, chronology and the input artifact SHA.
> Before proposing code, verify which B/C corrections the cohort requires.
> Compare eligible effective fixture history to recorded competition, season,
> stage, group, precision, date status, source cutoff and score-basis
> predicates. Reuse dated history decisions, approved qualification and
> existing form/H2H owners. Do not make new history retroactive to an earlier
> knowledge cutoff. Use affected-only forecast readiness for future fixtures,
> and do not fit, promote or rewrite artifacts or historical forecasts.
>
> For External V3, trace current/legacy decisions, candidate evidence,
> context-day enqueue and downstream settlement selection. Start with 238
> review, 76 unmatched and the auditor's 37 settlement candidates. Count
> actual revisions only after a real isolated run. Keep contextual candidates,
> verified identity, supported market, qualified finished result, and
> historical versus prospective eligibility distinct. Never change a settled
> or void result. Use V3, existing identity/aliases, date reviews, worker
> fences and affected-only enqueue. A blanket contextual backfill requires
> separate evidence and authority.
>
> Add tests for newest-first last five and last ten, away/home, official and
> friendly policies, repeated meetings, provisional duplicates, category and
> stage mixing, revoked results, awarded/abandoned seasons, ET/shootout,
> cutoff boundaries, same-kickoff sealing, V1/V2 stale current state,
> cross-day false positives, source disagreement, unsupported markets,
> crash/retry and duplicated committed events. Verify affected fixture and
> external prediction panels in the browser, including status/freshness.
> Require equal historical forecast checksums and zero unsupported
> settlements or negative-control associations. Report newly qualified rows,
> form/H2H corrections, future eligible IDs, actual forecasts, external
> matches and actual settled revisions separately. Record storage and replay
> cost and zero provider requests for the retained rehearsal.
>
> Use existing persistence unless independent evidence requires review of a
> migration. Run applicable test and quality gates. Open a detailed PR with
> targeted cohort, input digests, measured changes, abstentions and rollback.
> Revert code and use dated correction procedures if production work later
> needs reversal. Do not edit historical forecasts or confirmed settlements.
> Require separate owner decisions for deploy, migration and any data batch.

## Prompt E — Make discovery and recovery routine

> In a new task branch, build only the authorized recurrence work demonstrated
> by the operating audit and A–D acceptance evidence. Coordinate with P06
> Admin SSR, P03 orchestration, P04 events, P05 and the existing storage
> lifecycle. Measure full scans, repeated decision payloads and provenance,
> WAL, lock waits, queue/lease age, heap/index growth and Admin read cost on
> a frozen copy. Compare estimates to actual plans and queries. Keep original
> evidence and every decision required for lineage. Choose a measured query
> or index improvement before proposing any governed compaction, and preserve
> effective decisions and inspection history.
>
> Use the existing schedule and `identity-discovery` read-only mode for a
> weekly run. Store local checksummed plan evidence and dimensional counts
> for CONFIRMED, ADMIT, REVIEW, REJECT and BLOCKED. Compare evidence
> fingerprints, keep rejected cases visible without repeated processing,
> and reconsider them when inputs or policy change. Detect stale native
> bindings and possible twins. Use no quota for retained-data discovery and
> never run apply from weekly discovery. Record fail/skip/partial status
> distinctly and resume after an interrupted pass through existing ownership.
>
> Route committed verified competition/scope, trusted team/crosswalk, season,
> trusted kickoff revision and duplicate decisions to affected natives and
> representative fixtures. Route a qualified final observation to result,
> history/report and open settlement work where the current rules permit.
> Provider entitlement or capability changes target blocked provider scope
> after separately controlled activation. In every route deduplicate the
> affected stable key and generation, fence publication on authoritative
> commit, rely on existing backoff and leases and preserve old decisions.
> Leave ambiguous evidence, provisional identities, contradictory scores
> and rights questions for review. A future automatic admission policy
> requires a distinct owner decision and independently checked positive and
> negative controls, including zero known false admissions.
>
> Use the authoritative UI HTML and existing Next.js/shadcn conventions for
> Resolution Center work. Prefer SSR, existing search/pagination, scope
> filters and expandable evidence. Show plain issue, trusted evidence,
> expected effect, next action and review reason. Use one click for routine
> approved actions and at most two deliberate steps for exceptional review.
> Keep existing controlled operations for destructive changes. Use P04 SSE
> and existing projections; do not add a browser poll, decision registry
> or worker framework.
>
> Test concurrent lease, stale generation, changed evidence, same evidence
> re-run, out-of-order event, lost connection/resume, rollback, independent
> negative controls, keyboard navigation and browser SSR/updates. Measure
> jobs woken, harmless duplicates suppressed, query and browser latency,
> rollout resource costs and any migration needed. Preserve protected
> archives and raw payloads. Open a focused PR with tests and an explicit
> rollback to the former schedule and read paths. Document separate release,
> migration, workflow activation and identity admission gates.

## Evidence required at each handoff

Use one frozen source snapshot and audit time for each before/after experiment.
Record code SHA, schema, source digest and runtime versions, row counts, class
rules and exact commands. Attach dated evidence to the canonical owner document
and keep per-record exports in protected local storage. All candidate work
requires independent positives, ambiguous cases, adversarial negatives,
concurrency and idempotency checks and a documented abstention rule.

For every initiative report unique denominators, overlaps and abstentions.
Track observations, native IDs, canonical fixtures, qualified scores, history,
external associations, settlements, future eligibility and actual forecasts
separately. Unknown or unmeasured recovery is explicitly unresolved. A pass on
a limited verification corpus does not establish real-world error rate.
