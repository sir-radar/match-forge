# Global football data integrity audit — 16 November 2026

The operating data has separate recovery problems. Some native fixtures have
observations but lack verified competition or team identity. Some fixtures have
already received a score whose basis or identity prevents publication or history
qualification. Other fixtures depend on an API-Football date window that has
closed. PR #269 improved links, but its replay produced six foreign-key errors.
The database log identifies four history-only candidates behind those errors.
Fix and rehearse that narrowly scoped failure first.

This investigation covers retained operating data and the pre-apply backup.
Findings below distinguish verified results, audit classifications and work
that still needs evidence. The [implementation prompts](../architecture/unified-redesign-2026-11-10/data-integrity-remediation.md)
are proposals for separate owner authorization.

## Release and operating state

| Capability | Verified state and remaining work |
|---|---|
| #268 identity code | Merged at `0c3d2bb` at 04:33 UTC. Recorded release verification includes a pre-release restore, migration rehearsal, service readiness and the Dobrudzha–Etar 2–2 representative. [PR #268](https://github.com/sir-radar/match-forge/pull/268), [release evidence](global-identity-recovery-release-2026-11-16.json). |
| #269 release documentation | Merged at `4db7009` at 06:48 UTC. GitHub showed seven successful checks and an empty submitted review list with `REVIEW_REQUIRED`. The operating actions have separate owner decisions. [PR #269](https://github.com/sir-radar/match-forge/pull/269), [apply authorization](owner-decision-authorize-global-identity-discovery-apply-and-contextual-backfill-2026-11-16.json). |
| Operating checkout | Clean `main` and GitHub `main` both at `f6b1db34` during acquisition. GitHub returned no open PRs at acquisition. #270 P05 and #271 release documentation followed #269. Local worktrees cover P03–P06, PitchAPI scheduling, identity admissions, settlement and storage. The P06 local task tracker is a separate initiative. |
| Operating migrations | Read-only PostgreSQL 18.6 query confirmed `202611190100`, `202611190200` and `202611190300` applied. The migration ledger and release evidence agree. |
| Operating services | Go listened on port 8080 and returned ready. Next.js listened on 3000. PostgreSQL and Redis containers were running. A later lane check found active FotMob and result recovery runs with worker IDs and heartbeats five and seven seconds old, respectively. A dev checkout and readiness probe establish availability, while the executable's exact commit and match-day latency need separate evidence. |
| P02/P09 | Recovery candidates and dated history decisions exist. The [P09-01 plan](../architecture/unified-redesign-2026-11-10/p09-01-historical-completeness-plan.md) keeps score basis, duplicate identity and league-season coverage separate. A recovery-candidate count is narrower than the eligible historical corpus. |
| P03/P04 | Affected dependency enqueue and committed event delivery are recorded as applied. P03 fairness and P04 latency still have match-day monitoring gaps. Workers use PostgreSQL work and leases. PitchAPI ordinary sync and the separate LIVE polling gate have different operating status. |
| P05/P06 | P05 is deployed per the operating record, with a 94-minute outage of unresolved cause and a stale development bundle cleared during the recorded restart. P06 Admin SSR and PitchAPI live scheduling are separate gates. [P05 operating evidence](p05-operating-release-2026-11-16.json), [project status](../project-status.json). |
| Authority | Current request authorizes investigation and isolated experiments. Existing release, discovery and backfill decisions describe completed bounded actions. Further deployment, migration, identity apply, provider activation and operating data changes each require the relevant owner decision. |

