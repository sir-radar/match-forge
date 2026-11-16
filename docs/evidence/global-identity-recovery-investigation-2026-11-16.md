# Global identity and result recovery: investigation (16 November 2026)

Phases 0 and 1 of the global competition, provider-link, external prediction and
recovery programme. Read-only: every operating query ran with
`default_transaction_read_only=on` in one `REPEATABLE READ` snapshot per census,
no provider was called and nothing was written. Counts are from that snapshot and
move as synchronization runs; rerun [the census](../../scripts/identity/provider-link-census.sql)
for current figures.

## Phase 0: operating state and ownership

| Item | Value |
| --- | --- |
| Code | `main` at `92ac1ea` (PR #267). No open PRs. |
| Applied migrations | Through `202611180100_committed_product_events`; nothing on `main` is pending |
| Running | FotMob and PitchAPI `--date` syncs and the Go API watcher, from the main checkout at `main` |
| Programme PRs | #230, #231, #239, #241, #244, #246, #249, #255, #256, #257, #258, #260 and the P04 PRs #265–#267 are merged and deployed with the migrations above |

Merged does not mean every path is exercised: the census below shows which
recovery paths do not reach the cases this programme targets.

### Owners reused, not replaced

| Concern | Owner (module under `football.product`) | Consumers |
| --- | --- | --- |
| Native ID → canonical fixture | `operational_identity` (`_resolve_fixture`, `_reconcile_retained_members`, `_resolve_reviewed_member`) | FotMob, PitchAPI, API-Football syncs; result recovery replay |
| Schedule revisions | `fixture_schedule`, `reviewed_schedule`, `operational_reviewed` | resolver, Resolution Center `RESOLVE_DUPLICATE` |
| Duplicate display | `fixture_identity_resolutions` (`DUPLICATE_RESOLVED`, `ProductFixtureCrosswalkV1`), `fixture_reconciliation`, `product_effective_fixtures` | serving views, history, recovery |
| Duplicate review | `identity_worklist`, `fixture_duplicate_audit` (read-only) | Resolution Center, `identity-backlog` |
| Mapping trust | `identity_trust`, `product_mapping_trusted()`, `identity_admission`, `identity_evidence` | resolver, `apply-identity-backlog.sh` |
| Competition crosswalks | `competition_provider_mappings` (one provider competition → one canonical competition), `identity_crosswalks`, `competition_geography` | resolver, backlog |
| Result recovery | `result_recovery` (`due_fixtures`, `discover_unmapped_fixtures`, `_replay_retained`), P03 scheduler lanes | Go scheduler |
| External association | `external_match_context`, `external_prediction_matching` (policy V2), `external_prediction_association`, `external_prediction_recovery`, `external_match_audit` | `/predictions`, settlement, Resolution Center |

File overlap between the proposed PRs: `operational_identity.py` is shared by
stale-link repair (PR A) and provider linking (PR C); `result_recovery.py` by
historical recovery (PR E) and coverage automation (PR F); the `external_*`
modules are touched only by External V3 (PR D). Each phase below therefore
lands as its own commit so later PRs can be cut along these boundaries.

## Phase 1: census

### FotMob and PitchAPI natives that kicked off but are unlinked

The latest observation of each native match has no canonical fixture.
"Verified twin" means a `VERIFIED` fixture with the trusted competition and both
trusted team mappings, same orientation, within seven days.

| Provider | Window | First failing gate | Natives | Final score | One verified twin |
| --- | --- | --- | ---: | ---: | ---: |
| FotMob | last 30 days | competition not verified or unmapped | 4,280 | 4,154 | n/a |
| FotMob | last 30 days | team mapping not trusted | 432 | 424 | n/a |
| FotMob | last 30 days | bound to a `PROVISIONAL` fixture | 143 | 141 | 44 |
| FotMob | last 30 days | entities trusted, unbound | 55 | 48 | 22 |
| FotMob | last 30 days | bound to a `VERIFIED` fixture | 54 | 53 | 15 (33 with several) |
| FotMob | older | bound `PROVISIONAL` / unbound / bound `VERIFIED` | 3,208 / 1,528 / 798 | almost all | 50 / 35 / 69 |
| FotMob | older | competition / team not trusted | 365 / 710 | | n/a |
| PitchAPI | last 30 days | competition / team not trusted | 1,683 / 264 | 1,562 / 263 | n/a |
| PitchAPI | older | competition / team / other | 259 / 151 / 6 | | |

The 15 November baselines (183 kicked off, 107 with final scores) were a
narrower recent cohort. Most unlinked natives belong to competitions MatchForge
does not track, so the useful measure is whether a canonical counterpart exists.
Name discovery (normalized names, ±2 hours, last 30 days; discovery only, never
admission) finds exactly one verified canonical counterpart for:

| Provider | Blocker | Natives with one counterpart |
| --- | --- | ---: |
| FotMob | competition not verified | 2,122 |
| FotMob | team not trusted | 185 |
| FotMob | bound `PROVISIONAL` | 59 |
| FotMob | bound `VERIFIED` (other fixture) | 39 |
| FotMob | entities trusted, unbound | 28 |
| PitchAPI | competition not verified | 909 |
| PitchAPI | team not trusted | 143 |

These overlap with the stuck-fixture counts below; they are not separate
recoverable fixtures.

### Competition identity

For recent unlinked natives, FotMob has 114 competitions with a provisional,
untrusted deterministic mapping (3,303 natives) and 72 with no mapping (977);
PitchAPI has 32 provisional (849) and 32 `VERIFIED` but untrusted (822).

The largest name-discovered cohorts show a contract gap, not only missing
admissions: one FotMob competition ID covers several canonical competitions.
FotMob `8947` carries Southern Premier Central, Southern Premier South, Isthmian
Premier and Northern Premier (160 natives); `8944` carries National League North
and South (61); `147` carries Serie C Girone A, B and C (92).
`competition_provider_mappings` allows one canonical competition per provider
competition, so these cannot be admitted without a group-scoped mapping. Other
large cohorts (MLS, Serie B, J3 League, Eredivisie, LaLiga2) are ordinary
one-to-one competitions awaiting evidence-scored admission through the existing
`identity-backlog` owner flow; name similarity alone ("Liga 1" vs "Primera
División") is not enough to admit them.

### Stale provider-to-fixture links (Dobrudzha vs Etar)

FotMob native `5874272` (Second Professional League, Bulgaria):

1. 14 October: first observed at 14 November 16:00 UTC. FotMob teams `10140`
   and `10135` had no trusted mapping, so the resolver created provider-scoped
   fixture `a12c6962` (`PROVISIONAL`, provider-scoped teams) and bound the native
   ID to it with `mapping_method='deterministic'`.
2. 15 October: both teams were admitted; the provider-scoped team mappings closed.
3. API-Football bound its own native `1571620` to verified fixture `3adfa5f9`
   at the revised kickoff, 15 November 11:30 UTC. Same competition and season.
4. 14–15 November: FotMob moved the kickoff to 15 November 11:30 and later
   reported FT 2–2. The resolver finds `3adfa5f9` as the unique verified
   candidate, but the native ID is still bound to `a12c6962`. It recorded
   `CONTRADICTORY: existing match mapping conflicts with exact fixture candidate`
   206 times; every FotMob observation since 14 November is unlinked.

Exact failing predicates:

* `_reconcile_retained_members` only offers members whose retained observation
  has `kickoff_at = row.kickoff_at`. The provisional member was observed only at
  the old kickoff, so no `DUPLICATE_RESOLVED` resolution is written and
  `_trusted_duplicate_representative` stays empty.
* `reviewed_schedule.reviewed_schedule_move` handles kickoff moves only for
  `VERIFIED`, still-`SCHEDULED` members, and needs an operator review.
* `result_recovery.discover_unmapped_fixtures` skips any native that already
  has a binding, so the retained 2–2 is never replayed for `3adfa5f9`.

The same shape — provisional member at the old kickoff, one verified twin at the
observation's kickoff, same competition and season, no history or active
resolution on either, no FotMob binding on the twin, consistent score — covers
**41 natives** (12 twins still `SCHEDULED`, 29 twins already finished by another
provider with the provisional copy still present). The rest of the 94 bound-
provisional natives with one twin are different: 49 sit in a different season
from their twin with history on both and an active resolution, and 4 are
singletons. Those stay in review.

### External predictions (policy V2, same snapshot)

`external-match-audit` over 1,721 retained predictions: 89 `VERIFIED`, 1,300
`CONTEXTUAL_MATCH`, 246 `NEEDS_REVIEW`, 86 `UNMATCHED`. Calibration: 83 of 83
policy matches agree with verified native bindings, 0 false associations in 267
negative controls. Review reasons: 104 multiple candidates, 84 opponent
unconfirmed, 26 weak corroboration, 11 competition mismatch, 8 date offset.
Unmatched: 61 no corresponding fixture, 25 one team only.

Mamelodi Sundowns vs AS Far Rabat (`matchoutlook`, "Clubs CAF Champions League
Women", 15 November) is `UNMATCHED / NO_CORRESPONDING_FIXTURE`. The fixture
exists: `4d9fc7ea`, Mamelodi Sundowns W vs FAR Rabat W, CAF Women's Champions
League, 15 November 15:00 UTC, `VERIFIED`. Failing predicate:
`external_match_context.match_name` requires equal markers; the source team
names carry no `WOMEN` marker (only the competition text does), so neither side
pairs and the candidate is dropped before competition is evaluated. The same rule
would let V2 pair an unmarked source in a women's competition with a men's
fixture of the same clubs.

### Stuck fixtures and provider coverage

Verified fixtures more than three hours past kickoff and not final: 1,548 bound
only to API-Football (1,259 in the last 30 days, 53 live-like), 44 FotMob-only,
18 football-data.org-only, 10 unbound. API-Football recovery state for them:
874 `PROVIDER_RATE_LIMITED`, 645 `PROVIDER_UNAVAILABLE`, 31 no state.

For the 1,576 with no FotMob or PitchAPI binding: 167 have an unlinked FotMob or
PitchAPI final under the same normalized names (identity gap), 4 were seen
without a final, and 1,405 have no FotMob or PitchAPI observation at all
(coverage gap: lower divisions, cups, youth, women's and regional leagues).
Improved matching cannot help the 1,405.

### Operational cost

Mapping decisions are recorded on every resolver pass without new evidence: in
three days, 229,089 `provider season label unavailable` and 183,659 `no exact
canonical candidate` rows for about 900 natives each. Phase 8 must not add to
this.

## Classification of the recent FotMob/PitchAPI blockers

| Class | Evidence | Safe automatic correction |
| --- | --- | --- |
| Stale provider-to-fixture mapping (provisional twin, kickoff revision) | 41 FotMob natives | Yes, within existing contracts (Phase 2) |
| Unverified competition identity, one-to-one | most of 4,280 FotMob and 1,683 PitchAPI | Only through evidence-scored admission (existing backlog flow) |
| Provider competition covering several canonical competitions | FotMob `8947`, `8944`, `147` | No; needs a group-scoped mapping contract (Phase 3) |
| Untrusted team mapping | 432 FotMob, 264 PitchAPI | Existing team admission evidence |
| Provider season label unavailable | recorded for ~900 natives | Recorded as a decision; not the first failing gate for linked cases |
| Different season, history on both copies | 49 | Review |
| Bound to a different verified fixture | 54 FotMob | Review (possible native ID reuse or wrong binding) |
| Provider acquisition or coverage limitation | 1,405 stuck fixtures | Coverage work (Phase 7), not identity |

## Architecture decision

No new registry, service or worker. Fixes extend the owners above:

1. Stale links (Phase 2): extend `_reconcile_retained_members` to prove a
   provisional provider-scoped member at an earlier kickoff, write the existing
   `DUPLICATE_RESOLVED` resolution, and let recovery discovery offer natives
   whose only binding is a provisional fixture. Retained replay then publishes
   through existing qualification.
2. External V3 (Phase 5): age and gender markers printed in the competition text
   apply to both team names on both sides; policy version V3; same audit.
3. Shared competition identity (Phase 3): the group-scoped competition mapping
   is a schema change to `competition_provider_mappings` and needs an owner
   decision before implementation; one-to-one admissions keep using
   `identity-backlog`.
4. Coverage (Phase 7): a measured plan; no provider activation or extra quota.

Before/after measurement uses the census script and `external-match-audit` on a
restored copy, then the same queries on the operating database after an
authorized rollout.

## Phase 3: shared competition identity (proposal, superseded)

History: this section was the proposal awaiting the owner decision. The owner
approved Phase 3 and 4 development and isolated rehearsal later on 16 November;
what was built is in [Phase 3–4 implementation](#phase-34-implementation-owner-approval-16-november-2026).

### Existing infrastructure is enough for one-to-one competitions

`competition_provider_mappings` (one provider competition → one canonical
competition, with `valid_from`/`valid_to`), `product_identity_admissions`,
`product_mapping_trusted()` and the evidence-scored `identity-backlog` plan already
carry source, native ID, canonical candidate, evidence, trust and the review
decision. MLS, Serie B, J3 League, Eredivisie, LaLiga2 and similar cohorts need
admissions through `scripts/identity/apply-identity-backlog.sh`, not new code. Name
discovery stays a discovery aid: "Liga 1" vs "Primera División" is not admissible
on names.

### Demonstrated contract gap: one provider ID, several competitions

FotMob reuses one competition ID for several divisions or groups and only the
competition name tells them apart (last 60 days):

| FotMob ID | Names carried | Provisional competition holding all of them |
| --- | --- | --- |
| `147` | Serie C Grp. A, B, C (152 natives) | "Serie C Grp. A" |
| `8944` | National League North, South (119) | "National League North" |
| `8947` | Isthmian, Northern, Southern Central, Southern South (285) | "Isthmian Premier Division" |

The provisional copies are therefore mislabeled (Group B and C matches under
"Grp. A"). They are `PROVISIONAL` and not forecast-eligible, but one-to-one
admission of these IDs would be wrong.

Proposed minimal change for owner review:

1. Add a nullable `provider_competition_scope` (the provider's exact competition
   name, normalized) to `competition_provider_mappings`, part of the exclusion key,
   with a CHECK that unscoped and scoped rows for one provider competition never
   overlap in time.
2. Resolver lookups (`_verified_provider_entities`, `_resolve_fixture`,
   `_create_provider_scoped_fixture`, recovery discovery) prefer the scoped row
   for `(provider_competition_id, normalized provider_competition_name)` and fall
   back to the unscoped row only when no scoped row exists for that ID.
3. Admission evidence for a scoped row must include the retained resource whose
   competition name matches the scope.
4. Existing provisional fixtures under the wrong group stay as history; new
   observations re-resolve through the scoped rows.

Negative tests required: same-name groups across seasons, a group renamed
mid-season, a provider name that matches two scopes, and unscoped IDs (unchanged).

## Phase 4: FotMob and PitchAPI linking (proposal, superseded)

History: see [Phase 3–4 implementation](#phase-34-implementation-owner-approval-16-november-2026).
The automatic reassessment it needs already exists: recovery wakes
`IDENTITY_UNRESOLVED` fixtures when an identity decision is recorded
(`_IDENTITY_WAKE`), and Phase 2 lets recovery discovery offer natives whose only
binding is their own provisional copy. Once admissions land, the census shows the
before/after linking counts directly.

## Phase 6: historical result recovery (measured on a restored copy)

No new worker. Phase 2 feeds the existing order — verified mapping change,
retained replay through `reconcile_retained_observation`, canonical publication,
history qualification — and recovery's own schedule and wake rules decide when.
Measured on `football_gir_rehearsal`, restored from a `pg_dump` of the operating
database started 16 November 2026 00:57 UTC (no provider request was made):

| Measure | Before (`main`) | After (this branch) |
| --- | ---: | ---: |
| FotMob finals offered by recovery discovery | 0 | 10 |
| Of those replayed into a verified fixture | 0 | 9 |
| New qualified results in `product_team_match_history` | | +9 |
| Stale-link cohort (41 natives) resolved `DUPLICATE_RESOLVED` | 0 | 33 |
| Resolved members whose competition or season differs from the target | | 0 |
| Active native mappings closed or changed | | 0 (same digest) |
| Second replay changes anything | | No |

Dobrudzha vs Etar: `3adfa5f9` is `FINISHED` 2–2 with one history row; the
provisional `a12c6962` is kept, resolved to it, and no longer served.

The 8 cohort natives left unresolved stay in review: 3 kickoff moves of 11 to 41
days (outside the seven-day window) and 4 Ghana copies 30 minutes off with other
meetings of the same clubs nearby, plus one FotMob reported postponed (`PP`),
which has no final to replay. Nothing was forced to `FINISHED`; all 33 representatives already had a
final from FotMob or another provider.

Downstream: the nine new results reach form, H2H, standings and forecast
readiness through the existing history readers; published forecasts are not
rewritten. External settlement picks them up through its qualified-result
workflow.

## Phase 7: API-Football-only coverage gap (plan; no quota or provider change)

Of the 1,576 stuck verified fixtures with no FotMob or PitchAPI binding (Phase 1
snapshot):

| Class | Fixtures | Next step |
| --- | ---: | --- |
| Fixable identity gap: unlinked FotMob/PitchAPI final under the same names | 167 | Phases 2–4 (admissions, scoped competitions) |
| Second provider observed, no final yet | 4 | Existing FotMob/PitchAPI recovery |
| No FotMob or PitchAPI observation; API-Football rate limited | 780 | API-Football quota scheduling |
| No FotMob or PitchAPI observation; API-Football reports unavailable | 596 | Coverage review per competition |
| No second observation, no recovery state yet | 29 | First recovery cycle |

Largest uncovered competitions: Division One League (51), Premier League (47,
non-English), Coupe de France (34), FA Women's Cup (31), Friendlies (23),
U21 Divisie 1 (21), Championnat National (18), plus lower regional, youth and
women's leagues. FotMob and PitchAPI publish none of these fixtures in the
retained snapshots; better matching cannot help them.

API-Football runs on 100 requests a day with a 20-request live reserve and a
50-request recovery reserve and a one-day recovery window
(`MATCHFORGE_API_FOOTBALL_RECOVERY_*`). One request covers one date, so the
backlog is a date backlog, not a fixture backlog.

Prioritized acquisition, fitting the existing P03 recovery lane:

1. Retained replay before requests (already the order in `run_recovery`).
2. Dates with the most overdue verified fixtures first, then dates nearest the
   provider's history limit (`API_FOOTBALL_MAX_HISTORY_SEASON`), then the rest.
   Today `select_dates` splits newest and longest-waiting; weighting by fixtures
   per date is a bounded change once measured on a restored copy.
3. Mark competitions where API-Football answered `PROVIDER_UNAVAILABLE` on
   repeated dates as coverage-limited in the recovery report, so they stop
   counting as identity failures.
4. Any additional provider only for a cohort that justifies it, after checking
   its real competition coverage, terms and quota. Not authorized here.

No quota change, provider activation or extra request is made by this branch.

## Phase 8: continuous re-evaluation

What already wakes affected work only, and is reused rather than duplicated:

* Result recovery re-checks an `IDENTITY_UNRESOLVED` fixture as soon as an
  identity admission names its competition or a team, or a duplicate resolution
  names it as representative (`_IDENTITY_WAKE`); other blocked fixtures wait for
  their own retry deadline.
* With Phase 2, discovery also offers finals held by a native's own provisional
  copy, so a team admission now reaches the stale-link cases automatically.
* External V3: `external-contextual-backfill` re-evaluates POLICY decisions made
  under an older policy version in bounded, resumable batches; verified and
  owner-reviewed associations are never selected.
* P04 delivers the resulting fixture and prediction changes through its existing
  committed events; nothing here adds a transport.

Not done here, for owner decision:

* Mapping-decision volume. Decisions are de-duplicated per source snapshot, but
  every sync snapshot re-records the same blockers: 229,089 `provider season label
  unavailable` and 183,659 `no exact canonical candidate` rows in three days for
  about 900 natives. Recording a decision only when its evidence differs from the
  native's latest decision would cut this, but changes the per-snapshot audit the
  Resolution Center reads, so it needs a decision.
* Resolution Center: the duplicate worklist already proposes `RESOLVE_DUPLICATE`
  for the 29 stale copies whose verified twin finished through another provider.
  Showing "safe to resolve automatically" for cases that meet the Phase 2 proof is
  a frontend follow-up.

## Phase 9: validation

Machine-readable results: [rehearsal evidence](global-identity-recovery-rehearsal-2026-11-16.json).

External V2 and V3 on the same restored snapshot (1,721 predictions):

| | V2 | V3 |
| --- | ---: | ---: |
| `CONTEXTUAL_MATCH` | 1,300 | 1,314 |
| `NEEDS_REVIEW` | 246 | 241 |
| `UNMATCHED` | 86 | 77 |
| Agreement with verified native bindings | 83 / 83 | 83 / 83 |
| False associations in 267 negative controls | 0 | 0 |
| Newly settleable | 38 | 40 |

No prediction V2 matched changed fixture or class. The 14 new matches are
women's and youth fixtures (CAF and UEFA women's club competitions, French
Division 1 Féminine, UEFA U19 and U21 qualifiers, Liga Revelação U23), each
checked by fixture name. Limit: the verified reference set barely covers women's
and youth fixtures, so the reference agreement says little about V3's gain.

Regression tests (disposable PostgreSQL): Dobrudzha–Etar replay and idempotency;
different season, a copy another provider observed, and a nearby distinct
meeting all stay `CONTRADICTORY`; recovery discovery replays the retained final
with no provider request. Matcher unit tests cover Mamelodi Sundowns vs AS Far
Rabat, the men's fixture of the same clubs, unmarked competitions (V2 behaviour),
AS FAR vs FUS Rabat, senior vs youth, and reserve-like tier names ("Liga II",
"Serie B"). The existing identity, recovery, reconciliation and external suites
pass. Not covered here: concurrent workers on one fixture beyond the existing
lock tests, and FK Podgorica vs Budućnost Podgorica (no change touches team
admission).

## Phase 3–4 implementation (owner approval, 16 November 2026)

Approved scope: development, tests and isolated rehearsal. No operating migration,
deployment, provider activation or admission. Machine-readable results:
[Phase 3–4 rehearsal evidence](global-identity-recovery-phase3-4-rehearsal-2026-11-16.json).

### What was built

* **Scoped competition mappings** (migration `202611190100`):
  `competition_provider_mappings.provider_competition_scope` with the exclusion
  constraint, a trigger that keeps one native ID either scoped or unscoped, and the
  scope in `provider_mapping_history`. Every operational lookup matches
  `scope IN ('', observed scope)`. 58 FotMob primary IDs carry several names in
  retained payloads; only the ones whose names land in different competitions are
  scoped.
* **Shared competition-name reading** (`football.product.competition_identity`):
  the scope normalization, gender and age markers, and an order-insensitive name key
  ("CAF Women's Champions League" = "CAF Champions League Women"). External V3 now
  reads equal keys as a competition `MATCH`. Keys only propose candidates.
* **Competition-first discovery** (`identity-discovery`, `ProviderMappingEvidenceV2`):
  per (native ID, scope), observations land on the VERIFIED fixture at their exact
  kickoff when both team names agree under the external matcher's rules, in the same
  orientation, uniquely, without a disagreeing final. Admission needs 3 landings over
  2 team pairs in one competition; teams are admitted only from admitted or trusted
  scopes. Names alone never admit: FotMob calls the English, Scottish and Polish cups
  all "FA Cup" and the landings put each in the right competition.
* **Apply and affected-only re-evaluation**: `--apply` (owner decision ID required)
  writes explicit crosswalk mappings and `CROSSWALK` admissions after re-verifying
  retained bytes, then replays the latest retained observation of each affected,
  not-yet-verified native through the unchanged resolver. No provider request.
* **Resolver fixes found on the way**: the candidate query no longer needs a team
  alias row (it existed only if the provider had created a fixture before); cross-year
  seasons use the canonical start-year season when one covers the kickoff.
* **Performance fixes found on the way**: the team-alias context trigger scanned all
  fixtures on every alias upsert (~290 ms → ~3 ms, migration `202611190200`), and
  resource observations had no index by provider match (0.5–1.5 s → ~6 ms per link,
  migration `202611190300`). Together they made each newly linked observation cost
  about a second on the copy.

### Fixed-snapshot results

Restored from a dump started 01:49 UTC; the same copy before and after. No provider
request was made.

| Measure | Before | After |
| --- | ---: | ---: |
| FotMob natives linked to VERIFIED fixtures | 41,146 | 44,484 |
| PitchAPI natives linked to VERIFIED fixtures | 145 | 1,366 |
| FotMob recent kicked-off natives unlinked (census) | 4,965 | 2,541 |
| PitchAPI recent kicked-off natives unlinked | 1,948 | 958 |
| FotMob recent natives blocked on competition identity | 4,281 | 596 |
| PitchAPI recent natives blocked on competition identity | 1,683 | 244 |
| Competition admissions (FotMob / PitchAPI) | | 270 / 55, 36 scoped |
| Team admissions (two rounds, FotMob / PitchAPI) | | 1,390 / 685 |
| Qualified history rows | 540,305 | 540,582 |
| API-Football-only stuck fixtures | 860 | 796 |
| Previously active native bindings closed or changed | | 0 |
| Fixtures with two natives of one provider | 854 | 855 |

Multi-division IDs: `147` Groups A, B and C and `8944` North and South each map to
their own competition; `8947` maps Northern, Southern Central and Southern South,
while Isthmian stays in review (ambiguous landings).

Correctness of the 4,568 new verified links: 4,551 exact kickoff and 17 within 30
minutes; 4,456 comparable finals, none disagreeing. 149 have differing names: 143
spellings or rebrands of the same club, 6 FotMob "WSL 2" rows that omit a women's
suffix on women's sides; all came through trusted team mappings. The one new
double binding is PitchAPI issuing a second native ID for a match it moved by 30
minutes (Belgrano v Barracas Central; fixture correct at 2–2).

External V3 on the same snapshot: 1,305 → 1,321 contextual matches before identity
changes and 1,323 after; no earlier match changed; 90/90 reference agreement; 0
false associations in 288 negative controls; Mamelodi Sundowns vs AS Far Rabat
matches `4d9fc7ea`.

Cost: discovery 16 s (FotMob) and 4 s (PitchAPI) read-only; apply 183 s and 78 s;
affected-only re-evaluation 784 s for 14,214 FotMob natives and 136 s for 2,822
PitchAPI natives after the two performance fixes.

### Cohorts from the 15 November report

* Stale provisional links (~34 reported): 41 qualified, 33 resolved (Phase 2); the
  rest are kickoff moves over seven days, nearby meetings or postponed.
* Provisional competition identity (~108 reported): recent FotMob natives blocked on
  competition identity fell from 4,281 to 596; the rest have no landed verified
  fixture, too few landings, ambiguous landings or a score conflict (207 scopes in
  review, 7 rejected).
* Remaining after both: 1,557 recent FotMob and 644 PitchAPI natives wait on team
  mappings with too few repeated landings; they qualify as matches accrue, because
  discovery keeps scoring teams in trusted competitions. 97 replays were refused by
  the history identity guard (same-team, same-kickoff twins) and stay in review.
* Coverage, not identity: 796 API-Football-only stuck fixtures, most with no FotMob or
  PitchAPI observation at all (Phase 7).

### Decision volume and "safe to resolve" (evaluated, not changed)

In the last 24 hours 97% of 81,177 mapping decisions repeated the native's previous
decision for that reason exactly (3.56M rows, 2.7 GB in total). Readers take the
latest decision per native, and the two high-volume reasons alternate within each
pass, so skipping repeats per reason can leave a stale latest reason, and skipping
only exact repeats of the overall latest saves nothing. A safe reduction needs a
per-pass decision set or a retention policy; both change the audit record and need an
owner decision.

A "safe to resolve automatically" flag needs the Phase 2 and V2 proofs evaluated per
case; inferring it from reason codes would mislabel cases. After this work most cases
that would qualify are resolved by the apply step's re-evaluation instead. Not built.

### Not covered

FK Podgorica vs Budućnost Podgorica appears only as a matcher negative control;
concurrent workers on one fixture and interrupted runs rely on the existing lock and
per-native transaction tests; six replays hit an existing foreign-key failure when a
history-only candidate cannot be materialized (`_reconcile_exact_fixture`).

## Phase 10: rollout and status (16 November 2026)

| Phase | Status |
| --- | --- |
| 0, 1 investigation | Done |
| 2 stale provider links | Released 16 November ([release](global-identity-recovery-release-2026-11-16.json)) |
| 3 scoped competition mapping | Released with migrations `202611190100`–`202611190300`; no scoped mapping admitted yet |
| 4 FotMob/PitchAPI linking | Applied 16 November under `AUTHORIZE_GLOBAL_IDENTITY_DISCOVERY_APPLY_AND_CONTEXTUAL_BACKFILL_V1`: 270/55 competitions, 1,387/678 teams ([evidence](global-identity-discovery-apply-and-backfill-2026-11-16.json)) |
| 5 External V3 | Released; `external-contextual-backfill` re-evaluated 1,363 stored decisions on 16 November, 0 false associations |
| 6 historical recovery | Measured through Phase 2; no new worker |
| 7 coverage | Plan only; no quota or provider change |
| 8 continuous re-evaluation | Existing paths reused; decision volume and Resolution Center follow-up need decisions |

Operating rollout needs separate owner decisions: one for the release and its
migrations, and one for applying an identity plan.

1. Confirm a current verified backup (existing backup gate).
2. Apply migrations `202611190100` (scoped mappings), `202611190200` (alias trigger)
   and `202611190300` (resource index); about 8 s on the restored copy. Merge and
   restart the sync and API processes on the new `main`.
3. Record the census (`scripts/identity/provider-link-census.sql`) and
   `external-match-audit` before and after.
4. Let scheduled result recovery replay the stale-link finals, or run
   `recover-results --fixture-id <id>` for named fixtures.
5. Run `external-contextual-backfill` in bounded batches to re-evaluate POLICY
   decisions under V3.
6. Under its own owner decision, per provider: `identity-discovery --provider fotmob
   --output plan.json`, review the plan, then `identity-discovery --provider fotmob
   --output plan.json --apply --owner-decision <ID>`. Repeat for PitchAPI. Re-run
   discovery weekly; teams qualify as matches accrue.

Rollback: revert the code and restart; migrations roll back with `goose down` (the
scoped-mapping down fails while scoped rows exist: close them first). Admitted V2
mappings are ordinary explicit crosswalk rows with `CROSSWALK` admissions whose reason
starts `ProviderMappingEvidenceV2`; closing them (`valid_to`) revokes trust through the
existing trigger. Resolutions written by Phase 2
are ordinary `DUPLICATE_RESOLVED` rows (`resolution_version` `operator-review:<decision>`);
deactivating them restores the earlier serving state. V3 associations are
`basis='POLICY'` rows; reverting and rerunning the backfill restores V2 decisions.
Monitor: new `DUPLICATE_RESOLVED` rows with `schedule_move.rule =
own_provisional_native_copy_at_revised_kickoff`, recovery outcomes, and
external `CONTEXTUAL_MATCH` counts against the rehearsal figures.
