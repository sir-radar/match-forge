# Provider capability, competition identity and result recovery

16 November 2026. Investigation and proposed follow-up for P03/P05 and P08/P09.
Research baseline `f6b1db34` on `main`. Each follow-up needs its applicable
release, identity or spending decision. This investigation used read-only
database sessions and bounded lookups with existing credentials.

## Decision summary

1. Recover retained evidence first. The product audit found **318 fixtures
   with evidence for identity review** and **2 candidates classified for direct replay**. Both carry previous
   qualification failures. Check those refusals before retrying.
2. Preserve the existing API-Football route and test its date prioritization.
   The old census still counts **796 verified overdue fixtures mapped solely
   to API-Football**. A day request covers multiple fixtures, but older days
   expire out of the current window.
3. Qualify existing sources before integrating another live feed. The current
   football-data.org and Sportmonks accounts returned **0 of 79** verified
   overdue fixtures on the sampled date. Existing PitchAPI live support is
   the first route to rehearse for freshness under the P03/P05 gates. This
   investigation established **zero newly publishable live fixtures** from
   additional providers.
4. Where the operational sources miss a competition, start with a narrow
   official club, league or federation pilot. On a four-fixture reference
   sample, public pages showed results or leads for all four, but source
   chronology, match identity, and access determine what can be admitted.
   Research the next paid option only after obtaining account-level coverage
   for the affected competitions.

## Current operating baseline

