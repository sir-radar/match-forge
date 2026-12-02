# Foundation, compatibility and deferred-feature acceptance

Checkpoint I2. **Design definitions and future acceptance, not implemented gate
passes.** Read [current evidence](current-state.md), [target design](design.md),
[learning](learning.md), [recovery](storage-recovery.md),
[ADR 0005](../../adr/0005-unified-architecture-evolution.md) and the single
[roadmap](roadmap.md). Source paths below are repository-relative; Python modules
are beneath `python/football/src/football/` unless a full path is given.

## Fifteen foundation requirements

The disposition describes the required change, not automatic authorization.
Existing tests are reusable harnesses, not claims that this investigation ran
all of them. The acceptance column defines the additional deterministic contract.
All rows use proposed ADR 0005 and preserve the original scientific/phase gates.

| ID | Current owner / contract and maturity | Disposition | Exact negative/positive acceptance and harness | Ticket / subsequent handoff |
| --- | --- | --- | --- | --- |
| A02 | `forecasting/market_catalogue.py::MarketDefinition`, `products.py`, `model_runner.py`; target catalogue and score projections implemented; publication/settlement compatibility partial | EXTEND | 1X2 partitions, draw/double-chance unions, strict/quarter lines, censored tails, period/basis and unsupported model preserved across Go→TS; extend market/product tests and `web/lib/contracts.test.ts`; incompatible ET never settles regulation | P06-02, P05-01; BASE-RULES → F7; A01 excluded |
| B01 | `identity/repository.py`, `player_source_facts`, match participation, `context/live.py`; source/team associations exist, full temporal registration query not established | EXTEND | 2024 query excludes 2026 transfer/loan/call-up; opposite-team ambiguity rejected; extend identity-history/participation integration tests | P08-02; BASE-IDENTITY → POST-F2-01 |
| B02 | `LineupObservationV1`, `player_position_stints`, V3 resource observations; shape/grid fields implemented, tactical segment meaning partial | EXTEND | Starting formation remains unchanged after source-proven substitution/shape revision; unknown coordinates are not zero; extend live-context and rich-observation fixtures | P08-02; BASE-SOURCE/API → F3 |
| B03 | `context/live.py::LineupObservation`, `PredictedLineupV1`, current lineup-mode enum; PARTIAL not a distinct current mode | EXTEND | Partial/predicted never labelled confirmed; late confirmation excluded at old cutoff; duplicate starter/opposite-side invalid; new version does not alter old bytes | P08-02; BASE-IDENTITY/SOURCE → POST-F3-01/03 |
| B04 | `AvailabilityObservation`, `context_sync.py` default-disabled gates; qualified operating rows 0, effective activation unverified | EXTEND | Empty/unsupported/restricted/stale/unknown/no-reported-issue remain distinct; injury/suspension/doubt/rest/tactical cause preserved; extend `test_context_sync.py`, `test_live_context.py` | P08-02 policy only; actual intake/UI → F4 |
| B05 | `docs/source-acquisition.md`, raw/context/export owners; general access policy exists, specific new health/minor policy not established | BLOCKED_EVIDENCE | No new availability source before source-rights/minimization/correction/expiry/minors policy; restricted export and diagnostic log tests; no clinical inference | P01-02, P08-02, P12-01; BASE-PRIVACY → POST-F4-01 |
| C01 | `forecasting/features.py`, `dataset.py`, feature snapshot contract, current model runner; centralized history implemented; future-feature parity unverified | EXTEND | Same source/cutoff/null/category vectors produce identical fit/shadow/serve features; post-kickoff correction and same-batch targets excluded; extend feature/backtesting and model-runner tests | P16-02; BASE-SCIENCE → F5/F6 |
| C02 | `forecasting/evaluation.py`, `uncertainty.py`, post-match monitoring; paired scoring implemented, monitoring denominator counts issued forecasts | EXTEND | Easier subset cannot win on raw accuracy; paired eligible IDs/horizons and full eligible-denominator/abstention/segment shift report required | P16-01/03; BASE-SCIENCE → F6 |
| C03 | `runtime_models.py`, `model_runner.py::ModelRegistry`, artifact loader and `model-registration.schema.json`; exact artifact/retired checks implemented; operating registry empty | ALREADY_SATISFIED at loader/registry code scope only | Extend `tests/integration/test_runtime_model_registry.py` and runner/API tests for missing/corrupt/incompatible/RETIRED approved role: unavailable, no implicit fallback; retain history | P06-02, P16-01 verification; BASE-SCIENCE/API → F7 |
| C04 | `evaluation_protocol.py`, `experiments.py`, `replacement_holdout.py`, artifact/governance contracts; frozen protection implemented; automated lifecycle not operating | EXTEND | Inspected/spent/protected targets cannot become unspent; identical run retry converges, immutable fit/artifact/policy hashes; missing policy stops before outcome load | P16-02/03; BASE-SCIENCE → F5/F6 |
| D01 | `product_standings`, standing observations and Go standings API; source tables implemented, competition-rule completeness unverified | EXTEND | Deduction, ordered tie break, split/playoff, award/abandonment and aggregate golden cases; unknown rule yields partial source table; extend serving/context tests | P06-02, P08-02; BASE-RULES → POST-F1-02 |
| D02 | `providers/capability_registry.py`, `resource_authority.py`, scoped capability schema; SHADOW_ONLY, 26 retained rows | EXTEND | Entitlement/methodology/season change blocks only affected scope; UNKNOWN/UNSUPPORTED/RESTRICTED/PARTIAL not empty confirmed; preserve original source values and version history | P08-01; BASE-SOURCE → F0/F2/F3/F4/F10 |
| E01 | `work/contracts.py`, `work/storage.py`, Go operations and sync APIs; operating work and expired RUNNING rows observed | EXTEND | Task IN_PROGRESS with zero valid leases does not imply running workers; SUCCEEDED+BLOCKED report stays blocked acceptance; DB/API/SSR/event views agree on lease/generation | P03-01, P05-02, P06-01; BASE-OPS → F8 |
| E02 | `app.go::version`, build ldflags in Makefile, Goose and registry/stage settings; code provenance supported, operating values unknown and migration absent | EXTEND | Running commit/lock/schema hashes/model/route mismatch prevents adoption claim; `/readyz` 200 alone insufficient; extend version/readiness/serving tests | P00-01, P14-01, P18-01; BASE-OPS → F0/F8 |
| E03 | `admin_access.go`, source-path/immutable stores, experimental DB guard; current local controls implemented, future streams/backups need integration | EXTEND | Host/Origin/peer/token/JSON, SSE scope/resume, SSR secret/cache, SSRF/traversal/bomb, wrong-key/operating-restore target and stale fence failures; use existing Go, raw, restore and Playwright harnesses | P01-02, P04-02, P06-01, P12-01/P17-01; BASE-PRIVACY/OPS |