During the audit, [#272](https://github.com/sir-radar/match-forge/pull/272)
opened for API request cancellation and [#273](https://github.com/sir-radar/match-forge/pull/273)
opened for standalone PitchAPI live scheduling. The parallel
[provider-capability PR #275](https://github.com/sir-radar/match-forge/pull/275)
shares the recovery baseline, provider coverage and Admin proposals.
It reports a separate scope-aware census and provider sample.
Review these changes together before working on matching areas. The audit
branch is still based on `f6b1db34`.

## PR #269 integrity

Saved before/after tables agree with the following recorded figures. The
historic census classifies by its first failing predicate and uses a 30-day
recent slice anchored at each run. It screens for a trusted competition by
native ID alone, so it cannot validate today's scoped competition resolver.
Its full first statement timed out after 120 seconds on the operating database
inside effective fixture/team lookup. The fresh census uses independent
definitions.

| Stored measure | FotMob | PitchAPI |
|---|---:|---:|
| Recent competition-first blockers | 4,282 → 596 | 1,683 → 244 |
| Older competition-first blockers | 365 → 113 | 259 → 35 |
| Recent team-first blockers | 432 → 1,566 | 264 → 660 |
| Older team-first blockers | 710 → 710 | 151 → 205 |
| Competition admissions confirmed in ledger | 270 | 55 |
| Team admissions confirmed in ledger | 1,387 | 678 |
| Untrusted mappings closed per apply logs | 1,204 | 533 |
| Native replay counted linked per apply logs | 6,131 | 1,662 |
| History guard errors, apply session only | 57 | 40 |
| Candidate-fixture foreign-key errors, apply session only | 2 | 4 |

API-Football-only overdue verified fixtures in the saved three-hour,
non-postponed census fell from 865 to 796. A fresh four-hour operational
candidate view also contains 796 API-Football-only verified scheduled/live
fixtures (763 scheduled, 33 live), plus 271 postponed fixtures when included.
Equality of two aggregate counts does not establish equality of the member
sets. The operating validity windows confirm 1,204 FotMob closures (155 competition,
1,049 team) and 533 PitchAPI closures (27 competition, 506 team). A looser
05:51:00 cutoff picks up 77 additional FotMob closure/replacement pairs, which
illustrates why comparisons must use the exact apply window. Pre-apply trust
and semantic crosswalk correctness are separate checks. All 1,737
replacement pairs are active and pass the current trust predicate. All
1,737 prior mappings were present, active and untrusted in the restored
pre-apply snapshot. Provider and original canonical IDs agreed. This
establishes closure policy conformance. Independent football identity review
of every replacement remains outstanding.

The operating ledger independently returned zero native mapping closures in
the apply window. Comparing active native keys in the restored backup and
the later operating snapshot found zero missing or retargeted keys in
either provider. FotMob rose from 85,559 to 87,946 active keys, gaining
2,387 on distinct verified fixture IDs. PitchAPI rose from 1,826 to 2,822,
gaining 996 keys on 995 distinct verified fixture IDs. That interval
includes scheduled worker activity and measures net bindings. The apply
counter counts non-null resolver returns, which may include a retained or
existing association. It cannot be equated with net additions, new scores
or newly qualified history.
The saved second round reports zero ADMIT decisions. A fresh PitchAPI plan
reproduced that result (nine competition reviews and one rejection, 717 team
confirmations, 176 reviews and 46 rejections). The fresh FotMob plan hit a
120-second limit in the effective fixture/team lookup. The 1,557 and 644 rehearsal
figures and the later 1,566 and 660 are native case counts across different
runs, distinct from mapping rows. A competition admission can expose a team
blocker previously hidden by first-failure reporting. The saved tables establish
a change in classification counts. They cannot separate reclassification,
new arrivals and regression without joining the native keys. See the
[recorded apply](global-identity-discovery-apply-and-backfill-2026-11-16.json)
and [fixed rehearsal](global-identity-recovery-phase3-4-rehearsal-2026-11-16.json).

### Refusals and missing foreign-key parent

PostgreSQL emitted 57 history guard errors for the FotMob apply session and 40
for the PitchAPI session. Counting those sessions matters because scheduled
workers also emitted guard errors during the window. Add the two and four FK
errors for **103 total apply refusal events**. The log excerpt identifies the
guard and insert, and the apply summary groups error strings. Neither summary
provides all refused native keys. The number of distinct history-refused
natives needs replay or a retained parameter-level trace. The
[effective guard](../../infrastructure/migrations/202610140700_history_alias_qualification.sql)
blocks a different fixture at the same kickoff when either team overlaps
and the existing fixture has no active `DUPLICATE_RESOLVED` entry pointing
at the new representative. It detects an identity conflict before inserting
history. Additional evidence is required to classify a match as a duplicate.

All six FK events named
`product_provider_mapping_decisions_candidate_fixture_id_fkey`. Two candidate
IDs appeared in both sessions and the other two only in PitchAPI. All four are
absent from `product_fixtures` and present in exact, eligible history according
to `product_eligible_fixture_history_at`. The alternative source-snapshot FK was
not implicated in these six log entries.

In
[`OperationalIdentity._resolve_fixture`](../../python/football/src/football/product/operational_identity.py),
the trusted-ID query can choose a history-only fixture. If an existing direct
binding points elsewhere, the resolver calls `_resolve_conflicting_candidate`
before `_materialize_history_fixture`. When retained-member reconciliation
cannot establish an approved duplicate, that branch passes the history-only
UUID to `_record_mapping_decision` as a contradictory candidate. The
[constraint](../../infrastructure/migrations/202610090500_operational_provider_reconciliation.sql)
requires a real `product_fixtures` parent. The name-based
`_reconcile_exact_fixture` calls materialization first and must also check what
happens when the insert selects no eligible row. The direct conflict branch is
the leading code path to reproduce. The log identifies the failed insert and
constraint, with no Python stack or native ID for each of the six events.
`reevaluate_affected` runs each replay in its own transaction and logs the
truncated first line. It cannot supply row-level diagnostics for attribution.
The [disposable FK reproducer](../../scripts/identity/reproduce-history-only-candidate-fk.sql)
reproduced SQLSTATE 23503 on each of the four candidate IDs, using real
eligible history and a valid source snapshot in the restored copy. It
verifies the database failure and rolls back. It does not replay each
provider-native Python call or reconstruct the concurrent event ordering.

Do not create an operational fixture solely to record an unresolved conflict.
A repair can record a nullable FK and retain the history candidate's ID and
provenance in the existing structured evidence, if the Resolution Center and
mapping review consumers demonstrably preserve that diagnostic. Where
materialization is part of an otherwise authorized association, require the
parent to exist in the same transaction before persisting the reference.
Test both branches, a missing source snapshot, a valid FK, retry and a binding
race. Preserve the existing history guard and publication fence.

### Backup

`.local/gir-apply/before-apply.dump` is 4,148,063,051 bytes.
`shasum -a 256 -c .local/gir-apply/dump.sha256` passed. PostgreSQL 18.6 reads it
as custom archive 1.16 with gzip. Its TOC header says 1,667 entries. The listing was 1,678 lines including
header and formatting, which accounts for the earlier count.
The host PostgreSQL 14.3 tool cannot read that archive version.
A full `pg_restore --exit-on-error --no-owner --no-privileges` into isolated
PostgreSQL 18.6 exited successfully with an empty error log. Post-restore
checks found all three identity migrations, 309,522 product fixtures, 540,351 history rows, 265,067 provider
fixture observations, 570,072 native mapping rows, 98,720 source snapshots,
zero discovery crosswalks and zero observations missing their source
snapshot parent. The restored data also contained 408,914 resource
observations and 644,348 read reports. Both mapping-decision foreign keys
were present. The schema contained 168 tables, 22 views and 350 user
triggers. Two unvalidated `CHECK` constraints concern
competition rules on baseline forecasts and Sprint 2 evaluation runs.
These counts describe the pre-apply snapshot, not current operating state.
The archive was mounted read-only and the container had no network or
operating database connection. Use an unused container name and the
operating checkout's read-only evidence path when reproducing.

```sh
docker run --rm -d --name "$audit_container" --network none \
  -e POSTGRES_HOST_AUTH_METHOD=trust \
  --mount "type=bind,src=$operating_checkout/.local/gir-apply,dst=/evidence,readonly" \
  postgres:18.6-bookworm
# Continue after pg_isready -h localhost reports ready inside the container.
docker exec "$audit_container" createdb -U postgres gir_audit
docker exec "$audit_container" pg_restore --exit-on-error --no-owner --no-privileges \
  -j 4 -U postgres -d gir_audit /evidence/before-apply.dump
docker exec -i "$audit_container" psql -Xw -U postgres -d gir_audit \
  < scripts/identity/reproduce-history-only-candidate-fk.sql
```

The logical rehearsal skips original ownership and ACLs.
The configured storage policy monitors the checkout's `.local` root and names
other managed cleanup paths. There is no listed disposable-root cleanup rule
for `gir-apply` and no explicit path protection for that directory in the
inspected policy. Preserve the source dump and register explicit protection
through the existing storage procedure before relying on future cleanup policy.

## Global retained-data census

The aggregate SQL snapshot began at 11:34:49 UTC. CLI runs use separate
read-only PostgreSQL snapshots close to that time. They establish a current
baseline. A before/after remedy simulation must use one frozen source and an
identical audit clock in both arms.

| Provider | Latest native observations | No active native binding | Latest observation has no fixture ID | Of those, retained final score |
|---|---:|---:|---:|---:|
| API-Football | 1,873 | 0 | 0 | 0 |
| FotMob | 92,524 | 4,578 | 9,204 | 8,963 |
| OpenFootball | 24 | 0 | 0 | 0 |
| PitchAPI | 3,882 | 1,060 | 1,306 | 1,154 |

These counts cover every date in the operational observation table (FotMob
kickoff range 2010–2027, PitchAPI 2025–2026), including future fixtures. Bulk
import and historical datasets have different stores. None of these four
providers had multiple active bindings for the same native key in this join.
Multiple distinct native keys on one fixture can be valid. The difference
between observation and binding counts requires a consistency check, including
older unlinked observations, provisional fixtures, legitimate representative
changes and publication timing. Final observations with a null fixture are
raw reports and may overlap by match or fail qualification.

Existing `result-recovery-audit --all-reasons` returned 2,392 distinct
candidate fixtures, including 828 provisional and 1,564 verified. It found
1,434 overdue unfinished (1,005 scheduled, 66 live and 363 postponed) and 958
finished (642 unknown score basis and 316 unqualified history). It reports
2,385 as served. These are operational recovery candidates after the existing
identity-resolution exclusion. They exclude other finished score bases,
resolved members and records outside the view's policy.

| First path in existing audit | Fixtures | Decision before recovery |
|---|---:|---|
| Provider window expired | 990 | Check alternate retained sources and actual scope access before classifying unavailable. |
| Retained final basis unknown | 533 | Review native period and raw score basis. Never infer regulation scores from a final score alone. |
| Postponed | 363 | Confirm later schedule or an independently verified result. Elapsed time cannot decide status. |
| Similar finished twin | 213 | Prove equivalence with trusted IDs, category, scope, season and schedule. Same teams or names alone are insufficient. |
| Identity not verified | 99 | Resolve provider, team and competition proof. |
| Automatic recovery active | 82 | Audit due work, freshness, attempts, source restrictions and real outcomes. |
| Retained final identity blocked | 54 | Review identity before offering retained evidence. |
| Alternate provider evidence | 36 | Check binding, geography/scope, agreement and score basis. |
| Retained final kickoff moved | 15 | Compare provider-native continuity with nearby repeat meetings. |
| No recovery route | 5 | Determine whether coverage, access or integration is absent. |
| Retained final replayable | 2 | Both have prior qualification failure. Trace and rehearse before counting recovered scores. |

For the 796 verified non-postponed API-Football-only candidates, the primary
paths are 704 expired windows, 71 automatic recovery active, 19 alternate
provider candidates and two similar finished twins. Independent recovery
states recorded 721 outside-window and 75 live-reserve deferrals, which
overlap these primary paths. None had a retained final report in the audit.
Only two had a latest own operational observation, so absence from this
store leaves bulk history and other permitted retained sources to check.
Include the 271 postponed cases separately. None of the 19 alternatives
or two twins is an evidenced score recovery at this stage.

The two retained-replay candidates are Sutton Utd–Boreham Wood (FotMob
`5906501`, retained 0–2) and San Antonio–New Mexico United (FotMob
`5110011`, retained 1–0). The latter has an identity refusal in the details of
a `QUALIFICATION_FAILED` state. A focused follow-up query found both canonical
scores already agree with the retained finals and both have `UNKNOWN` basis,
no history row and no recorded score conflict.
[`_apply_finished_result`](../../python/football/src/football/product/operational_store.py)
allows an agreeing regulation score to upgrade `UNKNOWN` after fixture
resolution. Trace that path for Sutton and isolate the prior identity refusal
for San Antonio before proposing a replay or score-basis change.
The audit's `_retained_path` tests the
`IDENTITY_UNRESOLVED` outcome itself, so this independent blocker is invisible
to its primary label. The 84 automatic and 318 identity-review-with-evidence
counts from the tool are queueing classifications. No newly recovered score,
qualified history row, approved identity or actual forecast follows by counting
them. The earlier fixed rehearsal measured changes of 3,409 in active match
mappings, 67 in finished fixtures and 277 in history rows, with zero change
in fixture count. Those are measured effects of the earlier code on its own
snapshot, not a forecast for this programme. Put qualification detail beside the first failing predicate and de-duplicate
by effective fixture across native IDs, providers and initiatives.

For live scores, verify explicit `1H`, `HT`, `2H`, FT and the associated
period scores against the native resource and its timestamp. A provider binding
or a resource labeled available is insufficient. Keep football status separate
from `stale_after`, cache expiry, last fetch and provider update time. Trace
fixture observations to canonical status, the scheduled lane and lease, P04
committed event offsets and the Go and Next.js projections. The current reports SSE stream emitted a ready event. The root and three P05
Admin routes returned HTTP 200 status headers, with two Admin response bodies
incomplete at the 10-second cap. This does not establish browser hydration,
match-day per-transition latency. A separate request returned the verified
Dobrudzha–Etar 2–2 final through the Go live endpoint, agreeing with the database.
In a repeat localhost-only Chromium smoke check after the restore, Fixtures,
Live Sync and Market Readiness rendered visible headings with HTTP 200, no
error banners and no page errors. Data Sync still exceeded the 25-second
navigation limit. The smoke check establishes basic page availability for
the completed routes. The Data Sync timeout and match-day parity require
further verification.

## Scope, identity and provider coverage

Use the existing [provider access register](../source-acquisition.md#provider-wide-execution-and-access-register)
for terms, adapters and acquisition restrictions. Current account access must
come from retained entitlement/headers or separately authorized access
verification. Every opportunity needs an intersection of native competition,
season, resource, date window, retained rights and independently resolvable
fixture identity.

| Source | Operating evidence and realistic next check |
|---|---|
| API-Football | Daily budget ledger showed 80 used and 20 remaining on 16 November at snapshot time, with several preceding dates recording about 100 used. Configured daily floor 20, recovery reserve 50, one-day recovery window and history season cap 2024. This is consistent with the advertised free limit, and does not prove subscription or endpoint entitlement. Measure actual yield by native date request and compare expiry-aware and current P03 priorities on frozen queues. [Official quota and coverage](https://www.api-football.com/documentation-v3), [pricing](https://www.api-football.com/pricing/). |
| FotMob | Enabled and observed in sync history. From retained operational resource rows, 8,272 native IDs have available match details, 8,261 events and 5,475 lineups. Their rows carry 3,706, 3,695 and 2,516 distinct observed fixture IDs respectively. Coverage is partial and resource-specific. Check trusted candidate scope and independent evidence before replay. Check the existing terms decision before any acquisition expansion. [FotMob terms](https://www.fotmob.com/tos.txt). |
| PitchAPI | Enabled for ordinary sync. Dedicated live polling remains separately gated. PitchAPI advertises free access, with fair-use throttling and a native catalogue by season. Available details span 2,624 retained natives and 992 observed fixture IDs. Unknown basis dominates many finished provisional cases. Compare raw result, events and period resources, including the Belgrano–Barracas Central dual-native invariant. [PitchAPI reference](https://pitchapi.dev/). |
| football-data.org | Token configured and history fallback present. No rows in the operational fixture observation census under this code. Existing bindings occur on overdue fixtures. Join crosswalk and actual subscription scope before estimating marginal results. Public free plan advertises 12 competitions, delayed scores and 10 calls/minute. [Coverage](https://www.football-data.org/coverage), [pricing](https://www.football-data.org/pricing). |
| Football-Data.co.uk | Bounded retained CSV/ZIP and bulk import. Full-time, half-time and statistics vary by competition and season. Batch historical candidate, with independent verification and retained-use rules. [Catalogue and usage](https://football-data.co.uk/data.php). |
| OpenFootball | Bulk result importer and pinned sources, in addition to the small operational observation cohort. Match and date coverage varies. Join qualified retained season files before any new request. [OpenFootball data](https://github.com/openfootball/football.json). |
| StatsBomb Open Data | Selected seasons with events and lineups. Check pinned archive, version and licence. No deduction of operating live coverage or model eligibility. [Open Data](https://github.com/statsbomb/open-data). |
| ESPN, Flashscore, Soccerway, Understat, WhoScored | Registered beyond the four observed operational codes. Inspect retained manifests, league/season and resource decisions separately. Experimental or research sources require the existing rights, provenance and eligibility checks; Flashscore and Soccerway together do not establish independent corroboration. |
| Sportmonks, TotalCorner and internal provider codes | Sportmonks credentials relate to external predictions subject to config, not a verified operating results entitlement. TotalCorner is a documented candidate. The provider table also contains 30 opaque/internal codes, including Sprint 2 entries. Map those to stored source provenance before treating them as distinct vendor coverage. |

The parallel [provider report at its reviewed head](https://github.com/sir-radar/match-forge/blob/de7a442dee8e10dd1cf097b5b72fea4126ce353f/docs/architecture/unified-redesign-2026-11-10/provider-capability-and-recovery.md)
covers 17 providers and reports a bounded 15 November sample. Both configured
alternative API accounts returned zero equivalents for 79 overdue fixtures on
that day. A different day's positive controls produced 34 football-data.org
finals and six Sportmonks finals. The same report identifies ADO Den Haag's
retained final as an identity lead and records Norwich and Omarska as
independent-source candidates. Treat these as reported cross-checks from
#275. This worktree made no football data API requests and published no
new results. Neither sample proves season-wide access.

The operating `provider_resource_coverage` table returned zero rows at the
snapshot. This registry cannot currently substantiate league/season resource
coverage from report counts. Use retained inputs and validated snapshots,
including regulation/extra-time/shootout distinctions, before estimating incremental recoveries. The separate acquisition
ledger shows 578 pending FotMob competition-season scopes, 332 failed, nine
deferred and two succeeded. The failures include 236 `BLOCKED_IDENTITY` and
94 `COMPLETED_WITH_ERRORS`, with stored snapshots for all 332. PitchAPI shows
288 pending, 11 deferred, three failed with `COMPLETED_WITH_ERRORS`, and one
running. All 20 deferred scopes report live sync priority. The legacy API-Football
attempt ledger has 382 stored, 202 unavailable and 54 empty competition-season
keys. These counts are acquisition stages. They do not prove rights, resource
availability, canonical publication or freshness.

The operating table holds three verified scoped targets for FotMob `8947`
(Northern, Southern Central and Southern South), two for `8944` (National
League North and South) and three for `147` (Serie C groups A, B and C).
The correct runtime scope is determined by
`competition_identity.competition_scope`. The
[`history_coverage`](../../python/football/src/football/product/history_coverage.py)
report groups observations and season states by provider/native competition
ID and joins that key back to each active competition mapping. For shared
IDs it can copy the same native-level counts and first-blocker inputs onto
several different canonical rows. Keep native inventory totals and
independently attributed canonical scope counts distinct. Check category,
season, subdivision and stage in each consumer. Preserve three matches and two opponent
pairings for the current evidence route. Score alternatives only when a trusted
crosswalk or independent official records can support the same identity, and
validate women's, youth, reserve, regional and transliteration negatives.
Recompare possible stale or duplicate bindings against trusted schedule
revisions and repeat fixtures. Both PitchAPI native IDs `m_0HOqV8` and `m_2fHnYt` for
Belgrano–Barracas still point to one verified 2–2 finish in the operating
database. Retain this invariant. An accepted duplicate
uses the existing `DUPLICATE_RESOLVED` decision and one representative in
history and reports.

### Repeated decisions and storage

In one bounded 24-hour insertion sample, 40,859 of 46,404 FotMob decisions
and 215 of 1,743 PitchAPI decisions repeated the prior disposition,
candidate and evidence for the same native and reason within the sample.
The first occurrence per native/reason has no earlier comparator in this
query. This window and comparison do not reproduce the previous 97% of
81,177. PostgreSQL estimated 3,259,491 decision rows and measured
2,845,097,984 bytes including indexes and TOAST. A whole-table distinct
JSON payload aggregation exceeded the 120-second query limit. Repeated
payloads may carry distinct source lineage, and the earlier audit showed
that high-volume reasons can alternate in one pass. Measure query plans,
and compare effective latest decisions and provenance before any write
deduplication. The audit establishes no WAL or lock reduction estimate.

## History, forecasts and external predictions

The product fixture census found a corresponding `matches` registration
for each of 309,522 rows. Among 242,560 verified finished fixtures, 219,187
lack a full recorded season date range, 2,341 fall outside their recorded
UTC date range and 118,938 have no round label. Missing dates and round
labels need competition-specific interpretation. These counts flag review
cohorts and do not establish wrong seasons or incomplete fixtures.

Future effective fixture state contained 2,341 verified and forecast-available,
93 verified lacking sufficient history, five verified with incomplete sources,
and 3,511 provisional with incomplete sources. Those are availability labels,
not proof of artifact or forecast creation. Recompute only future eligibility
through existing point-in-time history and affected-only forecast work. A
recovered historical row must be qualified at its actual knowledge time.
Check last-five and last-ten, home/away, official/friendly and non-played policy,
newest-first ordering, duplicate-safe H2H, and stage/season coverage in P09.
Historical forecasts, labels attached to prior cutoffs and published model
artifacts require immutability controls.

A fresh read-only External V3 audit on 1,740 retained predictions reproduced
1,330 contextual matches (1,272 verified fixtures and 58 provisional), 238
review cases, 76 unmatched, 96 verified associations, 90/90 agreement where
policy matched, six reference abstentions and zero detected incorrect matches
across 288 generated controls. Review reasons include 104 multiple candidates,
79 opponent unconfirmed, 22 weak corroboration, 11 competition mismatch, nine
date offsets, six source conflicts, six unresolved canonical identities and one
reschedule. Among unmatched, 57 lack a corresponding fixture and 19 have only
one team. The tool's 37 newly settleable candidates require the real settlement
selector and score-basis/market check before any batch. The saved #269 backfill
processed 1,363 records and newly settled two. These are different measures.
Current persisted V1/V2 decisions coexist with V3, and 11 V1 records had no
result or a pending result in the NOT_APPLICABLE date group (four missing and
seven pending).
Use the stored docket directly for any follow-up, including the 18 open V1
verified-date rows (three missing and 15 pending). P03's
[`expand_external_context_pending_days`](../../infrastructure/migrations/202611170200_affected_only_dependency_enqueue.sql)
only queues effective statuses other than `MATCHED`, even when a V1/V2
decision remains current. Native fixture-evidence changes have a separate
keyed trigger. Rehearse an admission that changes only trust, a legacy
already-matched open prediction and a newly qualified score through each
applicable trigger and worker lease. Preserve settled and void decisions.
Include different category, same-day double-header, date-only and conflict
controls.

## Reproduction and limits

Run from the audited revision with the existing configured DSN furnished by
the operator. Keep per-record outputs outside Git. Do not run discovery with
`--apply` or invoke the recovery worker to obtain a measurement.

```sh
psql "$DATABASE_URL" -Xw -P pager=off -f scripts/identity/global-data-integrity-census.sql
export PGOPTIONS='-c default_transaction_read_only=on -c default_transaction_isolation=repeatable\ read -c statement_timeout=120000 -c lock_timeout=2000'
uv run --locked python -m football.product.cli result-recovery-audit --all-reasons --output .local/tmp/recovery.json
uv run --locked python -m football.product.cli external-match-audit --output .local/tmp/external-audit.json
uv run --locked python -m football.product.cli identity-discovery --provider fotmob --output .local/tmp/fotmob-plan.json
uv run --locked python -m football.product.cli identity-discovery --provider pitchapi --output .local/tmp/pitchapi-plan.json
```

For the backup comparison, export each provider/match key, bound fixture,
mapping ID and validity start from active `match_provider_mappings` joined
to `providers` and `product_fixtures`. Compare key sets and fixture IDs
between the pre-apply restore and the operating snapshot. For the 1,737
closed competitions and teams, join by mapping ID to the restored mapping
table and evaluate `product_mapping_trusted` against both the raw and
effective target. Keep UTC window predicates from the census.

See the existing [provider-link census](../../scripts/identity/provider-link-census.sql),
[identity backlog](../../python/football/src/football/product/identity_backlog.py),
[P09 plan](../architecture/unified-redesign-2026-11-10/p09-01-historical-completeness-plan.md)
and [earlier global investigation](global-identity-recovery-investigation-2026-11-16.md)
for legacy definitions and per-record investigation commands. Read current
mapping state and old trust in separate datasets. Compare stable IDs and record
episode timestamps in UTC. When tracing a fixture, preserve every independent
blocker from acquisition, access, native identity, competition/team/season,
representative, qualification, publication, recovery and delivery. For every
candidate store the evidence reference, subsystem, next action and expected
disposition. Stop at the earliest unverified dependency while recording other
known failures.

The read-only audit establishes measured cohorts and the FK failure class.
Items still requiring evidence include each historical guard refusal and stale
link's classification, per-native application-level replay of the six FK
events, independent semantic validation of replacement identities, global
competition-season-resource entitlement joins, an expiry-priority simulation,
measured match-day lifecycle and browser parity, and frozen before/after
remediation yields. These gaps remain open in the implementation prompts.