[PR #268](https://github.com/sir-radar/match-forge/pull/268) merged at
`0c3d2bb` (head `5963468c`, 23 commits) at 04:33 UTC. GitHub returned
`REVIEW_REQUIRED`, zero submitted reviews, and seven successful CI checks
for the merged PR. Related open work includes the API cancellation fix [PR #272](https://github.com/sir-radar/match-forge/pull/272) and the two follow-ups below.
[PR #269](https://github.com/sir-radar/match-forge/pull/269) records the
subsequent release and owner-approved discovery apply and External V3
backfill. Operating Goose history confirms `202611190100`,
`202611190200`, and `202611190300` applied at 04:50 UTC. The original
fixed-snapshot rehearsal linked 4,568 new natives, with zero disagreements
in 4,456 comparable finals, and resolved 33 of 41 stale-link cases. The
live apply reports 6,131 FotMob and 1,662 PitchAPI links in the evaluated
cohorts and no closed native bindings. These measurements used different
populations. The 97 history-identity guard refusals, six foreign-key refusals,
weekly discovery scheduling and match-day observation remain follow-ups.
[Investigation](../../evidence/global-identity-recovery-investigation-2026-11-16.md) ·
[Restored-copy rehearsal](../../evidence/global-identity-recovery-phase3-4-rehearsal-2026-11-16.json) ·
[Release](../../evidence/global-identity-recovery-release-2026-11-16.json) ·
[Operating apply](../../evidence/global-identity-discovery-apply-and-backfill-2026-11-16.json)

[PR #260](https://github.com/sir-radar/match-forge/pull/260) supplies P03
worker fairness and the unscheduled PitchAPI live snapshot client.
[PR #265](https://github.com/sir-radar/match-forge/pull/265) supplies the
transactional P04 event log and SSE. [PR #270](https://github.com/sir-radar/match-forge/pull/270)
and [PR #271](https://github.com/sir-radar/match-forge/pull/271) record the
P05 release and authorize the remaining P06-01, PitchAPI live and identity
gates under their recorded conditions. The existing PitchAPI lane
continues acquiring fixture and detail resources. During this investigation,
[PR #273](https://github.com/sir-radar/match-forge/pull/273) opened at
`4002acd7` with polling in the existing lane behind a default-off switch.
Its separate three-day sample reported 12 of 76 in-play fixtures with
verified PitchAPI bindings, and FotMob observed all 76 live. The PR proposes
a fallback and reports disposable integration tests. Its operating
rehearsal and incremental live yield remain unverified. Use that PR for
the scheduled client, budget, metrics and UI work.

The parallel integrity audit [PR #274](https://github.com/sir-radar/match-forge/pull/274)
at `75cb5d76` independently returned 2,392 recovery candidates and identified
four history-only fixture IDs behind the six foreign-key refusals. Reuse its
read-only SQL and planned repair for integrity work after review. Provider
qualification depends on those repairs only where they block the selected
cohort. Coordinate its lifecycle/recovery and Admin work before opening
implementation PRs. [P03 follow-up](p03-follow-up.md) ·
[P05 owner decision](../../evidence/owner-decision-authorize-p05-release-and-gates-2026-11-16.json)

Around 11:35 UTC, the prior 24 hours showed FotMob 188 succeeded, 17 failed,
14 cancelled and one running. PitchAPI had 331 succeeded, six failed, 12
cancelled and one running. Result recovery had 30 succeeded, two failed,
eight cancelled and one running. MVP/API-Football had one success. A single
FotMob history backfill succeeded. The local settings enable both operational
sources and set a two-minute operational interval, a 30-minute recovery
interval, a one-day API-Football recovery window, and a 50-request recovery
reserve. Scheduled history, context, injury and lineup jobs and Sportmonks
predictions are disabled in the inspected settings. A disabled lineup job
can coexist with lineups collected inside a provider's normal detail sync.
Current database counters showed API-Football 80 used, 20 available
(reserved for live), FotMob 2,154 and PitchAPI 17,539 requests on the UTC
day. Successful batches and row counts are evidence of operation. Provider
freshness and per-competition availability require their own measures.

## Provider inventory and capability matrix

Registered counts are validated source snapshots in the operating database
at 11:37 UTC. Qualification depends on the resource, scope and account.
A history row is a row attributed to that provider in
`product_team_match_history`. It is a measure of current use and does not
estimate uniqueness against all archived providers. A normalizer can expose
fields that its acquisition adapter does not collect on a schedule.
Policy and pricing were reviewed on 16 November. Only the endpoints called
in the bounded checks below establish current account responses.

| Provider and state | Acquisition, schedule and replay | Usable now and observed limits | Access, cost and decision |
| --- | --- | --- | --- |
| FotMob · `ACTIVE` | Operational calendar, league-season, and match detail, plus `FotmobSource` for other resources. `FOTMOB_SYNC` and recovery. 64,510 snapshots, 92,524 native fixture IDs, 88,685 history rows. | Calendar and in-play/final scores, clock/added time when present. Retained events, lineups, ratings, shots/xG, statistics and H2H. Native competition IDs can span divisions. Retain distinct period, extra-time and shootout facts only when observed. | Publicly visible app with automated/systematic use restricted by published terms. Continue the existing bounded operating route. Prove scoped identity and source freshness before adding load. [Terms](https://www.fotmob.com/tos.txt) |
| PitchAPI · `PARTIALLY_ACTIVE` | Configured operational fixture, season and detail client, `PitchApiSource`, `PITCHAPI_SYNC` and recovery. 33,364 snapshots, 3,882 native fixture IDs, 804 history rows. Dedicated per-match live endpoint implemented and unscheduled. | Retained events, lineups, ratings, shots/xG, statistics and H2H. The live route documents clock, running score, current XI and in-play stats, `fetched_at`, age and stale flag. Catalogue history advertised from 2021. Opaque native IDs, optional analytics. | Free key. Ordinary 429/Retry-After plus separate live limit of 60/minute/key and at least 10 seconds between calls per match. Use the existing P03 live qualification. [API reference](https://pitchapi.dev/) |
| API-Football · `ACTIVE` | Configured `ProductSync`, `HistorySyncWorker` and result recovery; MVP and recovery jobs observed. 747 snapshots, 1,873 fixture-observation native IDs and 118,900 history rows. | Native league, season, team and fixture IDs. Dated results and standings observed. Events, detailed score periods, lineups, injuries, player and statistical resources vary by season and coverage flags. Some rich resources tested on one fixture only. A live score path requires an individually qualified operating workflow. | Free account has 100/day and season/window limits. Preserve reserved live capacity and persistent quota. Prioritize already-bound and expiring dates. [Pricing and coverage](https://www.api-football.com/pricing) · [Rate limits](https://www.api-football.com/news/post/how-ratelimit-works) |
| football-data.org · `PARTIALLY_ACTIVE` | Configured `FootballDataOrgClient`, public normalizers and explicit season/competition history fallback, with no dedicated live lane. 167 snapshots, 5,416 history rows and 11 active competition crosswalk rows. | Official v4 fixture/team/competition IDs, statuses, half-time, regular, extra-time and penalty fields, `lastUpdated`. Paid detail can include goals/cards, squads, lineups and changes. The existing app uses a subset. In the probe, 34 finished control rows across seven competitions, zero rows on the gap date. | The observed 10/minute allowance is consistent with published free pricing. Free scores are delayed, the paid live add-on starts at €12/month, and history/detail entitlements vary. Attribution required. Keep endpoint-specific date semantics under test. The competition-scoped call behaved differently from the global endpoint. [v4 scores](https://docs.football-data.org/general/v4/overtime.html) · [Pricing](https://www.football-data.org/pricing) · [Terms](https://www.football-data.org/about) |
| Sportmonks · `CONFIGURED_NOT_SCHEDULED` | Existing probability benchmark only and its switch is off. Current token authenticated for match-day and in-play endpoints. Zero validated operating snapshots, no score ingestion adapter or match crosswalk. | Existing account returned six control finals, all from Danish Superliga or Scottish Premiership, and zero rows on gap day or in the single in-play response. Official paid plans offer distinct score periods, events, players, injuries, lineups, stats and optional xG. Read freshness from state and source data. | Token reported Football Free Plan and a 180/hour fixture window. Public paid plans and trials differ by selected leagues/add-ons. Keep as a two-league control. Require written account scope and a measured gap before any purchase or general adapter. [Free plan](https://www.sportmonks.com/football-api/free-plan/) · [Pricing](https://www.sportmonks.com/football-api/plans-pricing/) · [Rate limits](https://docs.sportmonks.com/v3/api/rate-limit) |
| ESPN · `EXPERIMENTAL` | `ESPNSource` scoreboard and summary, native normalizers. Three snapshots, three partial registrations, 120 artifacts. No scheduled score ingestion. | Retained fixtures and results, events, lineups, players and stats. One native final joined to a dated fixture in the retained sample. Clock, period and lower-tier coverage require per-resource proof. | Public consumer route and no established provider-authorized API for this use. Terms and feed stability limit unattended work. Keep retained research only until a usable route and cohort exist. [ESPN terms](https://support.espn.com/hc/en-us/articles/360035445091-Terms-of-Use) |
| Flashscore · `EXPERIMENTAL` | `FlashscoreSource` and normalizers for league, summary, events, statistics and lineups. Seven snapshots, six partial registrations, 1,183 artifacts. No scheduler. | 197 retained native finals in the measured subset. Site shows live/FT and competition-dependent clock, events, xG and lineups. Some fixtures receive finals only. Four retained team/date leads, zero with exact kickoff and agreeing competition key. | Public browsing and restricted automated extraction. High maintenance/permission cost for recurring use. Keep a reference and retained research role. [Terms](https://www.flashscore.com/terms-of-use/) · [Coverage FAQ](https://www.flashscore.com/faq/data/) |
| Soccerway · `EXPERIMENTAL` | `SoccerwaySource` subclasses `FlashscoreSource`; shared feeds/normalizers. Seven snapshots, six partial registrations, 1,183 artifacts. No scheduler. | 197 native finals and the same counts for team/date leads and stricter scope. Public fixture/results and rich data vary by competition. | Consumer terms restrict extraction. Livesport owns both brands, so count them as one source family in corroboration unless provenance demonstrates independent collection. Keep as retained research/reference. [Terms](https://www.soccerway.com/terms-of-use/) · [Ownership](https://livesportdigital.eu/soccerway) |
| WhoScored · `EXPERIMENTAL` | `WhoScoredSource` reads retained native region, tournament, season and stage selectors, and embedded fixture pages. One snapshot, one partial capability, 55 artifacts. No scheduler. | Eight retained finals and one exact kickoff/team/competition-name lead in the gap cohort. That final has unknown score basis. Retained team stats exist. Consumer ratings, event and player coverage do not establish a recurring fixture API. | This review's public web request returned 403. Preserve sample and native stage IDs. Replay for research only. [Provider site](https://www.whoscored.com/) |
| Understat · `EXPERIMENTAL` | Session-backed `UnderstatSource` results and shots. Two snapshots, three partial registrations, 2,361 artifacts. No scheduler. | 380 retained finals and shots with source-specific xG over a scoped historical sample. No exact ongoing score/clock, full event, lineup or injury route proved. Retained results had unknown score basis and no date/team overlap with this recovery cohort. | Public homepage returned a maintenance message. Do not turn this into a current access claim about other resources. Prefer existing retained xG for research with dataset and eligibility review. [Provider site](https://understat.com/) |
| Sofascore · `NORMALIZER_ONLY` | Retained event, incidents, statistics and lineup decoders. No acquisition adapter, configured recurring access or operating registration. | Public page confirms an exact women's cup gap and contains FT, HT and stoppage-time events. No authorized programmatic match feed tested. | Sofascore says it cannot share data as API endpoints under its data agreements. Public scores and partnership widgets do not confer feed access. Use as a human reference. [API FAQ](https://sofascore.helpscoutdocs.com/article/129-does-sofascore-offer-sports-data-api?lng=en) · [Terms](https://www.sofascore.com/terms-and-conditions) |
| FBref · `NORMALIZER_ONLY` | Archived match HTML decoder. No acquisition adapter, scheduled route or operating registration. | Public basic historical match, team and player records. The publisher removed its advanced third-party data in January 2026. Current xG availability cannot be inferred from the decoder. | Site terms and bot controls apply even if basic pages are visible. Retained permitted reference only. [Publisher update](https://www.sports-reference.com/blog/category/general/) · [Data use](https://www.sports-reference.com/data_use.html) |
| ClubElo · `NORMALIZER_ONLY` | Ratings archive decoder. No acquisition adapter, scheduled route or operating registration. | Historical club ratings can be a separate research input after licensing, native club identity and PIT qualification. No verified fixture/results/clock recovery route. | Public rating site, API path returned 403 to this review. Keep out of score selection. [Publisher](https://clubelo.com/Start) |
| StatsBomb Open Data · `HISTORICAL_ONLY` | Commit-pinned source adapter and canonical event ingestion. Eight validated snapshots. No scheduled score route or current product-history attribution. | Native competition, season, match and player IDs, historical events, lineups, xG and selected 360 files. Curated season and match coverage includes women's football. 360 is a separate normalization gate. | Research terms and attribution apply. Pin revisions and keep authorized datasets isolated. Highest-priority retained open source for event enrichment where scope matches. [Open repository and terms](https://github.com/hudl/open-data) |
| Football-Data.co.uk · `HISTORICAL_ONLY` | Bounded CSV/ZIP catalogue, importer and manifest bindings, manual/bulk lane. 67 of 68 snapshots validated and 236,900 history rows. | Historical FT/HT and selected shots, corners, fouls and cards, varying by column, season and competition. File league codes and names need trusted mapping. Odds and event-level semantics are separate. CSV refresh has no reliable live clock or lineup contract. | Free file downloads with published fair-use limits, including at most twice weekly for light automated personal use. 429 previously observed. Use retained archives and digests before fetching. The site's linked paid API is a separate service without a MatchForge route. [Data](https://football-data.co.uk/data.php) · [Fair use](https://football-data.co.uk/contact.php) |
| OpenFootball · `HISTORICAL_ONLY` | Commit-pinned mirror and bulk importer, no recurring live lane. One validated snapshot, 89,930 history rows and 24 operational-style fixture observations from retained history. | Public-domain fixtures/results in season files. Revisions can supply corrections. League/file scope and established identities are needed. No live clock, events, player or xG resource. | No API key and low periodic acquisition cost. Use retained files and pinned scoped refreshes. [Upstream](https://github.com/openfootball/football.json) |
| TotalCorner · `NOT_CONFIGURED` | Documented candidate only. No adapter, token, operating registration or scheduler. | Advertised native match/league routes, fixtures, live and historical results, half-time/FT stats including corners, shots and cards. No verified lineup, injuries, usable history admission or gap coverage. | VIP token, 30/minute enforced as five per ten seconds. Account timezone/language matter. Keep on hold until a date/competition sample and entitlement justify the cost. [API and access](https://www.totalcorner.com/page/api) |

Among the 42 registered provider rows, 12 are named football-data providers
above and 30 are generated `provider_*` repository registrations. The
generated group points to one `example/open-data` locator, has 33
`acquired` snapshots and zero validated snapshots, and has no identified
provider schedule or useful replay for this inquiry. External prediction
source registrations are Forebet (disabled, technically unavailable),
FreeSoccerTips (review required, missing adapter), Manual Import, MatchOutlook,
r2bet, Slybet and Tips1960. Those are pick ingress, not factual-score
sources. The external settlement and contextual association paths can
consume qualified results without elevating predictions to source evidence.

## Dataset-wide gap audit

The current recovery audit ran at **11:36:36 UTC** on the operating database
in one repeatable-read, read-only transaction. It used
`product_result_recovery_candidates` for all observed dates and all reasons,
including unqualified finals and postponed rows. Of 2,392 records, 2,385
were served, 1,564 verified and 828 provisional. There were 1,434 overdue
unfinished, 642 finished with unknown basis and 316 with unqualified history.
The audit found zero missing-score finals in this snapshot. Identity review
means a lead needing independent verification or an existing decision.

| First recovery path | Fixtures | What to do |
| --- | ---: | --- |
| `PROVIDER_WINDOW_EXPIRED` | 990 | Find a permitted alternative or primary evidence. The current route's date window is exhausted. |
| `RETAINED_FINAL_BASIS_UNKNOWN` | 533 | Qualify the score basis from the retained source or obtain more precise evidence. |
| `NOT_PLAYED_POSTPONED` | 363 | Wait for evidenced reschedule or terminal disposition. |
| `DUPLICATE_OF_FINISHED_FIXTURE` | 213 | Review the possible twin with the existing identity workflow. |
| `IDENTITY_NOT_VERIFIED` | 99 | Resolve trusted competition/team/fixture proof before replay. |
| `AUTOMATIC_RECOVERY_ACTIVE` | 82 | Let the existing route check when eligible. Includes rate-limited and pending work. |
| `RETAINED_FINAL_IDENTITY_BLOCKED` | 54 | Resolve the specific identity guard. |
| `ALTERNATE_PROVIDER_EVIDENCE` | 36 | Review unbound FotMob finals against competition and team crosswalks. |
| `RETAINED_FINAL_KICKOFF_MOVED` | 15 | Verify the fixture revision and nearby meetings before using the score. |
| `NO_RECOVERY_ROUTE` | 5 | Find an entitled acquisition route or submit verified evidence. |
| `RETAINED_FINAL_REPLAYABLE` | 2 | Check prior qualification refusals before triggering replay. |

These rows are mutually exclusive in the audit. The 318 evidence-backed
identity candidates comprise the 213 twin, 54 retained identity, 36 alternate
and 15 kickoff-move rows. Additional per-provider states can overlap that
classification. On these candidates, API-Football carried 1,420
`PROVIDER_UNAVAILABLE` and 89 rate-limited states. FotMob and PitchAPI
carried 18 identity refusals, 95 qualification failures, 50 not-yet-published
states and 55 not-returned states combined. Those are operational dispositions,
not evidence that a provider has a final ready to publish. A pending worker
with a bound fixture and no final is distinct from an unbound observation
or a provider fact that failed publication. Both rows classified for direct replay
already had a FotMob `QUALIFICATION_FAILED` disposition. One records a
failure to resolve one verified fixture. For the other, the audit state
contains the reported regulation score without a specific qualification
reason. Inspect that refusal before another attempt. The classification
alone does not establish a successfully recoverable result.

Using the audit's four-hour threshold and removing postponements leaves
**848 verified overdue**. This includes 704 outside the existing provider
window, 79 currently routed, five with no route and 60 retained-evidence
identity leads. Largest cohorts include Ghana Division One (51), Botswana
Premier League (32), English FA Women's Cup (31), international friendlies
(23), Dutch U21 Divisie 1 (21), Benin Championnat National (18) and Brazilian
Paraense U20 (17). Source names explicitly mark 115 women's and 113 youth
fixtures, with three overlapping. The 623 unmarked fixtures have unknown
category from this heuristic. Twenty have no registered season range; season
grouping uses the fixture's `matches.season_id`, not the competition's
current display label. Real season examples include Ghana Division One
2026-09-19 to 2027-05-22 (51) and Botswana Premier League
2026-08-28 to 2027-05-22 (32). These groups are candidates for pilot sampling,
not confirmed additions from another provider.

The two overdue sections of [PR #268's original census](../../../scripts/identity/provider-link-census.sql)
ran at **11:41:48 UTC** using its three-hour cutoff and verified nonterminal
fixture population. They returned **871 fixtures**: 796 API-Football only,
44 FotMob only, 18 football-data.org only, six without a confidence-1
binding, five API-Football plus FotMob, one API-Football plus FotMob and
PitchAPI, and one PitchAPI only. Of the 802 with active API-Football
bindings, 726 were unavailable and 76 rate-limited. The original query's
first section timed out at both 90 and 300 seconds inside
`product_fixture_team_at`. It also looked up competition mappings by
native ID alone and could choose a different division after the scoped
migration. The separate scope-aware census below avoids this lookup error.
The original **1,405** was a pre-apply estimate of fixtures with no
secondary observation, based on a separate name/time comparison. The current
796 is a mapping count over a changing population and cannot be subtracted
from 1,405 as an identity or recovery improvement.

A scope-aware read at **11:42:49 UTC** counted latest validated native
observations in the last 30 days with no canonical fixture ID. FotMob:
1,930 with a compatible trusted competition scope, 595 with no trusted
competition mapping, and 47 with a trusted mapping only for another
scope. PitchAPI: 730 compatible and 244 with no trusted mapping.
A compatible competition scope leaves team, season, fixture and score
checks pending. Of the 848 verified overdue audit fixtures, 46 had an
active FotMob or PitchAPI binding. For the other 802, the latest retained
records yielded 18 final and three nonfinal name/time leads. For 781,
this scan found no lead. It required the same UTC date, ordered normalized
teams, compatible competition markers and kickoff within two hours.
Aliases, unretained observations and native coverage outside those
criteria remain unknown. Fifteen of the 18 final leads were already in the
audit's alternate-evidence path. This measures observed gaps without
treating a text match as proof or claiming provider-wide absence.

### Existing evidence versus new source acquisition

The checksum comparison read 3,802 retained fixture, result, team and
competition artifacts from validated snapshots for the five experimental
adapters. Native result-to-fixture joins used the provider's own IDs.
The lead comparison used ordered team names and UTC date. The stricter
column also required exact kickoff and an equal shared competition name key.
Both pass types are diagnostic. The results in this retained subset all have
`UNKNOWN` score basis.

| Source | Dated native finals | Team/date leads among 2,392 | Also exact kickoff and competition key | Newly publishable results proved |
| --- | ---: | ---: | ---: | ---: |
| ESPN | 1 | 0 | 0 | 0 |
| Flashscore | 197 | 4 | 0 | 0 |
| Soccerway | 197 | 4 | 0 | 0 |
| Understat | 380 | 0 | 0 | 0 |
| WhoScored | 8 | 1 | 1 | 0 |

No retained product score observations from these five sources were found in
`product_provider_fixture_observations`. Their normalized evidence remains
available through its own immutable artifacts. Historical archives already
supply 326,830 qualified-history rows from Football-Data.co.uk and
OpenFootball combined. This census did not measure the counterfactual
incremental history of a new archive refresh or any richer data promotion.

### Bounded requests and public reference comparison

The two existing credentials were sent only to their documented API hosts
by headers. No API-Football, FotMob or PitchAPI quota was used for new
provider probes. Each probe used one HTTPS request, a 15-second timeout,
a 2 MB response limit, no redirect and no retry. Raw bytes were retained
privately under the investigation worktree's `.local/tmp/` with their
SHA-256 digest in the filename. The evidence below records UTC times, route
scope and results. No raw provider data or credentials are included in the PR.

| UTC on 16 November | Route and sample | Observed | SHA-256 |
| --- | --- | --- | --- |
| 11:37:50 | Sportmonks v3 `/football/fixtures/date/2026-11-15`, include participants, scores, state | HTTP 200, 0 fixtures | `3495721e131255242342cfffd5e9ab547737b52ac18c42d49eae031b75f12df0` |
| 11:37:51 | Sportmonks v3 `/football/livescores/inplay`, same includes | HTTP 200, empty. One observation with no measured latency or freshness. | `5962b919c3420dc1ae7ea8f78b2738e317b7e1fef2bac9dc21979f4fb44c2fa1` |
| 11:39:55 | football-data.org v4 `/matches`, 15 November UTC to exclusive 16 November | HTTP 200, 0 fixtures | `42cd239989538d7e396e6f21b6fd43ccdd940bdcf81735fe9c449fcdde5696de` |
| 11:39:57 | football-data.org v4 `/matches`, 8 November UTC to exclusive 9 November | HTTP 200, 34 finals across seven competitions, including five Premier League finals | `dcbbaeb4e88e48418dc195b107a145cb5ed6902c7200c8d34a536f26fc726518` |
| 11:39:59 | Sportmonks v3 `/football/fixtures/date/2026-11-08`, same includes | HTTP 200, six finals, league IDs 271 and 501; no further page | `630e3cf13577374fd49059eef17de30331bfbdb435d4d2ad7fef998a59109c86` |

The first football-data.org probe used equal start/end dates and returned an
empty collection at 11:37:48 UTC (SHA-256
`e4967f718c8ac1f7b8aff025fdb8d9772072cea59a2a12e068ca3a3c8799be82`).
The v4 documentation describes exclusive `dateTo`, so coverage totals use
the explicit one-day interval. The existing
[`FootballDataOrgClient.fixtures_for_date`](../../../python/football/src/football/product/football_data_org.py)
uses the competition-scoped route. That route returned the same five
Premier League finals for equal dates at 11:43:09 and for the one-day
interval at 11:43:10, with byte-identical SHA-256
`4bfdf0217b23b3d2d69100215ee627df593c6548ab23b7fec689b88798eb64bf`.
The control therefore found no client defect for this competition and day.
Test endpoint-specific date ranges before expanding coverage.
[v4 date filtering](https://docs.football-data.org/general/v4/)

On 15 November, the current cohort had 79 verified overdue fixtures after
postponements, 72 with active recovery, four with alternate retained evidence,
two outside the window and one possible twin. Each authenticated date feed
returned 0/79 for this cohort. The November 8 probes are positive controls
for account reachability and parsing. Of the 84 verified overdue fixtures
on 8 November, neither result set had an oriented normalized team-name
hit. This check does not count aliases that lack a verified crosswalk.
This experiment does not establish
season coverage or ongoing live reliability.

Four deliberately selected public comparisons span an English women's cup,
a Dutch women's league, a Slovak lower division, and a Bosnian lower
division. They are diagnostic examples within the 79, with a retained
identity positive control and an intentionally inconsistent reference.
Observed gains are confined to this sample. The public pages were read
as references without calling undocumented feeds. None was published.

| Fixture | Evidence and disposition |
| --- | --- |
| Norwich City W vs AFC Bournemouth W | Sofascore displayed 2–1, 0–1 HT, regulation stoppage-time goals and 12:00 UTC. The away club confirms the final and chronology, and the FA lists the round and kickoff. Existing active route had no retained final lead. A primary-source recovery candidate after evidence intake. [Sofascore](https://www.sofascore.com/football/match/norwich-city-lfc-bournemouth-women/PMYcsyIjd) · [Club](https://www.afcb.co.uk/news/2026/november/15/cherries-secure-spot-in-women-s-fa-cup-third-round/) · [FA](https://www.thefa.com/Competitions/Fixtures/Fixtures?competitionId=5&page=1) |
| ADO Den Haag W vs De Graafschap W | Club schedule confirms home side and local kickoff. A match report shows 0–2. FotMob native `5874517` already retains the 0–2 regulation final at the same UTC kickoff. Review the existing identity path before requesting another provider. Reject the reversed in-play reference. [Club schedule](https://adodenhaag.nl/nl/teams/ado-vrouwen/programma) · [Report](https://ado.headliner.nl/item/vrouwenvoetbal-verslag-en-foto-ado-dh-delft-onderspit-tegen-de-graafschap-adofans-10371) · [Reversed reference](https://www.sportscore.es/football/match/de-graafschap-vs-ado-den-haag-women/l7oqdehgwv73r51/) |
| Rača vs Veľké Ludince | Flashscore surface identifies the pairing and date. Betstudy shows a 1–1 final. Indexed pages disagree about kickoff time and may share upstream data. Hold for a federation record or verified schedule revision. [Flashscore](https://www.flashscore.co.za/match/soccer/raca-nTjh4HMO/velke-ludince-b5vINpaa/) · [Betstudy](https://www.betstudy.com/soccer-stats/result/raa-veke-ludince-19833562/) · [Schedule lead](https://stadiro.com/matches/slovakia/3-liga/2026-11-15/raca-v-velke-ludince/) |
| Omarska vs Romanija Pale | Home club and SportDC report a 5–1 final. SportScore displayed a 1–0 live state. Use the dated club final as the primary lead and preserve chronology so stale in-play cannot overwrite it. Verify competition, round and kickoff before admission. [Club](https://www.fkomarska.com/?m=20261115) · [SportDC](https://sportdc.net/game/597407-omarska-romanija) · [In-play reference](https://www.sportscore.es/football/match/fk-omarska-vs-romanija-pale/zp5rzghgnx25q82/) |

This yields one retained-identity lead, two confirmed club finals to take
through evidence intake and one unresolved kickoff lead. Zero API observations
or publishable score changes resulted from either new feed on that date.
Country, category and competition samples are too small to extrapolate. Use
a frozen cohort per source, record unknown or restricted cases in the
denominator, and measure time-sensitive live yield on an actual match day.

## Competition-aware resolution

Reuse [`competition_identity.py`](../../../python/football/src/football/product/competition_identity.py),
[`identity_evidence.py`](../../../python/football/src/football/product/identity_evidence.py),
the fixture resolver and the existing Resolution Center. Migration
[`202611190100`](../../../infrastructure/migrations/202611190100_scoped_competition_provider_mappings.sql)
stores the observation's normalized provider competition name in
`provider_competition_scope`. A time-valid empty scope handles a
one-to-one native ID. A time-valid nonempty scope must match the
observation's exact normalized provider label. Scoped and unscoped mappings
for one native ID cannot coexist over an overlapping period. Mapping history
keeps the scope. The broader `competition_name_key` proposes candidates
and should not be used as a scope or as identity proof.

| Operating example | Verified current scope rows |
| --- | --- |
| FotMob `147` | Serie C Groups A, B and C each have a scoped mapping. |
| FotMob `8944` | National League North and South each have a scoped mapping. |
| FotMob `8947` | Northern Premier, Southern Central and Southern South. Isthmian remains in review. |

The operating crosswalk contained 36 scoped FotMob rows across its active
mappings, and 11 native IDs pointing to multiple distinct competitions.
No other registered provider had active multicompetition IDs or scoped rows.
Within product fixture observations the multi-name screen found 65 of 493
FotMob native competition IDs with multiple normalized name keys, 0 of 75
PitchAPI, 0 of 103 API-Football, and 0 of 6 OpenFootball. Name-key changes
can indicate aliases or rebrands as well as actual reuse. For providers
without an equivalent operating observation set, stable source IDs and scope
remain unverified. Test archived catalogues for the same native ID, same
season, different country/group/category or contradictory trusted landings.
Document whether a true split exists before extending the approved scope.

1. **Discover.** Use native catalogues, season IDs and existing aliases first.
   Build candidate lists from country/region/confederation; gender, age and
   reserve category; tier, division and group; season, stage, round and format.
   Normalize translations, sponsor and naming changes for search. Preserve
   native scope strings and source snapshots. Unknown context stays unknown.
2. **Verify.** Require the explicit scoped competition mapping or the existing
   repeated, conflict-free discovery evidence and admission. Require trusted
   native team identities in correct home/away order. Confirm native match
   identity and compare the actual fixture season, stage, observed kickoff and
   identity history. Only use kickoff revisions through the existing
   provisional-copy reconciliation proof. If the same teams met twice nearby,
   bindings disagree, or season/stage is incompatible, hold both candidates.
3. **Apply.** Keep PR #268's affected-only, reviewed discovery apply.
   Missing scope under a known scoped ID may enter the provisional workflow
   and must never fall across to another group. A rebrand can create another
   exact scope for the same canonical competition if independently supported.
   If a provider truly reuses the same normalized label with no safe
   discriminator, propose an extension to the existing mapping and history
   constraint under a separate owner decision. No second competition registry.
4. **Review.** Hand unresolved cases to the Resolution Center with reason,
   native scope/season and provenance, candidate fixture IDs, category and
   time differences, and the actions to inspect, recheck or review. Keep
   canonical identity and qualified-history admission separate.

`Clubs CAF Champions League Women` and `CAF Women's Champions League`
can share a candidate name key. Inherit a trusted competition marker to
interpret `Mamelodi Sundowns` versus `Mamelodi Sundowns W`, then require
team and fixture evidence. A reserve marker must come from source metadata
or a verified name, because `Liga II` or `Serie B` may simply mean tier.
`National League North` cannot land in South, and a country or regional
mismatch defeats generic names like `FA Cup` or `Premier League`.
External V3 is a prediction association policy, so preserve its contextual
backfill and tested negatives without turning it into canonical admission.

## Live publication and automatic recovery

Run inside the existing P03 provider and recovery lanes. Discover resources
in existing clients and use `provider_history_scopes`, catalogue cache, the
shared work leases and persisted provider budgets. Resolve the competition
and fixture, retain the observation, then let the existing publication
and correction owners update verified factual state. Let affected-only
requalification and refresh update history, H2H, form, standings and
external settlement. The existing P04 committed event is the sole delivery
path from the transaction to SSE and browser refresh.

Select a source by competition, season, resource, actual entitlement,
verified fixture link and freshness. A final-result route can be useful
with delayed or unavailable live data. A catalogue can help discovery
without supplying a complete season. An in-play observation missing its
clock can still supply a verified running score. Preserve current score
basis, provenance and provider clock, including the original `fetched_at`
when a response reports stale data. Distinguish in-play, half-time,
interruption, postponed, awarded, regulation, extra time and penalties.
Never use missing goals as zero, elapsed time as a final, or an inferred
score basis as qualified history. Prefer an intact verified result to stale,
out-of-order or conflicting data. Reconcile credible conflicts using the
existing result-conflict records.

Detect stale/missing scores from the in-play freshness window and recovery
candidate view. Check identity, last acquisition attempt, entitlement,
cooldown, source status, retained evidence and publication/requalification
state in that order as applicable. Replay verified retained evidence first.
For new requests, check the exact historical scope and account window.
Batch by date where supported, then schedule an entitled fallback from the
existing registry checks. Do not acquire again over a pending lease or when
an unchanged rejection requires new evidence. Maintain source timing and
audit history when a correction causes a dependent recalculation.
Historical cutoffs stay explicit and immutable forecasts remain sealed.

- Fit the existing API-Football one-request-per-date path to its date
  window, persistent quota and reservations. In an isolated replay, compare
  current oldest/newest selection to eligible fixtures per date, preserving
  the oldest-work share. Respect the 20-request live reserve and separate
  50-request recovery reserve as configured. Provider denials are observations
  with an expiry, with 429 handled through `Retry-After` and persistent budget.
- For PitchAPI, use the implementation in PR #273 for the approved experiment with a bounded set of
  already verified bindings, use its existing per-key budget and per-fixture
  time floor, and run within `PITCHAPI_SYNC`. At the documented ten-second
  floor, ten simultaneous matches would consume all 60 calls/minute. Leave
  headroom by lowering the concurrency or lengthening the interval according
  to measured freshness. Compare against the retained FotMob stream and
  exercise degraded service in both directions. Read [the rollout conditions](p03-follow-up.md#3-pitchapi-live-score-activation-separate-p03-follow-up).
- If a later account has demonstrable Sportmonks yield, prefer an
  `inplay` snapshot and reconcile after reconnect. Its `latest` endpoint
  only covers the last ten seconds, so a slower consumer can silently miss
  updates. Continuous 5–8 second polling would cost 450–720 requests/hour,
  exceeding this token's observed 180/hour. A scheduled pilot needs a
  separate measured budget and an account entitled to its cohorts.
  [Provider endpoint](https://docs.sportmonks.com/v3/endpoints-and-entities/endpoints/livescores/get-latest-updated-livescores)
- Use the existing `_IDENTITY_WAKE` and affected-only re-evaluation when a
  trusted competition, team or representative changes. New qualified
  observations can wake only their fixture and dependent jobs. Route an
  unchanged identity refusal to review once per evidence change. Proposed
  comparison fields are source-native identity and scope, candidate IDs,
  season/time proof, mapping decision versions, score basis, rule version
  and disposition. Retain each observation and its provenance and the
  earlier decision. If reviewed and approved, amend the existing decision
  writer and its readers to show first/last evidence or episode count
  without appending an identical decision on every snapshot. Roll back
  by reverting the writer behavior while retaining both sets of evidence.
  [PR #268 measured repeats and open owner decisions](../../evidence/global-identity-recovery-investigation-2026-11-16.md#phase-8-continuous-re-evaluation)

## Admin and public status

Keep Data Sync as the day-to-day recovery queue, Live Sync for provider health
and Resolution Center for ambiguous identities, in line with the
[Admin page responsibilities](../../frontend-engineering.md#7-admin-pages).
Use the existing backend pagination and filters, SSR initial reads,
classified error handling, guarded actions and SSE. Reuse the row and action
patterns already in those pages.

- **Data Sync:** Add compact counts for retained replay, identity review,
  new acquisition needed and provider-held cases. Filter a cohort by
  competition, reason, date or source, then use the current one-fixture
  recheck or reviewed bulk workflow. Show the last outcome, next eligible
  attempt and whether a replay or provider request would run.
- **Live Sync:** On existing provider rows, show effective schedule,
  approved/entitled scope versus observed scope, last successful agreement,
  observation age, sample denominator, remaining quota and provider cooldown.
  A health check uses one bounded request under the existing lane, with an
  explicit scope and the last observed result as the default view.
- **Resolution Center:** Show the native scope and provenance beside ranked
  candidates, contradiction reason and reviewed action. Link directly to
  the existing case. Eligibility for an automatic action must come from
  backend evidence and proof. Retain the existing review/approval flow.
- **Fixture copy:** The current public `SOURCE_NOT_COVERED` means no live
  provider binding. Change “No live score source for this match” to “Live
  score unavailable for this fixture”. Keep `AWAITING_PROVIDER_UPDATE`,
  `SOURCE_FRESHNESS_UNKNOWN` and `IDENTITY_REVIEW_REQUIRED` tied to the
  existing lifecycle and blocker. In Admin, proposed reasons
  `NO_CONFIGURED_ROUTE`, `OBSERVATION_UNMATCHED`, `PROVIDER_RESTRICTED`,
  `AWAITING_PROVIDER` and `STALE_OBSERVATION` should map to explicit
  configuration, observation and attempt evidence. Audit unknown route
  separately. Introduce new API enum values only after OpenAPI and old-client
  fallback review. [Current API contract](../../api/openapi.yaml) ·
  [Fixture text owner](../../../web/components/fixture-explorer.tsx)

## Phased follow-up and release gates

| Phase | Smallest reviewable task and dependencies | Expected gain and acceptance | Risk and rollback |
| --- | --- | --- | --- |
| A · Inventory and census | Freeze read-only baseline through `result_recovery_audit.py`, `providers/data_audit.py` and the provider-link census. Use the last two legacy sections as-is and build on PR #274's read-only SQL before adding another scope diagnostic. Preserve the stop condition for wide census queries. | Reproduce aggregate cohorts from the same restored data and label missing, restricted, identity, publication and qualification outcomes consistently. Compare exact scope, current binding and retained-final leads. | Record snapshot time and source digests. A changing operating re-run produces comparison counts, never a causal before/after. Rollback is removal of diagnostic use. |
| B · Identity readiness | Depends on A and deployed PR #268. Use `competition_identity.py`, `identity_evidence.py`, `operational_identity.py` and `fixture_reconciliation.py`. Review `8947` Isthmian and affected work only. | Use the 318 evidence-backed review candidates as an upper bound. Confirm women/youth/reserve exclusions, group split and rebrand, reordered names, missing scope, stage/season, same teams twice, stale binding and verified kickoff move. Zero false associations or protected rows changed. | A schema change requires reproducible ambiguity under the existing constraint, a migration rehearsal and owner approval. Revoke a bad mapping through history with an approved decision, not by removing its audit record. |
| C · Qualification | Depends on A; B is required for publication claims. Run retained-digest checks for archives and experiment adapters. Start primary-source pilot with Norwich and Omarska, continue ADO through retained replay review. Lock in football-data.org endpoint-specific date filtering with control fixtures before any adapter expansion. | Report acquired, parsed, uniquely associated, score-basis-qualified, published and history-qualified counts per source and cohort. Freeze eligible scopes and negative controls before acquisition. Require a nonzero safely publishable increment for a new result route. Compare proven live freshness against agreed pilot thresholds. | The sample had 0/79 for both configured alternatives. Stop when the authorized sample, scopes or quotas end. Retain evidence and enforce attribution/budget/terms. No operating writes for qualification. |
| D · Priority source integration | Depends on C proving an increment. Prefer existing clients and resource authority over another ingestion path. Use `operational_provider_sync.py`, `sync_history.py`, the existing normalization pipeline and Go scheduling/lane contracts where applicable. | Smallest qualified competition/resource set only. Disconnected, denied and exhausted cases need explicit results. Contract tests verify scope, fields, limits, replay and source lineage. Any recovery source expansion must account for the explicit three-provider check in `product_result_recovery_state` and `RECOVERY_PROVIDERS`. | No migration for sources confined to existing adapters or offline intake. If a new scheduled provider requires a widened persisted contract, review its migration and backward compatibility first. Disable its acquisition/schedule and retain observations on rollback. |
| E · Live and recovery | Depends on A/B, applicable P05/P06 gates and a successful PR #273 or alternative qualification. Use `result_recovery.py`, `history_requalification.py`, external settlement and P04 transactional events. | Measure distinct in-play fixtures with a new verified score, age from source, fallback success, eligible finals recovered per request, idempotency and downstream convergence. Test outage, 429/cooldown, no-clock score, conflicts, late correction, HT/ET/shootout, no change on replay and no duplicate event. | Restore baseline route selection and stop the new polling lane at the existing switch. Keep fallback and old readers compatible. Only owner-approved corrective replay or verified backup restore can reverse canonical changes. |
| F · Monitoring and Admin | Depends on A for counts and D/E for activation claims. Reuse `resolution_overview.py`, Admin APIs, Data Sync, Live Sync and Resolution Center. Evaluate evidence-change recording as a separate decision. | Dashboard separates eligible/observed/published yield. Record request totals/429, last successful acquisition, freshness p50/p95, repeated dispositions, queue age, duplicates and conflict rate. Cover zero/unknown/stale/access states, keyboard actions, pagination, filter URLs and SSE reconnect. | Revert copy and presentation or turn off new telemetry without changing identity or facts. Keep previously committed observations and decision provenance available. |

Before a future operating release, review the selected source terms and
actual account limits, freeze the candidate and control sets, and rehearse
on a disposable or independently restored database. Record release SHA,
migrations, provider payload digests, request allocation, original and
after mappings, qualified history, fixture state, forecast/artifact hashes
and committed event counts. Compare protected data across repeated replay.
Exercise matching negatives, 429/backoff, publication interruption and SSE
reconnect with retained payloads or deterministic fixtures. For schema or
consequential data changes, use the existing verified backup and isolated
restore gate and explicit operating owner decision. Start with one qualified
scope in the existing lane. Stop on identity drift, broken corrections,
budget overruns, regression in incumbent lanes, or protected data changes.
Paid access and broad activation require separate decisions. [Recovery and
backup procedures](../../recovery.md)

## Reproduction and evidence limits

- Use `python -m football.product.cli result-recovery-audit --all-reasons
  --time-zone UTC --output .local/tmp/product-audit.json` with the established
  database configuration on a read-only connection. The measured run invoked
  its `audit` function in a repeatable-read transaction with UTC bounds from
  1900-01-01 through the transaction time, and included every reason in the
  candidate view. The detailed output lists source snapshots, fixture IDs
  and per-provider outcomes. To reproduce the legacy overdue counts without
  the long initial identity query, run the last two statements of the
  census script in the same read-only transaction.
- Use `providers.data_audit` for registered versus normalized resources.
  The inventory above groups `providers LEFT JOIN source_snapshots` by
  provider and validated status, counts fixture observation revisions by
  provider and distinct native ID, and groups qualified history by
  `source_provider_code`. Join `resource_observation_artifacts` to validated
  snapshots and verify each `artifact_sha256` under the configured data root
  before comparing experimental evidence. Join fixture/result/team and
  competition observations only within one provider's native IDs.
- Use the current fixture's `matches.season_id` for season breakdown, retaining
  nulls. Mark category hints with the common `competition_markers` helper and
  report other contexts as unknown unless independently verified. Country or
  region comes from stored competition metadata. A team/name match within
  the selected time window is a discovery lead only.
- The isolated historical restore (last applied migration `202611160400`)
  returned 3,494 candidates at 11:41:29 UTC: 2,232 overdue, 757 unknown
  score basis and 505 history unqualified. It returned 313 twin leads,
  91 alternate-evidence leads and one direct replay candidate. The audit
  performed no replay writes. This restore predates PR #268, so compare
  counts only as an independent diagnostic check. Use PR #268's documented
  fixed-snapshot rehearsal for its identity controls and migration checks.
- The unanswered activation questions are competition-level incremental
  in-play reliability and freshness, archive refresh yield, and entitlements
  beyond the current accounts. The bounded results and restored diagnostics
  do not complete those gates. No new provider claims are published.