B05 blocks its sensitive source scope; it does not block a read-only team page
using already qualified public results. C03 code support does not confer an
operating gate PASS. New enum meanings or member/formation contracts require
actual source fixtures and compatible later versions, not edits to old schema
fingerprints. Core completion does not require deferred F-pages or new science.

## Remaining audit-ID handoff

The companion's phase table supplies references for the other 24 non-P0 IDs;
A01 is the twenty-fifth non-P0 item and remains explicitly excluded. Together
with the 15 foundation IDs, these account for all 40 IDs without inventing the
missing original audit definitions. `registers.json` retains the exact ID→F-phase
references; use the companion's actual ticket scope, not an inferred gap title.

| ID group | Deferred IDs | Companion phases containing those references |
| --- | --- | --- |
| A | A03–A08 | F0/F1/F2/F7/F9/F11, as individually mapped in the register |
| B | B06–B10 | F0/F2/F3/F5/F6/F10 |
| C | C05–C07 | F0/F5/F6/F7/F8 |
| D | D03–D05 | F0/F3/F7/F10 |
| E | E04–E10 | F0/F6/F8/F9/F10/F11 |

## EXT-01–EXT-09 dispositions

| ID | Verified owner/version and current maturity | Target seam and remaining gap | Ticket / acceptance |
| --- | --- | --- | --- |
| EXT-01 | Actual dependency map in current-state; `scripts/check_architecture_boundaries.py`; IMPLEMENTED direct-boundary guard, SHADOW canonical path | Keep one writer per domain; extend checks only for demonstrated new SQL/worker/UI bypasses; no generic platform | P00-01/P14-01; unauthorized import/writer and duplicate scheduler fixture fails |
| EXT-02 | `ProviderPayload`, native models, resource-observations V1–V3, capability registry; IMPLEMENTED/SHADOW by path | Typed resource/field semantics, independent identity/known time/capability; fill only approved gaps | P08-01/02; new field/resource/null tests, cases X1–X3 |
| EXT-03 | `WorkType`, `WorkRequest`, leases/fences, dependency state events; OPERATING for observed work | Reuse work registration and versioned committed event publication; event seam DOCUMENTED_ONLY | P03-01/P04-01; crash/retry/correction/no-starvation and X1/X6 |
| EXT-04 | SQL migrations, OpenAPI, TS parser, model schemas; existing versions IMPLEMENTED, mixed future releases UNVERIFIED | Explicit N/N−1 contract window, scoped event versions and reversible expand/migrate/contract | P06-01/P14-01/P17-01; old/new producer-consumer rehearsal |
| EXT-05 | Next SSR shells, expanded fixture, HTML designs, shared components; IMPLEMENTED partial composition | Typed server-query-owned optional sections, request-rendered Admin data and shared event cache; no runtime plugins | P06-01/P07-01; X4/X7, keyboard/mobile/SSR/capability-off parity |
| EXT-06 | `MarketDefinition`, model/feature/experiment/artifact contracts; IMPLEMENTED scientific owners, future models blocked separately | New market/model must declare supported distribution/period/inputs/evaluation and authority | P06-02/P16-02/03; X5/X6, C01–C04 |
| EXT-07 | Immutable raw/artifact stores, SQL lock/fence and experimental guards; IMPLEMENTED; new archive/release path UNVERIFIED | Per-slice resource/rights/backup/migration and serving rollback record | P01/P10/P11/P12/P18; interruption/disk/corrupt source/rollback |
| EXT-08 | Architecture, schema, feature, Go/TS contract and migration test harnesses exist | Extend current `make check`/integration/CI; no new framework; release fitness tests remain unimplemented | P14-01/P17-01; run deterministic positive/negative X1–X7 |
| EXT-09 | Path-level owner inspection and tests below; compression/RNG experiments are separate technical proofs | Seven future release demonstrations all UNVERIFIED until authorized scoped fixtures/rehearsals run | P17-02; measured actual diff radius/resources, no speculative pluggability PASS |

## Seven path-level extension demonstrations

The file counts are **proposed minimum edit radius** from current owner inspection,
not measured production extension diffs or a guarantee that no central registry
will change. Named existing paths are verified; `<new>` names denote future files,
not created code. All seven future-feature operating proofs are **UNVERIFIED**.
The static route and exact test design are delivered now; execution/acceptance is
attached to P17-02 or the relevant independently authorized F-ticket.

| Case / localized edits | Source/authority and contract fixtures | Tests, resource effect and switch/rollback |
| --- | --- | --- |
| X1 another provider: `providers/sources/<new>.py`, `providers/native/<new>.py`, `providers/normalization/<new>.py`, current capability/adapter registration and provider fixture tests (about 5–7 files) | Exact native resource sample, source terms/entitlement/quota, schema and processing version; old native fields + additive unknown enum, new native ID reuse and unsupported resource | Extend `test_provider_resource_capabilities.py`, normalizer/native tests, work/fence integration; zero calls until approved capability; source-scoped disabled rollout, stop adapter and retain raw observations. No new identity/queue |
| X2 player metric: existing typed observation/measurement declaration, versioned resource schema only if needed, coverage/consumer parser and tests (about 4–6 files) | Unit/population/period/method version and real known-at; absent historical value=null, observed zero=0; preserve original player ID and snapshot | Rich-observation/identity/feature differential fixtures; display-only field adds payload/storage, not champion inputs. Capability-gated display, revert reader while retaining new source bytes; old snapshot/hash unchanged |
| X3 injury source: provider-owned adapter, capability/authority, `context_sync.py`, `context/live.py` only if a new sourced meaning, tests (about 4–7 files) | BASE-PRIVACY and exact provider/league entitlement first; missing/stale/revoked/empty versus no reported issue; minor and correction expiry fixtures | Context sync/live and security/export tests; bounded context calls below live reserve, canonical player verification. Existing context flags stay disabled until approved; stop that scope, retain policy-compliant lineage, no probability effect |
| X4 formation section: `web/components/expanded-fixture.tsx`, one `<new>` section, `web/lib/contracts.ts`, existing Go context DTO/query if missing, component/E2E tests (about 4–6 files) | Qualified `LineupObservation`/grid/shape/confirmation version; list alternative, partial formation and unknown coordinates; no inferred XI | HTML comparison, SSR/hydration, keyboard/mobile/axe, no duplicate requests/new timer/connection. Section switch is proposed, not existing; disable presentation without model/fixture edits or deleting observations |
| X5 market: `forecasting/market_catalogue.py`, `products.py` or approved product owner, Go/OpenAPI/TS consumers and tests (about 5–8 files) | Exact event/line/period/basis/distribution and model support; old 1X2 fixture, incompatible ET fixture, unresolved-tail fixture; separate scientific authority where model changes | Product coherence/complement and settlement tests; no renamed unrelated probability. Market capability disabled until accepted; revert selection/publication route, preserve old probability and settlement revisions. No A01 filter |
| X6 challenger: approved Python adapter, immutable registration/config, existing fit/feature/evaluation owners and tests (about 4–7 files plus authorized numerical implementation) | One hypothesis, exact artifact/feature versions, qualified snapshot, unspent holdout and resource/scientific decisions; retired/missing/corrupt variant fixtures | Runtime registry, firewall, fit/reload/reproduce, paired denominator and no-fallback tests. Candidate disabled/shadow by default; zero fit calls until authorized; cancel candidate work and retain exact approved champion |
| X7 match-detail section: one `<new>` React section, `expanded-fixture.tsx`, shared API/parser only for genuinely new data, tests (about 3–5 files) | Existing qualified source/identity/section contract; initial/partial/unavailable/additive-field fixtures; resource query and invalidation owner | Shared snapshot/subscription, no duplicate fetches, a11y/mobile/reflow/SSR and disabled-section probability parity. Proposed presentation switch; revert section only, retain data and subscriptions for existing consumers |

