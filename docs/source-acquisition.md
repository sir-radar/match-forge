# Source acquisition

## Boundary

Source acquisition preserves provider bytes before parsing or normalization. The production flow is:

```text
FootballDataProvider
    → pinned provider resource descriptor
    → bounded fetch
    → immutable raw publication
    → SourceManifestV1
```

Canonical ingestion consumes this boundary only after re-verifying the immutable manifest and every declared resource. See [Canonical ingestion](canonical-ingestion.md). Normalized event publication then consumes the same verified acquisition and registered canonical catalogue. See [Event datasets](event-datasets.md). Published event datasets receive policy-driven [data validation](data-validation.md), and each ingestion publishes immutable [ingestion reports](ingestion-reports.md). 360 normalization remains a later phase.

## Project use policy

MatchForge is a private, local, non-commercial experimental research project,
not intended for distribution, resale, or external publication of provider data.
Commercial-use and redistribution rights are not sought for this research scope;
this does not imply that other provider restrictions cease to apply.

### Standing owner decision: provider-wide research acquisition

The repository owner has expressly authorized MatchForge to **pursue automated,
including bulk, research acquisition across every configured or future football
data provider**, not only FotMob. The decision covers discovery, historical
backfills, incremental synchronization, raw retention, validation, normalization,
identity reconciliation, and eligible downstream recovery, within MatchForge's
existing architecture and scientific gates.

The owner's instruction is to proceed autonomously with technically accessible
research acquisition, even where published provider terms restrict automated or
bulk access, rather than repeatedly requesting the same owner approval. This
records the owner's risk decision; **it is not a statement that a provider has
given consent, a licence, or a contractual waiver**. Maintain an accurate,
source-specific record of terms, permissions, account entitlements, retention
limits, attribution obligations, and any unresolved legal or contractual risk.
Do not describe the access as provider-authorized unless independent evidence
establishes that fact.

Do not bypass authentication, CAPTCHAs, anti-bot protections, paywalls, account
boundaries, or other technical access controls. Respect enforced rate limits,
provider quotas, and the existing `ProviderRuntimePolicyV1`; never use account
multiplication, credential misuse, or technical circumvention to increase
capacity. Research and use legitimately available alternative sources whenever
access is denied or unavailable. Third-party data must not be redistributed or
published unless the corresponding rights permit it.

This standing owner decision replaces the need for repeated **project-owner**
approval of the same acquisition objective. It does not approve new paid plans,
new credentials, additional spending, technical bypasses, destructive data
changes, scientific evaluation, model promotion, or Architecture V2/V4 cutover.
Document genuinely new decisions separately. Provider-specific restrictions
remain recorded as facts, but should not repeatedly halt unrelated research,
recovery, or provider work.

### Factual results and historical refresh

Use the accessible resource that can answer the request, then apply MatchForge's
separate identity, score-basis and history rules. A partial scope or missing
xG, events, lineups or model qualification does not prevent factual result
acquisition. An experimental normalizer alone supplies no evidence of a
working acquisition route or suitable fixture identity.

Successful history imports carry no mandatory waiting period. Explicit
refresh checks the source again even for a completed season. Catalogue caching
serves discovery. Provider cooldowns, enforced quotas, current work leases
and retry backoff still apply. Forecast history sufficiency is a bootstrap
shortcut in MVP sync and is outside the result recovery path. The scheduled
result recovery run can recheck an exactly mapped FotMob or PitchAPI fixture
before its retry deadline when a newer validated final observation has a known
score basis. Replay uses the original snapshot and still passes the existing
identity and history checks before anything is published. A correction check
confirms an unchanged final only when the provider returns a complete final in
the accepted score basis. Access refusals, deferred fetches and missing evidence
remain visible as recovery outcomes alongside the accepted result.

The [pre-P03 provider audit](evidence/pre-p03-acquisition-audit-2026-11-13.md)

## Hybrid Provider Acquisition and Maximum Match Enrichment Standard

Every operational football provider (Soccerway, FotMob, official sources, and future integrations) follows one shared hybrid acquisition and enrichment standard:

1. **Three-path acquisition hierarchy:**
   - **Direct structured feeds/APIs** remain the primary routine pathway for speed and incremental syncs.
   - **HTML and embedded page data** recover competition metadata, pagination, archived seasons, and canonical routes when direct feeds omit them.
   - **Bounded headless browser extraction** (`official_source_browser` / `soccerway_hybrid`) activates only when primary enumeration is incomplete, direct/HTML acquisition fails, expected fixtures/results remain missing, or a scheduled cross-path audit runs. Multiple pathways of the same provider are never treated as independent corroboration.
2. **Maximum match enrichment:**
   - For every eligible finished or live fixture, providers must acquire all available relevant categories (`MATCH_DETAILS`, `NORMALIZED_EVENTS`, `NORMALIZED_STATISTICS` including corners and expected metrics, `LINEUPS`, `PLAYER_RATINGS`, and manager/coach assignments into `football.product_coach_observations`) with exact observation timestamps and provenance (`INELIGIBLE_POST_MATCH` for post-match feeds vs pre-match snapshots).
   - Canonical manager identities are keyed by verified provider-native identifiers (with Soccerway as primary mapping authority), preserving point-in-time tenure boundaries, preventing duplicate appointments via idempotent `ON CONFLICT` upserts, and never merging distinct managers solely by name.
   - Unavailable statistics and manager profile fields remain missing (`NULL`), never coerced to `0` or fabricated, and unknown source availability is never reported as 100% completeness.
records the retained registrations and observed access. The
[readiness handoff](architecture/unified-redesign-2026-11-10/PRE_P03_PROVIDER_AND_RESULT_RECOVERY_HANDOFF.md)
records where unattended fallback is implemented and where evidence is pending.

### Development acquisition routes

The existing [development decision](evidence/owner-decision-public-development-data-access-2026-10-31.json)
also covers ordinary public JSON/browser endpoints, HTML and embedded state,
CSV/JSON feeds, open datasets and maintained community wrappers. Use the existing
cache, immutable storage, request budgets, quotas, cooldowns and orchestration.
Record the actual route and external restrictions separately from technical
availability. Access-control bypass remains prohibited. New experimental outputs
remain `EXPERIMENTAL_ONLY` until independently qualified; public access does not
prove canonical identity, source meaning or historical availability. MatchForge's
own Admin authentication, Origin checks and consequential-operation approvals
remain unchanged.

### Source verification and recovery priority

Prefer primary/official sources for missing historical facts. When primary
records are unavailable, two genuinely independent credible sources may support
a corroborated factual observation if existing identity, provenance, temporal,
and validation contracts permit it. Mere agreement in names or scores does not
establish a provider-native identity. Preserve source URLs, observation times,
independence analysis, original bytes and immutable hashes. Never represent
newly corroborated data as a replacement for a missing, checksum-registered
original. Prioritize data that measurably improves eligible football history and
forecast readiness; never weaken qualification gates to improve status counts.

### Official result authority

Verified official competition-organizer results and records issued by its
authorized competition bodies take precedence over conflicting secondary
observations for the same fixture and result basis once identity, authority and
the effective revision are established. This applies to FotMob, API-Football
and other secondary providers. Establish authority for the competition, season,
resource and result basis. Verify accepted native identifiers and scoped
crosswalks through the existing identity workflow. Use aliases to find
candidates and independent evidence to confirm fixture linkage.

Keep the played regulation score, an interrupted or abandoned match's on-field
score, the formally awarded result and disciplinary actions as distinct facts.
Check the referee or organizer record, any appeal and the effective revision
before treating an official record as final. A newer verified official revision
supersedes the earlier version for that fact. Stale official or secondary
observations must not reverse it. Send ambiguous, conflicting, inaccessible or
insufficient authoritative evidence to review. Such a fixture is a
`NEEDS_ADMIN_REVIEW` exception with its observations, evidence, missing proof
and downstream exposure: it is not verified, its score basis and finality are
not inferred, and it is excluded from automatic correction. It does not block
technical gates for other fixtures.

Once the G2 writer is qualified, a routine verified official correction must
apply automatically through the existing governed recovery workflow. Secondary
disagreement alone does not trigger manual review. Reconcile affected serving
results, team form, standings, eligible external prediction settlements and
historical forecast inputs. Use the existing qualification, settlement and
projection paths. Preserve published forecast provenance and point-in-time
eligibility. Retain original observations, immutable official evidence, identity
and authority decisions, revision history and correction lineage. Govern
reversals through the same recovery workflow. Repeated sync, backfill and
replay must converge without duplicate fixtures or settlements, redundant
recalculations or result oscillation.

