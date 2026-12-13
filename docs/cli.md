# Data pipeline CLI

## Commands

The `football` console script exposes the data pipeline and Sprint 2 gate:

```bash
football ingest competitions
football ingest season <id>
football ingest season <id> --competition-id <id>
football validate season <id>
football validate season <id> --competition-id <id>
football resolve sprint2-lifecycle
football resolve sprint2-kickoffs
football resolve sprint2-corners
football evaluate sprint2
football provider status
football provider status --provider-id <id>
```

Competition ingestion acquires the commit-pinned StatsBomb catalog and publishes canonical competitions and seasons. Season ingestion refreshes that catalog, resolves exactly one competition, acquires and ingests the season match list, acquires every match lineup and event resource, publishes one normalized event dataset, and validates it. An empty season succeeds without publishing or validating a dataset.

Use `--competition-id` when a provider season ID is ambiguous or when the pinned
`competitions.json` omits the requested competition-season pair even though its match list exists.
For example, the approved Sprint 2 corpus is:

```bash
football ingest season 27 --competition-id 2
```

The explicit pair selects `data/matches/2/27.json`. When that pair is absent from the catalog,
canonical ingestion derives the missing competition-season observation only from consistent
metadata in that preserved match-list resource and records the resource as lineage. It does not
modify provider bytes or infer a pair from the non-unique season ID alone.

Season validation resolves exactly one canonical StatsBomb competition-season pair and validates
its latest published normalized event dataset. Use `--competition-id` when the provider season ID
is ambiguous. `passed` and `warnings` return success. `quarantined` and `failed` remain registered
results but return nonzero exit codes.

Both ingestion commands publish immutable JSON and Markdown reports and print their paths. See [Ingestion reports](ingestion-reports.md).

`football resolve sprint2-lifecycle` publishes immutable `completed` claims only when every match
in the approved corpus has exact score-reconciled validator v3 lineage and terminal event evidence.
It does not alter provider match observations or treat `match_status=available` as football
completion. See [Match lifecycle claims](lifecycle-claims.md).

`football resolve sprint2-kickoffs` preserves timezone-naive provider date/time and publishes
separate UTC claims using exact lifecycle and competition facts, `Europe/London`, and pinned
`tzdata 2026.3`. See [Match kickoff claims](kickoff-claims.md).