Unavoidable shared edits are explicit: X1 may require static provider registration;
X2/X3 may require a typed observation version; X4/X7 may need a missing context DTO;
X5 crosses scientific and settlement contracts; X6 may need substantial authorized
model code. These are targeted owner changes, not proof that arbitrary new data
or models are plug-and-play. Measure touched production paths, query count,
payload/bundle/DOM/CPU/RAM/disk/provider calls against the frozen same-workload
baseline; reject unexplained unrelated changes instead of enforcing an invented
universal file-count ceiling.

## Compatibility and staged-release fixtures

Support the current approved producer/consumer release N and its preceding
release N−1 during a staged extension rollout. Old versions are retired only after
all required clients/workers are accounted for, the measured stream replay window
and rollback period expire, stored representations remain readable, usage proves
no required consumer, backup/restore passes and owner cutover is authorized.
Immutable historical artifact/schema readers remain available for their retention
lifetime; N−1 deprecation cannot rewrite their bytes.

| Producer / consumer | Positive fixture | Negative / rollback fixture |
| --- | --- | --- |
| Old SQL/API → new Go/TS/SSR | Missing additive field becomes unknown with preserved zero/null/omitted meaning | Required incompatible field or semantic version fails only the affected resource; no silent default |
| New API → old TS/SSR | Additive optional fields ignored; known fields and IDs unchanged | New enum/market/period is explicit unavailable; never relabel as an old meaning |
| Old/new long-lived SSE | Versioned event + entity predecessor and scoped resume checkpoint; old/new clients coexist | Unsupported event/gap causes bounded authorized snapshot; no permanent HTTP timer fallback or leaked Admin event |
| Expanded SQL → old/new worker | Additive migration, existing IDs and constraints retained; bounded backfill checkpoint retry | Transactional failure/restart leaves old data/Goose versions exact; no half-applied destructive contract |
| New model/observation representation → historical reader | Explicit supported loader/codec/schema version, original checksum preserved | Missing/corrupt/RETIRED/incompatible artifact fails closed; never load a latest alternative |
| Optional UI enabled → disabled | SSR layout/cache/API/subscription stays coherent; probability bytes identical | Disable only new section/reader/job; preserve source, forecasts, history and completed unrelated work |

Freeze at least these concrete fixture relationships in implementation tests:
`score=null` versus `score=0`; a source `confirmed=false` versus `true`; unknown
availability versus a successful empty response; regulation 1–1 with ET 2–1;
5+ censored bucket versus exact five; old event entity version 4 arriving after
version 5; snapshot scope offset 10 while concurrent publication 11 commits;
transaction allocated offset 11 rolls back while 12 is attempted; changed source
semantics with unchanged wire field name; absent/corrupt/retired approved role.
Use synthetic fixture UUIDs and controlled clocks, not protected real outcomes.

Expand → migrate → contract: introduce compatible fields/readers off the active
route; shadow compare exact scope outputs; perform bounded authorized backfill
without fabricated historical known times; record mixed-version and restore
proof; enable selected routing; observe; retire only under separate approved
contract step. Rollback disables routing/worker/display, retaining additive schema
and immutable publications. A compensating forward migration is distinct from
restoring a prior service route; do not assume destructive SQL down migrations.

## Pre-P03 result recovery

- Refresh a completed scope twice on the same day and retain each distinct
  result observation. Confirm ordinary completion does not schedule duplicate
  season requests and an actual cooldown still defers acquisition.
- Miss a result in live polling, recover it from the retained source or a
  verified provider date, and confirm canonical status, score and basis.
  Repeat across midnight and outside the usual date range.
- Deny a provider through quota, access or a missing resource while an
  independently mapped source can still recover the result. Resume on the
  provider's retry deadline and on worker restart.
- Publish an eligible correction and check older knowledge cutoffs, immutable
  forecast bytes, team history and settlement without an internal forecast.
  Preserve ambiguous identity, score conflicts and unavailable evidence.
- Verify claims, duplicate requests, request volume and populated database
  costs. Check the Admin date and fixture selectors and active documentation.
  The [handoff](PRE_P03_PROVIDER_AND_RESULT_RECOVERY_HANDOFF.md) records which
  conditions are verified and which remain open.

## Live-score regression assignment

These are proposed deterministic extensions to existing harnesses, not new passing
results. P02/P03 own backend publication, P04 transport/cache, P17 integrated proof.
Every case retains original forecast and compatible settlement behavior.

| # | Controlled scenario | Owning harness and required assertion |
| --- | --- | --- |
| 1 | SCHEDULED→LIVE | Operational sync + Go fixture/live DB tests; qualified lifecycle published together |
| 2 | Verified live 0–0 | Native/normalizer/Go/TS fixture; zero remains present, not unavailable |
| 3 | 0–0→1–0 | Live-order + event/cache tests; next version reaches collapsed and expanded view |
| 4 | HT and FT | Lifecycle/period fixtures; compatible final only, no elapsed-time inference |
| 5 | Delayed final | Provider refresh/work tests; bounded retry, last verified state and reason retained |
| 6 | Source correction | Resolution/settlement/post-match tests; new revisions, old bytes unchanged |
| 7 | Missing score | API/React contract tests; null with exact evidence cause, no event-count guess |
| 8 | Unknown freshness | Go/TS fixture; unknown clock cannot become FRESH |
| 9 | Stale resource | Controlled DB clock/deadline + browser state; separate score/event/stat freshness |
| 10 | Provider outage/recovery | Worker/source fixtures; retry/cooldown and unrelated-provider independence |
| 11 | Quota exhaustion | Provider policy/work fixtures; real cooldown, live reserve and no unbounded catch-up |
| 12 | Worker interruption/lost lease | Work/publication-fence integration; successor only publishes |
| 13 | Conflicting provider identity | Existing MC Oran synthetic binding fixture; withhold resource and retain conflict |
| 14 | Status/incident contradiction | Go live DB + UI partial-state fixture; incident feed cannot choose lifecycle |
| 15 | Out-of-order update | Source/football-clock ordering + entity versions; old fact does not overwrite |
| 16 | Repeated response | Raw/observation/work tests; same logical update does not duplicate output |
| 17 | Reload/tab resume | Playwright controlled events; resume/checkpoint or one exceptional snapshot |
| 18 | Browser closed | Go schedule + worker integration; acquisition/publication independent of UI |
| 19 | Expired cache | Use-resource generation + event fixtures; old HTTP response cannot regress state |
| 20 | Concurrent sync | Work/lock/fixture DB fixtures; one qualified publication, independent jobs usable |
| 21 | Midnight/timezone | Schedule/date-filter fixtures; Africa/Lagos boundary and earlier-day final catch-up |
| 22 | Newly verified identity | Existing correction/replay integration; affected unbound score becomes reconsidered only after proof, old cutoff unchanged |