G1 establishes the policy and gathers read-only evidence. G2 implements and
tests automatic correction through the existing provider, recovery and serving
paths. Development may proceed in parallel against disposable databases.
The owner has authorized evidence-verified operations under
[#497](https://github.com/sir-radar/match-forge/issues/497), including both
operating canaries and routine activation. Use independent technical checks
to verify G1, backup and disposable restore, writer replay, and each canary's
identity, finality, score basis and evidence. Merging the PR authorizes its
deployment and declared automatic operations. The checks and deployed
configuration determine when the writer can run. Routine verified operations
require no separate Admin or owner decision.

#### Official result writer

`football.product.official_results` implements G2 for admitted official
scopes. After each acquisition or re-extraction it reconciles the scope's latest
retained snapshot:

| Step | Rule |
| --- | --- |
| Identity | Names and the official date ±1 day locate candidates within the mapped competition. In a women’s scope, lookup includes secondary names with the trailing `W` omitted. Multiple candidates or reversed orientation is `AMBIGUOUS`. A write requires a unique verified fixture and an organizer-native ID with an exact kickoff corroborated by an independently mapped retained schedule. The registered season must belong to the competition, and any recorded bounds must cover the local kickoff day. Registered league and club-cup categories must agree with the mapped competition. A verified archival API-Football schedule can corroborate the exact occurrence when no normalized observation was stored. Its retained resource hash, native competition and ordered teams, and mapped season must agree. Admission records the scope-qualified native key, season, and source evidence in the existing provider mapping and decision tables. |
| Outcome | `RECOVER` (no final yet), `CORRECT` (a different final, or the same score with an unknown basis), `CONFIRMED`, `STALE` (a later official revision is in force), `HELD`, `BASIS_MISMATCH` (extra time or penalties), `NOT_APPLICABLE` (postponed, awarded or still in play). |
| Holds | An explicit block, deferral, evidence request or different independently approved value holds that fixture. A registered score disagreement resolves automatically when the checked organizer final agrees with every official claim and cites the exact retained resource and checksum. Contradictory evidence, disputed basis, and pending appeals stay in review. |
| Apply | `RECOVER` and `CORRECT` add an `official_<publisher>` provider observation, change the fixture result and team history, refresh current-season derived (`matchforge_results`) standings, release the secondary-disagreement quarantine and record one `official_result_applications` row. Existing triggers queue settlement revisions, context, form, reports and serving events. |
| Precedence | `keep_official_fixture_result` and `keep_official_history_result` keep an applied official result against any later non-official write and record it in `official_result_refusals`. Secondary finals that disagree with it are not disputes. |
| Review | `AMBIGUOUS`, `HELD`, `BASIS_MISMATCH` and not-played cases register the official claim (checksummed citation) on each fixture concerned in the Resolution Center (`agent:official-results`). |

Every reconciliation is an immutable `official_result_decisions` row; the same
revision against the same canonical state is recorded once, so scheduled runs,
backfills and re-extractions converge. Earlier knowledge-time reads keep their
values through the history decision trail, and the first settlement record
stays as it was while the latest settlement revision is effective.

Decisions are always recorded. Applications run only while
`canonical_writes()` reports `ALLOWED` (`gate_g1` and `gate_g2` `PASS` in
`docs/project-status.json`); until then the scope's Manage panel shows what
each official result would do. Older snapshots cannot replace newer verified
official results. A different score arriving in a later fetch needs evidence
that it supersedes the previous official result. An independently approved
claim can establish that revision when it cites the exact retained checksum
and agrees on score and basis. Automatic application records the decision and
current evidence hash in the Resolution Center. The migration refuses to roll
back once applications exist.

After independent G1 checks pass, set `gate_g2` to `CANARY` and
list the verified records in `g2_canaries`. Each entry names the exact
`publisher`, `scope`, `snapshot_id`, `fixture_id` and `native_id`.
Only that scoped replay can apply while routine writes are gated.
Record independent production verification of the missing-result recovery
and the historical correction before moving G2 to `PASS`.

Use `official-sources --source-operation admit-fixture` for a prospective
identity-only admission, or `--source-operation reconcile-fixture` to replay
one retained final through the same gated writer. Both require `--source`,
`--scope`, `--snapshot-id`, `--fixture-id`, and `--native-id`. Admission
requires an enabled scope and changes only provenance and identity records.
Fixture replay follows the canonical write gates, including any exact canary
authorization, and the fixture's review decisions. A fixture that shares a team
and kickoff with unresolved history stays held. The history qualifier accepts an applied official result
when its exact fixture mapping and retained observation match the canonical
result. It records a dated decision and preserves earlier as-of reads.

Use `official-sources --source-operation resolve-duplicate` with the same
exact identifiers to resolve a scheduled copy against an already-qualified
regulation final. It requires the retained organizer result, the scheduled
copy's independent exact binding and the representative's eligible history
from a different provider. The fixtures must agree on season, kickoff,
oriented team names and score, and pass the existing same-event contradiction
checks. The resolution retains the provider mappings and historical forecasts.


### Daily official reconciliation

All enabled official scopes share one cycle per day, opening at 07:00 Africa/Lagos (06:00
UTC): matches in the Americas have ended, and the nightly result retrieval has run. Each
scope is read once, compared with the canonical results and
[decided field by field](#official-result-authority).

- A success closes the scope until the next day's slot. Repeating it changes nothing.
- A failed scope alone is retried after 30 minutes and again after 2 hours, then waits for
  the next day. Scopes that succeeded are not read again.
- `schedule_interval_hours` counts whole days: 24 or less is daily, 168 is weekly.
- Unresolved scopes are inspected automatically at most once per cycle, however many
  builds are deployed that day. Discovery keeps its own interval.
- Run now, backfill, inspection and recovery stay available at any time.

Admin → Official Sources shows the cycle: sources reconciled, failed and waiting,
competitions covered, records checked, corrections found and applied, and conflicts held.
Corrections reach canonical results only while G1 and G2 allow it
([project status](project-status.json)); until then they are recorded as planned.

Before 13 December 2026 each scope ran 24 hours after its own last success, so the twenty
scopes ran throughout the day, 3 to 13 syncs failed each day, and every deploy
re-inspected the unresolved scopes (100 to 350 inspections a day).

## Hybrid provider acquisition standard

Hybrid acquisition is the default permanent standard for all existing and future
MatchForge provider integrations whenever a provider supports multiple viable,
permitted acquisition pathways. Do not default to a single acquisition method
when additional pathways can improve coverage, accuracy, reliability,
verification, or automatic recovery.

Single-path acquisition is acceptable only when alternative pathways are
unavailable, unsuitable, or provide no meaningful additional value. Apply this
standard to every future provider integration and progressively to existing
providers during relevant remediation, expansion, or redesign. Do not initiate
an unnecessary system-wide provider redesign solely to retrofit working
providers.

### Pathways to evaluate

When integrating, upgrading, expanding, or investigating any provider, evaluate
all available and permitted acquisition pathways:

- direct APIs and structured data feeds;
- HTML and embedded structured data extraction (for example JSON-LD,
  `__NEXT_DATA__`, or embedded script payloads);
- rendered website extraction using browser automation;
- sitemaps, archives, and competition discovery routes;
- other reliable provider-specific acquisition mechanisms.

### Multi-pathway operating rules

Where multiple viable pathways exist for a provider:

- Use the fastest reliable pathway for routine synchronization.
- Use supplementary pathways for coverage verification, missing-data recovery,
  and discrepancy investigation.
- Automatically compare and reconcile data across the provider's available
  pathways.
- Recover additional available data rather than relying on assumptions or
  incomplete observations.
- Treat manager and coach acquisition (canonical identities, native IDs,
  profiles, tenures, and match assignments) as mandatory wherever a provider
  supplies the information.
- Keep original raw bytes, source URLs, acquisition pathway metadata,
  observation times, and native identifiers.
- Deduplicate observations across pathways under the provider's native identity.
- Never treat multiple pathways from the same provider (or same provider family,
  such as Soccerway and Flashscore) as independent sources of corroboration.
- Respect provider permissions, quotas, rate limits, `robots.txt`, and technical
  access controls (never bypass authentication, CAPTCHAs, paywalls, or anti-bot
  protections).
- Keep supplementary pathways from unnecessarily slowing routine
  synchronization by using separate lanes, schedules, or bounded request
  budgets.
- Reuse shared acquisition, normalization, reconciliation, and recovery
  infrastructure wherever practical.

### Provider onboarding and remediation

Before implementing any new provider integration, and whenever an existing
provider undergoes significant remediation, expansion, or redesign:

1. Investigate all viable, permitted acquisition pathways.
2. Compare completeness, accuracy, reliability, performance, and operating cost
   across pathways.
3. Determine whether hybrid acquisition adds coverage, verification, or recovery
   value.
4. Document the selected acquisition strategy and rationale in the provider's
   entry or section in this document.
5. Explicitly justify any decision to use only a single acquisition pathway.
6. Verify automatic fallback and cross-path reconciliation where multiple
   pathways are supported.
7. Establish measurable acquisition and mapping acceptance criteria.

## Official publisher discovery

The [official source catalogue](../config/official-source-catalog.json) records
publisher websites, competition scopes, discovery evidence and reasons a route
is inactive. Run `uv run --locked python -m scripts.official_source_catalog` to validate and list
the catalogue. Use `--publisher CODE` to inspect one publisher. Update the entry
when the organizer, endpoint, published restrictions or evidence changes.
A reachable page establishes only what the inspection captured. Review
acquisition rights, request limits, season coverage, identifiers and score
semantics before integrating a route.

The catalogue is a seed, not a whitelist. The API loads it into the durable
official-source registry (`football.official_source_*` tables) when a build
carries a new catalogue digest; Admin decisions and rows added by Admin or
discovery are never overwritten by a reseed.

### Official source registry and onboarding

Admin → Data Sync → [Official Sources](../web/app/admin/data-sync/official-sources/page.tsx)
manages the registry. Every network step runs as an `OFFICIAL_SOURCES` sync run
in its own lane (`OFFICIAL_SOURCE:<publisher>/<scope>`), through the existing
sync runner, audit log and stop/retry controls.

| Step | Who | What happens |
| --- | --- | --- |
| Add source | Admin | Validates HTTPS URLs, resolves the publisher by code or canonical domain (never a second publisher for a known domain), warns on duplicate names, resources and competitions, blocks a duplicate competition-season scope, then starts an inspection. |
| Discover | Owner or schedule | Nominates organizers of covered MatchForge competitions without an official scope, from Wikidata (organizer P664 with official website P856, same country, exact label or alias). Bounded by the configured candidate limit. Existing and rejected candidates are skipped. When Wikidata has no answer, a gap whose country has exactly one admitted official publisher is nominated under it (`REGISTRY_COUNTRY_PUBLISHER`). Off by default. |
| Inspect | Schedule, Admin or automatic | Finds a working resource without an Admin ([automatic repair](#automatic-source-repair)): reads the listed URL, same-publisher evidence pages, the publisher's site and the fixture or result links they contain, best first and within a fixed budget, through the bounded external-source reader (public addresses only, robots policy, request, size and redirect limits). Keeps the bytes immutably and records every attempt. Sets `ACCESS_RESTRICTED`, `ADAPTER_REQUIRED`, `MAPPING_REQUIRED`, `INSPECTION_REQUIRED` or `EXTRACTABLE` with a `diagnosis`. The API schedule inspects new scopes, re-inspects every unresolved scope once when a newer repair engine is deployed and otherwise on its backoff, two per tick. |
| Map | Owner | Binds the scope to a MatchForge competition, the competition code inside the resource, the score basis and extra evidence. |
| Edit source | Owner (preview needs no session) | Corrects an existing scope instead of adding a duplicate: resource URLs with a purpose and one primary resource, metadata, publisher details, mapping, kickoff timezone and extraction mapping. See [Editing a source](#editing-a-source). |
| Set kickoff timezone | Owner | Records the IANA timezone of the resource's local kickoff times with the authority and HTTPS evidence that establish it, then re-extracts the retained snapshots. Removing it needs a note. |
| Admit | Automatic (or owner) | An inspected scope whose adapter parses fixtures, whose competition is mapped and which has a score basis and official evidence is admitted and scheduled daily (`AUTO_ADMITTED`). A scope is mapped automatically by fixture identity (`AUTO_MAPPED`, see below), or, for a discovered scope, when at least four, and half, of its parsed teams are teams of the discovered competition; a league defaults to `REGULATION_90`. A resource on the publisher's own domain is its own provenance evidence. The database refuses admission without evidence, an adapter, a mapped competition and a score basis. |
| Enable / pause / resume | Automatic, owner can change | [One reconciliation cycle per day](#daily-official-reconciliation). The API scheduler runs due scopes without a browser, at most three at a time. |
| Run now / backfill | Owner | Same acquisition job; backfill reports fixtures and results within the date range. |
| Reject / retire / reopen | Owner | Immutable audit event; rejected candidates are kept and never renominated. |

#### Editing a source

Open a scope (Manage, or a `?open=<publisher>/<scope>` link) and choose
**Edit source**. The workspace shows the selected source first, with tabs for
Overview (readiness and the next recommended step), Configuration, Extraction
(what inspection read, tables found and sample rows), Acquisition and Evidence &
history. Every tab and the open editor are plain links, so they can be shared.

- **Resources.** A scope has up to ten resource URLs, each with a purpose
  (fixtures and results, fixture schedule, match results, results archive,
  standings, match reports, correction notices, announcement or news page).
  Exactly one is primary: it is the scope URL that inspection and acquisition
  read. Inspection then tries secondary fixtures, results or archive pages on the
  same domain before plain evidence pages, and never tries an announcement,
  standings or report page as a feed.
- **Preview.** Preview validates and canonicalizes every URL (HTTPS, default
  port, public DNS name), resolves new hosts and refuses private or reserved
  addresses, and checks duplicates: another scope with the same name and season
  or a publisher domain already owned elsewhere blocks the save; a shared primary
  resource, a resource outside the publisher domain, a non-feed primary purpose,
  or a URL that does not match the scope's gender (a men's feed for a women's
  scope) is a warning. It shows the old and new values, the status and schedule
  effect, and the snapshots and decisions that stay attributed to their original
  resource. It writes nothing.
- **Save.** Saving needs the owner session and the revision the form was opened
  at; a newer revision or a running job for the scope is refused with a
  reason. A changed resource, mapping, score basis or season returns the scope to
  `INSPECTION_REQUIRED` (a changed primary resource also clears the adapter) and
  starts an inspection. Inspection admits it again only through the normal
  integrity checks; when the scope is mapped and MatchForge knows enough of the
  competition's teams, the parsed teams must also be that competition's
  (`COMPETITION_MISMATCH` otherwise). A timezone-only change re-extracts retained
  snapshots, and descriptive edits start nothing.
- **History and rollback.** Each save records an immutable `SOURCE_REVISED`
  event with the full before and after configuration, so earlier URLs are never
  lost. Any recorded revision can be previewed and restored; the restore is a new
  revision. Snapshots, extractions, runs and result decisions are never
  rewritten, and acquisition refuses bytes fetched under a configuration that
  changed mid-run (`SOURCE_REVISED`).
- **Reseeds.** An edited scope has a revision above 1 and an edited publisher a
  `PUBLISHER_EDITED` event, so catalog reconciliation at startup or release
  never restores the seeded values.
- **Repair guidance.** For an HTML or PDF resource, inspection records its
  tables (kind, headers, three sample rows, and a suggested mapping for a results
  table) and links on the publisher's own pages that name the competition and
  match the scope's gender. The workspace lists these as unverified suggestions
  with a one-click prefill into the editor; nothing is admitted from a suggestion
  until it is saved and inspected. A resource no adapter reads gets a specific
  task: declare or correct a results-table mapping, choose a fixtures or results
  page instead of a standings or news page, or add an adapter.

Example: the seed catalog pointed Bhutan Women's National League
(`bhutan_ff/womens_national_league`) at the men's BPL news category. Its
inspection now suggests the federation's women's pages; the competition page
holds a standings table only, so the scope stays `ADAPTER_REQUIRED` with that
explanation until a results resource or an adapter exists.

#### Acquisition policy

The owner authorizes MatchForge to fetch and process data from every accessible
football information source. No source needs a per-publisher permission
decision: publisher terms are kept as metadata (`terms_url`, `terms_notes`) and
never block inspection, admission or acquisition. Technical controls are
honoured, not bypassed: authentication, paywalls, HTTP refusals, rate limits and
robots `Disallow` rules stop that request and are recorded, and inspection then
tries the scope's other same-domain resources. A `robots.txt` that is not a
robots file (an HTML page served with 200) has no rules, as RFC 9309 parses it.
Admission is a data-integrity step (adapter, competition identity, score basis
and evidence), not a permission review.

A resource needs no code when an existing parser reads it
(`football.product.official_sources.ADAPTERS`):

| Adapter | Reads | Needs |
| --- | --- | --- |
| `OPENFOOTBALL_JSON` | football.json fixtures and results | Competition code |
| `FOOTBALL_DATA_CSV` | Results CSV (`Div`, `Date`, `HomeTeam`, `AwayTeam`, `FTHG`, `FTAG`) | Division code |
| `HTML_RESULTS_TABLE` | An HTML results table | Extraction mapping |
| `PDF_RESULTS_TABLE` | A results table in a PDF's text layer | Extraction mapping |
| `WELEAGUE_SCORESHEET_PDF` | One WE League scoresheet: halves, final score, kickoff, document number | None |
| `STRUCTURED_MATCH_DATA` | Matches in schema.org `SportsEvent` JSON-LD, page JSON (`__NEXT_DATA__`, `application/json` scripts), or a JSON endpoint such as an EFL club match centre | None |

The two table adapters are declarative. In Map, an owner gives the scope an
extraction mapping: the header text of the date, home, away and score (or home
and away goals) columns, optionally kickoff time, match number and round, one to
five `strftime` date formats (`%d %m %y %Y %b %B %j` only) and an optional
table index. For example, a J.League-style results page:

```json
{"version": 1,
 "columns": {"date": "試合日", "time": "K/O時刻", "home": "ホーム", "away": "アウェイ", "score": "スコア", "round": "節"},
 "date_formats": ["%y/%m/%d"]}
```

Text is NFKC-normalized, so full-width digits and dashes read as ASCII, and a
weekday such as `(土)` after the date or `ons.` before it is ignored. Section
rows shorter than the header (`Runde 2`) are skipped, and cells after the
mapped columns are ignored. A score that is not a plain `n-n`
(penalties, awards, abandonments) refuses that row rather than guessing it. A
renamed or missing header reports that no table matches, so a publisher's layout
change never shifts columns. A PDF must have a text layer: an encrypted or
scanned PDF is `ADAPTER_REQUIRED` with `EXTRACTION_UNAVAILABLE`, and OCR is not
enabled. Parsing is bounded (5,000 rows, 40 PDF pages, 2 million characters).
The scoresheet adapter accepts a final score only when it equals the sum of the
halves and the recorded duration is 90 minutes. Each extraction records the
mapping digest, so a corrected mapping adds an extraction beside the old one.

`STRUCTURED_MATCH_DATA` treats an object as a match when it names two different
teams and an ISO date. It emits a result only when the object says the match
finished and gives both goals as whole numbers; a live, scheduled or unknown
state stays a fixture, and cancelled or postponed matches are skipped. A stated
UTC offset (`2030-11-20T19:30:00+0000`) makes the kickoff exact.

#### Automatic source repair

Seeded scopes often point at a publisher's home page or a news article.
Inspection ([official_source_repair.py](../python/football/src/football/product/official_source_repair.py))
repairs them as a class instead of one by one:

1. **Find the fixture resource.** Up to eight resources are read per
   inspection, best first: the listed URL, up to three same-publisher evidence
   pages, the publisher's site, then links (and URLs named in scripts) on the
   publisher's hosts whose path or text has a fixture or result route word in
   one of several languages (`fixtures`, `spielplan`, `kampprogram`,
   `resultados`, `日程` ...). Links that name another gender or age group than
   the scope, or that are news, video, shop, standings or account pages, are
   not followed. A refused URL is recorded and not retried around.
2. **Infer the mapping.** When a scope has no extraction mapping, the table
   adapters try mappings read from the resource's own headers (`Dato`, `Hjemme`,
   `Ude`, `Resultat` ...) and the one `strftime` format that reads at least 90%
   of the date cells. Formats that read the same cells differently (day/month
   against month/day) give no mapping. A mapping counts only if the adapter then
   parses fixtures from the same bytes.
3. **Choose the best resource.** The resource with the most results, then
   fixtures, is kept, unless its path or title names another gender or age group.
4. **Map the competition by fixture identity.** Parsed fixtures are compared
   with MatchForge fixtures: both teams (club affixes such as `FC` ignored) on the
   same date, give or take a day. The competition is mapped only when at least
   three fixtures and half of the parsed ones match, its name has the scope's
   gender, age group and division (an unmarked name is a senior men's top
   division), and no second competition matches 80% as well. For a scope already
   mapped, a resource whose fixtures belong to another competition, or whose
   teams are not the competition's teams, is not used (`COMPETITION_MISMATCH`).
5. **Keep the repair.** Only then does the scope get the new URL
   (`RESOURCE_SWITCHED`, with the old URL in the event) and the inferred mapping
   (`EXTRACTION_INFERRED`). Each repair increments the scope revision, so catalog
   reconciliation never restores the seeded URL.

6. **Client-rendered pages.** When no resource parses, inspection renders up to
   two fixture routes once in headless Chromium
   ([official_source_browser.py](../python/football/src/football/product/official_source_browser.py))
   and collects the JSON responses the page received and its rendered HTML.
   Each captured `GET` API is replayed directly, first over a season-long
   window (date parameters widened to ±240 days, page size to 200), then as
   captured; a replay that parses becomes the scope's resource and needs no
   browser again. The publisher page that called it is its provenance
   evidence. Only when no replay parses (for example a GraphQL `POST`, or an
   API that refuses direct reads) is the scope acquired by rendering
   (`acquisition_method` `BROWSER`, page in `inspection.browser_page`); each run
   renders the page and keeps the response with the resource's host and path,
   or fails with `BROWSER_RESOURCE_MISSING`. Rendering is bounded: one page at a
   time host-wide (`BROWSER_BUSY` otherwise, retried on backoff), a 256 MB
   JavaScript heap, no images, media, fonts or stylesheets, no service
   workers, a 30-second navigation limit, at most 40 responses of 2 MB, robots
   honoured for the page and HTTPS to public addresses only. It uses the
   Playwright Chromium build already installed for web tests.

7. **Known API families.** Some APIs serve many competitions and are named by
   the publisher's page rather than fetched by it. When a page names a family's
   base and parameters, the endpoint is built and verified like any other
   candidate. The first family is UEFA: competition pages name
   `https://match.uefa.com/` with `competitionId` and `seasonYear`, giving
   `v5/matches` over a six-week window (the API returns about 22 KB a match).
   A family may state the basis of the scores the reader takes: UEFA records
   give `score.regular` (after 90 minutes) apart from `score.total`, so a
   confirmed UEFA resource records `REGULATION_90` (`SCORE_BASIS_SET`) and its
   cup scopes need no other basis evidence.

8. **Team directories.** Some match APIs name teams only by id. While
   rendering, inspection collects id -> name pairs from the page's JSON
   (objects with an id and a name) and from its scripts' minified switches
   (`case"<id>":return"<club-slug>"`, slugs used only when no JSON names the
   id). A structured resource is also read with that directory; when it then
   parses more, the ids it uses are stored in the scope's extraction settings
   (`team_names`), so scheduled acquisitions read the same names. A directory
   only names ids; it never creates a match.

Fixture identity (step 4) in detail:

- The share counts only parsed fixtures on days the competition has MatchForge
  fixtures, so sparse coverage does not hide a match. Fifteen identical
  fixtures are decisive on their own, because publishers spell clubs
  differently ("GNK Dinamo" for Dinamo Zagreb).
- The competition's name must share a distinctive word with the scope's name
  or code, ignoring the publisher's own words and generic words (league, cup,
  UEFA ...): "UEFA Europa League" never maps to "UEFA Nations League", while
  "LaLiga" matches "La Liga" and the code `segunda` matches "Segunda División".
- A feed whose identified fixtures fall in several competitions (more than 20%
  elsewhere) is not mapped (`COMPETITION_MIXED_COMPETITIONS`). MatchForge can
  hold one competition as several records, one per provider ("MLS" and two
  "Major League Soccer" records); records whose names agree, including by
  acronym, are aliases: their fixtures neither mix the feed nor make the
  mapping ambiguous, and the best-covered record is mapped.
- Several candidates may parse; the best-ranked one whose fixtures identify the
  scope's competition is used (`inspection.chosen_over` names a higher-ranked
  candidate that belonged to another competition).

Date-windowed API resources are re-centred on the day of each acquisition, with
the window length unchanged, so a stored endpoint never drifts out of season.
Acquisition reads that window in windows of at most 31 days
(`official_sources.acquire_windows`): an answer with as many records as the page
size it asked for may be cut short, so it is not stored and its window is halved
and read again. Each window is a snapshot of its own and is reconciled on its
own; a window without fixtures (an off-season) is skipped, and only a range with
no fixtures at all is an acquisition failure. A
`robots.txt` answered with any 4xx except 429 has no rules, and robots.txt
redirects are followed across hosts (RFC 9309); page redirects to another host
are still refused.

Each inspection records `diagnosis.code`: `ACTIVATED`, `EXTRACTABLE`,
`COMPETITION_<outcome>` (`TOO_FEW_FIXTURES`, `NO_MATCHING_COMPETITION`,
`WEAK_MATCH`, `AMBIGUOUS`), `FIXTURE_ROUTE_CLIENT_RENDERED` (a fixture route was
found, but neither its APIs nor its rendered page gave parsable matches), `NO_FIXTURE_ROUTE_FOUND` or `COMPETITION_MISMATCH`. It
also records the repair engine digest, the outcome and a failure count: an
unchanged outcome under the same engine and URL is retried after 6 hours,
doubling to at most 7 days (`next_attempt_at`).

The Official Sources page leads with these outcomes instead of raw statuses:
**Working and scheduled** (admitted), **Awaiting automated repair** (not yet
inspected by the current engine) and **Technical exceptions** (inspected by it
and not repaired; still retried on backoff), with exceptions grouped by
diagnosis, the fixtures and results acquired, the number of sources repaired
automatically and the next automatic retry. Each tile filters the list
(`?outcome=`), and each row shows its diagnosis, next automatic attempt,
repair attempts and latest acquisition (fixtures and results). An enabled source
is not assumed to work: working sources are split into **verified** (a snapshot
and a successful latest acquisition) and **awaiting acquisition**, and verified
ones into **producing results** and **fixtures only**; exceptions whose next
attempt is scheduled are counted as **scheduled retries**.
Adding or discovering sources sits behind a disclosure.

Any other format stays `ADAPTER_REQUIRED` and the scope shows the development
task for a new adapter. Admin cannot submit parsing code, expressions or
regular expressions; a new layout is a reviewed adapter in
`football.product.official_formats`.

Seed catalogue formats (134 scopes, 22 November 2026): 13 HTML pages, 8 PDFs,
1 HTML table and 112 with the acquisition method still unresearched. Several
HTML and PDF scopes are schedules or announcements without results
(`SCHEDULE_ONLY_SAMPLE`, `ANNOUNCEMENTS_ONLY_SAMPLE`) and a few endpoints refuse
anonymous requests (`HTTP_FORBIDDEN`, `SIGN_IN_REQUIRED`). The J.League data
site and WE League scoresheets parse with these adapters.

Acquisition stores each distinct resource once
(`football.official_source_snapshots`, raw bytes under
`raw/official-sources/`) and records each parse in
`football.official_source_extractions`: adapter, extraction version, timezone
rule, fixture and result counts, exact and date-only kickoffs, and finding
counts. Identical bytes under the same adapter version and timezone are parsed
into one extraction; a new verified timezone or adapter version adds a row and
keeps the earlier ones. Structured extraction records
`MF_NORM_OFFICIAL_SCORE_CONFLICT` and keeps only the fixture when a regulation
score disagrees with the published final total. Acquisition writes no canonical
football data directly. The reconciliation writer applies authorized scoped
canaries after independent G1 acceptance. The page shows the routine-write
gate, which opens when G1 and G2 reach `PASS`.

#### Discovery reliability

Discovery reads Wikidata in two permitted ways
(`football.product.official_source_lookup`). The SPARQL query service is tried
first in batches of 25 names; a timed-out batch is split in half and later
batches shrink with it. Names the service cannot answer are looked up through
the Wikidata Action API (`wbsearchentities`, `wbgetentities`), at most 20 per
run. Each request is retried at most three times with jittered exponential
backoff (up to 60 seconds); `Retry-After` is honoured up to 90 seconds, and a
longer one stops that path for the run. A run makes at most 60 requests in 15
minutes.

Every response is kept under `raw/official-sources/discovery/`, and each name's
outcome is checkpointed in `football.official_source_discovery_lookups`. A name
found or confirmed absent is answered from its kept evidence for 30 days; a
failed name waits from 15 minutes, doubling up to 7 days. A rerun therefore
resumes where the last one stopped and never retries in a loop. The run summary
(`lookup`) reports requests, cache hits, deferrals, per-query attempts, HTTP
status, latency and reason codes, and the Official Sources page shows them.
One unavailable provider never blocks inspection, acquisition or other scopes:
discovery has its own lane.

#### Kickoff times

Official adapters use only the scope's verified timezone, never a country
default. A local time without one, a stated offset that contradicts it, or a
wall time that a daylight-saving change skips or repeats is kept as
`DATE_ONLY` with a `TIMEZONE_REQUIRED`, `OFFSET_CONFLICT`,
`LOCAL_TIME_NONEXISTENT` or `LOCAL_TIME_AMBIGUOUS` finding; the fixture
keeps its date and UTC midnight is never invented. A row with an explicit
offset (`19:30+02:00`, `17:30Z`) is exact. Historical daylight-saving rules
come from the IANA database (`football.product.kickoff_time`). The
Football-Data.co.uk provider path keeps its country table but no longer assumes
UTC for an unmapped country.

Diagnostics: run history and failures for a scope are on its Manage panel and
in the Data Sync audit log (type Official sources). Run a step by hand with
`uv run python -m football.product.cli official-sources --source-operation
{reconcile,inspect,sync,reparse,discover} [--source CODE --scope CODE]`.
`reparse` reads only retained snapshot bytes and is safe to repeat.

Integrated providers use the existing provider registration, competition mappings,
resource capabilities and history scope checkpoints. Store fetched bytes and
lineage through the immutable snapshot and resource paths below. Use trusted
native mappings and the existing result recovery path for any future verified
results. The external prediction source registry tracks a different kind of
publication and supplies no result authority.

For coverage and discrepancy review, set `DATABASE_URL` to the verified target
and run `uv run --locked python -m scripts.identity.official_source_baseline`.
The census uses a read-only transaction and returns one JSON object per line.
Keep detailed output under `.local/tmp/`. The
[global integrity census](../scripts/identity/global-data-integrity-census.sql)
reports provider budget and observation totals. The
[result recovery and duplicate audits](cli.md#operational-sync) supply more
detail for individual cases. Counts cover the recorded population at the
transaction time. A source disagreement or candidate identity needs evidence
review before correction.

## WhoScored historical requests

`WhoScoredSource.season` accepts the native region, tournament, season and slug
from retained league-selector links. Its optional stage ID selects the linked
monthly fixtures page. Normalization checks both requested season and stage IDs
against the embedded fixture payload. A reachable season page or month is not
complete-season coverage. Native UTC values and source-side IDs still require
independent canonical identity and target qualification before historical use.

## Auditing retained provider data

Run a read-only inventory against the configured database:

```sh
set -a; . ./.env; set +a
. ./scripts/toolchain.sh
uv run --locked python -m football.providers.data_audit --artifact-root .local/provider-audits
```

The command writes a content-addressed diagnostic report through the existing
immutable file store. It reads existing registrations, observation tables and
registry counts; it makes no provider requests or qualification decisions.
Native statistic fields are measured separately by provider, stored competition
and season IDs, and period. Current competition display labels never supply a
historical season. Missing scope IDs remain unknown.

Resource revisions, repeated measurements and distinct stored fixtures have
separate counts. Numeric zero remains distinct from an unreported value. A
recognized normalizer field does not prove physical raw-byte retention,
semantic/identity/PIT qualification or model support. Those unknown states remain
null. Use existing capability, authority and coverage owners for qualification;
this diagnostic report is not another registry or a historical feature reader.

Understat's development adapter uses its public JSON resources after the ordinary
anonymous page/session bootstrap. Cookie values remain private and ephemeral.
Every HTTP request can use the existing scheduler/budget guard. Wire bytes and
checksums remain immutable; gzip expansion uses the established source byte limit
before strict JSON/native validation. The existing historical manifest and
registration owners support retained resources without inventing Git revisions.

Use the existing normalization CLI with `results` or `shots` after registration;
shot decoding requires the explicit native fixture scope. Unknown source timezones
remain DATE_ONLY fixture metadata with no inferred event time. Shot assistant
names and final match scores do not become identities or before-shot context.
Coordinate frames and market/PIT/identity qualification remain separate. Adapter
availability and scoped sample capability do not enable production collection.

## Provider capability registry

### Provider admission

`football.provider_admission_decisions` is the append-only provider control ledger. Each row is either administrative intent (`kind = 'INTENT'`: `ENABLED` or `DISABLED` per channel `ALL`, `SCHEDULED`, `MANUAL` or `BACKFILL`) or trust (`kind = 'TRUST'`: `TRUSTED`, `CONDITIONAL`, `RESTRICTED` or `SUSPENDED` per provider, ISO country, competition, season, data type or source revision, with a canonical level and a model-input level of `FULL`, `CONFIRMED_ONLY`, `STAGING_ONLY` or `NONE`). Each carries a cause, an origin, an actor, a reason, evidence, the decision it replaces, its `control_seq` version and the effective result before and after. `football.provider_admission_current` is the latest decision per (provider, kind, channel, scope).

`football.provider_permission(provider, operation, channel, scope)` computes what a `FETCH`, `CANONICAL` or `MODEL_INPUT` operation may do now. It fails closed: an unknown provider, a provider without a provider-wide trust decision, an unknown scope value under a narrower restriction, or any error gives `NONE`, and the most restrictive applicable decision wins. Database guards enforce it on `source_snapshots` (fetch of at least `STAGING_ONLY`, with the channel taken from the sync run), `match_provider_mappings` and `product_team_match_history` (canonical `FULL`; `CONFIRMED_ONLY` is not checked yet and refuses), whatever the entry point. Importers check fetch permission before fetching, so `sync-all` and `backfill-history` record the step as `PROVIDER_SUSPENDED` while the direct command fails.

Decisions are written only through `football.record_provider_decision()`, whose transition trigger also binds the bootstrap login and migrations. It refuses stale decisions (`expected_control_seq` differs from `football.providers.control_seq`) and every raise that needs evidence the database does not record yet: `TRUSTED`, a change of approved revision, lifting an `INTEGRITY` hold (reinstatement), and admitting a new provider other than through an owner-approved official-source activation or an owner decision that cites a clean assessment (handler `provider-assessed-admission@1`). Providers registered at the rollout received `CONDITIONAL` with both levels `FULL`; every provider registered later, including `official_<publisher>`, starts `RESTRICTED` with canonical `STAGING_ONLY` and model input `NONE`. Agents and release operations use `python -m football.product.cli provider-permission` and `provider-decision` (origin `OPERATION`), which cannot reinstate.

OpenFootball is `SUSPENDED` with cause `INTEGRITY` since 2 December 2026 under owner directive `AUTHORIZE_COMPREHENSIVE_PROVIDER_DATA_INTEGRITY_REMEDIATION_AND_PREVENTION_V1`, with canonical level `NONE` and model-input level `CONFIRMED_ONLY`, until its integrity remediation and reinstatement requirements are met. Its existing rows are unchanged by the suspension.

The [Data Provider Control and Integrity Center design](architecture/provider-integrity-center.md) adds the remaining guards, the model-input read fence, integrity assessments, incidents, remediation receipts and reinstatement. Until its PRs ship, the rules above are what runs.

### Provider-wide execution and access register

The standing decision above applies to each row below and to future adapters.
This register was checked against provider documentation on 3 November 2026.
Advertised coverage is not proof of retained coverage or this account's access.

| Provider | Existing acquisition owner and resources | Coverage and access limits |
| --- | --- | --- |
| API-Football | `ProductSync` / `HistorySyncWorker`; fixtures, results, standings and enabled lineup/injury context; additional capability ports | League/season coverage and credentials are account-specific. Request the native season and honor observed plan denials and persistent daily/minute quotas. [Official rate limits](https://www.api-football.com/news/post/how-ratelimit-works) and [coverage guidance](https://www.api-football.com/news/post/how-to-get-started-with-api-football-the-complete-beginners-guide) do not authorize a larger plan. |
| football-data.org | Existing explicit-crosswalk history fallback; competition fixtures, results and standings | v4 resources and historical access depend on subscription. The free plan advertises ten calls/minute; history is separately offered in paid plans. Keep the existing client pacing and entitlement failures. [API reference](https://www.football-data.org/documentation/quickstart), [plans](https://www.football-data.org/pricing). |
| FotMob | `OperationalProviderSync`, `provider_history_scopes`, `fotmob_browser`, `fotmob_discovery`, and `FotmobSource`; hybrid Path A API (when permitted), Path B SSR `__NEXT_DATA__` + XML sitemaps (`/sitemap/en/leagues.xml`), Path C Playwright rendered DOM fallback/reconciliation; calendar/season results, match stats, events, shotmaps, lineups, coaches, and player stats | Seasons come from native catalogues and sitemaps; public SSR pages carry `Cache-Control: s-maxage=3600` (classified cached/delayed, never real-time live). Unsigned `/api/data` requests return HTTP 401 and `robots.txt` disallows `/api/*` for generic agents; MatchForge never forges signatures or bypasses controls, backing off refused API calls and routing through public HTML/sitemap/browser pathways. [Published terms](https://www.fotmob.com/tos.txt) restrict automated/systematic use; the owner decision is recorded separately. |
| PitchAPI | Existing operational client, season checkpoints and `PitchApiSource`; results, events, shots, statistics, lineups and ratings | [Reference](https://pitchapi.dev/) advertises catalogue history from 2021 and no daily allowance, with a fair-use burst guard and `Retry-After`. Missing analytics remain missing. Current access does not establish historical knowledge or compatible xG-series identity. |
| OpenFootball | Bulk JSON importer; **suspended** (see [Provider admission](#provider-admission)) | [football.json](https://github.com/openfootball/football.json) publishes public-domain fixtures/results, with season directories from 2010/11. File coverage and update completeness vary; it does not supply event, player, injury or xG data. |
| Football-Data.co.uk | Existing bounded CSV/ZIP discovery, immutable manifests and bulk importer | Results/statistics columns differ by country and season; odds remain outside baseline features. [Column notes](https://www.football-data.co.uk/notes.txt) and the [fair-use policy](https://football-data.co.uk/contact.php) distinguish personal/academic use and light automated downloads (at most twice weekly) from heavy automated training projects. The catalogue returned HTTP 429 during this review; do not evade it or infer a complete current catalogue. |
| StatsBomb Open Data | `SourceAcquirer`, pinned adapter and canonical ingestion | [Open repository](https://github.com/statsbomb/open-data) supplies selected competition/seasons, events, lineups and selected 360 files. Preserve its licence and attribution. Broader acquisition does not resume paused model research, protected evaluation, 360 normalization or automatic product-history admission. |
| Flashscore | `FlashscoreSource` and native normalizers through the existing source pipeline; experimental retained summaries, events, statistics and lineups | [Terms](https://www.flashscore.com/terms-of-use/) restrict substantial extraction and automated requests. Public pages are research evidence, not an undocumented API contract or provider-native crosswalk. |
| Soccerway | `SoccerwayClient` (daily listings, the live change feed and complete competition result pages) through `OperationalProviderSync` in scheduled result recovery, historical backfill and primary live scores ([Soccerway result recovery](#soccerway-result-recovery)); research feeds through `SoccerwaySource` and the shared native contracts | [Terms](https://www.soccerway.com/terms-of-use/) impose extraction/automation restrictions; Soccerway has granted MatchForge no permission, and the owner's standing decision is not one. Public pages and existing public feeds, plus the browser's public `dlie2` lineup and `epmsd` player-statistics queries as expressly authorized by the owner on 26 November 2026. At most one request every two seconds, with the shared cooldown and no login, CAPTCHA or protection bypass. Flashscore and Soccerway are both Livesport services: their agreement is never independent corroboration. |
| TotalCorner | Documented candidate; no configured production adapter | [Official API](https://www.totalcorner.com/page/api) requires a VIP token and account timezone/language; it advertises history from 2014 and 30 requests/minute in ten-second windows. No new subscription, token or paid boost is authorized by this task. |
| Sportmonks | Existing external-prediction integration, not a general historical import adapter | [Football API](https://www.sportmonks.com/football-api/) offers results, player/context resources and optional xG. An existing prediction token does not establish historical data entitlements. Keep prediction collection separate from model inputs. |

Use the existing provider-specific command or capability port rather than adding
a second acquisition engine; a single provider engine should support multiple
acquisition pathways when needed. Before enabling a new provider or materially
redesigning an existing one, complete the evaluation, strategy documentation,
fallback/reconciliation checks, and measurable acceptance criteria required by
the [Hybrid provider acquisition standard](#hybrid-provider-acquisition-standard),
and establish its native resource/schema contract, actual credentials and
coverage, runtime policy, immutable retention/provenance, and normalization
support. Unknown support stays unknown. Resource capabilities and source
registrations do not by themselves admit identities, complete a season, or
qualify forecasting markets.

For measurements, count retrieved resources, parsed records, admitted identities,
eligible history and newly available forecasts separately. Live background-worker
additions are not attributable to a controlled recovery run. Preserve a fixed
knowledge cutoff for before/after historical comparisons and record the actual
later admission time.

Each provider declares an immutable `ProviderCapabilityV1` before it is enabled. The declaration
records terms status, supported competition/season scopes, resource-level historical coverage,
update semantics, cursor/webhook support, rate limits, credential references, and adapter version.
The registry stores only non-secret credential references; API keys and tokens never belong in the
capability declaration.

The current StatsBomb Open Data adapter declares World Cup 2022, Premier League
2015/16, La Liga 2015/16, Liga F 2023/24, and Serie A 2015/16 scopes. Serie A
`12/27` is authorized only for research qualification of pinned fixtures,
events, and lineups; its declaration does not admit it to Evaluation V2 or
authorize model implementation. Its commit-pinned snapshot contract is enabled
for research use without a credential reference. This registry describes capability, not global
source authority; later reconciliation policy remains responsible for field-level source selection.

Provider roles use the versioned `tier_a` (event intelligence), `tier_b`
(match/statistical enrichment), and `tier_c` (market benchmark) vocabulary. A
provider may declare more than one role; roles describe supplied capability, not
trust priority. StatsBomb Open Data is currently declared as `tier_a` only.

### Soccerway result recovery

`recover-results` runs Soccerway after FotMob and PitchAPI and before
API-Football, so a final Soccerway recovers spends no API-Football quota
([soccerway_recovery.py](../python/football/src/football/product/soccerway_recovery.py)).
`MATCHFORGE_SOCCERWAY_ENABLED=false` turns it off; it is on otherwise. Each run
is bounded:

| Step | Rule |
| --- | --- |
| Listings | The daily listing (`f_1_<offset>_0_en_1`) serves seven UTC dates on either side of today. Today's and yesterday's are read again after 15 minutes, two or three days old after 3 hours, older after 12 hours; tomorrow's after 1 hour and later upcoming days after 3 hours (never past the start of the listed day). |
| Competitions | Up to six result pages a run: competitions already admitted that hold missing finals first, then competitions whose recently listed matches meet the kickoff (±15 minutes) and a team name or alias of any verified fixture in a competition with missing finals. The page states its result count; the paging feed (`tr_…`) is read until the distinct results reach it, or the read fails as `SOCCERWAY_COMPETITION_INCOMPLETE`. Archived seasons are read when missing finals predate the page's season; `--soccerway-route <country/league-YYYY-YYYY>` reads any season now. |
| Retention | Every response is kept byte for byte (`operational/soccerway/…/*.txt`, its media type, URL, time and SHA-256). Every listed match becomes a retained observation; only a match that already resolves to one verified fixture reaches identity resolution, so unrelated listings never open review cases. |
| States | The client's `eventStageTranslations` table: Full-time is `REGULATION_90` with the full-time result (`AT`/`AU`), After Extra Time is `EXTRA_TIME` with the after-extra-time result (`REA`/`REB`), After Penalties is `PENALTY_SHOOTOUT` with the played score and a decided shootout (`RPA`/`RPB`). Postponed, Cancelled, Interrupted, Abandoned, Awarded and Walkover carry no played score; Awaiting updates is not observed. A match with missing or contradictory scores is left out and reported (`SOCCERWAY_MATCH_REJECTED`). |
| Identity | Schedule corroboration (`schedule_corroborated_crosswalk_v1`, [schedule_corroboration.py](../python/football/src/football/product/schedule_corroboration.py)). Names only propose: a Soccerway team is admitted as a canonical team when at least three of its fixtures agree with that team's verified fixtures in one competition on kickoff (±15 minutes), orientation and opponent, no other team claims either side, no aligned kickoff contradicts it, and women's, youth and reserve markers agree. The competition is admitted when at least five fixtures align, no more than 20% of the touching fixtures carry conflicting evidence and exactly one competition qualifies. A team whose fixtures split across canonical teams nobody else claims exposes an unmerged MatchForge team: it is reported (`canonical_duplicate_teams`, with the canonical teams it votes for in `canonical_duplicate_team_groups`) and never mapped; each pair of those canonical teams becomes a team identity reconciliation candidate, merged only under R08's own gates. Accepted fixtures are written as `explicit_crosswalk` mappings with an `AUTO_ACCEPTED` decision; identity admission verifies the retained bytes and that decision before trusting them. When a competition aligns with the canonical competition its untrusted unscoped crosswalk already names, and every aligned fixture is already bound, the decision is recorded on an aligned binding seen in the mapping's own source snapshot, so a crosswalk demoted by a stricter re-qualification can be admitted again. |
| Results | The ordinary path: a missing final is applied, an `UNKNOWN`-basis final with the same score gains its basis, and a different final for a settled fixture is a `product_source_result_conflicts` row, not a change. Official results keep precedence. Settlement, history, form and standings follow the existing triggers. |
| Recovery | The shared recovery pass replays retained evidence and requests listings only inside their window; per-fixture outcomes are in `product_result_recovery_state`. Checkpoints are `product_provider_refresh_state` rows: an interrupted run resumes at the reads still due, failures back off from 30 minutes to 6 hours, and a competition that does not align is read again after three days. |

Soccerway does three jobs, each with its own run type, lane, schedule and Admin
metrics, so a failure in one never stops the others:

| Job | Run type and lane | Schedule | What it does |
| --- | --- | --- | --- |
| Recurring result recovery | `RESULT_RECOVERY` (`RESULT_RECOVERY`) | `MATCHFORGE_RESULT_RECOVERY_INTERVAL` | The table above. Soccerway runs whatever FotMob's and PitchAPI's health, not only when they fail. |
| Fixture sync | `SOCCERWAY_FIXTURES` (`SOCCERWAY_FIXTURES`), `soccerway-fixtures` | `MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL` (default `15m`; a scheduled start skips a claimed lane) | [Independent fixture acquisition](#soccerway-independent-fixture-acquisition) only. |
| Historical backfill and mapping repair | `SOCCERWAY_BACKFILL` (`SOCCERWAY_BACKFILL`), `soccerway-backfill` | Manual-only (automatic scheduling permanently disabled; `MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL` cannot reactivate it) | [Soccerway historical backfill](#soccerway-historical-backfill); fixture acquisition runs here only when selected dates intersect the daily listing window (or full history without the fixture lane). |
| Primary live scores | `SOCCERWAY_LIVE` (`LIVE_SOCCERWAY`), `soccerway-live` | `MATCHFORGE_OPERATIONAL_SYNC_INTERVAL` starts a session when none runs; off with `MATCHFORGE_SOCCERWAY_LIVE_ENABLED=false` | See below. |

#### Soccerway independent fixture acquisition

`acquire_soccerway_fixtures` makes Soccerway a fixture source on its own: it
does not need another provider, an existing fixture or a mapping first. It reads
the daily listing for yesterday, today and tomorrow, then the remaining upcoming
days the listing serves (up to seven ahead), and admits every listed match
through the shared governed pathway (`_ingest_observations` with provider-scoped
admission, kickoff revision and same-match consolidation). A listing that is
still fresh under the refresh rule above is not requested again: its retained
bytes are replayed, so repeat runs cost no requests and an outage still admits
what was already acquired. A failed, empty or partial listing removes nothing.
Identity conflicts are held with their reason. Each run reports per day and in
total: fetched, admitted, updated, mapped, held, failed, skipped and requests.

It runs on its own `SOCCERWAY_FIXTURES` lane (scheduled: the rolling window;
manual: the selected UTC days, up to seven days ahead, read even when fresh).
The general history backfill dispatches Soccerway history to `SOCCERWAY_BACKFILL`,
so it neither duplicates a lane's work nor waits on it. [Full Sync](#full-sync-order)
reads yesterday through tomorrow and leaves later days to this lane. With
`MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL=0` the fixture lane is off,
`SOCCERWAY_BACKFILL` acquires fixtures inline and Full Sync reads the whole window.

#### Soccerway post-match details

The scheduled and date-scoped Soccerway backfill also checks verified, finished
fixtures with exactly one active Soccerway binding. Recently finished matches
receive a check ahead of archive results. A Full History run starts with up
to one detail request for a verified fixture outside the recent window, before
replaying retained mapping evidence. Each schedule or results read that
uses the request budget gives one due historical fixture a turn before the
next route. The worker processes more of the same bounded batch when route
work leaves budget. Both date ranges and Full History include settled fixtures.
Page and detail requests share the existing ceiling and provider cooldown.

Rich detail checkpoints use `rich-match:` keys in the provider refresh state.
A fixture interrupted by the run budget gets priority when its checkpoint is
due. It can reuse the verified match page and completed feed snapshots. A
failed feed records its family and error and can reuse those snapshots on retry.
An unadvertised feed uses no request. The existing result and one-time recovery
ledgers retain their own checkpoints.

The match page must agree with the retained native fixture ID, kickoff and
ordered team IDs. It advertises statistics, lineups and player-statistic
availability independently. The worker uses the existing signed summary,
incident and statistics feeds and the public `dlie2` and `epmsd` queries.
The lineup's event participant IDs must agree with the match page. Player
statistics require an exact lineup player ID on one side. Canonical player
IDs come from existing trusted, time-valid mappings. Native player IDs and
unresolved identities remain visible in the retained evidence.

The operational resource store records immutable response bytes and hashes,
the match page and listing snapshots, acquisition time and findings. Validated
facts attach to the canonical fixture with `INELIGIBLE_POST_MATCH`. This
backfill does not alter result, settlement or model history. It treats
Flashscore and Soccerway as one source family. Existing nonempty event and
statistic resources from other sources have serving precedence. Unknown
fields and conflicting values stay in the original payload or normalization
findings. A legacy `0% (0/N)` pass value can establish an attempt count but
does not supply an accurate-pass count.

No separate backfill process starts at deploy. The normal Soccerway backfill
schedule resumes on the serving release; each run records rich-detail requests,
checked fixtures, admitted resource counts and findings in its durable summary.
Measure rollout coverage from distinct canonical fixtures with qualified
measurements and compare per-field, per-competition and per-season counts.

#### Soccerway primary live scores

Since #505 Soccerway is a primary live provider beside FotMob, with PitchAPI as
failover ([soccerway_live.py](../python/football/src/football/product/soccerway_live.py)).
In `primary` mode (`MATCHFORGE_SOCCERWAY_LIVE_MODE`, the default) Soccerway polls
every verified open fixture with exactly one Soccerway match, whatever FotMob and
PitchAPI report. A fixture is a target from five minutes before kickoff to 150
minutes after, or for up to four hours while MatchForge holds it in play (extra
time, penalties, a long interruption). `fallback` mode keeps the earlier
behaviour and polls a fixture only while neither FotMob nor PitchAPI covers it
(`PREFERRED_UNBOUND`, `PREFERRED_STALE` after
`MATCHFORGE_SOCCERWAY_LIVE_FALLBACK_AFTER_SECONDS`, default 150, or
`PREFERRED_NOT_PLAYING_AFTER_KICKOFF`).

Measured on 23 November 2026, the daily listing is served from a CDN cache. It
returns `Age` 57-148 s, which caused the slow updates seen earlier. The change
feed `r_1_1` is uncached (`Age` 0): each row names a match and only the changed
facts, with `AR` the source's update time. A change stays in it about 280 s and
appears 6-16 s after `AR` at a 15-second poll. Because that window exceeds the
listing's cache age, the listing of each target's day plus every later change is
the match's current state.

A run is one supervised session of up to `MATCHFORGE_SOCCERWAY_LIVE_SECONDS`
(default 3300, at most 3600), not a fixed 90-second window:

- it re-reads its targets every 60 s, so fixtures that kick off are added and
  finished ones dropped, and it ends when none is left (a run with no target
  makes no request);
- it polls the change feed every 15 s once a target has kicked off, every 60 s
  before;
- a failed poll doubles the interval up to 120 s; eight failures in a row end the
  session, and the next scheduled run starts a new one;
- if the feed could not be read for longer than 240 s it may have lost a change,
  so the listing is read again before anything more is observed;
- after each successful poll the latest retained observation of every unchanged
  match is confirmed current (`last_fetched_at`), so failover and freshness see
  Soccerway as live without storing unchanged rows. A held or rejected state is
  never confirmed.

Soccerway can publish a higher in-play score before its source timestamp
changes. A later delta for the same native match can advance the score if
both score pairs agree, neither side loses a goal, and independent evidence
does not corroborate the previous state. The original source timestamp and
response stay intact. Equal-clock goal reversals remain conflicts.

The `LIVE_SOCCERWAY` lane and the run lease (15 s heartbeat) keep one session at
a time; the operational schedule's next start is a no-op while one runs, and
`MATCHFORGE_LIVE_SYNC_MAX_RUNTIME` does not apply to these sessions. A crash or
restart loses only the in-memory merge: the next session reads the listing again.
Each run summary records sessions' targets, requests, failures, listing re-reads,
covered fixtures and the change lag (`AR` to fetch) p50/p95; Admin → Live Sync
shows them with feed availability. PitchAPI failover now counts a fixture as
covered when FotMob or Soccerway fetched it within
`MATCHFORGE_PITCHAPI_LIVE_FALLBACK_AFTER_SECONDS` (default 150, was 240), with
reasons `PRIMARY_UNBOUND`, `PRIMARY_STALE` and
`PRIMARY_NOT_PLAYING_AFTER_KICKOFF`.


When an open verified fixture lacks a Soccerway binding, the live session reads
the listing for its UTC kickoff day. It uses trusted competition and team IDs
and the existing fixture resolver to attach a unique native match, then polls
that native ID in the same session. Competing native IDs stay unbound and
appear in Resolution Center. The Live Sync session shows the number of
unmapped fixtures checked and new mappings.

Live discovery records the last fixture attempt, its retained listing and any
verified candidate IDs. An unresolved fixture can retry after the four-minute
feed retention window. A kickoff change makes it eligible sooner, and completed
bindings follow the normal live polling path. Live Sync shows the latest
attempt outcomes by reason for its monitoring window. Resolution Center →
Fixtures → Soccerway discovery shows the individual attempt, source snapshot,
and retry time. If historical replay reaches a proven fixture and the qualified
history guard refuses it, the same diagnostics keep the candidate and snapshot
with the collision reason. The guard continues to block the write until identity
reconciliation establishes which fixture owns the result.

Cross-year season labels can use the registered season key when one dated season
of the verified competition covers the kickoff and the source label names the
same years. Calendar-year seasons, overlapping periods and split-season labels
keep their own keys. Bulk archive occurrence IDs retain their original label.

A regulation final can reconcile a history-only copy under a cross-year label
when the independently retained score, ordered teams, competition and exact
kickoff agree. The fixture identity decision preserves both registered season
IDs and source snapshots. The existing history, report and settlement queues
receive the representative's verified result in the same transaction.

The same proof can supersede a legacy single-member `UNIQUE` decision for the
history-only copy. The worker matches and retains the preceding decision and
its evidence, and the new decision records the preceding identity and checksum.
Quarantined, reviewed and multi-member decisions stay active. If result
reconciliation fails, the binding, replacement and history writes roll back
together.

A failed listing request ends an uncovered live session as
`LISTING_UNAVAILABLE` and preserves the acquisition error. A session that loses
more changes than the feed retains discards its merged listing. During a
session, the live reader rechecks due listings every two minutes. An unchanged
score can be confirmed by the change feed while the last complete listing
covers that fixture and the feed remains continuous. A successful poll with a
bare empty body counts toward poll health and supplies no fixture confirmation.
A malformed response leaves the previous merged state intact, so the next valid
poll can still apply its changes. Unclocked score changes are retained and
block freshness until the canonical score accepts a complete clocked update
or verified facts from a refreshed listing. Missing or partial listing rows
leave freshness unresolved.

The live reader retries uncommitted observations with the same fetched time
and immutable response, up to four attempts in the session. An offered state
awaiting complete facts retains its raw change response. The next session
rebuilds its state from the source listing and change feed.

Competition schedule discovery includes routes with provisional fixture identities
and current or upcoming postponed and interrupted fixtures. A validated retained
results page can supply the schedule rows it already carries. The original
snapshot owns those rows. A complete embedded schedule satisfies the fixture
checkpoint for the remainder of its freshness window. A partial schedule leaves
the dedicated paginated fixture read due. Fixture bindings still require verified
identities and the existing corroboration rules.

Each acquisition pass checks due current and upcoming schedules before walking
current and archived result pages. Both use the same request and time budget.
Fresh schedule checkpoints leave the result pass free to continue.

New team and competition identity decisions make affected retained observations
due for corroboration again, even when the source bytes and fixture are unchanged.

The backfill checks prior refused alignments once per cross-year reconciliation
policy version and records the version on the existing checkpoint. While more
retained repair batches are due, the worker reads one competition between batches
so a long network traversal cannot consume every batch's time.

#### Live-score reliability baseline, 25 November 2026

[Issue #521](https://github.com/sir-radar/match-forge/issues/521) tracks the
follow-up. The operating API and web agreed on release
`r20261125T202046-08504e52` at the start of the sample. GitHub main was
`67655c3a`, which the release agent was preparing. The measurements below use
committed PostgreSQL records around 21:07 UTC and report their own denominators.

| Measurement | Result |
| --- | --- |
| Live runs requested in 24 hours | 162 total at the sample: 59 no targets, 11 session limits, 72 targets missing from the listing, 2 listings unavailable, 17 cancelled, 1 running |
| A completed session reaching its time limit to the next live worker start | 11 transitions, 60.12 s p50, 90.45 s p95, 104.97 s max |
| Fixture event recording to durable publication | 9,300 published events for 24–26 November fixture dates, 0.015 s p50, 0.852 s p95, 29.647 s max |
| Effective fixtures kicked off 3–48 hours earlier and still marked live | 22, all without a verified Soccerway binding. 15 had provisional fixture identities. The other 7 had verified identities and discovery found no verified candidate |
| Recent canonical finals with an agreeing retained Soccerway final | 264 fixtures, 6 with a Soccerway source timestamp, 94 with a score or status event recorded within five minutes of the selected observation |

For eight sampled stale fixtures, the last score or status change reached the
committed event log. None of those fixtures had a retained Soccerway
observation. This establishes an acquisition or identity gap for that sample.
A separate read of the public Soccerway daily listings returned 237 rows for
24 November and 250 for 25 November. Those responses cannot establish the
states of fixtures without a verified binding. The change feed was reachable
and returned 17 blocks in the same probe.

The runtime enabled Soccerway in primary mode with a 3,300 s live session.
Historical backfill had a ten-minute schedule, a 3,000 s run budget and a
900-request-per-hour budget. In 24 hours, 18 backfill runs ended at their time
budget, 16 were cancelled and 2 failed. Live and history held separate claims
with recent heartbeats during the database sample. The host had 16 GiB of RAM
and 8.63 GiB of occupied swap. One container sample put PostgreSQL at 869 MiB
and 192% CPU. The database had no blocked locks in the sample. These are
point samples and leave resource contention and release-time throughput to
be measured over a representative window.

macOS logged true idle sleep, maintenance dark wakes and full wake. A
35-second sleep on AC and a later full wake after an hours-long interval
show why an assumed continuously running host cannot establish polling
continuity. The release cycle also interrupted live and backfill work.
One cutover cancelled both lanes at 21:06:49 UTC and the next workers
started at 21:06:57 UTC.

A direct SSE probe received `ready` in 17 ms and heartbeats at 20.03 s and
40.15 s on the API. The operating home page opened one working same-origin SSE
connection in Chromium. A controlled freeze and resume followed by focus and
a persisted page restore left that connection in place. The browser code
returned early when the manager reported `live`. Code review also confirmed
the watchdog started only after the first message and a failed targeted HTTP
request discarded its pending IDs even when the stream stayed healthy.

Repeat the operating cohort on the deployed release with read-only,
time-bounded queries against `product_sync_runs`, `product_effective_fixtures`,
`match_provider_mappings`, `product_provider_fixture_observations` and
`product_events`. Join by fixture identity and verified native binding.
Compare the actual score and status across each boundary before calculating
latency. The published-event distribution excludes missing events. The
agreeing-final counts are lineage coverage, and a nearby event alone does
not show which provider caused it. The sample has no defensible end-to-end
provider-to-render or final-to-FT percentile. Measure source availability,
acquisition, commit, publication, browser receipt and render together for the
post-release sample, including misses and timeouts.

At the end of a successful active session, the worker commits its run
completion and releases the live lane. The Soccerway dispatcher then requests
the next live session immediately through the same lane. Queued manual
requests retain priority. Empty automatic sessions and provider errors use the
regular scheduling interval.

#### Cross-provider live resolution

Every provider's rows go through the same observation owner: identity
resolution, then `live_update_order`
([live_resources.py](../python/football/src/football/product/live_resources.py))
and the canonical lifecycle rules in the one canonical writer
([operational_store.py](../python/football/src/football/product/operational_store.py)).
Each provider's observation is retained with its provenance whether or not it
changes the displayed state. Between two providers:

- A provider clock (Soccerway's `AR`; FotMob and PitchAPI record none) more than
  30 s after the current state began proves the incoming state newer; a state
  MatchForge already held before the current one's clock is stale.
- A later match minute from another provider orders play, but never takes a goal
  back on its own.
- A score that goes back is a `SCORE_CONFLICT`: the displayed state is kept,
  unless the incoming provider ranks higher, its clock is newer beyond the
  margin and no independent provider holds the current score. Soccerway and
  Flashscore are one feed and never corroborate each other.
- A state that only advances (a goal, kickoff, a final that keeps every goal) is
  newer.
- Otherwise equivalent in-play evidence that carries its own clock is decided by
  preference: Soccerway, then FotMob, then PitchAPI.
- A final is held (`FINAL_CONTRADICTED`) while an independent provider's own
  clock shows play after it began. A held final never reaches settlement;
  settlement already holds any fixture whose providers' finals disagree.

When Soccerway sends the terminal stage before its score, the live reader
can accept a complete, consistent final score at the same source timestamp.
The later row must agree with the retained match identity and terminal stage.
Normal final and history qualification checks still apply. Result recovery
gives recent overdue LIVE and HT fixtures priority within the recent half of
a multi-date run. The other half serves the longest-waiting dates.

Refused states are kept once per disagreement in
`football.product_live_score_discrepancies` and resolved when a later ordered
state replaces them. Admin → Live Sync shows open and recent ones per provider.

#### Catch-up after host and database interruptions

The API starts the live providers and result recovery on startup when enabled.
Every two seconds it samples elapsed wall time, PostgreSQL readiness and
addresses on active network interfaces. A host gap, database outage or newly
attached address leaves one catch-up pending until PostgreSQL answers.
The network check reads local interface state without a provider request. An
upstream outage that leaves the interface unchanged still relies on normal
provider polling and backoff. The live-provider and result schedulers each take
one wake signal and submit their existing jobs. These submissions use the
normal lane claims and lease expiry checks. A worker that still holds a valid
claim keeps it.

Admin Live Sync shows recorded-to-published timings for fixture score and
status changes in the selected window, capped at the 5,000 most recent recorded
events. The pending count and oldest age cover unpublished rows visible to
the diagnostics query. These figures help distinguish an event backlog from
a provider delay. Browser receipt and rendering need a separate
trace correlated by change ID.

Use the API log entry `live synchronization catch-up requested` to find when
the schedules were notified. Check the next run's start, lane claim and
heartbeat in Admin → Live Sync for actual dispatch. A wall-time gap can also
reflect process suspension or severe host contention. Use macOS power logs
to distinguish those causes.

#### Soccerway historical backfill

The backfill refreshes the public Soccerway competition catalog to find
route candidates by registered geography and competition name. Fixture evidence
governs identity admission. The backfill selects those candidates and known
Soccerway competition routes that contain unmapped verified fixtures. Scheduled fixtures use the public competition
fixtures page and its paging feed. Completed fixtures with scores can qualify
for historical discovery. Schedule and result reads have separate checkpoints,
and the route selection gives earlier attempts priority. A retained observation
can attach using already-trusted competition and team IDs and a unique fixture
pair inside the existing kickoff tolerance. The attachment and any retained
final are processed in the same canonical reconciliation transaction.

A full-history backfill reads Soccerway's upcoming daily listings for dates
in the next seven days with unmapped fixtures. Positive offsets share the
existing request budget and use Soccerway's fixture kickoff timestamps.
An upcoming listing can stay fresh for up to 12 hours, ending by the
fixture date so today's refresh still runs. The worker reads due competition
fixture pages first, then upcoming listings, then result and archive pages
within the same budget. Backfill works through
its backlog continuously ([soccerway_recovery.py](../python/football/src/football/product/soccerway_recovery.py)).
It also targets retained Soccerway competitions that share at least three
distinct team names or aliases with a MatchForge competition holding verified
missing finals. It reads archived seasons covering fixture or score gaps, newest
first, including archives of competitions whose current season is still fresh. It makes passes
until nothing is due, `MATCHFORGE_SOCCERWAY_BACKFILL_SECONDS` (default 3000)
pass, or the source pushes back. The 40-requests-per-pass budget is gone:

- requests stay under `MATCHFORGE_SOCCERWAY_BACKFILL_REQUESTS_PER_HOUR` (default
  900, at most 1,800, the two-second pacer's limit), spaced on average by the
  ceiling;
- the spacing doubles (up to 60 s) after a failed or slow page and eases back
  after clean reads. Slow means over 8 s of fetch and processing time per
  request, excluding the pacer's own wait. A failed daily listing uses the same
  request budget and response to throttling as a failed competition page;
- A Soccerway HTTP 429 on the signed feed or a page sets the existing provider
  request budget's `deferred_until` deadline from `Retry-After`. Live, result
  recovery and history share it. Scheduled and queued manual Soccerway jobs
  wait for it to expire. Other providers and retained-result replay can proceed.
- HTTP 403 pauses backfill for 60 s, then 240 s. A third stops it with
  `SOCCERWAY_HTTP_403` as its blocker.
- the run summary records elapsed time, requests per hour including time
  spent repairing mappings, pacing, passes and why the run ended
  (`NO_DUE_RESULT_ROUTES`, `TIME_BUDGET`, `REQUEST_BUDGET`, `MANUAL_QUEUED` or a blocker).
  Routes in cooldown and fixtures with missing mappings or source evidence can
  remain open when there are no due routes.

It shares recovery's per-route checkpoints, so neither re-reads a page the other
just read, an interrupted run resumes at the pages still due and pages are
retained once by their SHA-256. Finals are applied through the same retention
and corroboration owners as recovery's. Backfill writes no per-fixture recovery
state, so it never delays recovery's own schedule.

Data Sync → Advanced operations accepts inclusive UTC fixture dates across
competitions and seasons. A through date alone selects one day. Select
**Full History** to use the same backlog as scheduled runs. Scoped runs use
retained observations and complete source pages to corroborate identities.
The observed and canonical kickoffs must both be in scope to apply a result,
create a match binding, or move a fixture. Scoped runs leave global mapping
repair and duplicate reconciliation to full-history work. They do not advance
the full-competition alignment checkpoint.

A competition schedule conflict remains open. Soccerway can attach an
undisputed final within that competition when its existing competition and
team mappings prove a unique exact kickoff and an eligible independent
source already holds the same ordered teams and regulation score. The
binding links to the independent snapshot. Fixtures with disputed
participants, quarantines, or recorded result conflicts still require review.


Manual requests wait in `football.product_sync_runs` until their own lane is
available. Equivalent waiting or running requests join the same run. On a
manual backfill request, an automatic run finishes its current route checkpoint
and its associated writes, then yields. After one manual run, automatic
recovery resumes from due checkpoints and can yield again for the next request.
Ending a run keeps all committed evidence, cooldowns and route freshness.
Queued requests survive API restart. A run interrupted after execution starts
can be retried with its original scope from Admin.

Live Sync → **Sync Soccerway Now** uses the current live window by default.
Optional inclusive UTC dates filter the fixtures already eligible for that
window. Dates outside the current window need historical backfill. A queued
date-scoped live request is checked again before polling, since its live window
can expire while it waits.

An archived season's freshness adapts: seven days after its first complete read,
then double the previous freshness each time its pages return byte for byte
unchanged (at most 90 days), and one day after a read that found changes. A
result dispute recorded on a fixture the season holds, after its last read,
makes it due at once (`SOCCERWAY_ARCHIVE_INVALIDATED`). The current season is
read every 12 hours while it holds missing finals.

Each full-history pass repairs a batch of up to 40 competitions with validated,
unbound observations before selecting routes. It starts with the least recently
checked competitions and gives scored finals priority when checks are equally
recent. Existing mappings and missing finals do not determine whether retained
evidence can be reviewed. New bindings can open more discovery routes in the
same run. The pass repeats while reads or repairs advance the backlog, within
the run's time and request limits. Alignment checkpoints record when the evidence
read started so observations and identity admissions made during that pass can
trigger the next one. Earlier aligned checkpoints receive a one-time retained
replay. The next run uses the stored alignment checks and refresh checkpoints
to resume. Schedule corroboration admits only
what the schedules prove and applies each proven final through the usual
owners. Every other outcome is kept in
`football.product_provider_competition_alignments` and listed in Resolution
Center → Identity as an unmapped provider competition, with the reason
(`TOO_FEW_ALIGNED_FIXTURES`, `CONFLICTING_SCHEDULE_EVIDENCE`,
`AMBIGUOUS_COMPETITION`, ...), the best candidate and the evidence counts. Names
never map anything on their own.

Since 23 November 2026 the home page no longer embeds the public feed header
(`window.environment`); the client signs feeds with a competition results page.

### Historical count-statistics recovery

V3 R09_STATS recovers full-match corners, cards and the referee from evidence
MatchForge already holds; it downloads nothing
([statistics_recovery.py](../python/football/src/football/product/statistics_recovery.py)).

| Aspect | Behaviour |
| --- | --- |
| Run type and lane | `STATISTICS_RECOVERY` on the `STATISTICS` lane only, every `MATCHFORGE_STATISTICS_RECOVERY_INTERVAL` (default `30m`, `0` turns it off). It never holds or waits for a live, result-recovery, bulk or Soccerway lane. |
| Durable work | One R06 `NORMALIZATION` work item per retained Football-Data.co.uk resource and CSV member (competition, season and revision), semantic key `statistics:football_data_uk:<sha256>:<member>`. Revisions become available at their acquisition time, so the first availability of a fact is kept. A run claims only these items, at most 60 within 600 s. |
| Failures | Missing or altered retained bytes block the item until new evidence (`STATISTICS_EVIDENCE_UNAVAILABLE`); an unreadable member fails alone (`STATISTICS_PAYLOAD_MALFORMED`); database errors retry with backoff. Other items continue. |
| Publication | Typed observations through `football.publish_fixture_statistic_observations` for qualified bindings only; see [the receipt](evidence/v3-r09-stats-football-data-observations-2026-11-29.json). |
| Reconciliation | Each run then projects up to 2,000 new FotMob, PitchAPI and Soccerway observations and decides up to 2,000 qualified fixtures ([rules](evidence/v3-r09-stats-reconciliation-2026-11-29.json)). |

#### Measured historical statistics depth

Measured on 29 November 2026 ([receipt](evidence/v3-r09-stats-provider-depth-2026-11-29.json));
verified availability is kept apart from untested assumptions.

| Provider | Verified | Unknown |
| --- | --- | --- |
| Football-Data.co.uk | Retained corners, cards and referee for 22 divisions since 2000/01 | Divisions not in the archives |
| Soccerway | Corners and cards for every sampled 2019-2021 match and one competition through 2026; three sampled competitions summary only | Before 2019; unsampled competitions |
| FotMob | Premier League corners 2010-2024 samples, statistics-block yellow cards from 2018; three sampled competitions without statistics | Unsampled competitions and seasons |
| API-Football, official sources | Nothing measured | All depth (no statistics capability port; budget owned by R12) |

### SoccerVital live scores and daily results

SoccerVital republishes API-Football: its numeric match IDs are API-Football fixture IDs
(1,043 of 1,043 shared IDs named the same teams on 13 December 2026). The two are one feed,
never two sources: neither confirms the other (`live_resources.FEEDS`,
`football.same_provider_feed()`). A match binds only to the verified fixture API-Football's
accepted mapping serves, after both team names and the kickoff agree
(`shared_feed_identity.py`). SoccerVital never creates a fixture, and the predicted scores
on its schedule pages are never read as results.

| Job | Run type | Schedule | What it does |
| --- | --- | --- | --- |
| Live scores | `SOCCERVITAL_LIVE` | Every operational tick (`MATCHFORGE_OPERATIONAL_SYNC_INTERVAL`); off with `MATCHFORGE_SOCCERVITAL_LIVE_ENABLED=false`, which also turns the daily job off | Reads the live page and its score changes, stores scores, status, minute and up to 10 matches' events, and reads the result page of each match that left the live page (at most 20 per poll). The first poll of a UTC day stores the day's full match list. |
| Daily results | `SOCCERVITAL_SYNC`, mode `post_match` | Once a day from 03:30 Africa/Lagos (02:30 UTC) | Reads every listed match that has no final, no events or is due its one recheck, by its own ID, in kickoff order |
| Manual | either, from Admin or `soccervital-sync --mode …` | On demand | Unchanged, plus `post_match` |

**Why 03:30.** The site dates its list in UTC and drops a day's list at 00:00 UTC, so the
list must be kept before then; result pages stay readable by ID for at least 30 days. A
match that kicked off at 23:30 UTC has ended by 02:30 UTC. Matches finish in every hour, so
no time catches them all: an unfinished match stays in the queue for 7 days and is then
counted as expired.

**Recovery.** The retained observations are the queue. A match leaves it when its final and
events are stored, so an interrupted or failed run continues where it stopped and repeats
nothing. One failed page leaves only that match waiting. The run stops after 8 failures in
a row, at 3 hours, or at once when the site refuses access (401, 403, 429); it is then
recorded as failed and retried after 30 minutes, at most 4 failed runs per day. A final is
read once more, at least 3 hours after it was stored and within 48 hours of kickoff. The
site can show a wrong score just after full time, so the nightly run rereads the finals
live polling stored that day. A correction is kept as a new observation.

**What the site has.** Scores, status, goals, cards, substitutions and penalties. It has no
lineups or match statistics; half-time scores are not shown, and a shootout score appears
only as status text. Admin → Live Sync shows both jobs' last success, matchday,
competitions, matches found, processed, incomplete and failed, events, and the backlog.

**Before 13 December 2026.** SoccerVital was enabled but contributed nothing: staging only,
no live run ever, one manual sync, and 1,893 stored observations bound to no fixture. Otherwise
only Full Sync read it. Its finals agreed with every independent
provider that had one (Soccerway 382 of 382, PitchAPI 35 of 35, FotMob 19 of 19).

### Full Sync order

**Daily run.** The API starts one Full Sync at 01:00 `Africa/Lagos`, whatever the host's
timezone, as the same `ALL_DATA` run **Run Full Sync** starts on Admin Data Sync; the run
records `FULL_SYNC_SCHEDULE` or the Admin as its `initiator`. A Lagos day has one scheduled
run, whose identity is derived from the date, so a restart or a second API process cannot
start it twice. A start missed while the API or the host was down is made up until 06:00
Lagos; a deployment or restart after that starts no bulk run that day, while an interrupted
run is still resumed. A start refused because another bulk run holds its lanes is tried
again every minute. `MATCHFORGE_FULL_SYNC_SCHEDULE=off` turns the daily run off.

The daily run adds no schedule and removes none. The Soccerway fixture lane, external
prediction collection, scheduled history, live scores, result recovery (including
SoccerVital's 03:30 post-match retrieval) and every provider's manual sync keep their own
cadence; the lane gates below keep Full Sync and a provider's own run from reading the
same listings at once.

Full Sync (`ALL_DATA`, `sync-all`) schedules steps by what each one needs
(`football.product.full_sync`). A step starts once its needs have ended, whatever their
outcome:

1. **API-Football fixtures** first; every other step needs them.
2. **Every other provider at once**: Soccerway, PitchAPI, SoccerVital and the archives
   (OpenFootball, then Football-Data.co.uk, which share a sync lane), beside API-Football's
   history queue. Fixtures are then filled from the history they stored.
3. **External predictions**, after the providers whose fixtures they are matched to, and
   after SoccerVital, whose site serves both.
4. **MatchForge predictions**, after the providers admitted to `CANONICAL` data. They do not
   wait for a staging-only provider or external predictions.
5. **FotMob**, after everything else: retained mapping repair, acquisition, then mapping
   convergence.

Official sources are not a Full Sync step: they keep their own
[daily reconciliation cycle](#daily-official-reconciliation) from 07:00 `Africa/Lagos`, after
the night's matches in the Americas have ended.

Predictions wait at most 20 minutes for their inputs after step 1. They then start, record
which inputs were missing, and run once more if one arrives before FotMob. When every
provider they read from failed, they are deferred instead. Full Sync refreshes no
predictions after FotMob; the scheduled pending-forecast refresh is separate and still
picks up changed fixtures once Full Sync releases the `FORECASTS` lane.

**Eligibility.** `full_sync_providers()` lists the adapters; a new provider needs an entry
there and joins the daily run, the dashboard and step retries; a test fails while a provider
the API can sync has none. API-Football is not in that list: its two steps (fixtures, then
the history queue) always run first, and every other step waits for its fixtures. The installation setting and the provider control ledger decide whether one runs. A
disabled or suspended provider is `SKIPPED` (`reason` `DISABLED` or `SUSPENDED`), and Full Sync never changes
its controls. Access cooldowns, retry-after times and exhausted budgets defer the step
and record when it may run again (`reason` `UNAVAILABLE` while a provider keeps refusing
access). External sources come from their own registry.

**Busy providers.** A provider whose own lane is running is not read twice: its step waits
in the queue, without using a slot, for up to 20 minutes (FotMob 60) and uses that run's
result when it succeeded and covered the same days. FotMob and PitchAPI yield again to a
scheduled run that starts meanwhile. The Soccerway and SoccerVital fixture schedules wait
while Full Sync reads them.

**Retries.** Lock and statement timeouts, lost connections and server errors are tried up to
three times, with exponential backoff and jitter. Refusals (401, 403, 429) and defects are
not. At most four steps run at once, or two while at least six database sessions wait for
locks, 75% of connections are used or the host load reaches four per CPU.

One failed step is also retried alone, as its provider's own manual sync for the same
dates, from the step on Admin Data Sync.

`summary.pipeline` records every step's status, times, attempts, records acquired and
processed, reason and next retry, and
the overall outcome (`SUCCEEDED`, `PARTIAL` or `FAILED`), and is updated while the run is
active. The run itself is `FAILED` whenever a step failed or timed out. A retry, or the
automatic resume after an API restart or a lost worker, keeps the steps that succeeded for
the same dates in the last six hours, and repeats predictions only when one of their
inputs brought new data.

### Operational provider transport

FotMob's Python adapter uses ordinary `www.fotmob.com/api/data/` JSON endpoints.
The MIT-licensed [FotMob-API](https://github.com/writeshh/FotMob-API) informed its
endpoint and cache mapping.

Since 30 November 2026 FotMob refuses every unsigned `/api/data` request with
HTTP 401 and `x-mas-rejected: missing`. Its `robots.txt` disallows `/api/*` for
generic agents. MatchForge does not compute or forge the `x-mas` signature,
because that would bypass an access control. The public pages, which `robots.txt`
allows, server-render the same JSON in `__NEXT_DATA__`:

- `/leagues/{id}` and `?season=` give the whole season's fixtures, results, table
  and rounds.
- `/match/{id}` gives match details: events, lineups, statistics and shot map.

These pages use the API's native IDs, so both methods feed one FotMob provider
identity and cannot create duplicate fixtures.

`MATCHFORGE_FOTMOB_ACQUISITION` selects `auto` (default), `api` or `web`. In
`auto`, a 401 or 403 refusal switches to public pages; an outage is not treated
as a refusal. The refusal is recorded as `api-access` in
`product_provider_history_discovery`. Runs skip the API for 1 hour, then the
backoff doubles per consecutive refusal up to 24 hours. A successful probe clears
it. Pages are requested with gzip: a league page is 137 kB instead of 1.19 MB, and
the transport bounds the decompressed body.

FotMob has no server-rendered daily listing, so the daily sync assembles each day
from the league pages of competitions with retained FotMob fixtures within a day
of it, capped by `MATCHFORGE_FOTMOB_WEB_MAX_LEAGUES` (default 200). The copied
rows keep the source page URLs and hashes. A league page that fails is skipped
and is not requested again in the same run. Pages use the same request budget and
429 handling as the API, at least 1 s apart.

The pages are CDN-cached for up to one hour, so they are suitable for fixtures,
results, kickoffs and statuses but are not a live-score source. The sync summary
reports the method used, the API refusal and page failures under `acquisition`.
Team, player, search and transfer resources remain API-only. Provider trust and
fetch permission are unchanged: the owner's FotMob suspension still stops every
request until it is lifted.

League pages are retained as snapshots (`league-page-{id}`) and reused for 20
minutes across runs. The daily scope combines two sources:

- retained FotMob fixtures within a day of the date;
- FotMob mappings of competitions whose canonical fixtures, from any provider,
  fall in the same window.

The second source finds leagues whose retained FotMob schedule is stale. Stage
IDs (9xxxxx, 1000xxxxxx) return 404 for a league page and cool down for 7 days;
failed pages cool down for 1 hour. The match page of a retained match in the stage
names its `parentLeagueId` (943230→42, 942853→161, 938794→9138). The client reads
the parent page instead and records `league-parent-{stage}` for 30 days, and the
daily scope then requests the parent directly. Parent-page rows use the parent ID,
like the API's `primaryId`.

FotMob stamps an unset kickoff time as 00:00 UTC (140 Ligue 1 rows on
7 December). League-page rows don't flag it, so the page reader marks an unplayed
midnight row `kickoffTimeUnconfirmed` and reads `matchDateTbd` from its match page
(at most 40 per run, retained 6 hours). Only an explicit false keeps the time;
otherwise the kickoff is stored date-only. API rows keep their time unless FotMob
flags them, so real midnight kickoffs (Americas evenings) are unaffected.

FotMob public-page coverage, checked on 7 December 2026:

| Data | Page and field | History and scope | Status |
| --- | --- | --- | --- |
| Fixtures, kickoffs, statuses, scores | `/leagues/{id}[?season=]` `fixtures.allMatches` | Full seasons; PL 2010/11 380/380; CL from 2010/11 | Implemented |
| Daily listing | Assembled from league pages | Mapped and observed leagues | Implemented |
| Season catalogue, rounds, standings | League `allAvailableSeasons`, `fixtures.fixtureInfo`, `table` | Same as above | Seasons used by discovery; standings not consumed |
| Cup brackets | League `playoff` | Cups | Not consumed |
| Match details: events, lineups, formations, substitutions, statistics, xG, shot map, momentum, H2H, unavailable players | `/match/{id}` | Per match | Implemented (`match_details`); same consumers as the API |
| Teams, squads, coach history | `/teams/{id}` `fallback.team-{id}` | Current | Available; API-only in the client |
| Players | `/players/{id}` `data` | Current | Available; API-only in the client |
| Competition discovery | `sitemap/en/leagues.xml` (390 leagues); match `parentLeagueId` for stages | Sitemap is partial (160 of 470 mapped IDs); pages work by ID without it | Mappings and stage parents drive discovery; sitemap not used |
| Live scores | League and match pages | CDN-cached up to 1 h | Not a live source; Soccerway and PitchAPI stay live |
| Search, transfers, `allLeagues` | No page equivalent | n/a | API-only |

Against retained FotMob observations for six top leagues, every current-season
native ID matched, with 0 score and 0 team differences. Kickoff differences
(0–192 per league) were stale retained schedules that the pages correct; for
example, Elversberg v Stuttgart moved to 6 December 16:30 UTC, which matches
Soccerway. Cup results with `AET` and `Pen` keep the API's reason codes.

PitchAPI sends its server-side token and requests
`status=all` for fixture listings. Live lanes have priority over bulk history.
API-Football reads daily and minute quota from distinct response headers,
defers on `Retry-After` and keeps missing header values unknown.

API-Football suspends accounts that call it through a VPN. Before sending any
request, `ApiFootballClient` verifies via Cloudflare's trace endpoint that the
host's traffic does not leave through WARP (`require_vpn_off`). Verified
`warp=off` / `gateway=off` state may be cached briefly within a bounded TTL
(`MATCHFORGE_API_FOOTBALL_VPN_CHECK_TTL_SECONDS`, default 30 s, max 120 s) and is
invalidated immediately—along with pooled HTTP connections—on any error,
unexpected field, egress IP change, or WARP-on signal. If WARP is on, or its
state cannot be confirmed, the request is refused with `ApiFootballVpnBlocked`
before it uses quota or reaches the provider, and the work is deferred for at
least five minutes. Other providers are not checked and continue. The check
detects Cloudflare WARP only, not other VPN products.

#### PitchAPI live snapshots (gate 4)

Owner decision `AUTHORIZE_UNIFIED_P05_RELEASE_AND_FOLLOW_UP_GATES_V1` approves
PitchAPI live scheduling under section 3 of the
[P03 follow-up plan](architecture/unified-redesign-2026-11-10/p03-follow-up.md).
The scheduled `PITCHAPI_SYNC` run polls `GET /v1/matches/{id}/live` after its
date listings, only when `MATCHFORGE_PITCHAPI_LIVE_ENABLED=true` (default off;
setting it to anything else is the rollback):

- Targets: PitchAPI matches whose latest observation is bound to a verified,
  non-duplicate canonical fixture, with no second PitchAPI match on that
  fixture, from 5 minutes before kickoff to 150 minutes after it.
- Mode: FotMob is primary. In the default `MATCHFORGE_PITCHAPI_LIVE_MODE=fallback`
  a target is polled only when FotMob is not bound to the fixture, its last
  fetch is older than `MATCHFORGE_PITCHAPI_LIVE_FALLBACK_AFTER_SECONDS`
  (default 240, two sync intervals), or it has not reported play 3 minutes after
  kickoff; such matches are polled first. `all` polls every target. Polling
  stops once the canonical fixture is final.
- Limits: at most `MATCHFORGE_PITCHAPI_LIVE_MAX_MATCHES` (default 20, at most
  60) a run, at most 60 live requests a minute per key counted across runs,
  10 seconds per match, no transport retries. A 429 or an active
  `Retry-After` stops the run and defers the whole key through the existing
  request budget.
- Publication: each snapshot goes through the normal observation and
  canonical-publication path and must re-resolve to the same fixture with
  matching team identifiers. Its observation time is PitchAPI's own
  `fetched_at`, so a stale snapshot keeps its original time and loses to
  newer FotMob or listing facts. Browser delivery is the P04 committed-event
  log over SSE; there is no PitchAPI-specific channel.
- Monitoring: each run's summary has a `live_snapshots` block (requests,
  accepted, refused with reasons, canonical updates, rate-limited, stale,
  oldest snapshot age, fallback reasons, matches left to fresh FotMob). The
  Live Sync page shows the switch and those totals for the selected window and
  reloads on `admin:sync` events.

PitchAPI documents no push delivery (no webhooks, WebSockets, SSE or
streaming; checked on pitchapi.dev on 16 November): the live route is polled,
at most 60 requests a minute per key and every 10 seconds per match, with
`Retry-After` on 429. It lists 77 leagues and no daily quota.

On 16 November a read-only census of the 3 days before found 76 in-play
fixtures. FotMob observed all 76 live, 12 (16%) had a verified PitchAPI
binding and the PitchAPI date listing never reported one as live. A repeat on
65 served verified in-play fixtures found PitchAPI bound to 12, 4 more
qualified by the reviewed-mapping rules, 4 with only one team matching and 45
with no PitchAPI match at all, mostly women's leagues, Portugal's Segunda Liga
and Central American leagues outside its catalogue. Over the same days
FotMob's successful runs were a median 111 s apart (p95 493 s), with 99 gaps
over 5 minutes (about 41 hours in total) and 117 failed or cancelled runs, so
PitchAPI's measured value is as a fallback, not a second primary.
Activation on the operating stack needs the measured rehearsal and thresholds
of the follow-up plan first; this code does not enable it.

Detailed operational FotMob/PitchAPI observations are development-only.
Their conservative knowledge time is actual acquisition, so only subsequent
eligible cutoffs may use them. Production forecasts and protected evaluations
do not consume these observations.

Keep original download bytes and registration times. OpenFootball and
Football-Data.co.uk use immutable `HistoricalSourceManifestV1` records for
new imports. Football-Data.co.uk ZIP decoding accepts only bounded stored or
deflated members, checks paths, types and declared sizes, and decodes in memory.
Limits are controlled by the existing `MATCHFORGE_ARCHIVE_*` settings.
Legacy path-digest evidence and the applied binding repair are documented in
[the recovery record](operations/fduk-manifest-path-digests-2026-11-12.md).

### Research and Evaluation V2 are separate qualification levels

Ordinary private research follows the provider-wide standing owner decision
under **Project use policy**. Research acquisition and technical feasibility
must be evaluated separately from third-party contractual permission. Record
published terms, current account entitlements, source capabilities, restrictions,
and observed technical access accurately; do not infer provider consent from
public accessibility or from non-commercial project status. Within existing
approved request budgets, Codex may research and execute bounded acquisition
without repeatedly asking for the same project-owner approval. New spending,
new accounts, expanded paid quotas, bypasses of access controls, and any other
separately governed actions remain subject to their existing authorization rules.

Research acquisition is not Evaluation V2 qualification or publication
approval. Provider-specific source limits, immutable retention evidence, model
provenance, point-in-time requirements, and the evaluation firewall remain
independent gates. A source unsuitable for Evaluation V2 can still be studied
and reported as experimental evidence without silently promoting its outputs.

Research contract fixtures and sanitized, bounded technical checks do not
qualify a provider for Evaluation V2. Evaluation qualification additionally
requires complete frozen coverage, exact source and xG-series identity,
permitted immutable retention, correction/revision lineage, stable traceable
identifiers, source hashes, and every applicable corpus and firewall rule.
Experimental outputs must be labelled `EXPERIMENTAL_ONLY` and cannot be used as
Evaluation V2, promotion, or production evidence.

`validate_pitchapi_audit` is the offline PitchAPI qualification boundary. It
accepts externally supplied fixture manifests, match-scoped shot responses, a
sanitized request log, a predeclared request budget, and explicit qualification
evidence. It performs no network or persistence operation. It separately emits
technical and Evaluation V2 dispositions, treats missing shot resources as
missing rather than zero, accepts only explicit regulation periods, identifies
penalties only by provider situation, rejects non-finite/out-of-range xG and
mixed xG-series claims, and never includes raw payload values in its report.

The owner-authorized full-season audit completed for Bundesliga 2023/24 and
Ligue 1 2022/23: 686/686 match-shot resources, 17,873 finite in-range shots and
244 explicit penalties, with no observed missing, malformed, duplicate,
period, situation, xG or team-membership error. This establishes current
technical completeness for those two audited snapshots only. It does not
establish the upstream xG
supplier/model/version, cross-season series identity, correction and revision
history, provider-ID stability through rebuilds, or historical point-in-time
availability. PitchAPI's xG remains outside Evaluation V2. See the [readiness assessment](evidence/evaluation-v2-readiness-assessment-2026-09-23.md).

Offline contingency preparation adds an evidence-backed PitchAPI xG-series
gate and provider-neutral synthetic corpus firewall. These are validation-only:
they do not fetch, retain, register or normalize provider data. A production
adapter remains blocked until an approved fixed export supplies exact schema,
revision, model, correction, ID-migration and retention evidence. The current
Git-specific `SourceManifestV1` and `DatasetManifestV1` must not represent an
API snapshot with a fabricated Git SHA. See the [contingency preparation
record](evidence/pitchapi-contingency-qualification-preparation-2026-09-23.md).

That qualification restriction concerns the Evaluation V2 adapter. The existing
operational PitchAPI client and historical season checkpoints use their separate
contracts, as listed in the provider register above; their acquisition is not
Evaluation V2 qualification.

TotalCorner is a gated `tier_b`/`tier_c` candidate under the official JSON REST
API (`/v1/`). Technical enablement still requires valid credentials, account
timezone/language, documented coverage scopes, and a compliant provider runtime
configuration. Record its access terms and any restrictions separately under
the provider-wide standing owner decision; do not misstate owner authorization
as provider consent. Its aggregate statistics cannot substitute for Tier A event
geometry, and provider-defined fields such as `dangerous_attacks` retain provider
provenance. Evaluation V2 qualification remains separately gated.

Enabled providers also require an immutable `ProviderSyncPolicyV1`. It binds
resource and competition/season scope to configurable discovery cadence,
look-ahead/backfill windows, historical-backfill mode, cursor strategy,
timeouts, bounded retry delays, rate/burst limits, freshness objective, and
adapter version. A webhook can trigger work, but scheduled reconciliation
remains required for recovery; a missing update is never treated as valid data.

Provider-specific `ProviderRuntimePolicyV1` separately governs request timeout,
concurrency, steady/burst limits, quota budgets, retryable status/error classes,
bounded exponential backoff with jitter, circuit-breaker thresholds/cool-down,
probe cadence, and stale-data escalation. Runtime degradation is observable and
must not silently publish missing data or create an unbounded retry storm.

Provider resources declare `ProviderResourceContractV1` with explicit schema,
adapter, parser, and normalizer versions plus required/optional fields and
enumerations. Compatibility inspection accepts additive fields, surfaces
unknown enum values as warnings without relabeling them, and quarantines
missing required fields or unsupported explicit schema versions. Historical
fixtures for each declared contract remain deterministic evidence for adapter
upgrades.

Authenticated providers use `ProviderCredentialRefV1` and `ProviderConfigV1`.
Only non-secret URI references, credential type, rotation metadata, HTTPS base
URL, and policy references are persisted. Tokens never enter source control,
manifests, logs, exceptions, artifacts, or reports. Credential rotation changes
the reference metadata, not provider identity or historical source lineage.

`ProviderSyncWorkerV1` remains Python-owned. Its callback performs one complete
acquisition/validation/publication cycle and advances durable progress only
after that cycle is safe to retry. The worker supports cooperative shutdown
between cycles; restart is therefore at-least-once and relies on durable
cursor/job identity for semantic convergence. Go may expose controls later but
does not own provider normalization or reconciliation.

`AutomaticAcquisitionFlowV1` fixes the steady-state order: discover, checkpoint,
acquire, preserve, validate, normalize, resolve, reconcile, quarantine, publish,
advance the cursor, emit a change set, then trigger downstream eligibility.
Failure stops the flow before later stages; a successful fetch is never treated
as canonical publication.

Durable synchronization state is relational: `provider_sync_runs` records
operational attempts, `provider_resource_cursors` records checkpoints,
`acquisition_jobs` provides at-least-once semantic identity,
`acquired_resources` binds published bytes to source lineage,
`quarantine_records` isolates unsafe units, and `canonical_change_sets` records
trusted downstream changes. Cursor advancement is valid only after the linked
resource contract completes; retries converge on the same resource revision.

## Contract fixtures

Contract fixtures exercise a provider adapter without becoming provider evidence.
Their source snapshot has `source_kind = CONTRACT_FIXTURE`, a required immutable
`fixture_id`, and the same provider ID as the adapter under test. Real sources
use `source_kind = REAL_PROVIDER`; existing source rows retain that meaning by
default. `fixture_processing_attempts` and `quarantine_resolution_outcomes`
append each failed, reviewed, and reprocessed result without replacing the
original quarantine.

Fixture-backed `CanonicalChangeSetV1` records use
`publication_scope = CONTRACT_FIXTURE`. They are acceptance-only: fixture
snapshots cannot create normal analytical datasets, and downstream model or
rebuild readers must consume only `REAL_PROVIDER` change sets. A successful
fixture publication therefore proves the publication path without affecting
provider coverage, missingness, model training, evaluation, features, ratings,
forecasting, or continuous learning.

`PartialFailureReportV1` isolates each resource outcome as `SUCCEEDED`,
`RETRYABLE`, `QUARANTINED`, or `FAILED`. Aggregate status is `SUCCEEDED`,
`PARTIAL`, or `FAILED`; one bad resource never silently invalidates or marks
unprocessed resources as complete.

Trusted publication emits immutable `CanonicalChangeSetV1` evidence binding sync
runs, source-resource checksums, affected canonical IDs, added/superseding
observations, analytical partitions, football/knowledge-time ranges, and both
resolution and quality policy versions. Downstream eligibility responds to this
change set, never to raw provider notifications.

## Observability

Each provider/resource observation is emitted as an immutable,
machine-readable `ProviderObservabilitySnapshotV1`. It records freshness
timestamps and target, discovery/fetch/unchanged counts, acquired bytes,
validation and resolution outcomes, quarantine and conflict backlog, retries,
rate-limit responses, processing latency, publication/reconciliation failures,
change-set emissions, cursor lag, and circuit state. The snapshot exposes a
deterministic freshness status and alert-condition codes for stale or never
successful resources, open circuits, and present validation, quarantine,
conflict, publication, or reconciliation failures. Spike and drop thresholds
remain versioned operational configuration; consumers compare these snapshots
without changing the recorded evidence.

Snapshots from the PostgreSQL lifecycle reader include `unmeasured_fields` and
`PROVIDER_MEASUREMENTS_UNAVAILABLE` when that scope has no durable measurement
for a field. Consumers must treat the named fields as unavailable, including
zero counters and the legacy `CLOSED` circuit value. These placeholders do not
establish provider health. Measured snapshots without missing fields keep their
existing serialization and digest. The reader also lists `current_state_fields`
for job discovery, retry and processing-failure counts. These describe current
job state; an earlier observation time does not reconstruct their past values.

Phase 2B extends the same snapshot with schema-compatibility failures, quota
exhaustion, resolution-review backlog, dataset-rebuild queue depth, stale
dependency count, and cursor-advance time. These fields make the required
foundation health signals consumable without requiring a dashboard.

`ProviderPlatformAcceptanceReportV1` records the reviewed Phase 1B gate. It
requires explicit evidence references and reports provider schema/runtime
safety, secret-reference boundaries, resolution, quarantine/reprocessing,
cross-source reconciliation, and trusted change-set publication. Overall PASS
requires at least two approved provider namespaces exercised end-to-end;
missing evidence remains `NOT_RUN` and a single exercised provider is `FAIL`.

## StatsBomb Open Data

`StatsBombOpenDataAdapter` implements the provider boundary for competitions, season matches, lineups, and events. It also exposes StatsBomb 360 resources without adding them to the provider-neutral protocol.

Every adapter instance requires a full 40-character lowercase Git commit SHA. Resource URLs use `raw.githubusercontent.com` with that immutable revision; branches and tags are rejected. Requests have a 60-second timeout and a 128 MiB per-resource limit. Provider identifiers must be positive integers.

The shared HTTP transport retries only `URLError`, `OSError`, and HTTP 408, 429,
500, 502, 503, or 504. It makes at most four attempts, with fixed delays of one,
two, and four seconds between attempts. A terminal failure identifies the exact
URL, attempt budget, exception class, HTTP status when available, and provider
error; it does not publish a partial source manifest.

StatsBomb attribution is retained in every source manifest:

```text
Data provided by StatsBomb
```

## Football-Data.co.uk Phase 1B proof

`FootballDataUkAdapter` is restricted to the approved Phase 1B corpus:
`notes.txt`, Premier League `E0/2526`, and Premier League `E0/1516`. It uses
the `football_data_uk` namespace, direct provider-published CSV resources, no
credentials, and the Tier B match/statistical-enrichment role. Its
`FootballDataUkHistoricalLeagueCsvV1` contract requires result fields,
preserves additive columns, and quarantines missing or duplicate headers.

This adapter does not expose event, lineup, or 360 resources. A URL is only a
locator: later acquisition records immutable raw-byte SHA-256 identities and
the observed MatchForge acquisition time. It must not claim strict historical
provider knowledge time or alter Sprint 2 evidence.

`FootballDataUkSourceResourceV1` is the content-addressed receipt for each
captured resource. It binds the frozen path, HTTP response metadata, byte size,
SHA-256, MatchForge observation time, adapter/parser/normalizer versions, and
the matching MatchForge resource contract. It records no provider-native schema
version and classifies historical knowledge as `retrospective`; the resource
cannot imply when Football-Data.co.uk first knew a historical row.

`FootballDataUkRawStoreV1` writes a receipt-verified payload beneath a path
containing both the source-path digest and raw SHA-256. A later capture at the
same provider path with changed bytes therefore receives a separate immutable
file. A same-byte retry verifies the existing file; a receipt/payload mismatch
fails before any write.

`FootballDataUkAcquisitionEvidenceStoreV1` immutably publishes the ordered R1,
R2, and R3 source receipts separately from raw bytes. Its identity hashes the
full receipt metadata, including request/observation times and HTTP metadata;
same-evidence retries verify the prior file, while changed evidence produces a
separate record.

`parse_football_data_uk_csv` validates receipt-matched UTF-8 CSV bytes before
provider normalization. It keeps header order, records a deterministic header
SHA-256, reports per-column non-null/null counts and coverage for that exact
resource checksum, preserves additive columns, and rejects malformed rows.
Missing required fields return schema quarantine evidence rather than a
partially normalized dataset.

A leading UTF-8 BOM is treated only as an encoding marker during parsing; the
immutable raw payload and its checksum remain unchanged. This prevents a valid
provider `Div` header from becoming a different field name while retaining the
exact bytes that supplied it.

`FootballDataUkCoverageEvidenceStoreV1` publishes the complete per-column
coverage report as an immutable JSON artifact keyed by its canonical report
SHA-256. A retry verifies the exact existing report; it cannot rewrite
missingness evidence for the same identity.

`normalize_football_data_uk_record` then produces a provider-normalized
match-level observation only. It validates full-time and half-time score/result
consistency, preserves a timezone-naive provider date/time, and retains all raw
columns. Recognized shots, corners, fouls, cards, booking points, free kicks,
offsides, and woodwork fields remain provider aggregate statistics; this path
does not create events, lineups, or 360 data.

The frozen CSV contract accepts provider `Date` values in either `dd/mm/yy` or
`dd/mm/yyyy` form. Both normalize to the same calendar date while the original
field remains in the immutable raw row; no timezone or kickoff instant is
invented.

`FootballDataUkAcquirerV1` is the only bounded live-acquisition entry point for
this proof. It requests `notes.txt`, E0/2526, then E0/1516; captures request
start and observed completion time plus HTTP status/content type/ETag/Last-
Modified; creates the content-addressed receipt; and writes the receipt-verified
bytes immutably before returning. It cannot accept paths outside that frozen
three-resource scope.

`FootballDataUkOverlapPrefixSelectionV1` applies the frozen P1 source order:
provider match date, valid local kickoff time when present, then CSV record
index. It selects the shortest prefix covering the R3 team universe, a valid
HC/AC pair when those columns exist, and a record explicitly supplied as trusted
by later canonical-resolution evidence. It neither resolves identities nor
derives trust from names, scores, or provider IDs.

`FootballDataUkAcceptanceCorpusManifestV1` freezes the exact bounded proof
inputs: content-addressed R1/R2/R3 receipts, R2 and R3 coverage reports, the
P1 selection-rule version, ordered selected CSV record indexes, trusted selected
record indexes, and provider team universe. Each coverage report binds its own
raw resource SHA-256, while selected rows bind R3; changing any source bytes
creates a different manifest identity.

`FootballDataUkAcceptanceCorpusStoreV1` publishes that manifest immutably,
without copying any provider payload. A same-manifest retry verifies the existing
artifact; a different bounded corpus receives a distinct content-addressed path.

`FootballDataUkPostgresSourceRegistryV1` registers the frozen receipt bundle in
PostgreSQL before any resolution or canonical publication. It creates or verifies
the `football_data_uk` provider as `file_download`, records the receipt-bundle
SHA-256 as the source-snapshot revision, and registers each raw resource using
its exact path, byte size, SHA-256, media type, and MatchForge observation time.
`notes.txt` is `not_applicable` to CSV parsing and already valid as acquisition
evidence. R2 remains pending downstream parse and validation; R3 may reach the
separate bounded P1 publication path only after its reviewed resolution and
reconciliation checks. Any existing provider, snapshot, or resource with
incompatible metadata fails explicitly rather than rewriting provenance.

`FootballDataUkPostgresTrustedPublicationV1` is limited to the frozen R3 P1
overlap resource. It verifies the reviewed `AUTO_ACCEPTED` match decision before
adding each completed score observation, keeps the source snapshot/resource and
MatchForge observation time, and emits one immutable `CanonicalChangeSetV1`.
The caller supplies the reviewed quality-policy version. Repeating identical
evidence verifies existing observations and the existing change set; this path
does not advance a provider cursor or resolve quarantined records.

`PostgresResolutionDecisionStoreV1` persists each existing
`ResolutionDecisionV1` as an append-only semantic record. Its decision SHA-256
is the unique key; an identical retry verifies the stored fields, while a
different record at that key fails. Canonical candidate, selected, and
superseded decision references must be UUIDs at this PostgreSQL boundary. The
store alone creates no resolution decision and publishes no canonical fact.

`FootballDataUkTeamCrosswalkV1` maps an exact provider label only after review.
`resolve_football_data_uk_team` creates an append-only `ResolutionDecisionV1`
when that reviewed mapping agrees with one context-qualified canonical candidate.
An unreviewed label is never auto-merged: it remains review-required when
candidates exist and is quarantined when none exist.

`FootballDataUkMatchResolutionContextV1` requires those reviewed canonical
competition, season, and ordered team IDs together with the provider match date.
`resolve_football_data_uk_match` auto-accepts only one date-compatible canonical
candidate, recording an append-only `ResolutionDecisionV1`. No candidate or a
date mismatch is quarantined; multiple candidates require review. Scores and
results are deliberately absent from match identity.

## Immutable layout

The local production store writes beneath a configured data root:

```text
raw/
  provider=statsbomb_open_data/
    snapshot=<git-sha>/
      data/...

manifests/
  provider=statsbomb_open_data/
    snapshot=<git-sha>/
      scope=<resource-set-sha256>/
        source-manifest-v1.json
```

Provider paths must be normalized relative POSIX paths. Absolute paths, parent traversal, backslashes, symlink escapes, and immutable-path conflicts are rejected.

Publication writes a temporary file on the target filesystem, flushes it, and creates the final path with an exclusive hard link. Concurrent writers can never replace an existing final file. Temporary files are removed after success or failure.

## Idempotency and recovery

The manifest scope key is deterministic for provider, source revision, resource paths, and media types. A completed identical rerun verifies the manifest and raw checksums without network access or file modification.

If an interrupted first acquisition preserved some raw files but did not publish a manifest, the retry fetches those resources and byte-compares them before reuse. If a manifest exists but a raw file is missing, the resource may be restored only when fetched bytes match the manifest checksum and size. Existing changed bytes are never overwritten.

Checksum conflicts use the stable `SB_SOURCE_CHECKSUM_MISMATCH` code defined by the StatsBomb quality policy. They are fatal for the acquisition scope.

### One-time historical recovery

`football.product.cli historical-recovery` (#471) plans, and with `--execute`
runs or resumes, one comprehensive recovery of MatchForge's historical gaps
([historical_recovery.py](../python/football/src/football/product/historical_recovery.py)).
It adds no writer of its own; each stage calls the existing owner:

| Stage | Owner | Effect |
| --- | --- | --- |
| `INVENTORY_BEFORE` | read-only SQL | Overdue unresolved fixtures, stale postponements, finished results without team history, provisional identities, date-only history kickoffs, recovery state, open reviews, external predictions, official decisions and official matches MatchForge lacks, each by year with the largest competitions and date range |
| `PLAN` | the owners' dry runs | History re-qualification in a rolled-back transaction, external settlement in audit-only mode, the due recovery work, the same-event census (rolled back) and the official history windows; a dry run that does not complete refuses the run (`PlanRefused`) |
| `PROVIDER_HISTORY` | `fotmob-sync`, `pitchapi-sync` | Offers each enabled daily-match provider, one day at a time, the dates (last 90 days) of overdue or history-less fixtures that precede its first successful sync; providers connected after a match never saw it |
| `IDENTITY_SAME_EVENT` | `fixture_same_event.census --apply` | Resolves fixtures split by an unlinked team that the census classifies `AUTO_ELIGIBLE`; other clusters stay for review or a team-merge decision |
| `OFFICIAL_HISTORY` | `official_sources.acquire_windows` | Reads each runnable date-windowed official scope back over 400 days in page-safe windows and reconciles every window; canonical writes stay behind G1/G2 |
| `OFFICIAL_REPARSE` | `official_sources.reparse_scope` | Re-extracts and reconciles retained windows in every runnable official scope, newest first. A newer record for the same native fixture, including a cancellation, prevents replay of older finals. Canonical writes stay behind G1/G2. |
| `REQUALIFY` | `history_requalification.run` | Replays retained API-Football responses through reconciliation and qualification, checkpointed per snapshot |
| `RESULT_RECOVERY` | `recover-results` | Recovery passes (eight dates per provider) until no provider selects a date; provider windows, quotas and per-fixture backoff decide what is requested |
| `EXTERNAL_SETTLEMENT` | `reconcile_external_predictions` | Re-settles external predictions against recovered results (append-only revisions) |
| `INVENTORY_AFTER` | read-only SQL | The same inventory, for the before/after report |

A dry run's inventory and plan are made again when execution starts, so the
before/after comparison describes the state the run acted on.

The run ledger is `football.historical_recovery_runs`: a stage's summary is
saved when it completes, and an interrupted run resumes at its first unfinished
stage. An advisory lock admits one executor, and a unique index lets one
comprehensive run (`COMPREHENSIVE_HISTORY_471`) complete; asking again returns
`ALREADY_COMPLETED` and changes nothing. Ongoing acquisition, result recovery
and settlement keep running on their own schedules.

The same ledger runs post-deployment drains:
`historical-recovery --execute --programme result-recovery-drain --kind KIND`
runs `INVENTORY_BEFORE`, `RESULT_RECOVERY` (until no provider selects a date;
reaching the pass limit fails the stage, and the next attempt resumes it),
`EXTERNAL_SETTLEMENT` and `INVENTORY_AFTER`, once per kind. All programmes share
the advisory lock. Release operations drive both programmes and verify them from
the ledger ([command handlers](operations/rollback-policy.md#command-handlers)):
`historical-recovery-486` finishes the comprehensive run and
`soccerway-recovery-492` drains result recovery with Soccerway once it has, and
`soccerway-primary-live-505` drains it again after that with Soccerway as a
primary provider and its repaired mappings.

## Storage evolution

`ImmutableRawStore` currently provides the local filesystem implementation used for development and deterministic tests. A later object-store implementation must preserve the same exclusive publication, checksum, path, manifest, retry, and attribution contracts.

## BTFStats external prediction source

- **Endpoint**: `GET https://www.btfstats.com/ajax/matchesData.php?date=YYYY-MM-DD&timezone=UTC` with `X-Requested-With: XMLHttpRequest`. `robots.txt` explicitly permits `/ajax/`.
- **Data & access**: Returns JSON fixture metadata, `card.sc` / `cardv.sc` Scenario scorelines with Poisson card probabilities and xG (`xh`, `xa`), last-5 `Avg goals` (`g5`), bookmaker odds (`o`), bookmaker attribution (`b`), publication timestamp (`at`), Free/VIP tier (`tier`, `free`, `vip`), and market tips (`1X2`, `O/U`, `BTTS`, `HT`/`FT`). `btfstats.com/terms` prohibits copying, downloading, reproducing, or transmitting content without an official licence (`info@btfstats.com`).
- **Operational gate**: Registered in `external_source_settings` with `lifecycle='ACTIVE'` and `adapter_status='ENABLED'` for local personal non-commercial use (pauseable via Admin External Sources). Shares the `btf_network` upstream family with BTFScores.

## BTFScores fixture, results, and live-score provider

- **Endpoints**:
  - Daily schedule/live/results HTML: `GET https://www.btfscores.com/classes/sports/soccer-0.php?timezone=UTC&date=YYYY-MM-DD&sort=Sort+league` (`X-Requested-With: XMLHttpRequest`), covering a rolling ±7 day window across senior men's, senior women's, youth, reserves, cups, and lower divisions.
  - Live delta JSON: `GET https://www.btfscores.com/classes/sports/soccer-5.php?timezone=UTC&date=YYYY-MM-DD&sort=Sort+league&type=0&last=<unix_ts>` (`X-Requested-With: XMLHttpRequest`).
  - Match detail HTML: `GET https://www.btfscores.com/match/soccer.php?m=m<id>` (half-time/second-half splits and minute-by-minute events where present).
  - `/widgets/` is restricted by CSP `frame-ancestors` to BTF sister domains and is not a public API.
- **Access & operational gate**: `/terms-conditions` §6.2 prohibits scraping/systematic extraction without written permission (`info@btfscores.com`); `robots.txt` disallows `/classes/`. Registered in `football.providers` (defaults to `RESTRICTED` / `STAGING_ONLY` in Provider Integrity Center) and enabled by default (`MATCHFORGE_BTFSCORES_ENABLED=true`, reversible via `false`) for local personal testing. Shares the `btf_network` upstream family with BTFStats (`DEPENDENT` in `config/provider-integrity/policy-v1.json`).