`football resolve sprint2-corners` publishes immutable home/away corner labels from exact
StatsBomb `Pass` / pass-type `Corner` ID-and-name semantics. Each label binds the completed
lifecycle claim, canonical teams, validated event file and checksums, source lineage, and validator
run. Use `football resolve corners --dataset-version <uuid> --source-snapshot <uuid>`
for another published StatsBomb dataset with complete lifecycle evidence for that
exact pair. See [corner outcome labels](backtesting.md#corner-outcome-labels).

`football evaluate sprint2` runs the pinned Sprint 2 workflow until the first blocking stage. It
starts with the approved StatsBomb EPL 2015/16 corpus (`competition_id=2`, `season_id=27`). A
complete execution retains an immutable report plus JSON, Parquet, bootstrap, calibration, and SVG
evidence, then returns exit code `7` at `baseline-policy-review`. Missing corpus data produces
`null` scope and metric fields; the command never substitutes synthetic matches or zero-valued
metrics. `make sprint2-evaluate` supplies repository provenance and propagates FAIL as a failed Make
target. Later modelling phases remain blocked.

The Make target refuses a dirty worktree so the recorded commit identifies the executed code.

## Configuration

Use environment variables for routine execution:

```bash
set -a
. ./.env
set +a
export FOOTBALL_DATA_ROOT='.local/football-data'
export FOOTBALL_STATSBOMB_GIT_SHA='<40-character-lowercase-git-sha>'
export FOOTBALL_QUALITY_POLICY='schemas/quality/statsbomb-quality-policy-v1.json'
export FOOTBALL_SPRINT2_REPORT_ROOT='.local/reports/sprint2'
export FOOTBALL_CODE_COMMIT_SHA='<40-character-lowercase-git-sha>'
export FOOTBALL_DEPENDENCY_LOCK_SHA256='<64-character-lowercase-sha256>'
```

`FOOTBALL_STATSBOMB_GIT_SHA` is required only for ingestion. The code and dependency checksums are
required when an eligible evaluation reaches execution; the Make target derives them from `HEAD`
and `uv.lock`. `DATABASE_URL` or `FOOTBALL_DATABASE_URL` must be set in `.env`; no database
credentials are embedded in application code. Other defaults target `.local/football-data`,
`.local/reports/sprint2`, and checked-in quality policy. Equivalent global
options include `--code-commit-sha` and `--dependency-lock-sha256`; place global options before the
command.

The CLI assumes production migrations are current. It never migrates PostgreSQL automatically.

`football provider status` is read-only and reports registered capability
declarations without connecting to PostgreSQL or a provider. Sync, backfill,
and cursor mutation commands remain gated on the durable worker contracts.

## Exit codes

```text
0  ingestion completed with no quarantine/failure, or validation passed/has warnings
2  invalid configuration, unknown/ambiguous season, or missing dataset
3  provider fetch or immutable source-integrity failure
4  database, canonical ingestion, publication, or validation execution failure
5  ingestion or validation completed with quarantined status
6  ingestion or validation completed with failed status
7  Sprint 2 evaluation completed with FAIL status; retained reports contain blockers
```

## Operational history replay

The product CLI (`python -m football.product.cli backfill-history`) maintains
separate provider, native competition, and native season scopes. `--refresh`
requeues only due scopes; it preserves attempts, retry deadlines, and active
worker claims. Native labels such as `2024/2025 - Apertura` and
`2024/2025 - Clausura` remain separate, including in retained response lookup.
An absent fixture list or an empty advertised season cannot complete a scope.

Forecast refresh claims competition rows before fixture rows and skips busy rows.
Deferred work remains pending for a later worker. Identity admission and fixture
reconciliation acquire the identity admission advisory lock before the fixture
crosswalk advisory lock. Maintenance can run alongside operational polling.

Use `make openfootball-sync` and `make football-data-uk-sync` for bulk results.
The former reads a pinned Git mirror and the latter preserves official CSV and
ZIP downloads. Changed resources append immutable snapshots; exact replays
reuse them. Provider conflicts stay separate from the stored canonical result.
`make history-backfill` or `backfill-history --provider-only <provider>` can
select FotMob, PitchAPI, OpenFootball or Football-Data.co.uk. API-Football and
football-data.org use the shared history queue. Its fallback order is eligible
local history, requested-season API-Football within its cap, explicit
football-data.org requested/previous-season coverage, then the capped
API-Football season. The cap applies only to API-Football.

For FotMob/PitchAPI, use the per-provider history actions in Admin Data Sync or
`backfill-history --provider-only` with optional `--competition`, `--season`,
`--provider-discovery-budget` and `--provider-scope-budget`. Closed seasons
replay verified retained bytes by default. Advertised scopes without qualified
identity or regulation scores cannot complete. Review per-provider unmatched
and history-depth diagnostics with `history-coverage`. For a provider competition
ID shared across several groups, each group counts only verified fixtures whose
retained provider name agrees with the admitted scope. The report lists native
fixture and season-request totals once in `provider_history_native_inventory`.
When a native ID has scoped mappings, `identity-backlog` uses the observation's
scope for duplicate review and holds cases with missing or conflicting scope.
Both `identity-discovery` and `identity-backlog` read verified candidates in
indexed exact-kickoff batches within one audit snapshot. They score evidence
across all retained dates together; no individual batch can produce a plan.
`fixture-same-event` classifies fixtures that record one match under different
team IDs and, with `--apply`, resolves the auto-eligible ones; see
[fixtures split by an unlinked team](recovery.md#fixtures-split-by-an-unlinked-team).
Repair existing provisional geography from retained bytes with
`refresh-competition-geography --provider fotmob` or `--provider pitchapi`.
These repairs do not fetch sources or refresh forecasts.

### Operational sync

`make fotmob-sync` and `make pitchapi-sync` accept `FROM_DATE` and `DATE`.
Enable each provider in the local environment before use. Live scheduling
is opt-in via `MATCHFORGE_OPERATIONAL_SYNC_INTERVAL` (minimum 30 seconds) and
covers yesterday through tomorrow in Africa/Lagos time. While a run is active,
Admin Data Sync shows its current phase. Each provider row and each 25-fixture
API-Football chunk commits separately, so concurrent syncs share the identity
admission lock instead of waiting for a whole day's batch. A scheduled run that
takes longer than the interval keeps that provider's lane busy, so a short
interval leaves little room for manual runs.
`MATCHFORGE_LIVE_SYNC_MAX_RUNTIME` (unset by default, minimum 30 seconds)
stops a FotMob or PitchAPI run that holds its lane longer, recorded as FAILED
and safe to retry. A run interrupted by an API restart is recorded as
CANCELLED "interrupted by API shutdown"; only an Admin stop reads "stopped by
operator". A run whose worker died without recording an outcome stops
heartbeating; at startup and every minute the API records it as FAILED "worker
lease expired; safe to retry" once its heartbeat is two minutes old, which frees
its lanes. Missed schedule ticks, for example across machine sleep, start one
run, not one per tick.
That interval covers live scores and results only. Everything else a provider
serves is read by the daily Full Sync at 01:00 Africa/Lagos, or when an Admin runs
that provider's own sync ([Full Sync order](source-acquisition.md#full-sync-order)).
`MATCHFORGE_FULL_SYNC_SCHEDULE=off` turns the daily run off; it is also off while the
operational interval is zero. Nothing schedules history acquisition: it defers to
live work and respects provider quotas and the configured per-run budgets, and
`backfill-history --scheduled` also needs `MATCHFORGE_HISTORY_SYNC_ENABLED=true`.
Explicit `backfill-history --provider-only PROVIDER --competition ID --season
SEASON --refresh` requests fresh data for completed scopes. Provider cooldowns
and technical retry deadlines still apply.
The Make targets require current migrations. Admin Data Sync can stop or
retry a run; retry preserves the original selectors. Failed providers and
unqualified history remain explicit in each run summary.

Admin Data Sync has a Result recovery action. On a disposable or separately
authorized database, the CLI equivalent is
`uv run --locked python -m football.product.cli recover-results`. The optional
`--date YYYY-MM-DD` selects a UTC kickoff date. `--fixture-id UUID` selects
an individual fixture and can recheck a finished result. Both run immediately,
whatever MatchForge's own retry schedule says, but never before a provider's
retry deadline. `--limit` bounds source dates per provider (default eight); half
go to the newest due dates and half to the longest-waiting ones.
`--soccerway-route country/league-YYYY-YYYY` reads that Soccerway results page
now, for an archived season (repeatable;
[Soccerway result recovery](source-acquisition.md#soccerway-result-recovery)).
`soccerway-backfill [--requests-per-hour N] [--seconds S] [--max-requests N]`
works through the Soccerway historical backlog until nothing is due or the time
budget ends, then repairs mappings from retained evidence, and
`soccerway-live [--mode primary|fallback] [--seconds S]` runs one supervised
primary live session, and `soccerway-fixtures [--date D | --from-date D]` runs
independent fixture acquisition alone. They run as
`SOCCERWAY_BACKFILL`, `SOCCERWAY_LIVE` and `SOCCERWAY_FIXTURES` on their own lanes;
only the live session is scheduled
([Soccerway result recovery](source-acquisition.md#soccerway-result-recovery)).
`MATCHFORGE_RESULT_RECOVERY_INTERVAL` controls unattended submission. A zero
interval disables scheduling. Start at `30m` after rollout: recent fixtures are
retried no sooner than every 15 minutes, and API-Football's daily quota, not
the interval, limits backlog progress
([measurements](evidence/pre-p03-pr230-integration-2026-11-14.md#capacity)).

Recovery is bounded. Fourteen days after kickoff, a provider that still returns
no final, or refuses the date under its plan, records `RESULT_UNAVAILABLE` and
is not scheduled again. The fixture keeps its stored status, is never given a
score and stays in the Resolution Center as `GENUINELY_UNAVAILABLE`; fixture
rows show `RECOVERY_BLOCKED` with `recovery_blocker` `RESULT_UNAVAILABLE`.
A manual recovery request, a new exact provider mapping or a newer identity
decision checks it again. Conflicting results, identity refusals, rate limits
and transient request failures keep their own outcome and schedule. Each run
summary reports `recovered`, `unavailable` and `unresolved` counts, and Admin
Data Sync lists each provider's recovery outcomes for unfinished fixtures.

`result-recovery-audit` is read-only. It gives every fixture whose result is
missing after kickoff one recovery path (for example
`PROVIDER_WINDOW_EXPIRED`, `DUPLICATE_OF_FINISHED_FIXTURE`,
`ALTERNATE_PROVIDER_EVIDENCE`) with its category and next action, and groups the
counts by local date, provider, competition and status. `--from-date` and
`--to-date` are calendar dates in `--time-zone` (default UTC); `--output`
writes the per-fixture JSON. `--all-reasons` adds finished fixtures that lack a
score basis or history. When replay of a retained final fails identity checks,
recovery keeps that reason separate from score qualification. The audit uses
refusals from the same provider that checked the retained observation or a
later one.

Two read-only commands support canonical-team merges (contract
`ProductTeamMergeV1`, table `football.product_team_merge_decisions`):

- `team-duplicate-census --min-shared N` compares eligible history at the current
  knowledge time or at an explicit `--knowledge-time` cutoff. Candidates share at
  least `N` distinct competition kickoffs with the same score, exact kickoff
  precision and different source providers. At least one side uses split team IDs.
  `consistent_fixture_pairs` counts fixture pairs whose split sides are all
  candidates. Retired copies leave the metric at their resolution cutoff.
  Add `--validate-min-pairs-per-season N --output FILE` to preview every current
  candidate in one read-only snapshot and record gate failures, held resolutions
  and multi-ID groups. A passed preview leaves survivor selection and merge approval
  to the owner.
- `team-merge-preview --survivor ID --absorbed ID --min-pairs-per-season N`
  prints the evidence a merge decision must carry, its gate result and its impact.
  It pairs the same copies as the census: serving fixtures, plus eligible history
  rows that have no serving fixture (shown as `FINISHED` with the recorded score).
  The gate fails on a score or side conflict, a meeting between the two IDs, a
  provider that maps them to different club IDs, an unscored or non-unique fixture
  pair, or a competition season (July to
  June by kickoff) with fewer than `N` exact pairs. A season where one side has
  fewer than `N` fixtures needs all of them paired. Each pair keeps the survivor's
  copy unless only the absorbed copy is eligible history. The exit status is 3
  when the gate fails.

Both thresholds are owner decisions and have no defaults. The approved values
are 3 pairs per season and 5 shared matches
([decision](evidence/owner-decision-approve-team-merge-contract-2026-11-17.json)).
Neither command writes anything.

`team-merge-apply` takes the preview arguments and `--approval-reference`. It
rebuilds the preview under the identity lock and prints the plan, then rolls
back. With `--confirm` it records the `MERGED` decision and a
`DUPLICATE_RESOLVED` resolution for each pair's retired copy, in one
transaction:

- It refuses a failed gate, a copy that another resolution already holds, and
  an ID already merged elsewhere.
- Rerunning an applied merge writes nothing.
- `team-merge-reverse --absorbed ID --approval-reference REF [--confirm]`
  records the `REVERSED` decision and deactivates that merge's resolutions.
  Nothing is deleted.

Each merge needs its own owner decision and a verified backup before
`--confirm`. The exception is a merge applied by the worker below under the
approved and activated `ProductTeamMergeAutomationPolicyV1`
([plan](operations/score-integrity-remediation-plans-2026-11-17.md)).

`team-reconciliation` is the worker for that policy. Each pass is recorded in
`football.product_team_reconciliation_runs`, and each census group's outcome is
appended to `football.product_team_reconciliation_outcomes` with its reasons,
evidence digest and checks.

- **Dry run (default).** Runs the census at 5 shared matches and groups the
  candidates. Each group is classified `ELIGIBLE` or `HELD`. A group is held for:
  - a multi-ID group (`MULTI_ID_GROUP`);
  - an earlier merge decision on either ID;
  - names that share no word;
  - survivor checks that disagree or all abstain;
  - a failed gate at 3 pairs per season;
  - an exclusion: unresolved fixture identity, an open provider-mapping review, a
    missing eligible result, conflicting history eligibility, or an active
    resolution or result quarantine.

  The dry run also reports every activation gate. It writes nothing else.
- **`--apply`.** Merges only when every gate passes:
  - `POLICY_APPROVED`;
  - `CLEAN_SYNC_7_DAYS`: 7 days since sync prevention deployed, with no duplicate
    serving fixture re-created on an absorbed ID;
  - `NO_STRANDED_PROVISIONAL_FIXTURES` on merged clubs;
  - `CENSUS_PREVIEW_PARITY`: no candidate fails with `NO_PAIRED_FIXTURES`;
  - `VERIFIED_BACKUP`: the release agent's latest backup has a restore rehearsal of
    `PASS` and was taken after the last merge decision;
  - `ACTIVATED`.

  Otherwise the pass is `BLOCKED`.
- **Batches.** The first batch is 3 merges, then up to 10. Each merge goes through
  `team-merge-apply`, with an approval reference naming the policy, the run and
  the evidence digest.
- **Checks after each merge:**
  - the survivor has no match twice;
  - the absorbed ID has no eligible history left;
  - form is distinct and newest first;
  - every forecast and settlement published before the merge is unchanged.

  A failed check reverses the merge with `team-merge-reverse` and stops the pass
  (`STOPPED`).
- **Concurrency and recovery.** An advisory lock allows one pass at a time; a
  second pass reports `BUSY`. A pass that crashed is marked `INTERRUPTED`. The
  merges it left unchecked are checked before any new work.

`team-reconciliation-activate --approval-reference REF
--sync-prevention-deployed-at TIME --confirm` records the owner switch. It refuses
while any other gate fails. `--deactivate` turns it off at any time. Both are
append-only.

From a merge on, history and form name the survivor:

- `football.product_fixture_team_at` resolves through the merge, so forecasts,
  context reports and interpretations name the survivor.
- History decisions are re-recorded with the survivor's ID, so eligible
  history includes the absorbed club's matches, each once.
- Form (`product_official_team_results_at`) covers the absorbed ID's fixtures.
  It removes retired copies at the requested knowledge time before applying per-team
  limits, then returns the newest matches first.
- Applying or reversing a decision queues upcoming affected fixtures through the
  existing forecast and context worklists. Published forecasts stay immutable.
- Operational sync can follow a known native fixture to its verified representative
  through a team merge and keep the original provider binding available for reversal.

A cutoff before the decision still sees the separate IDs.

Rivalry maintenance (`uv run --locked python -m football.product.cli
rivalry-maintenance`) imports `data/rivalries/registry-v1.json` (or `--registry PATH`),
when the last completed discovery is a week old nominates and verifies candidates
(`--discover` / `--no-discover` force it), links teams and rebuilds review suggestions,
and reruns the forecast-error study when enough new evidence exists. Admin Derbies &
Rivalries can queue it; `MATCHFORGE_RIVALRY_MAINTENANCE_INTERVAL` (zero disables, `24h` recommended)
schedules it. It writes only the rivalry tables.

The summary counts outcomes, not fetched resources: `recovered`, `corrected`,
`verified_unchanged`, `unresolved` and `coordinated` (covered by a concurrent
request), with per-provider `outcomes` and `deferred_until`. A fixture request
reports `request_outcome`; when that is not `RECOVERED`, `CORRECTED` or
`VERIFIED_UNCHANGED`, the status is `COMPLETED_UNRESOLVED` and the Admin run
fails with the outcome, for example `NOT_RETURNED` or `FIXTURE_NOT_FOUND`. The
coverage fields (`candidates`, `routed`, `runnable`, `never_checked`,
`oldest_runnable_age_seconds`, `by_reason`, `dispositions`) describe the
remaining population.

Use `provider-mapping-review --provider fotmob` (or `pitchapi`) to inspect
unresolved mappings. Supply `--provider-match-id` and `--fixture-id` only for
an independently verified relationship. Use `development-provider-preview
--provider fotmob --fixture-id UUID --knowledge-cutoff ISO_TIMESTAMP` for a
read-only pre-kickoff diagnostic. The target fixture is excluded, provider xG
definitions stay separate and this path does not publish forecasts.

### Reviewed team identity corrections

Run the read-only preview with separately reviewed IDs:

```bash
uv run python -m football.product.identity_correction \
  --database-url "$DATABASE_URL" --data-root "$FOOTBALL_DATA_ROOT" \
  --source-mapping-id "$SOURCE_MAPPING_ID" --target-mapping-id "$TARGET_MAPPING_ID" \
  --original-decision-id "$ORIGINAL_DECISION_ID" \
  --fixture-registration-id "$FIXTURE_REGISTRATION_ID" --orientation HOME
```

The operation verifies the exact original contradiction, fixture evidence,
retained bytes and target admission under `ProductTeamIdentityCorrectionV1`.
It appends a prospective correction for one team. Before an owner-approved
live `--apply`, verify current migrations and a recoverable backup, then run
`uv run python -m football.product.maintenance --output .local/r3-quiescence.json`.
Any other writer blocks the operation. Compare protected registrations and
publication hashes after applying. Rollback uses a prospective revocation
through the existing correction owner. See [identity rules](architecture.md#identity).

## External prediction bindings

`make external-predictions DATE=YYYY-MM-DD` runs enabled sources independently.
Add `FROM_DATE=YYYY-MM-DD` to collect an inclusive range, or `SOURCE=<source>`
to target one source. The optional `MVP_EXTERNAL_PREDICTIONS_IMPORT_FILE` uses
the append-only manual import path and accepts no collection range.

Each source/date attempt reports its configuration, accepted rows, known
rejections and publication counts. `NO_DATE_PAGE` identifies a date outside a
source's published window. `NOT_YET_PUBLISHED` records a source notice that picks
are pending. A partial extraction retains independent accepted picks and
reports the source's reasons. An operational failure returns a nonzero exit
code and leaves successful source/date transactions committed. Zero new
revisions is a normal outcome when all accepted predictions already exist.

Automated captures link to the source/date attempt and retain the original
selection text when the adapter extracts it. Repeat observations can add
captures to the same revision. The capture timestamp records observation, and
the source date identifies the published prediction page or section.

The repository timer specifies 06:00 Africa/Lagos. Verify installation and
alert delivery on the operating host separately.

For a capture without a native fixture ID, an operator can review an existing
verified native mapping against retained evidence:

```bash
uv run python -m football.product.cli --database-url "$DATABASE_URL" \
  external-binding-review --prediction-id "$PREDICTION_ID" \
  --mapping-id "$MAPPING_ID" --reason '<retained evidence and review rationale>'
```

The binding records the source revision, snapshot, mapping and reason. A retry
reuses the binding. Mapping revocation queues recovery and retains the original
capture. See [comparison and settlement rules](architecture.md#external-prediction-comparison).

Use a local directory of dated R2Bet pages named `r2bet-YYYY-MM-DD.html` to
preview historical bindings. Preserve the acquired bytes so the checksum in
the report and binding can be verified. Recovery checks both supported
historical capture digests and reuses the verified native mapping. The default
is read-only. Use `--apply` only on an isolated restore or under an authorized
operating-database rollout.

```bash
uv run python -m football.product.cli recover-external-bindings --archive "$ARCHIVE"
uv run python -m football.product.cli settle-external-predictions --audit-only
```

**Settle Finished Predictions** runs the same settlement evaluator as the
scheduled worker and covers every retained capture. Each prediction commits
independently. The admin run stores progress and outcome counts. A retry
counts committed outcomes as already settled. The manual job records potential
corrections for review and leaves finalized outcomes to the existing correction
workflow. The CLI reports the exact changed prediction IDs. Audit-only reports
each retained prediction's eligibility against its stored binding and applies
the same source-date validation in memory. Run binding recovery and settlement
on an isolated restore to preview changes that require new bindings. Compare
binding history, date reviews and result revisions before and after the run.

Contextual matching links picks without a native ID under
[the contextual policy](architecture.md#contextual-association). Preview it
read-only, then apply it to a bounded batch; each run resumes where the last
stopped and skips verified associations and owner reviews:

```bash
uv run python -m football.product.cli external-match-audit --output .local/tmp/census.json
uv run python -m football.product.cli external-contextual-backfill --limit 200
```

The census includes stored and proposed decisions grouped by source, date,
competition, classification and reason. Each record includes candidate checks,
the last evaluation time and whether refresh is queued. It also reports blind
verification and perturbed negative controls. For routine monitoring, pass
`--from-date YYYY-MM-DD --date YYYY-MM-DD` to restrict the report to recent
prediction dates and inspect repeated reasons per source in `status_census`.

Alias updates and season-bound changes enqueue affected dates through the
existing bounded worker. An identity-only change also wakes open policy
decisions in the affected match window when they omitted that fixture. The
policy upgrade processes pending, older `UNMATCHED` and `NEEDS_REVIEW` picks in
bounded batches. Existing verified and contextual associations, owner reviews
and finalized results are outside the backfill selection. The V4 operating
backfill requires explicit owner approval after isolated rehearsal.

Before an operating rollout, keep a verified pre-change dump and compare the
read-only audit against the isolated rehearsal. Apply the approved migration
and exact association and settlement changes, then verify the outcomes, rerun
the audit, and compare preservation checksums. Restore into a separate
database before any rollback decision. Treat later corrections as append-only
changes and preserve the operating database until the owner approves cutover.