## BASE-EXTENSION handoff manifest

Companion:
[MatchForge_Post_Redesign_Extensible_Football_Product_Implementation_Plan_v2_2026-11-09.md](../../../MatchForge_Post_Redesign_Extensible_Football_Product_Implementation_Plan_v2_2026-11-09.md),
SHA-256 `1af14d28180d97b8ab60f228c5dae539f841c3a4b98d5f1a175b35c79fb8c95a`.
This is a **scope-specific design handoff**, not a blanket runtime PASS.
POST-F0-00 must verify it for each selected feature/cohort. A01 is excluded from
all tickets and is not a prerequisite for this handoff.

| Manifest item | Delivered definition / current proof | Required independent implementation proof |
| --- | --- | --- |
| Module/writer map | Current-state owner/dependency map and EXT table | Selected scope's actual running writer/API/version; no duplicate owner |
| Extension/version | `ProviderPayload`, observation V1–V3, work contracts, `MarketDefinition`, `ModelRegistration`, source-backed UI composition | X-case scoped contract fixtures and any targeted missing seam accepted |
| SQL/API/event/model compatibility | N/N−1 and historical-reader policy above | Mixed-release Go→OpenAPI→TS→SSR→SSE tests; additive upgrade/retry and restore |
| Safe switches | Existing context enablement defaults off; explicit registry enabled set; stage routes LEGACY | Effective runtime flags must be observed; new per-section/source/candidate switches are proposals until implemented |
| Identity/source qualification | Stable/native IDs, bitemporal decisions and field-scoped capability owners | Exact selected provider/team/player/competition/season proof, known time and entitlement; no name-only merge |
| Rights/privacy/resources | Minimal availability policy, scoped export, Mac headroom/fairness | Approved source/health/media policy and measured provider/CPU/RAM/WAL/disk budgets |
| Migration/rollback/recovery | Existing immutable publication/experimental guard; recovery design | Verified complete referenced backup, disposable migrate/retry/rollback/restore, reversible route |
| Scientific boundary | Existing frozen governance/firewalls/artifact identity; no model change | New authority only for F5/F6, parity and untouched comparison; no promotion inference |
| UI acceptance | Authoritative HTML, no permanent sidebar, inline sections, SSR and accessibility | Actual typed initial HTML, no duplicate fetch/poll loop, states/keyboard/mobile/performance evidence |

| Companion gate | Scope and current readiness | Consumers |
| --- | --- | --- |
| BASE-IDENTITY | Existing contracts/code; selected feature cohort must independently prove identity/membership/corrections | F1–F4 |
| BASE-SOURCE | Capability/authority code exists; complete selected field/entitlement proof not universal | F0/F2/F3/F4/F10 |
| BASE-API | Existing Go/OpenAPI/TS owners; proposed new team/player/SSR contracts not implemented | All new pages |
| BASE-EVENT | Event design delivered; runtime **NOT IMPLEMENTED** | Live views/F8/F11; an independently justified static team view need not wait |
| BASE-PRIVACY | General restrictions known; new availability/media processing policy **NOT VERIFIED** | F4 and image/sensitive-data portions |
| BASE-SCIENCE | Prior governance exists; future feature/candidate dataset and run authority **NOT GRANTED** | F5/F6; does not block confirmed-lineup display |
| BASE-OPS | Active shared provider work observed; release provenance/full DR/new job budgets not accepted | New background work/F8 |
| BASE-RULES | Goal catalogue/projections exist; selected competition and settlement completeness must be proven | F1/F7 |
| BASE-EXTENSION | Design package delivered, X1–X7 future release acceptance **UNVERIFIED** | F1–F11, independently by slice |

Future-feature playbook: inspect actual code/deployment; select a qualified scope;
identify X-case and sole owner; freeze contract/rights/time/budget; repair one
missing seam only if necessary; expand and test old/new; rehearse failure/retry/
restore; authorize bounded rollout; verify running provenance; retain rollback;
contract later. Commit each independently authorized slice before its dependent
slice. No architecture-wide cutover or optional science dependency is imposed
merely to display an already qualified team field.

## FR-001–FR-016 compatibility and independence

[The original FR report](../../evidence/forecast-readiness-remediation-plan.md)
is dated 3 November, preceding merged PR #179/#182. Its counts are historical,
not a fresh backlog. Current cohorts in current-state supersede aggregate-count
assumptions only; earlier exact IDs/evidence remain preserved.

| FR | Redesign impact / classification | Current disposition and next bounded acceptance | Roadmap |
| --- | --- | --- | --- |
| FR-001 Ghana stranded identities | PARTIAL; independent defect/source relationship | Reuse merged replaced-native correction work; reverify selected old/new mapping and old-cutoff hashes before any new case. No recovery count promised | P02/P08/P09 |
| FR-002 missing native relationships | PARTIAL; AUTHENTIC EVIDENCE | Exact independent source/canonical relationship still required; no fuzzy matching or new identity database substitutes | P08/P09 |
| FR-003 retained ineligible results | DIRECT mechanism, PARTIAL data | Failed eligibility predicate and source/identity/known-time proof per cohort; bounded replay and future-history recomputation; old snapshot unchanged | P02/P09 |
| FR-004 genuine missing history | PARTIAL; EXTERNAL/SOURCE | New architecture cannot manufacture history; later separately scoped source work under standing access policy, exact retained bytes/qualification and current team coverage | P09 |
| FR-005 Scottish namespaces | PARTIAL; independent/source fix | Preserve merged parser/alias work; dated competition/season/identity census, no historical namespace rewrite or blanket admission | P02/P08/P09 |
| FR-006 admission refresh fanout | DIRECT scoped work/invalidations; independent optimization only after profiling | Merged bounded work reused; reproduce current populated deadline failure before another optimization; exact descendant/generation parity | P03/P14 |
| FR-007 rolling CSV identity | Independent defect fix already merged; preservation required | New-code hash/row semantics and old identity compatibility are regression cases; retained 1,491 conflicts are not proof of current recurrence | P02/P14 |
| FR-008 canonical fixture collision | PARTIAL; AUTHENTIC FIXTURE EVIDENCE | Explicit source/season/orientation/reschedule/ID-reuse proof; one accepted representative without false merge; distinguish already resolved cluster | P02/P08 |
| FR-009 unmatched observations | DIRECT bounded reprocessing, PARTIAL source proof | 10,873 FotMob + 2,097 PitchAPI latest finished unbound candidates; exact mapping/season/basis qualification, no fabricated success from execution | P03/P09 |
| FR-010 quota/retry/history scopes | DIRECT technical scheduling; PARTIAL access | Separate deterministic block, quota cooldown, live deferral and retry; expired worker fence cannot publish; actual source permission retained | P03 |
| FR-011 missing registered originals/manifests | PARTIAL prevention; AUTHENTIC EVIDENCE/EXTERNAL/OWNER | Complete checksum-exact restoration or retain explicit unresolved lifecycle; new websites cannot replace missing original hash; no last-copy deletion | P01/P11/P12 |
| FR-012 full V2 parity | PARTIAL; independent existing PHASE GATE/OWNER | Five execution-success/BLOCKED reports do not pass full canonical/serving/report comparisons; original Phase 35 then 36 gates remain | P17/P18 |
| FR-013 report backlog | DIRECT scoped work; independent throughput evidence | Reuse bounded workers and generation fencing; old 148,095 count is not current; measure pending/oldest current generation and completeness | P03/P14 |
| FR-014 StatsBomb legacy origins | PARTIAL; AUTHENTIC RELATIONSHIP/OWNER | Forward native-method compatibility is merged but not applied at B0; old independent proof blocks remain; no legacy rewrite/admission from method name | P08/P09 |
| FR-015 broader markets/player data | PARTIAL contracts; EXTERNAL/SOURCE/SCIENTIFIC AUTHORITY | Source/player/exposure/settlement proof plus independent model/evaluation/promotion; 53/14 prior diagnostic families not new markets enabled | P06/P08/P16 |
| FR-016 quarantines/conflicting results | PARTIAL; AUTHENTIC EVIDENCE | Source-specific correction/identity/basis proof; retain exclusions and immutable disputed claims until qualified | P02/P08/P09 |

No FR issue is automatically solved by a broker, SSE or a new schema. Ready
source-independent code investigation, existing bounded technical recovery and
checksum search can continue under their own prior authorization. This task does
not start those actions. Proposed universal reingestion, a second scheduler,
duplicate matching library or new settlement engine is redundant; qualified
source acquisition, exact identity proof, artifact recovery, full parity and
scientific gates are not made redundant by the redesign.

## Discrepancy register and recurring audit

Machine-readable details are in [registers.json](registers.json). These source-bound
summaries classify evidence instead of rewriting historical reports to agree.

| ID | Class / severity | Evidence and resolution |
| --- | --- | --- |
| UD-001 | HISTORICAL_DIFFERENCE / low | Companion/older task references pending PRs; GitHub confirms #178/#179/#182 merged. Preserve dated source; use combined baseline |
| UD-002 | MISSING_EVIDENCE / high | Running `/version` unknown while tested Git SHA is known. Existing ldflags path exists; separately deploy/verify exact build before adoption |
| UD-003 | IMPLEMENTATION_MISMATCH / high, release-specific | Merged `202611100200` absent in operating DB. No rollout claim; require approved pre-writer migration/restore plan |
| UD-004 | MISSING_EVIDENCE / high | Four stored historical RUNNING rows have no valid lease. Effective worker status differs from a durable state label; show expiry/recovery instead of active execution claim |
| UD-005 | IMPLEMENTATION_MISMATCH / medium, target-only | Post-match CLI/work exists but operating rows/schedule absent. Plan monitored scheduler; no current continuous-learning claim |
| UD-006 | FALSE_POSITIVE / low | Retained provider LINEUPS resources versus zero qualified context rows are different populations; no fabricated source contradiction |
| UD-007 | FALSE_POSITIVE / medium | `event_observations.n_live_tup=0` versus 2,609,128 exact rows is stale estimation; never delete based on estimates |
| UD-008 | MISSING_EVIDENCE / critical | Prior exact source/model/manifest gaps still constrain full recovery; search authentic backup, preserve blocker/disposition |
| UD-009 | FALSE_POSITIVE / medium | 281 same-key groups are candidates; example has accepted common representative. Do not submit another merge or claim 281 duplicate public fixtures |
| UD-010 | HISTORICAL_DIFFERENCE / low | MC Oran old SCHEDULED claim versus fresh verified canonical FINISHED 0–0. Preserve dated report and add current observation |
| UD-011 | UNRESOLVED_SOURCE_CONFLICT / high | MC Oran FotMob mapping/native kickoff/resource binding remains inconsistent and API marks conflict/partial; exact new proof required, no guard removal |
| UD-012 | HISTORICAL_DIFFERENCE / low | Integration aggregate exit 2 and later passing corrected focused tests are both true; never relabel earlier aggregate PASS |
| UD-013 | IMPLEMENTATION_MISMATCH / medium, target-only | Current External Predictions API/UI paginated; proposed requirement is unpaginated selected scope. P06 delivers compatibility, not a data repair |
| UD-014 | MISSING_EVIDENCE / high | Full required V2 parity not accepted; SUCCEEDED/BLOCKED and absent operating cutover are distinct truth |
| UD-015 | SUPERSEDED_INFORMATION / low | Older ordinary acquisition approval restrictions superseded by standing source policy, while this task's explicit no-acquisition limit applies |

Each future resolution binds conflicting references/cutoffs, authority, root
cause, confidence, exact affected IDs and dependencies, required authorization,
regression test and status. Incremental audits follow changed source/decision/
work/artifact IDs, migration checksums, OpenAPI/TS DTO fixtures and runtime version;
use existing project-status/architecture/schema/CI checks. Full historical scans
are occasional bounded reconciliation, not each UI read or timer tick. Generate
registry/schema reference excerpts where useful; never auto-rewrite owner ADRs or
immutable reports. Safe docs corrections are dated supplements; canonical changes
use existing prospective decision/replay owners in a separately authorized task.

## V3 event delivery, recovery and continuity

[The V3 acceptance index][v3-event-index] owns sequencing. [#557][v3-event-obligations]
owns cross-issue closure, [#521][v3-event-live] owns the P0 live reliability
cohort, [#572][v3-event-pages] owns rendered evidence and [#573][v3-event-db]
owns database publication evidence. Apply these extensions to the existing
requirements and phase exits. R14 proves scoped cutover, R15 proves operating
convergence and R16/G4 independently verify the combined result. Earlier DONE
receipts remain scoped evidence. The extensions below do not advance a gate.

### Evidence and disposition

From 18:39 to 18:49 WAT on 2 December 2026, the local operating API and web
reported release `r20261202T145434-af1edabf` at
`af1edabffaf2212cb6d4c1d026299fd61e47b540`, database migration
`20261202122241`. The inspected main was `76e303c4`. The API returned
`ready`. The Lagos-date fixture API returned 231, 297 and 18 fixtures
for 1–3 December, respectively. The 2 December response had eight
accepted LIVE fixtures with verified scores, seven marked STALE. One
other raw LIVE row and two INTERRUPTED rows were RECOVERY_IN_PROGRESS.
Of the 204 raw SCHEDULED rows, 79 were UPCOMING, 53 AWAITING_RESULT,
71 RECOVERY_IN_PROGRESS and one RECOVERY_BLOCKED. On 1 December seven
raw SCHEDULED rows were in recovery. Scheduled source status therefore
does not by itself identify a missed kickoff or a display defect.

| Owner symptom or risk | Disposition and current evidence |
| --- | --- |
| Started fixture still Scheduled | Partially implemented. The 2 December API distinguishes upcoming from awaiting and recovery. Independent kickoff and rendered list/detail samples are required to tell legitimate delays, source gaps and publication failures apart. The prior contradictory future-kickoff fixture in #521 remains a distinct regression case. |
| Scores lag or advance only after refresh | Partially implemented. Deployed code contains [6aa4de57](https://github.com/sir-radar/match-forge/commit/6aa4de57), which adds first-frame timeout, resume, queued retries and a visibility-gated snapshot fallback. The seven stale rows establish fixture freshness gaps. There is no paired provider change and same-tab observation for attributing the gaps to acquisition, publication or application. |
| FRO despite actual or expected coverage | Existing presentation requirement needs correction. [a79b611a](https://github.com/sir-radar/match-forge/commit/a79b611a) deliberately uses FRO as the default for accepted in-play missing scores and some paused cases. Only identity hold gets a different message. The tests intentionally group awaiting, uncovered, unknown and legacy absence. This confirms the classification defect in source and tests. The sampled accepted LIVE population contained zero missing scores, so it does not provide a live FRO cause denominator beyond that population. |
| Stuck halftime, missed final or disagreement between list and detail | Partially implemented. No accepted HALF_TIME was present in the first snapshot. The scoped fixture journal nevertheless recorded a normal LIVE → HALF_TIME → LIVE progression for Karmiotissa–Apoel. Portmore–Mount Pleasant was a confirmed missed final. The four initial detail responses did not expose a comparable accepted lifecycle revision. R05/R13 must prove agreement by revision and score basis, including deliberately different resource freshness. |
| Healthy stream with stale data | Observed at the service boundary. The same-origin bridge returned HTTP 200 and ready at checkpoint 2288, including a reset for an ahead checkpoint. The ready/reset first byte was 51 ms. A 16 s replay observation from 2288 saw ready and no changes. A subsequent isolated Chrome tab received offsets 2289 and 2290 with fixture versions 11 and 12 and made two additional fixture requests without reload. That tab's DOM extraction failed. A second isolated tab captured the DOM at 18:42:17 and 18:42:44 WAT with eight live fixtures, a connected indicator, delayed scores and zero FRO labels in both samples. At 18:42:33 it received a normal heartbeat at offset 2290. A later reconnect from offset 2288 replayed the retained changes in order. Comparing journal publication time with CDP receipt for the two observed live events gave about 47 ms and 22 ms. These are diagnostic samples using the shared host clock, with no percentile or provider-to-render claim. The DOM and receive evidence also does not exercise restore offset reuse. Untrusted-origin requests and the direct public Admin scope returned 403 in separate probes. |
| Event delivery, resilience and continuity | Existing controls with scoped evidence. [P04 rollout](../../evidence/p04-operating-rollout-2026-11-15.json) records a historical stop-to-listening interval of 21m38s around a backup, restore and migration. For the sampled release, the operating ledger records API stop 16:34:02 WAT, service restart 16:34:14, and verified health/readiness/SHA 16:34:29. The 12 s and 27 s ledger intervals have no simultaneous external user probe. [R02](../../evidence/v3-r02-restored-rehearsal-2026-11-28.json) records a 1,501 s restored-copy rehearsal with 191 tables, 21,132,691 rows and zero count mismatches. The [R12 storage receipt](../../evidence/v3-r12-storage-budgets-2026-11-29.json) records 11 passing restore rehearsals, a 904.1 s latest restore and about 26 min including dump, staging and checksum. Both receipts time recovery work. A current full loss-to-service RTO and observed RPO remain open. |
| Mixed workloads | Current evidence incomplete. [R12](../../evidence/v3-r12-admin-latency-2026-11-28.json) recorded concurrent-four maxima of 13.9 ms for Resolution overview, 2,106.6 ms for source registry and 6,150.8 ms for external predictions on release 16a829c7. The same receipt documents a first overview after restart or long idle of 13–20 s. These are different request populations. No new mixed-load or production fault injection was used. |

The read-only `matchforge_read` queries used bounded timeouts and
joined five known fixture IDs to source observations, fixture effects
and result-recovery rows. The recheck found these distinct cases.

| Fixture | Earliest verified boundary and remaining cause |
| --- | --- |
| Teuta Durrës–Vllaznia Shkodër, Soccerway `4nmjRkM7` | Source update at 18:32:36 WAT, observation at 18:32:46, worker SCHEDULED → LIVE at 18:32:59, score deadline at 18:35:46, fetch at 18:39:30. A later retained first-half observation lacked both scores. The API preserved 0–0 with stale evidence. Distinguish fetch and partial evidence from a qualified same-score confirmation. This is a successful backend Scheduled → Live transition. Browser transition timing is unavailable. |
| Karmiotissa–Apoel, Soccerway `xEd2bccl` | Worker entered HALF_TIME at 17:51:41 and returned LIVE at 18:09:06 WAT with 0–1. Bound observations contained 0–3 at 18:32:21 and 0–4 at 18:36:58 without native update time. At recheck, list and detail still served STALE 0–1 and detail flagged a score conflict. The gap reproduces before the browser. |
| Apollon–Omonia Aradippou `pbj4IIlK` and Olympiakos–Anorthosis `pv0AdyS0` | A retained Soccerway snapshot recorded 1–0 and 1–2 at 18:41:44 WAT, both without a native update timestamp. The corresponding live events published at 18:41:53.249 and 18:41:53.650 and reached Chrome at 18:41:53.296 and 18:41:53.672. Later list and detail reads still served STALE 0–0 for each with detail score conflict. The Go detail read restricts the provenance join to observations matching the effective fixture status/score. Event version advancement alone did not establish a new accepted score. Verify qualification and mixed clocks with independent source timing before changing the acceptance rule. |
| Portmore United–Mount Pleasant, `058e5144-a9d6-518e-9871-4ffada6b61d6` | [Concacaf's first-leg report][v3-portmore-final] gives 1–1 at the matching 19:00 Jamaica / 01:00 WAT kickoff. At 18:40 WAT MatchForge still served raw LIVE with list RECOVERY_IN_PROGRESS and LIVE/null score in detail. No linked provider fixture observation appeared in the scoped query. The only result-recovery row was API-Football, rate-limited since 05:06:37 WAT and scheduled to retry at 01:00 WAT on 3 December. This verifies the missing accepted final, with recorded source coverage/admission evidence upstream of the browser. Trace the exact mapping and official-result acquisition path before attributing it solely to any one provider. |

An isolated, read-only reproduction called the deployed
`live_update_order` rule with the three recorded same-provider score
changes. The newer validated observations had no match minute, added
time, period or native update timestamp. All three were `UNORDERED`,
with and without same-feed score-pair agreement. The live writer only
applies `NEWER` or `SAME`. The scoped check found zero stored
`product_live_score_discrepancies` for the three fixtures in the
investigation window, while the Go read inferred a conflict from
retained observations. R05/#521 must track and recover this unorderable
class explicitly. R04/#505 must determine which qualified clock or
source evidence is available. Both must preserve ordering safety for
real corrections and stale reoffers. See the [P0 handoff][v3-p0-handoff].

The short observation cannot establish provider-to-browser p50/p95,
coverage across match phases, FRO cause prevalence, recent release
interruption, provider publication lag, effective provider polling
overrides, independent availability or full recovery time. The
sampled API and web were on the same served release. The runtime file had no explicit Soccerway live mode/session, PitchAPI live enablement, result recovery interval, live freshness or event stream overrides among the allowlisted keys checked. Actual feed cadence still needs the scheduler and request records. A comparable
before/after capture needs provider-native ID and qualified observation,
effective polling and failure records, accepted transaction and journal
offset, Next/API response and cache generation, browser receipt, applied
revision and visible lifecycle/score, all joined by fixture and revision.
Preserve null or unknown values and the reason where a provider omits time.
Sample matched qualified opportunities and include misses and timeouts.

### Producer, consumer and refresh inventory

Use the relation/writer census in [R00](../../evidence/v3-r00-census-2026-11-28.json)
and the [route contracts](../../frontend/api-requirements.md) for per-relation
and per-endpoint detail. This inventory groups routes by their materialization
behavior. A changed resource with no committed dependency or verified
independent refresh remains an explicit gap.

| Producer or rendered resource | Initial read and update path | Recovery and proof still needed |
| --- | --- | --- |
| Soccerway, other authorized native feeds, official sources and historical imports | Backend provider lanes poll within real quotas, retain original evidence and resolve fixture identity before qualified reconciliation. Go schedules, Python acquires and normalizes. | Measure native target coverage, unsupported push, empty/partial feeds, cursor/cache lifetime, exact identity and result basis, 429/Retry-After, browser-closed progress and fallback. Pending identity and held source evidence re-enter only on relevant proof or bounded scheduled checks. |
| Canonical fixture, source resources and correction | R03/R04 identity and evidence precede R05 accepted selection. PostgreSQL writes accepted state and scoped committed change in one transaction where wired. R06 work admits dependency keys with leases and fencing. | Enumerate qualifying writer/routine effects against the journal; cover reschedule and redirect across old/new scopes, rollback silence, recovery with lost wakeup, scope contention and old worker fencing. |
| Home list, filters and expanded fixture | Client fixture-day fetch and one shared date stream, targeted rereads and bounded active/error snapshots. Filters and local clock read existing data. Expanded Live, Context, predictions and forecast sections fetch their own resources via named invalidations. | Verify selected date, expansion and scroll survive reset/resume; list and Live must prove the same accepted revision, while incidents/stats and history retain separate resource freshness. Forecast and model views preserve immutable as-issued content. |
| Performance and Predictions | Reports and predictions scoped streams reload clients. Competition/market reports, source/archive and fixture-linked reads have different request keys and generations. | Prove selected report/archive scope, cache generation, missed-event/resume and export parity. Verify stable historical reads have an intentional refresh policy and sealed forecasts never change. |
| Admin Data Sync, audit history, Live Sync | Authorized server reads plus shared `admin:sync` stream for runs, scoped progress/history and live providers. Elapsed clocks are local. | Verify scope independence, errors and owner authorization before serving data or actions. Measure run finish and stale lease versus displayed progress. |
| Admin Official Sources, External Sources, Resolution and Rivalries | SSR and scoped server reads. External operation completion has a scoped listener; other reads include action refresh or navigation. Resolution overview and case details have separate lifetimes. | Verify producer and invalidation for each mutable list, evidence detail, count, tab and drawer. Case and report generations must agree or show pending/stale. A completed operation elsewhere must reach the affected view. Keep unaffected sections usable after failure. |
| Admin Storage, Backup, Releases, Market Readiness, Approvals | Guarded server reads. Storage measurement and Release channels have specialized streams; Storage includes a timer for operation refresh. Readiness changes depend on published resource/model support. Approval compatibility follows current owner policy. | Justify stream overlap, preserve required release/operation control and privilege boundaries, prove independent completion states and durable restart, retire overlapping data refresh only after replacement proof. |
| Downstream history, standings, reports, settlement and model consumers | R10/R11 qualify history and settlement; R06 admits work from exact changed revision. M03/M09/M12–M17 consume approved evidence, bundles, displays and operations through frozen point-in-time rules. | Prove scoped replay, independent external settlement, report generation convergence and immutable historical forecasts/labels. Correction, replay or restored data grants no scientific access or promotion. |

### Phase exits and accountable requirements

The identifiers below extend the existing V3 audit requirements and
#521 work. Each owner retains one write or implementation responsibility.
Consumers depend on its receipt. The detailed transition, outage and
failure matrix in [Live-score regression assignment](#live-score-regression-assignment)
continues to apply.

| Requirement and disposition | Owner, dependency and measurable evidence |
| --- | --- |
| **V3-ED-01 · P0 lifecycle and FRO** · strengthen #521/#572 | R05 owns the accepted lifecycle, score basis and explicit missing-score meaning. R04/R07–R09 and #505 supply reliable evidence/coverage. R13 serves the same accepted version across list, expanded view and SSR. Retain distinct mapping, temporary delay, unavailable provider, unknown, identity hold and publication/application lag. FRO requires verified final-only capability within actual access. Fixture-grade receipts cover each pre-kickoff, live period, halftime, final and exceptional or corrected state, including zero versus null, current versus old/moved identity, and documented source timestamps. R15 reports each FRO cause as a numerator over all displayed missing live scores, with unknowns explicit. Immediate P0 triage belongs to #521. |
| **V3-A04 · atomic publication and replay continuity** · strengthen | R06 owns journal semantics, R05 writers and #573 verify exact transaction coverage, R14 owns handoff/restore. API snapshot and checkpoint come from the same compatible committed view. Reuse commit-ordered scope counters, journal replay, and LISTEN/NOTIFY wakeups. Distinguish scope/offset/stream history, entity previous/current version, event schema and change identity, affected resources, commit time and recovery reason. Require rollback silence, duplicate/out-of-order/gap/slow-client safety, bounded authorized reset and explicit receipt on restore with offset reuse under old tokens. |
| **V3-A08 · applied revision and cache recovery** · strengthen | R13/#572 owns per-page receipt from R05/R06 input and R10 reports; M12/M14 consume approved outputs. Receipt, targeted request success and rendered revision are separate. Preserve last good values while bounded retry or reset is pending. Cover stale HTTP response, missing rows, failed refresh, scope changes, SSR hydration, bfcache, hidden/wake/online, and healthy stream with stale provider or projection. Measure first usable and complete sections and operation updates. Require matching applied revision in the public and permitted Admin views and explicit stale/unknown when it cannot be obtained. |
| **V3-A09 · mixed workload and availability** · strengthen | R12 owns capacity with R02/R06 limits and M15 as a competing workload. Record sustained/burst live plus backfill, forecast, report, backup and restore workload in safe environments. Report queue age, p50/p95/p99/max, contention, live capacity reserve, backlog drain and historical fairness, CPU/RAM/disk/WAL/TOAST/pool ceilings. On actual sleep or dependency outage, separate period unable to serve, detection, readiness, recovery initiation and convergence. Quiesce only unsafe work and preserve checkpoint and lease fences. |
| **V3-ED-02 · release continuity and recovery** · strengthen R14/R16 | R14/#513 owns staggered old/new API, web and worker compatibility, readiness and drain, SSE reconnect, transaction fencing, release identity and lossless rollback. R02/#573 contribute classified migrations and validated backup/restore. R16 verifies exact release, failure-domain evidence, vetted restore age and recovery timing. Under safe staged tests measure interruptions with an external client through cutover, old streams and in-flight jobs, then observe ordinary deployed transitions. Require one canonical writer, no lost qualified updates and no misleading successful response during degraded operation. |
| **V3-ED-03 · independent operating receipt** · strengthen R15/R16/G4 | R15/#513 joins provider, API, browser, work and downstream receipts under concurrent normal work. R16/G4/#575 independently verify the cohort, observed releases, remaining blockers, required regressions and confidence limits. Report data freshness, stream and API availability separately, including partial/out-of-support scopes, and distinguish real operating observation from controlled failures. No gate credit for an open connection, successful refresh or process uptime alone. |

R00/R01 and M00/M01 provide the census, design and ownership inputs to G0.
R02/R03/R04/R06 minimum and G1 provide restore, identity, evidence and
work-fence prerequisites. R05–R13 and G2 supply accepted publication,
recovery, resources, settlement and scoped parity. M02–M09/M12–M13/M15
contribute registry, point-in-time features, supported markets, bundles
and governed operation. M10/M11/M14 and G3 retain their scientific and
display gates. M16/M17 and R16 bring independently verified science and
operating results into G4.

R14 and R15 maintain their current dependencies. P0 fixture triage and
bounded harness work may run alongside R08_ID remediation, R09_STATS
operation and no-access scientific preparation under their existing
authority. R15 takes R14 parity, R08_ID scoped dispositions and R09_STATS
evidence. R16 and G4 take the R15 result plus existing scientific
dependencies. #509 is landed discovery evidence and stays closed.
#496/#510 own identity and scoped remediation. #373 owns external
settlement invariants. Active work reviewed included #699 (score-only refresh), #687 (scoreless
final qualification), #695 (recovery-window reasons), #700 (identity
rehoming), #709 (external replay) and #724 (provider integrity design).
#652 and #686 are merged FRO presentation and event database test evidence.
Each PR stays with its existing workstream and acceptance scope. #397 is the Admin hook regression follow-up,
while #572 owns whole-page production evidence. No scientific candidate,
threshold or access decision follows from a repaired live projection.

### Reliability objectives and safe verification

Retain the published #521 proposed p95 targets: provider change to rendered
score under 25 s, qualified final to FT under 60 s, resume to fresh
snapshot under 3 s with healthy API, wake to recovery initiation under
5 s after readiness, and reachable network recovery under 30 s. Keep
24–48 hours of representative post-change live observation and extend until
fixture/source diversity, interruption cases and mixed load are covered.
Allocate commit-to-receipt and receipt-to-render budgets within the existing
25 s budget after measuring provider and internal shares. A timely result
must include version proof in the visible component. Record latency against
the first observable provider state, not a guessed source publication timestamp.

R12/R14 establish bounded detection, retry/failover, process restart and
release interruption budgets from the operating envelope. R16 measures
successful eligible operations over all opportunities per API, stream
and fresh-content service, across a sustained window with outside-host
observations. Use monthly budgets of 43m12s at 99.9%, 21m36s at 99.95%
and about 4m19s at 99.99% as cost and architecture comparisons. 99.99%
is aspirational. A single Mac with shared storage, PostgreSQL and network
cannot establish a defensible percentage from the sampled evidence.
Use 99.9% as an initial evaluation target for ordinary compatible service
windows, while reporting full-window availability including sleep and
planned downtime separately. Freeze an external commitment only after
a longer measured window and relevant independent failure domains.
For RPO measure age of latest recoverable qualified writes and cross-store
manifest consistency. For RTO start at loss, include restore, validation
and catch-up, and end at correct service under an accepted revision.
Existing retained backups and role rehearsals support planning these
budgets. They supply no general RPO/RTO guarantee.

Compare current launchd supervision, an always-on single host, redundant
application processes behind readiness-aware routing and an independently
recoverable data tier. The first three leave some common host/DB/network/
storage failures. Independently powered and networked replay-safe serving
with PostgreSQL and source-evidence recovery can reduce the common failures
at higher hardware/service, network, storage and operating costs. R12/R16
must measure the constraint and compare recurring cost before any separate
infrastructure decision. Preserve graceful degradation: available fresh
resources keep serving, last verified data carries staleness, and
authorization/qualification failures stay closed.

Use the existing Go DB and SSE tests, worker/lease/reconciliation integration,
release and restore rehearsals and Playwright fixture and Admin suites.
Exercise dropped wakeups, timeouts, expired or reused offsets, retries,
DB/API/web loss, provider partial/empty/429, slow clients, cached or
reordered responses, release and restore around commits, wrong identity,
result-less finals and protected access in disposable environments.
Verify browser moves and renders through kickoff, goals/correction,
halftime and FT, FRO recovery, background/resume, healthy-but-stale,
detail/list parity, and Admin operation completion. Production exercises
observe ordinary operations read-only. Record exact head, deployment,
cohort, expected revision, known unavailable inputs and actual result.

[v3-event-index]: https://github.com/sir-radar/match-forge/issues/575
[v3-event-obligations]: https://github.com/sir-radar/match-forge/issues/557
[v3-event-live]: https://github.com/sir-radar/match-forge/issues/521
[v3-event-pages]: https://github.com/sir-radar/match-forge/issues/572
[v3-event-db]: https://github.com/sir-radar/match-forge/issues/573
[v3-portmore-final]: https://www.concacaf.com/competitions/caribbean-cup/news/all-even-between-portmore-united-mt-pleasant-in-final-first-leg
[v3-p0-handoff]: https://github.com/sir-radar/match-forge/issues/521#issuecomment-7353678966
