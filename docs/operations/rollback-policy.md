# Rollback, suspension and incident ownership

**Status:** proposed operating contract. Command names and RPO/RTO/SLO numbers must come from approved operational configuration, not be invented here.

- Each release records a signed/hashed deployment manifest referencing application revision, DB migration, feature/model/calibrator versions, Rust build, validation policy, API version, capability state and rollback target.
- Feature/model/calibrator/engine rollback changes *future* forecast routing only. Previously published forecasts, failed experiment records, simulation sidecars and decision events are immutable and retrievable.
- A broken schema migration requires a rehearsed compatible rollback or roll-forward remediation; never destructively revert immutable raw observations or historical probability artifacts.
- Rust parity/tail/hash failure immediately blocks **new simulation-required publication**, quarantines the offending build/policy and alerts owner. If and only if a separately approved analytic-only exception policy exists, operators may enable it within recorded scope and with visible response labelling.
- A tag parity/integrity failure disables enrichment, not the valid forecast. Alert incident owner and attach hash evidence.
- Provider availability/semantic failure quarantines affected input tier and associated new forecasts rather than silently substituting incompatible values.
- Restoration drills must verify backups, replay, RPO/RTO, artifact hash chain, target firewall and correct current capability flags. Record actual evidence and improvement actions.

See [simulation failure runbook](runbooks/simulation-failure.md), and [capability registry](capability-registry.md).

## Classify the exact release

The owner's 17 November 2026 instruction makes a merge into `main` the complete
authorization to release that commit. The [release agent](#automated-releases)
runs the classification below automatically. `release_preflight` remains a
read-only diagnostic for operators; its owner-approval outcomes no longer gate
normal releases.

Run `python -m scripts.release_risk --deployed <sha> --candidate <sha>` from
a trusted checkout. Both arguments are full Git commit SHAs. Use the deployed
build identity, not a local branch name. An unknown release or non-descendant
candidate cannot pass preflight.

Prose changes are low risk. The classifier inspects Goose Up SQL and recognizes
a narrow additive case. Destructive SQL and bulk data mutation are high risk;
modified or removed deployed migrations and unresolved effects block. For
executable and configuration changes, provide `--review <private-json>` from
the release review. It contains `deployed_sha`, `candidate_sha`, an evidence
`reference`, and `changes` (exact paths mapped to `effect` and `reason`).
Review code and its reachable operations, including startup, schedules, writers,
cache persistence, deployment config and filesystem effects. Use `READ_ONLY`,
`DISPOSABLE_CACHE`, `COMPATIBLE_OPERATION`, `ADDITIVE_MIGRATION`,
`BEHAVIOR_CHANGE`, `DATA_MUTATION` or `DESTRUCTIVE`. Leave unresolved paths unclassified.
Create this file outside candidate-controlled automation. Review is evidence of
observed effects; it does not authorize operating changes.

Run `python -m scripts.release_preflight --candidate <sha> --policy <private-json>
--review <private-json> --json` in the operating environment for a read-only
decision. Omit `--json` for a short operator message. Only the two ready results
exit zero, and neither result authorizes deployment. Keep the policy and review
outside the candidate's control. The policy requires the approval reference,
PostgreSQL `database` identity (`name`, `oid`, `system_identifier`), explicitly
`allowed_scopes`, `max_capture_age_seconds`, and `reserve_bytes`.
`allow_disconnected_low_risk` is opt-in. It permits historical evidence reuse
for low risk with a warning; it does not make an offline backup accessible.

For moderate and high risk, `--compatibility` points to exact-commit isolated
rehearsal evidence: both SHAs, `schema_before` and `schema_after` lists, both
`previous_build_on_expanded_schema` and `candidate_build_on_expanded_schema`
set to `PASS`, and the evidence `reference`. For high risk, `--window` records
both SHAs, database identity, applied migrations, snapshot ID, evidence reference,
`protected_since`, `expires_at` and `nonrelease_writes_fenced: true`.
`--owner` binds the same database, migrations, commits and snapshot ID to an
expiring owner record with operation `DEPLOY_HIGH_RISK_RELEASE` and its reference.
An additional backup requires its own approval.

Goose records applied versions, not applied file checksums. The gate compares
the complete applied set with the deployed commit and rejects any rewrite in the
candidate. A successful worker record binds the enrolled Restic identity, verified
capture and isolated restoration; when mounted, preflight checks current
snapshot metadata without acquiring a repository lock or recopying verified
payloads. Measured database restore time does not establish an end-to-end RTO.
Preflight observes jobs and database locks at a point in time. A shared work
item blocks migration while it has a live lease. Expired leases already prevent
publication, and their work remains available for normal queue recovery.
Queued or running syncs, storage operations, active write transactions and
migration locks still block. Recheck under the existing release and shared-work
controls immediately before authorized execution.

## Record the decision and choose the recovery operation

Run preflight before the existing operating release review. Retain its JSON in
the protected release evidence directory alongside the compatibility proof and
the owner decision. The JSON records both commit SHAs, the applied migration set,
the risk, recovery-point identity and hashes of any supplied decision records.
Record the adopted build SHA and applied migration set again after release.
A ready result means another backup is unnecessary for that reviewed rollout;
it does not replace the release decision. A blocked result cannot be used to
proceed under this policy.

1. **Application rollback.** Confirm the previous build still supports the
   applied schema and current data formats, then use the existing service restart
   procedure to restore that build. Keep PostgreSQL, registered files and valid
   writes made after release. Stop if the earlier writer could reintroduce the
   defect or the current schema is incompatible.
2. **Migration recovery.** Prefer a rehearsed forward fix. Fence affected writers
   and obtain separate approval for consequential steps. Do not run `goose down`
   automatically. For an expand–migrate–contract change, rehearse old and new
   application readers on the expanded schema before any contract step.
3. **Data recovery.** Select the qualified point and scope for the incident,
   confirm repository and independent key access, and restore to isolated
   database and file roots first. Verify data, lineage and artifacts using
   [the recovery runbook](../recovery.md). Review data written since capture
   before choosing adoption. Operating replacement always needs a separate
   owner decision.

To show a recorded decision in Admin → Backup & Recovery, publish the JSON
from the trusted local preflight into `.local/release-readiness.json` at the
running API's repository root. Use a temporary file with mode `0600` and
rename it into place. The Admin route exposes only the risk, result, time,
reason and PITR observation. It blocks a ready record for a different running
build and labels all results as recorded observations. The release decision
and the full evidence stay in the protected operator release records.

## Automated releases

Set `MATCHFORGE_RELEASE_READ_DATABASE_URL` in the operating release agent's
runtime environment to use `matchforge_read` for migration inventory, the
busy-work preflight and recovery observations. These connections are
read-only and use `application_name=matchforge-release-agent`. Goose uses
`MATCHFORGE_MIGRATION_DATABASE_URL`. Backup capture and restoration keep their
existing recovery paths.

`scripts/release_agent.py` releases every merge into `main` without manual
approval, commands or restarts. A launchd job runs one cycle a minute. A file
lock serializes cycles, and the state, append-only ledger and logs live in
`.local/release-agent/` of the operating workspace.

In **Admin → Releases → Deployment queue**, select **Pause deployments** to
hold new cutovers. The agent still fetches, records and verifies merged PRs.
A cutover admitted before the hold can finish or follow its recovery path.
The hold survives agent and service restarts. Select **Resume deployments**
to let the agent pick up the queue on its next release check using the normal
merge and safety gates. The control becomes available after a compatible agent
publishes its first cycle. The supervisor falls back only to agents that
honor the hold.

Each cycle fetches `main` into a private mirror and records first-parent
commits from the running release. The agent selects the newest deployable
commit in the contiguous sequence whose merged PR it has verified for every
exact SHA. Since [Issue #448](https://github.com/sir-radar/match-forge/issues/448)
the owner's manual GitHub merge is the release authorization: GitHub must
report a PR merged into `main` whose merge commit is that SHA, and the commit's
second parent must be the PR head. CI is optional developer work. The agent
neither reads nor requires an Actions run, signed local CI, a CI window or
`CI_NONBLOCKING`; the release authorization records `"ci": "NOT_REQUIRED"`,
`ci_source: owner_manual_merge` and the policy `OWNER_MANUAL_MERGE issue-448/v1`,
and no test result is claimed. An earlier application build or deployment
failure can be included in a newer healthy release. The earlier failure
remains in history.

The agent refreshes the target before an expensive backup and before the first
migration or service switch. It verifies Git and the merged PR while the current API
still serves traffic, before pausing migration writers. It can select a newer
verified target while the serving release stays in place. Before a backup or
migration it always moves to the newest verified target, so one recovery point
covers the combined release. A code-only release that is already built and
assessed deploys even when a newer merge arrived during its build, and records
`NEWER_MERGE_FOLLOWS`; the newer merge deploys next (#465). Previously the
finished build was discarded at that point, which a steady stream of merges
could repeat indefinitely. Once it records the intent to migrate or switch
services, it completes that release or recovers it before starting another.
It checks for follow-up work immediately after health verification, with at
most three release attempts or reselections in a cycle. The launchd interval
still provides recovery and idle detection. A restart during migration checks
the ledger and follows the existing recovery procedure if any expected version
is pending. It resumes deployment if the ledger proves every expected version
landed. The agent reads state versions 1 and 2 and writes version 3. An older
supervisor fallback refuses version 3. A cutover stopped under an older CI
policy resumes after re-verifying the merged PR.

| Step | What runs | On failure |
| --- | --- | --- |
| Merge | GitHub's merged PR for the exact SHA and the merge commit's parents (gate name `ci` kept for state compatibility) | Records `CI_PENDING` and checks again next cycle; a GitHub outage blocks and retries |
| Prepare | Build-variable check, then `prepare_release.sh` from the mirror; writes `.build/authorization.json` | Missing configuration blocks (`BLOCKED_ENVIRONMENT`); a failed build is set aside and retried with backoff, then fails |
| Assess | `release_risk` with the merged PR as the code review; migration ledger check; runtime-variable check | Undeclared or understated migrations fail; an unexplained ledger or missing configuration blocks |
| Backup | Encrypted, checksum-verified release point when migrations exist | Blocks while no destination is reachable or a capacity limit holds |
| Migrate | Goose from the release copy. If work is running, the API is stopped first so its scheduled syncs drain (`drain_timeout_seconds`, 300) | Keeps or restarts the previous release; fails the commit. Work outside the API that outlasts the drain restarts the API and blocks until the next cycle. A sync run whose heartbeat is older than the 2-minute worker lease is an orphan and does not count as running work (#441) |
| Deploy | Points `current` at the release and restarts both services | Retries, then recovers as below |
| Verify | `/readyz`, API `/version` and web `/api/version` report the SHA and release ID | Rolls back when safe, otherwise requires a forward fix |

Each build checks out the exact merged commit. The uv, Go module and Go build
caches are shared by releases in `RELEASES_ROOT/.cache`
(`MATCHFORGE_CACHE_ROOT`). pnpm uses its content-addressable store. Frozen
dependency installation and Go's input-keyed compiler cache handle
invalidation. Python runs from the locked environment and compiles bytecode as
modules are imported. Preparation builds the Go API, Go storage tool and
Next.js app. The Python distribution and Rust workspace builds run in CI when
applicable. The operating services use the locked Python environment and the
Go and Next.js outputs. The previous release's agent runs the first
preparation after this change merges. The optimized preparation applies once
that release becomes current.

Webpack keys its cache to absolute paths, so a cache inside each release
directory never hits. Since #465 the Next.js app is compiled in one persistent
directory, `RELEASES_ROOT/.cache/web-build`, by `scripts/release_web_build.sh`
(the agent's own copy, not the commit's). It fetches the exact commit into a
sparse `web/` checkout, removes everything Git does not track except
`node_modules`, `.next` and `tsconfig.tsbuildinfo`, and requires every tracked
file to match the commit. The webpack, SWC and TypeScript caches survive
between releases, with Next.js's preview and server-action keys
(`.previewinfo`, `.rscinfo`), which Next.js keeps with a persisted cache by
design; regenerating them per release recompiled every module that embeds
them (about 7–13 s). Fetched data and images start empty for every release. The build still embeds the exact
commit (`BUILD_ID` and the version route's SHA), so no artifact crosses
commits. The cache starts empty when the Node or pnpm version,
`package.json`, `pnpm-lock.yaml`, `tsconfig.json`, `next.config.*` or the
build-variable fingerprint changes. If a build with a warm cache fails, it is
retried once from an empty cache before the commit is reported as broken. The
release receives `.next` without the compiler caches and installs its own
`node_modules`, which `next start` uses. Build preparation records the cache
state as `WARM`, `COLD` or `RESET`. Admin → Releases → Build caches can clear
it as `next-build`. Development checkouts keep their own caches in
`.local/`, `target/` and `web/.next/`.

The locked Python environment, the Go build and the release's web
dependency installation run beside the Next.js build. Each records its own
duration, so the stages overlap; `background_wait` is the time spent waiting
for them after Next.js finished. If any stage fails, the script waits for the
others before exiting, so nothing keeps writing into a release the agent sets
aside.

The shared caches are not pruned automatically. Admin → Releases → Build
caches shows their sizes, measured every ten minutes, and can clear any of
them after a confirmation. The API only records the request
(`POST /v1/admin/releases/build-cache/prune`). The agent clears the caches
under its lock in its next cycle with no release open, reports the space freed,
and writes `BUILD_CACHE_PRUNED` to the ledger. A cleared cache costs the next
release build its downloads and compilation again, and affects no data.

Before the first migration or service switch, the agent records the included
merge SHAs, their PRs, and the CI workflow run and attempt for each in the
release record and append-only ledger. After health verification it adds those PRs to
`.local/release-agent/released-pulls.json` with the merge SHA and the release
ID that shipped them. Storage cleanup reads the file to remove those pull
requests' worktrees, temporary dumps and Compose containers
([storage lifecycle](storage-lifecycle.md#deployed-pull-requests)).

A failed or blocked step is never recorded as successful. Admin → Releases
streams the running release, latest detected merge, pending target, backlog
size and oldest detection, failing or pending CI at the head of the required
sequence, and the last failed attempt. The queue can show an older active
target while a newer merge waits. The agent updates its lock-file heartbeat
while long stages run. Release history shows the included PRs,
superseding commit, gate results, retries, backup points and recovery
outcomes. Build preparation shows the timings for checkout, the locked Python
environment, the Go build, web runtime dependencies, Next.js, the wait for the
parallel stages and artifact checks, and the Next.js cache state. A
verified same-commit reuse shows the original build timings. While the backup
gate runs, Admin → Releases and `make services-status` show its current
phase (cleanup, dump and upload, checksum read-back or staging, archive
listing, restore rehearsal, retention), when it started and the measured time
of each finished phase. There is no percentage or estimate. A gate attempt
that failed or was interrupted is kept as `backup_progress_interrupted`
beside the retry. For the latest
merge it also shows configuration readiness (missing variable names, affected
services and how to fix them, never values), each
migration's declared and detected effect with its backup policy and
compatibility, the release point's per-stage timings, restore mode and worker
count, per-step timings, and duration from detection to finish. The API compares each
successful timed rehearsal of a verified point with the most recent earlier
successful timed rehearsal of a verified point covering the same backup scope.
It uses the full retained agent history before trimming or paginating the Admin
response. The comparison shows both archive sizes because restore times also
depend on archive contents and host load. A checksum-only point, a failed or
untimed restore, and a point without a comparable earlier rehearsal each have
an explicit unavailable state. Open a release's details in History to see its
recorded configuration, migration safety and per-step timings.

Retry is available for failed builds, builds waiting for automatic retry, and
code-only releases whose previous version was restored and verified. Admin
queues a request for the same release ID (`POST /v1/admin/releases/retry`).
The agent accepts each request once under its release lock and runs current CI
and the regular release steps again. The release stream reports the trigger,
stage and outcome. A failed migration, failed rollback, unsafe forward
recovery or blocked safety check displays the reason Retry is unavailable.
Fix missing prerequisites through their existing procedures. Normal releases
and CI reruns continue without an Admin action.

For `CI_BUDGET_BLOCKED`, confirm the GitHub job's startup annotation and the
owner's account allowance before starting another attempt. The release agent
does not wait for CI, so a budget refusal does not hold a merged release. For a CI configuration regression, land the correction
or revert through the ordinary PR and release workflow. Existing backup,
migration, authorization and deployment gates apply to that rollout.

#### Preparation benchmark and artifact reuse

A same-host warm-cache pair on commit `0548e4a6` timed the previous preparation
at 269.78 s and the optimized preparation at 132.82 s (50.8% faster). Both runs
used temporary release and runtime directories. The optimized run measured
1 s checkout, 33 s Python environment (including the import check), 5 s Go,
11 s web dependency installation, 82 s Next.js and less than 1 s artifact
checks at the timing resolution. Runner CPU time (user plus system) fell from
185.73 s to 80.67 s. This pair measures preparation only, with one observation
per revision. The operating release of PR #345 took 322.0 s
to prepare and 354.5 s from discovery to verified health.

Prepared builds are reused for the same SHA and build configuration. The
agent verifies the manifest before reusing a build and before pending
migrations. New manifests include the Next.js build ID alongside the Go
binaries and build timestamp. An invalid candidate is rebuilt while the
serving release stays in place.

Between releases, the agent removes release directories that nothing still
needs, then frees the shared web and Python artifacts that only those
directories referenced (#1241). A directory is kept if it is any of these:

- the target of `current` or `previous`;
- the running or previous running release;
- a release that has not reached a terminal state;
- a release whose post-deployment operations are still open;
- named in the command line of a running process.

Of the rest, the ten newest are kept, and no directory younger than two days
is removed. `.superseded` and `.incomplete` builds are untouched.
`state.json` records each pass under `release_dir_gc`.

Pruning gives way to deployment (#1244). Between directories it stops once it
has run for three minutes in a cycle, or as soon as the remote branch has a
merge newer than the fetched head. When a merge is waiting, the cycle also
skips the rest of its maintenance, so the next cycle deploys first. Interrupted
removals finish first on the next idle cycle, and `release_dir_gc` records
`stopped` and `deferred_count` for the directories still waiting.

Skipping final builds on documentation-only and component-only merges
requires cross-commit reuse. The Go binary embeds the commit and dependency
lock hash. The Next.js build ID and version route embed the commit too.
Cross-commit reuse would require the release record to bind the CI-approved
release SHA to each separately verified artifact. Each artifact would need
its source SHA, checked file digests, and a fingerprint covering its source
and shared inputs, build configuration, lockfiles, toolchain, and platform.
Service verification would check the release SHA and separately verify the
artifact identities against that record. Exact-commit builds remain required
until that contract and portable-artifact verification are in place.

#### 18 November queue and assessment measurements

At 14:45 UTC, both services still reported `7436df68` (#353). GitHub's
required `Deterministic checks` job had passed on all five main commits below.
The operating agent was still streaming the #360 release dump into Restic.

| Merge | Merged UTC | Detected UTC | Required CI passed UTC | Observed release state at 14:45 UTC |
| --- | --- | --- | --- | --- |
| `7436df68` #353 | 12:41:32 | 12:47:00 | 12:53:14 | Verified healthy at 13:01:27 |
| `d8a712b3` #360 | 13:35:33 | 13:36:46 | 13:47:35 | Backup began at 14:20:40 |
| `8236cfac` #354 | 13:38:41 | 13:39:53 | 13:54:41 | Last local CI result was pending |
| `40313e3b` #356 | 14:04:43 | — | 14:19:47 | Waiting for detection |
| `cc433959` #363 | 14:04:59 | — | 14:17:04 | Waiting for detection |

For the 17 successes completed on 18 November UTC before that snapshot,
merge-to-healthy was 2,102 s median and 3,819 s p95 and maximum.
Merge-to-detection was 197 s median and 1,542 s p95 and maximum.
The p95 uses nearest rank. In 15 releases with both local timestamps,
detection to observed CI pass was 772 s median and 2,133 s maximum.
It includes GitHub execution and any delay before the local agent checked.
For the named commits with local CI passes, the GitHub completion to local
observation gap was 246 s for #353 and 210 s for #360.
For #353, 702 of 1,195 s (59%) elapsed before GitHub completed required CI,
246 s (21%) elapsed before local observation, and 247 s (21%) covered local
preparation through verified health. Percentages are rounded.

| Agent stage | Samples | Median (s) | p95 / max (s) |
| --- | ---: | ---: | ---: |
| Preparation | 16 | 292.1 | 1,323.9 |
| Assessment | 16 | 22.7 | 562.9 |
| Backup, where required | 4 | 1,278.5 | 2,557.4 |
| Migration, where timed above zero | 5 | 6.0 | 7.1 |
| Deployment and service restart | 16 | 0.6 | 20.8 |
| Readiness and provenance verification | 16 | 5.8 | 269.4 |

In the three healthy builds with preparation detail, the median was 52 s for
the locked Python environment, 18 s for Go, 18 s for web dependency installation
and 101 s for Next.js. For the in-progress #360 release these took 73, 31, 61
and 955 s respectively, out of 1,166.5 s for preparation. Assessment took
606.9 s. Earlier in the day, the agent spent 1,510.1 s preparing `0548e4a6`
that later failed and was superseded, and 179.4 s building `fc9bdcf3` before
a remote fetch failure and supersession. The recorded stages cannot separate
all queue delay from CI lookup, or CPU contention from I/O delay. A concurrent
disposable restore and active operating PostgreSQL shared the Docker VM.
PostgreSQL reported `pg_dump` in `ClientWrite` with zero blockers during
the #360 backup. That establishes downstream backpressure at the sample time.
The backup later finished in 2,199.1 s, including 1,965.2 s to dump and upload
and 157.5 s to verify the stored checksum. The cutover Git fetch then failed
after a 100.9 s migration stage. The agent preserved the verified backup and
resumed #353 while retrying the remote.
The old agent detected #356 and #363 together at 15:00:48 UTC. It later
superseded #360, #354 and #356 and verified #363 healthy at 15:26:50 UTC, 4,911 s
after its merge. The #363 target took a fresh 740.0 s verified backup for
the same pending migration (`20261118092736`). The two backup attempts used
2,939.1 s in total. The old agent still showed pending CI for #354 and #356
when it superseded them, even though GitHub had already recorded both passes.

In a five-run same-host test on `7436df68..d8a712b3`, release classification
and the schema version inventory took 8.78 s median before and 0.26 s after,
with identical classification and ledger-version results. A separate
three-pair run reduced median CPU time from 7.70 s to 0.18 s and Git
subprocesses from 468 to 8. The new path reads migration versions from Git trees. It still reads and classifies changed SQL,
and recovery preflight still computes the existing SHA-256 checksums. The
hour-long capture deadline now covers the pipe transfer and both child exits,
and a timed-out preparation stops its Go and Next.js workers before retrying.

In an isolated queue replay, two new commits arrived while an additive
migration release was preparing. Both implementations built two exact
commits and applied the same two migration versions. The previous agent took
two release backups and two scheduler cycles. Pre-backup reselection took one
backup and one cycle. With the same simulated 180 s build, 420 s backup and
61 s scheduler interval, time to the final healthy commit was 1,322 s before
and 841 s after, a 36.4% reduction in the replay. Production wall-clock
performance still depends on merge arrivals, CI, backup sizes and host load.

### Environment configuration

`infrastructure/release/environment-contract.json` declares every variable in
`.env.example` (a unit test keeps the two in step): its scope (`runtime`,
`build` or `development`), whether it is `required`, `optional` or
`conditional` (required only while a feature is enabled, such as
`PITCH_API_TOKEN` with `MATCHFORGE_PITCHAPI_ENABLED=true`), the services it
affects and its format. The agent reads the contract from the candidate commit
and the configuration from `runtime.env`, which sources the workspace `.env`,
each time it checks; nothing is cached.

- Build variables (`NEXT_PUBLIC_*`) are checked before building. The validated
  values, and nothing inherited from the agent's own environment, are passed to
  the web build and fingerprinted in `.build/prepared.json`.
- Runtime variables are checked before the backup is chosen and again before
  migrating. If the build variables changed since the build, the unreleased
  build is moved to `RELEASES_ROOT/.superseded` and rebuilt first.
- A missing, empty, malformed or incompatible value marks the release
  `BLOCKED_ENVIRONMENT`. Nothing is built, migrated or restarted, the previous
  release keeps serving, and the ledger records the block once. Correct
  `runtime.env` or the workspace `.env`; the next cycle (about a minute)
  resumes the same merged release with no new PR, merge or restart.
- Reports name variables only. The agent never writes, generates or commits
  configuration or secrets. Commits from before the contract are not checked.
- Disabled features and optional variables never block. Development-only
  variables (local compose ports and passwords, the prototype database) are
  not checked for releases.

### Migrations

The merge authorizes the migrations it contains. Each new Goose file declares
its effect in a reviewed comment before `-- +goose Up`:

```sql
-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds a nullable reporting column."}
```

`scripts/release_sql.py` splits the Goose Up section into statements, ignoring
comments, string literals, quoted identifiers and dollar-quoted bodies, and
gives each statement one effect. Effects from least to most protective:

| `effect` | Meaning | Examples | Release point |
| --- | --- | --- | --- |
| `ADDITIVE_MIGRATION` | New objects only; no row and no existing write changes | `CREATE TABLE`, `CREATE INDEX`, nullable `ADD COLUMN`, `ALTER TYPE ... ADD VALUE` | Checksum-verified |
| `BEHAVIOR_CHANGE` | No row changes while migrating, but future writes or reads behave differently | `CREATE [OR REPLACE] TRIGGER`, functions and procedures, constraints, defaults, `SET NOT NULL`, replaced views, renames, dropping triggers, functions or indexes | Checksum-verified |
| `DATA_MUTATION` | Rows change, are rewritten or may change while migrating | `INSERT`, `UPDATE`, `DELETE ... WHERE`, column type changes, volatile defaults, `SELECT f(...)`, `DO`, `CALL`, dynamic SQL in a body | Checksum-verified and restore rehearsal |
| `DESTRUCTIVE` | Stored data is removed | `DROP TABLE`, `DROP COLUMN`, `TRUNCATE`, `DELETE` without `WHERE`, `... CASCADE` | Checksum-verified and restore rehearsal; needs `"irreversible": true` |

A trigger's event list (`AFTER INSERT OR UPDATE OR DELETE`) belongs to its
`CREATE TRIGGER` statement and never counts as executed DML. Function, procedure
and trigger bodies are runtime behaviour: writes in a body make the statement
`BEHAVIOR_CHANGE`, while dynamic `EXECUTE` or DDL in a body fails closed to
`DATA_MUTATION`. Unrecognised statements fail closed to `DATA_MUTATION` and
`ALTER SYSTEM`, `ALTER DATABASE` and role changes are rejected. A declaration
may be stronger than the detected effect, never weaker. A migration other than
a single nullable column with no default must be declared. Migration
`202611200300` (PR #310) is detected as `BEHAVIOR_CHANGE`. It stays declared
`DATA_MUTATION` because applied migrations are never edited, so its release
still took a restore rehearsal.
New versions must sort after every applied version.

- `ADDITIVE_MIGRATION` and `BEHAVIOR_CHANGE` need a checksum-verified release
  point. A behaviour change still alters future writes, so it is declared,
  reviewed and shown in Admin; the point is taken before it runs, and a
  rehearsal would only restore rows that the migration does not touch.
  `DATA_MUTATION` and `DESTRUCTIVE` migrations also need an isolated restore
  rehearsal in a network-less PostgreSQL container that matches tables and the
  migration ledger.
- Scheduled syncs run inside the API most of the time (91 % of one measured
  hour), so a migration never waits for a quiet moment. When work is running,
  the agent stops the API, which interrupts its runs as every deploy does (they
  run again on schedule), waits for the database to be quiet, migrates and then
  deploys, which starts the API on the new release. The API is down for the
  drain, the migration and the restart; the web app stays up. Before this, a
  release waited 52 minutes at the migrate step on 17 November 2026 until the
  API was stopped by hand.
- CI runs the same rules before merge (`python -m scripts.release_risk
  --check-base <target>` in the `Classify changes` job that `Deterministic
  checks` requires). It uses Git objects only, needs no database or secrets,
  and passes documentation-only and code-only changes. It rejects undeclared
  or understated effects, invalid declarations, duplicate or out-of-order
  versions and edits to committed migrations, naming the file, line and the
  declaration to add.
- When a new migration declares `BEHAVIOR_CHANGE` or the SQL classifier
  detects runtime behavior changes, CI also requires a committed
  `tests/integration/test_migration_<version>.py` entry in the `critical` group
  of `scripts/storage-integration-tests.txt`. This applies to changes that
  also rewrite data. The required storage job runs these tests against
  disposable PostgreSQL after Goose applies the candidate migrations.
  Missing test modules, empty collections and skipped or expected-failure
  cases fail CI. Test the affected statements and observable side effects:
  relevant INSERT, UPDATE and DELETE paths, accepted and rejected inputs,
  and rollback of both the write and its side effects. Call changed functions
  and procedures through their normal entry points.
- A migration rejected before it ran (CI, or a release that failed at Assess)
  is fixed by a follow-up PR that adds or corrects its declaration; merging it
  releases automatically. Never rewrite a migration the operating database has
  applied: add a new forward migration instead.
  If the migration is already on `main`, the pre-merge check
  (`make migration-safety-check`, CI) treats the correction as a history edit.
  It accepts the edit only when `DECLARATION_CORRECTIONS` in
  `scripts/release_risk.py` pins the exact original and corrected blobs, the
  files differ in the `matchforge-release` line alone, and the PR records
  evidence that the operating Goose ledger never applied the version. The
  corrected declaration must still pass every rule for a new migration. The
  release agent has no such exception: it compares with the deployed commit,
  where an unapplied migration is still an added file. Migration
  `20261121221522` (issue #441) is the one pinned correction.
- `previous_build_compatible: false` stops the API before migrating and makes
  application rollback unavailable. A failure then needs a forward fix, which
  the next merge releases automatically. Reverse migrations never run.
- Applied versions that the source does not contain block releases until
  `infrastructure/release/applied-only-migrations.json` lists each version
  with a `reason` and `reference`, reviewed in a PR. The one such version,
  `202610220100`, was written by an agent session in the operating checkout
  on 22 October 2026, applied and never committed. Its source was recovered
  verbatim and matched against the live database; see the
  [provenance record](../evidence/applied-only-migration-202610220100-2026-11-17.json).
  The ledger row and its effects are kept. The operating
  `product_serving_fixtures` view therefore also hides quarantined fixtures,
  which the repository's migrations do not; a reviewed forward migration is
  needed to align them.

`start_release.sh` refuses to start a build while its migrations are pending,
or when the database has applied versions the build does not ship. The only
exceptions are versions the agent recorded as compatible with that build and
reviewed dispositions. Both services report the commit, version, build time,
release ID and launch time. The API also reports the migration version.

#### Lock waits and cluster identity

Goose runs with `lock_timeout` (`migration_lock_timeout_seconds`, 10 s) beside
the `statement_timeout`, so a migration statement never queues behind a long
reader, such as a `pg_dump` holding every table, while blocking every later
query. Goose runs each file in one transaction and `NO TRANSACTION` files are
refused, so a timeout rolls that file back; files before it stay applied and the
release fails through the usual compatible-schema recovery. Before cutover the
drain also waits for sessions holding a lock on a migration target table (any
table when the targets are not fully known) or idle in a transaction for over
30 s, and blocks with the previous API serving when they remain.
PostgreSQL hides other roles' sessions, so this check uses the migration login,
whose owner role has `pg_read_all_stats`, and blocks if it cannot see them. A
running `pg_dump` blocks before the API is paused.

`infrastructure/release/operating-cluster.json` pins the operating cluster's
`system_identifier`. It is not a secret. Change it in a reviewed PR when the
operating cluster is rebuilt (a logical restore gets a new identifier; a physical
one keeps it). Before a release backup and
before migrating, the read and migration connections must reach it; every
backup capture checks the `pg_dump` source the same way; a restore rehearsal
refuses a container that reaches it. An unset or different identifier blocks
with nothing backed up or migrated. `make migrate` runs
`python -m scripts.cluster_identity refuse-operating`, which refuses a
`DATABASE_URL` that reaches the pinned cluster.

### Backups and recovery readiness

Code-only releases need no new backup: application rollback restores code and
keeps every write. Before any migration, the agent streams a `pg_dump` into a
fresh encrypted Restic snapshot tagged `matchforge-release-point`, hashing every
byte on the way. It then reads the snapshot back, compares the full-stream
SHA-256 and lists the archive, which must include the Goose ledger. The point
covers the database only and records the governed recovery point and its
documented exclusions for files.

Set `backup_role_env` in the release agent configuration to the absolute path
of the owner-only V3 role environment file. The release agent uses
`MATCHFORGE_DB_PASSWORD_RECOVERY` from that file to connect as
`matchforge_recovery` for database-only dumps. PostgreSQL logs identify these
sessions as `matchforge-release-backup`. Configured credentials must be readable
and valid for the backup to pass.

When a restore rehearsal is required, the agent reads the snapshot back only
once. It hashes the stream while writing it to an owner-only staged file in
`.local/release-agent/tmp/`, rejects it unless the SHA-256 and size match the
capture, lists the staged archive, and mounts it read-only into the
network-less rehearsal container for `pg_restore --jobs N` (`restore_jobs`,
default 4, limited by host and Docker CPUs). Staging needs free space for the
archive, twice the database and `restore_reserve_bytes`. With less, with
`restore_jobs` set to 1, or with fewer than two CPUs, the original path runs:
the checksum read-back, then a second read streamed into a serial restore. If
parallel startup fails or parallel `pg_restore` exits unsuccessfully or times
out, the agent removes the failed container and its volume, then streams the
same verified archive to a fresh isolated container for one serial attempt.
The ledger records the fallback reason, actual worker count and elapsed time
for both attempts. A failure in the serial attempt leaves the backup gate
closed. Docker's free space must also cover the database and 4 GB of WAL, or
the rehearsal retries with the measured figures.

A parallel restore loads each table on one connection, and
`product_read_reports` alone kept a four-job restore busy for about 25 of its 49
minutes on 12 December 2026, because its CHECK constraints parse every row's JSON.
The staged path therefore restores the definitions, then every other table's
rows, then that table's rows divided over the same number of connections, then
indexes, constraints and triggers. Every constraint stays active, and the rows
loaded must equal the rows in the archive; any difference or error uses the serial
fallback above. `timings.restore_phases` records each part.

The rehearsal server is thrown away after one restore, so since #465 it runs
with bulk-load settings from the PostgreSQL manual's "Populating a Database"
and "Non-Durable Settings": `fsync`, `synchronous_commit` and
`full_page_writes` off, `wal_level=minimal`, `max_wal_size=4GB`,
`checkpoint_timeout=1h`, autovacuum off, and a 1 GB `/dev/shm`. Memory
settings keep their defaults; the measurement below found a larger
`maintenance_work_mem` slower. The rehearsal records
`server_settings: DISPOSABLE_BULK_LOAD`. What it proves is unchanged:
`pg_restore --exit-on-error` must load every object of the verified archive,
and the table count and Goose ledger must match the operating database. The
operating database's settings are not touched.

Staged archives, rehearsal containers (labelled per workspace) and stale Restic
locks are removed before each point and on idle cycles, so an interrupted
cycle, a crash or a host restart leaves nothing behind for long. The agent
turns launchd's SIGTERM into a normal exit so its own cleanup runs. Each point
records archive capture and encrypted upload, checksum verification, archive
listing, and restore timings. Streamed checksum verification and archive listing
run together and share one duration. The restore duration includes isolated
container startup and teardown. Staging and stale-resource cleanup are timed
separately from retention. Older releases may report one combined retention
and copy duration. Older records omit unmeasured stages. Compare measured releases by strategy, archive size, and worker
count, using the release ledger and Admin → Releases. Use disposable benchmark
runs to compare candidate settings on identical data.

Restore reuse is not adopted. Treating a rehearsal of a point taken within the
previous 24 hours as evidence for a new high-risk migration would prove only
that an older point restores, not the fresh one that protects the migration.
It stays disabled and unimplemented unless a reviewed recovery policy adopts it.
A faster fresh point from a physical standby is proposed, not adopted, in the
[replica-backed recovery investigation](replica-backed-recovery-investigation-2026-12-14.md).

The point that preceded migration `202611200300` on 17 November 2026
(release `r20261117T143145-64aff324`, 30.3 GB) took 1,854 s for the backup
step: about 582 s to dump, upload and read back for the checksum, and 1,241 s
for the serial streamed restore. On the same Mac, a disposable 32.5 GB database (18.2 GB archive, eight indexed
tables) took 903.8 s to verify and rehearse on the serial path (26.6 s checksum
read-back, 877.1 s restore) and 652.2 s on the staged path with four workers
(42.3 s single read and staging, 608.6 s restore): 27.8 % less. The dump and
upload, unchanged, took 196.8 s. The
[benchmark record](../evidence/release-rehearsal-benchmark-2026-11-17.json)
holds the figures; `scripts/benchmark_release_rehearsal.py` reproduces them
without touching the operating database.

A follow-up tuning test used the repository's rehearsal benchmark with
PostgreSQL 18.6, eight tables of 500,000 rows, a 1.36 GB disposable database,
a 749.8 MB uncompressed custom archive and a fresh encrypted Restic
repository. Docker reported eight CPUs and 8.4 GB of memory. The tuned runs
set `maintenance_work_mem` through `PGOPTIONS` for the `pg_restore` sessions.
Dump and encrypted upload took 144.6 s. All four rehearsals used
the same snapshot and verified the full checksum, table count and Goose
ledger. Each configuration ran once. The runner took 1,015.8 s including
seeding and cleanup.

| Rehearsal | Maintenance memory | Checksum or staging | Archive listing | Restore | Verify and rehearse |
| --- | ---: | ---: | ---: | ---: | ---: |
| Serial streamed | 64 MB | 16.0 s | Included | 239.6 s | 256.4 s |
| Serial streamed | 256 MB | 41.9 s | Included | 184.1 s | 227.4 s |
| Staged, four workers | 64 MB | 4.9 s | 0.2 s | 75.1 s | 80.9 s |
| Staged, four workers | 256 MB | 7.3 s | 0.4 s | 91.4 s | 99.8 s |

Raising maintenance memory slowed the staged gate by 23.4%. The serial
total was 11.3% faster, but checksum time varied substantially. Keep the
default settings and the uncompressed custom format. The test archive is
smaller than the operating archive and the dump and encrypted upload ran as
one pipeline, so the figures cannot isolate encryption from storage I/O.
The prior 32.5 GB matched benchmark remains the operating-scale comparison.

Use `--backup-gate` to measure the full pre-migration backup gate with a
second disposable Restic repository attached. Run the same benchmark
against the old release agent and the proposed implementation, using the
same table count, row count and worker count. Each run creates fresh
repositories and removes its PostgreSQL containers and volumes on exit.

```sh
mkdir -p .local/tmp .local/logs
control=$(mktemp -d "$PWD/.local/tmp/backup-gate-control.XXXXXX")
trap 'rm -rf "$control"' EXIT
git archive 8236cfac scripts | tar -x -C "$control"
PYTHONPATH="$control" uv run --locked python scripts/benchmark_release_rehearsal.py \
  --backup-gate --tables 8 --rows 500000 --jobs 4 --output .local/logs/gate-before.json
PYTHONPATH="$PWD" uv run --locked python scripts/benchmark_release_rehearsal.py \
  --backup-gate --tables 8 --rows 500000 --jobs 4 --output .local/logs/gate-after.json
```

The old run includes the copy in the gate. The new run reports it
separately, including checksum and archive verification. Compare these
runs on the same host under similar load. The change removes the measured
inline copy time from the release gate. Differences in the dump and restore
times also reflect host load. Keep the staged archive sync, restore worker
count, and compression settings fixed when measuring copy deferral.

On 18 November 2026, five real releases after PR #323 completed automatically.
The two migrations were detected as `BEHAVIOR_CHANGE` and had reviewed
`DATA_MUTATION` declarations, so both used a fresh `VERIFIED_RESTORE` point.
Each point recorded a matching checksum and Goose ledger and passed an
isolated staged restore with four workers. API and web restarted and passed
the exact-commit health and readiness checks. The installed migration ledger
reached `202611200600`.

| Merge | Build | Dump and upload | Hash and stage | List | Restore | Backup gate | Migrate | Deploy and restart | Verify health | Detection to finish |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `836238c7` | 287.9 s | — | — | — | — | — | — | 0.8 s | 4.3 s | 2,038.2 s |
| `0eccf98c` | 304.9 s | — | — | — | — | — | — | 0.4 s | 6.0 s | 892.8 s |
| `612b7fb9` | 288.6 s | — | — | — | — | — | — | 0.3 s | 5.6 s | 1,432.0 s |
| `e4057236` | 304.7 s | 508.8 s | 326.9 s | 0.6 s | 689.0 s | 1,538.7 s | 6.0 s | 10.2 s | 3.7 s | 2,435.3 s |
| `ac2dd828` | 270.7 s | 236.6 s | 163.7 s | 0.6 s | 606.3 s | 1,018.2 s | 6.1 s | 10.4 s | 7.6 s | 3,469.4 s |

The two backup gates were 17.0% and 45.1% faster than the 1,854 s operating
baseline. Verify and rehearse took 1,016.5 s and 770.6 s on the approximately
30.6 GB operating archives. The 903.8 s and 652.2 s benchmark used an 18.2 GB
archive, so compare that benchmark within its own run. The recorded release duration starts when the agent detects the merge and
includes time waiting for CI and the release queue. Keep tracking the backup
stages separately, especially dump/upload and hash/stage, which varied most.
Disposable release tests repair a runtime configuration fault after backup
and verify that the same release keeps its backup and applies its Goose
migration once. A separate fault test creates a partial rehearsal database,
injects a parallel worker failure and verifies serial recovery on a fresh
volume. The release and recovery CI shard runs both scenarios. GitHub interruptions can
delay the queue. The internal SSD point does not protect against device loss
when the independent copy is unavailable.

In the first four successful deployments after PR #321, build preparation
took 270.7–304.9 s even for releases that needed no migration. Go and Next.js
embed the exact commit in their release artifacts, and Next.js also embeds
public build configuration. Reuse of final artifacts across commits would
require a reviewed provenance change. The agent already reuses a prepared
build for the same commit and build configuration and shares the toolchain
caches. PostgreSQL's parallel dump requires directory format. The release
point uses a streamed custom archive, so a parallel dump would require
changes to capture, verification and restore together. [PostgreSQL 18 dump
formats](https://www.postgresql.org/docs/18/app-pgdump.html).

Destinations are tried in configured order, and the first reachable one takes
the point:

- `LOCAL_REPOSITORY` is the primary: an owner-only (mode 700) directory on the
  Mac's internal SSD, so a destination is always attached. It must not overlap
  the workspace, the releases root or any `protected_paths` entry (the Docker
  data directory), and its password file must live outside it. It is logically
  isolated from PostgreSQL and application data, but it shares their disk: it
  protects against database corruption and operational mistakes, **not**
  against disk failure or loss of the Mac.
- `ENROLLED_DRIVE` reuses the NTC drive enrollment. With `"copy": true` it is a
  secondary. Idle maintenance cycles copy every verified point missing from
  the attached drive, newest first and one point at a time, so the latest state
  is protected off the Mac before older points. Busy cycles copy only the newest
  pending point, at most hourly, once the oldest has waited `copy_overdue_hours`
  (6). The order is fixed when a batch starts; a running batch is not reordered. Without this,
  merges arriving faster than the agent became idle left eight points
  (12–14 December 2026) on the internal SSD alone. A point counts as copied only after the agent reads back its new copy from NTC,
  checks its full SHA-256 against the primary record and lists the archive to
  confirm it contains the Goose ledger. Before copying it runs `restic unlock`,
  which removes only locks Restic judges stale (no refresh for 30 minutes, or a
  dead process on this host). A failed attempt keeps its cause (the Restic error
  line, not a stack trace) and retries after 15 minutes, 1 hour, then every
  4 hours. Restic skips copies already present and the agent records each
  verified copy before moving to the next. The copy runs outside the release
  backup gate and never blocks a release.

  Admin → Releases shows the copy state with its reason:
  `WAITING_FOR_DESTINATION` (drive not attached or not identified),
  `WAITING_FOR_IDLE` (with the time the newest point is copied anyway), `DUE`,
  `RETRY_SCHEDULED` (last error and next attempt) or `COMPLETED`. It also shows
  the number of uncopied points, the oldest, and whether the newest verified
  point has a verified copy. While it has none, the page says the point exists
  only on the Mac's internal disk.
- `RESTIC_REPOSITORY` destinations (SFTP, S3 or REST) must be marked
  independent, match their enrolled ID and must not share a filesystem with the
  workspace.

When none is reachable, migration releases block and code-only releases
continue.

Capacity and retention apply to each `LOCAL_REPOSITORY`:

| Setting | Operating value | Effect |
| --- | --- | --- |
| `max_repository_bytes` | 60 GiB | A point that could take the repository past this is refused |
| `min_free_bytes` | 40 GiB | A point that could leave less free disk than this is refused |
| `retention` | last 7, 14 daily, 8 weekly | Older tagged points are forgotten, then the repository is pruned and checked |

Before a point, the agent estimates its size from recent repository growth (the
database size for the first point). If a limit would be crossed it applies
retention first and blocks only if the limit still holds. Retention never
forgets anything unless a verified point is present, and it always keeps the
newest verified point, the newest point with a passing restore rehearsal and
the newest pre-migration point. Dumps are written uncompressed so Restic's
compression and deduplication keep daily points small.

Between releases the agent also:

- takes a scheduled, checksum-verified point every `backup_schedule_hours`
  (24), with an isolated restore rehearsal every `restore_rehearsal_days` (7)
  when free space allows;
- reads a twentieth of each local repository's data every
  `integrity_check_days` (7) with `restic check --read-data-subset`;
- records each point in `.local/release-agent/backup-catalog.json`.

Admin → Releases shows each destination: availability, where it physically
writes (path, volume name and UUID, internal or external storage, filesystem,
bus and free space, as `diskutil` reports them), whether the enrolled drive's
UUID matched, latest point and its rehearsal, retained points, usage against
the allocation and floor, the retention policy and what the store does not
protect against. A drive whose mount point is not mounted is shown as not
mounted. It is never described from the internal disk that an empty `/Volumes`
directory sits on.

Keep a copy of the local repository password
(`~/.config/matchforge/release-backup-password`) in the owner's password
manager. Without it the internal-SSD points cannot be read; NTC copies stay
readable with the NTC enrollment's own key.

Each cycle samples the WAL position, archive counters and the latest governed
recovery point, and publishes the measured WAL rate. Archive mode is not
changed by the agent.

PITR is a separately governed enhancement, and no release relies on it. Once it is
enabled, a migration waits while recovery storage is at its critical threshold; nothing
else about the archive blocks a release
([activation](../recovery.md#pitr-activation-not-approved)). Enabling it still needs:

1. a WAL archive destination independent of the database disk, sized from the
   measured WAL rate at peak;
2. a base backup taken with archiving on, whose chain to the archive is
   verified;
3. a restore of that chain to a chosen time in an isolated instance, with the
   ledger and table counts compared;
4. monitoring of archive failures, and an owner decision recorded in
   `docs/project-status.json`.

Until then the recovery points are the scheduled and pre-migration logical
points above, at most `backup_schedule_hours` apart.

### Rollback

Verification failure rolls the application back to the previous prepared
release when every applied migration is compatible with it. The database and
all writes are kept. Otherwise the release fails with
`FORWARD_RECOVERY_REQUIRED` and the next merged fix is released. Data
recovery from a release point or governed point is never automatic; restore it
to isolated roots first, following [the recovery runbook](../recovery.md).

### Post-deployment operations

Every PR adds one uniquely named JSON declaration under
`infrastructure/release/operations/`. A mother PR, or a sync of several `main`
merges, carries one declaration per merged change; each is validated like a
single PR's, and none may be changed or removed once merged. Use
`{"version":1,"classification":"NONE","operations":[]}` for changes that
require no follow-up. Use `REQUIRED` with one or more operations when the rollout
needs a backfill, reconciliation, recovery or independent verification. The
[manifest schema](../../infrastructure/release/post-deployment-manifest.schema.json)
defines the fields. Deterministic checks validate structure, immutable declarations,
registered handler versions, required Goose versions, operation IDs and the
dependency graph on the PR and exact merged commit. Reviewers must check
whether new behavior also requires historical work. CI cannot infer that
requirement from a general SQL or application change.

CI is optional since #446, so the release agent is the first to notice a
missing declaration: it blocks that merge and every release containing it.
If the block comes after the API was paused for a migration, the agent restarts
the previous API before blocking (#448). A merged PR cannot gain a declaration

Mother PRs (identified automatically from `INTEGRATION` programme registrations,
`mother-pr`/`integration-authorized` labels, integration PR body metadata, or
`integration/` branches with child merges) receive a permanent deployment-engine
exemption: `NONE` declarations are ignored, completed/settled/obsolete
operations are skipped with completion evidence preserved, overlapping
declarations are deduplicated, and outstanding non-critical operations are
deferred and queued automatically after deployment. Deployment cutovers take
priority over interruptible background operations, suspending live detached jobs
into `WAITING_FOR_CUTOVER` and resuming them automatically after deployment.
Malformed declarations, mutated manifests, cyclic/broken dependencies, and
schema/migration safety checks remain blocking safeguards and are surfaced on
Admin Releases.
afterwards, so a reviewed entry in
`infrastructure/release/undeclared-merges.json` is the only exemption. Each
entry names the merge SHA, its PR number and the reviewed reason. The agent
reads the list from the candidate it deploys, so adding an entry ships with the
next merge and needs no new agent code or bootstrap re-pin (#441). An entry
whose PR number differs from the merged PR, or an invalid list, blocks the
release. Entries: PR #451 (`8dc1d354`), PR #453 (`a9c607d6`), PR #449
(`e3108fb5`), PR #473 (`6f3269b3`), PR #632 (`81a14f9b`) and PR #731
(`13df4f97`). PR #731 declared `provider-integrity-holds@2` in the merge that
introduced it, which the serving agent cannot validate. Its unchanged operation
is in `infrastructure/release/adopted-operations.json` and activates once the
release carrying the handler serves; CI counts an adoption identical to a
declaration in the tree as one operation. PR #737 (`638491ea`) is GitHub's
revert of PR #736, which never deployed, and adds no declaration. Mother PR
#813 (`3e30a65e`) added 21 child declarations in one merge, which the agent
serving before it refused; its two `REQUIRED` operations are adopted unchanged.

Declare `AUTOMATIC` for a handler that expressly permits automatic execution.
Declare `APPROVAL_REQUIRED` for separately authorized writes and `MANUAL` when an
operator must execute the registered procedure. Merging the PR authorizes
deployment and its explicitly declared automatic work. The agent binds each
operation to its originating PR, exact merge
SHA and the verified deployment that activated it. Combined releases carry all
included declarations. A subsequent release keeps each previous operation's
identity, evidence and progress.

Admin → Releases shows the verified service deployment timestamp independently
from operational completion. When all required operations pass verification, the
release reaches `ROLLOUT_COMPLETE`. A release with `NONE` completes on service
verification. An earlier release can finish its operations while a newer release
serves. Admin keeps unfinished operations visible even after those releases
leave the recent history page.

Each outstanding operation leads with a short overview: its progress (ledger
stages done, items processed and remaining, failed attempts out of the
allowed attempts), the last problem in one plain sentence with the failed stage
and the recorded error, and the next step. A later successful step clears the
problem. Database failures record only the error class and SQLSTATE, never the
database message, because those can quote row data.

Each operation carries a lifecycle, shown as a badge apart from its execution
state. It comes from the declaration, else from the registered handler, and runs,
retries and restarts never change it:

- `PERMANENT` (red) is a standing operation. It stays listed between cycles, where
  it reads *Healthy, next cycle scheduled* with its last and next cycle times.
- `TEMPORARY` (green) is bounded work. It leaves the active list once its completion
  is verified and stays in release history.
- `UNCLASSIFIED` (amber) means neither source records one. Classify the handler; the
  lifecycle is never guessed. A new declaration without one is rejected.

**All**, **Permanent** and **Temporary** filter the list.

#### Pause and resume an operation

Select **Pause** on an outstanding operation to let other operations run first.
Pause is offered in every open status, including `PENDING`, `RETRY_SCHEDULED`,
`FAILED` and `BLOCKED`. It is not offered once an operation is `COMPLETED`,
`CANCELLED` or `SUPERSEDED`, or while its checkpoint is unreadable.

- The choice is recorded at once and shown as *pausing* or *resuming* until the
  operation worker applies it on its next cycle, including during a cutover.
  The last choice wins, and repeating it changes nothing.
- A paused operation keeps its checkpoint and evidence and is skipped, so the
  worker runs the next eligible operation. Operations that depend on it wait and
  name it in their reason.
- An in-process batch is never interrupted: the pause applies after the current
  step. A command job is stopped with `SIGTERM`; Admin shows the job as still
  exiting until it ends. Its run ledger resumes at the first unfinished stage,
  and a job stopped for a pause is not counted as a failure. Another executor
  that holds the run ledger keeps running.
- The operation's verified-backup job is stopped the same way, which frees the
  backup repository and the host. After **Resume** the worker takes a new
  verified point; the stopped job does not count as a failed attempt.
- **Resume** restores the exact status, reason, retry schedule and retry token
  the operation had when it was paused. A paused operation accepts no retry
  until it resumes. An owner disposition still settles a paused operation.

- Pausing a `FAILED` command operation whose job was still running stops the
  job; resuming continues it without a separate Retry, as the worker would have
  adopted the live job. Time spent paused does not count against the idle-host
  wait of the release performance check.

The API records the choice as an owner-only file under
`.local/release-agent/operation-pauses/`. Resume every paused operation before
rolling back to a release from before this control. Such a release does not
know the `PAUSED` status: its Admin rejects the release view, its worker leaves
a paused operation that was never activated as it is, and it counts the exit of
a job stopped for a pause as a failed attempt.

#### Resume after a dependency change

When a verified release changes dependencies watched by an unfinished operation,
the worker compares the serving tree and Goose ledger against the existing review.
**Admin → Releases** displays changed paths and unexpected or missing migration
versions. Exact matches to a tracked review resume automatically. Unexplained
migration versions block approval until the ledger is reconciled through the
existing migration safety process.

For a compatible change, review the dependency diff and rehearse the saved
checkpoint when needed. In **Review & Refresh Resume**, give the evidence and
approve with the owner session. On the operating host, the equivalent commands
use the same review and approval contract. Run from the serving release:

```bash
.venv/bin/python -m scripts.release_operation_worker ~/.config/matchforge/release-agent.json \
  --review-resume OPERATION_ID
.venv/bin/python -m scripts.release_operation_worker ~/.config/matchforge/release-agent.json \
  --review-resume OPERATION_ID --approve-resume REVIEW_ID --reason "Review evidence"
```

An approval binds the declaration, original activation, reviewed serving SHA,
exact dependency modes and blobs, full applied ledger, database identity and
the saved checkpoint. The next eligible worker cycle verifies the binding,
readiness and retained recovery point (when present) under the existing
operation lock. It stores the accepted record under the operation's evidence
directory and resumes the same checkpoint. Later releases may reuse that review
when the dependency blobs, migration ledger and database identity still match.
Handler-level approval, backup, writer protections and completion checks still apply. The final operation
status and receipt record execution and verification.

A tracked review can still ship at
`infrastructure/release/operation-resumes/<operation-id>.json`.
Its version is `1`. It records `declaration_sha256`, `paths` (Git mode plus
blob or `null` for a reviewed deletion), and `applied_only_migrations`.
Keep every changed watched dependency in `paths`. Inspect the operation
status and receipt after deployment.

#### R08 merges that fail their after-merge check

When an R08 merge unit (a pair, a group or a dependent closure) fails its
after-merge checks, every merge in that unit is reversed with one `REVERSED`
decision per merge, and the unit is quarantined. The batch then goes on with the
other units. Merges that passed their checks are kept, and nothing else is
rolled back.

- **What holds it.** The quarantine is derived from
  `football.product_team_merge_decisions`, not from worker state. A reversal
  whose `approval_reference` contains `after-merge check failed` holds its two
  teams apart. Restarts, deployments and a second worker therefore all see the
  same quarantine.
- **Where it applies.** Every plan holds each unit that would bring the two teams
  into one club, whether directly or through a route via other teams, as
  `QUARANTINED_AFTER_FAILED_MERGE:<reversal decision>`. This covers R08's own
  plan and the targeted plans of Resolve Duplicates and requalification. Before
  each unit is applied, the batch checks the quarantine again under the current
  merge roots. A stale plan, or a plan from another worker, is then recorded as
  `HELD_QUARANTINED` and is not applied.
- **What the ledger shows.** Each quarantine is recorded as
  `TEAM_MERGE_QUARANTINED`, with the reason, the reversal decision and the batch
  receipt. Reversals made before the quarantine existed are recorded at the next
  plan. The operation's `quarantine` progress shows how many units are held and
  how many have been released.
- **When R08 stops.** R08 stops only if `QUARANTINE_REVIEW_LIMIT` (3) units fail
  in one batch, because that points to a wider fault. The operation then becomes
  `FAILED`, with `review_required` and a retry token, and the ledger records
  `OPERATION_REVIEW_REQUIRED`. No worker run, new release or automatic recovery
  restarts it. Only the owner's **Retry** does, and that is recorded as
  `OPERATION_REVIEWED`.

  Before #1163 this stop was `BLOCKED`. `BLOCKED` is not terminal, so the next
  worker run prepared and planned the same failed work again without any
  review.

To release one quarantined reversal after reviewing it, run:

```bash
uv run python scripts/release_operation_worker.py <config> --release-team-merge <reversal decision id> --reason "<review reference>"
```

This writes an owner-only file under `.local/release-agent/team-merge-reviews/`,
and the next plan records `TEAM_MERGE_RELEASED`. A release does not approve a
merge. It lets the next plan judge the pair afresh under every gate and the
after-merge checks. If the merge fails again, the new reversal quarantines the
pair again.

##### Copies that state different final statuses

The `RESULTS_HIDDEN` reversal of 12 December 2026 involved one match stored as two
copies:

- football-data.co.uk: FINISHED 3–0
- FotMob: AWARDED 3–0

The merge served the AWARDED copy and resolved the FINISHED copy into it. The
after-merge check then counted the FINISHED result as hidden, because nothing
recorded its claim against the served fixture.

Since #1163, MatchForge keeps one canonical fixture and every source's claim:

- **Each copy keeps its claim.** The resolved copy keeps its own row, score,
  status and source evidence. A merge only adds a resolution, and nothing is
  rewritten to make the statuses agree.
- **The disagreement is a review case.** The served fixture's result review case
  lists the copy's claim as `RESULT_STATUS_CONFLICT`. The item carries the copy's
  `fixture_id`, its provider, source snapshot and score. Admins see the case in
  the Resolution Center next to the conflicts from the fixture's own provider
  observations.
  - The case is opened or updated when a resolution or successor starts or stops
    serving a copy, and when a copy's result changes.
  - The migration recorded the claims of copies that were already resolved.
- **The served status is MatchForge's interpretation.** A case changes no
  result, history eligibility or settlement by itself.
  - An AWARDED fixture stays out of played-match history.
  - External predictions settle only against FINISHED fixtures.
  - An owner decision on the case is the governed correction.
- **The after-merge check accepts a recorded claim, and nothing less.** A FINISHED
  copy served by an AWARDED copy with the same score passes only when the served
  fixture's case lists that claim, attributed to a source. Otherwise the result
  still counts as hidden.
- **Lost evidence still fails the merge.** The check also compares the final-result
  evidence of the merge's fixtures before and after: each final observation with
  its fixture and source, and each copy that states a final. Anything missing is
  reported as `RESULT_EVIDENCE_LOST`.
- **The plan gate still holds pairs that would hide a result.** It holds a
  FINISHED copy whose served copy would state no final (for example ABANDONED) as
  `FINAL_RESULT_UNSERVED:<fixture>`. Score conflicts, side conflicts and every
  other gate are unchanged.

#### The operations service

The release agent deploys, verifies readiness and registers operations; it
never executes them. A separate launchd job, `com.matchforge.operations`
(`scripts/run_operation_worker.sh`, `KeepAlive`), supervises the short-lived
batch worker on its own, so operations keep running while a cycle builds,
backs up or cuts over, when a cycle fails and when the agent job is stopped.
Each agent cycle makes sure the service is installed in `~/Library/LaunchAgents`
and loaded: the first cycle after this change installs it, with no setup
command. A disabled job (`make services-stop`) is reported in the agent state
as `operation_service.status` `UNAVAILABLE` and is never a reason to stop
releasing. Until #465 the worker started only after a whole cycle returned, and
until this change it ran inside the agent's own launchd job.

The service checks the worker every 15 s. Each run does one bounded step. The
next run starts 60 s after a clean exit; after a failed run the delay doubles
up to 30 minutes. A run longer than an hour (`MATCHFORGE_WORKER_TIMEOUT`) is
stopped, and killed if it has not ended after `MATCHFORGE_WORKER_STOP_GRACE`
(60 s). The next run starts `MATCHFORGE_WORKER_TIMEOUT_RESTART` (60 s) later and
resumes from the saved checkpoint. Only limits reached in a row double that
delay, up to the same 30 minutes, and the heartbeat then asks for a review. The
operation lock stays the fence against two workers: the next run starts only
after the previous process has ended. Every finished run adds one line to
`.local/release-agent/operation-worker-runs.jsonl` with its start, end, length,
exit status and the idle time before it. When the agent activates or adopts an operation it touches
`.local/release-agent/operation-wake`, and the next check starts a worker at once
instead of waiting for the interval (never during a failure backoff). The
service starts workers only from the release it was loaded from; after a
cutover it exits when the worker is idle and launchd starts the new release's
copy. It writes `.local/release-agent/operation-worker.json` (state, last exit,
failures, next start). Admin → Releases and
`make services-status` show it with each open operation's live checkpoint. An
activated operation without a checkpoint shows `AWAITING_WORKER` when no worker
has reported for three minutes, and `WAITING_FOR_CUTOVER` while a conflicting
release cuts over. There is one operating database batch at a time. A compatible
code release can proceed while it runs. A cutover that adds migrations or changes
registered handler dependencies waits for the current checkpoint. The worker
holds at the boundary while the cutover is pending. It rechecks serving code and
the Goose ledger before resuming. The V4 handler treats changes in its declared
source paths or migrations as incompatible until they can be reviewed.

#### Release precedence over operations

Releases go first (#927, #929). A release conflicts with the worker if it adds
migrations or touches the conflict paths of a handler that has unsettled work.
Failed and paused work counts as unsettled, because it can be retried.

The agent saves the changed paths at `ASSESS` (`operation_paths`) and judges the
conflict again at every cutover step. An operation that settles, opens or is
retried after assessment changes the outcome. Settled operations no longer
count: #922 changed only Soccerway code but waited behind R08 because the
completed contextual backfill still claimed `python/football/`. A release that
doesn't conflict cuts over while operations keep running.

The worker cannot start a step while a conflicting release is in `MIGRATE`,
`DEPLOY` or `VERIFY`. Before it polls for the lock, the agent saves the release
as `BLOCKED` with `fence_waiting_since`, so the worker can see it.

Every handler must declare `execution` (`EXECUTION_KINDS`). A handler that
doesn't declare it fails to import. The contract is also enforced in
behaviour:

- A `BOUNDED_STEP` batch is at most `MAX_BOUNDED_BATCH` (25).
- `DETACHED` handlers are exactly the command handlers.
- Every yield records how long the release had been waiting when the step gave
  way (`cutover_yields.last_seconds` and `max_seconds`). The time counts from the
  release's `fence_waiting_since`, so the worker's detection delay is included.
- A yield later than `YIELD_LIMIT_SECONDS` (120 s) counts as a breach
  (`cutover_yields.breaches`). Admin's progress line shows yields and late yields,
  and `make services-status` lists breaches. Every third breach also becomes the
  operation's "Last problem".
- Every step records how long it actually ran (`step_seconds.last` and `max`),
  so a batch is measured rather than assumed from its declared size. R08 batches
  also record their longest committed unit (`longest_unit_seconds`), and each
  merge in the batch receipt records its unit's time (`unit_seconds`) and the
  time of its after-merge checks (`verify_seconds`). Each batch also records its
  length, lock waits, and its backup's age and stage timings. `stage_history`
  keeps the last 60 finished R08 stages with their durations, and `plan.run` the
  plan's resumed components and throttled time.

- `BOUNDED_STEP`: one small batch per worker step. Used by the ledger,
  kickoffs, result reviews, external fixtures and the contextual backfill.
- `COOPERATIVE`: rereads the release state every `CUTOVER_CHECK_SECONDS` (10 s)
  and stops at the next safe point. Used by R08, provider holds and the provider
  assessment.
- `DETACHED`: command jobs. The worker never holds the lock for them.
- `NO_DATABASE`: the step never connects to the operating database.

Cooperative steps give way as follows:

- R08 merge batches, the duplicate-day sweep, competition rehoming and provider
  holds stop after the current committed unit, batch or day. Admission stops
  after the current read-only assessment. Each run commits at least one unit
  before it stops.
- The read-only R08 plan is cancelled. `cancel_safe` stops a running query, and
  the evaluation loop checks between components, because a cancel can land
  between queries. Evaluated components are added every 10 s and at the cancel to
  `team-identity-plan-partial.jsonl` (at most `TEAM_PLAN_MAX_AGE` old), so the
  next run resumes. The plan also stops itself `PLAN_TIME_RESERVE` (10 minutes)
  before the worker's limit. Preparation stays recorded until a plan is saved.
- The plan evaluates independent components on up to `MATCHFORGE_PLAN_LANES` (3)
  read-only connections. Every 10 s it counts the database's other active queries
  and uses fewer connections when the total would pass
  `MATCHFORGE_PLAN_DATABASE_LOAD` (4); a running backup job counts as one. Results
  are read back in component order, so the plan does not depend on the number of
  connections.
- Only a cancelled run that saved no evaluation counts towards `PLAN_YIELD_LIMIT`
  (3). Such a run was cancelled during the shared census and discovery, about
  1.5 minutes. After that limit, one batch runs from the saved plan, or else the
  next plan completes uncancelled.
- Saved and partial plans are safe after deployments and migrations: every
  merge rebuilds and checks its own evidence under the identity fence. A refusal
  rolls that unit back.
- The provider-integrity assessment judges the whole population at once
  (duplicates, kickoff patterns per file), so it cannot be split. It stops
  before its load, between load and checks, and before it completes. The
  cancelled run is recorded as failed with `AssessmentCancelled` and starts
  again. A saved FULL run is never repeated. After `PLAN_YIELD_LIMIT`
  cancellations a run completes.

The agent polls for the lock every second for up to `FENCE_WAIT_SECONDS`
(50 s) within its cycle. When it gets the lock it records
`OPERATION_FENCE_ACQUIRED` in the ledger and `fence_waited_seconds` on the
release. Steps record `cutover_yields`, `plan_yields` and `assessment_yields`.

Release blocking is at most 10 s (the next check), plus the rest of one
committed unit, plus 1 s (the agent's poll). The waits that remain are bounded
and justified:

- **One committed unit:** an R08 merge group, a rehoming batch, a hold batch or
  a duplicate day. Interrupting a mutation transaction could leave half a merge
  behind, so it is never done.
- **One `BOUNDED_STEP` batch:** at most 25 items.
- **The R08 census and discovery (about 1.5 minutes):** only after three
  cancellations in a row that saved nothing, and only for one plan.
- **One provider-assessment run:** only after three cancellations in a row,
  and only while a provider-assessment operation is open. None is open: the
  handler has never been registered as an operation, so it has no production
  times. Its ceiling is the worker's hard limit, `MATCHFORGE_WORKER_TIMEOUT`
  (3600 s), with each query also capped by the 30-minute `statement_timeout`.
  That is the worst case for any single step.

Migrations are not run alongside a read-only plan, because the plan's open
transaction would hold back the migration's exclusive locks (`lock_timeout` is
5 s).

Recovery:

- The operating-operation lock is an `flock`, so the kernel releases it when a
  process dies. No lock is ever left stale.
- A failed, rolled-back or superseded release is terminal, and the worker
  resumes.
- A worker that is killed mid-unit loses only that uncommitted transaction. The
  unit is replayed as `ALREADY_APPLIED` or applied again.
- A partial plan older than `TEAM_PLAN_MAX_AGE` is discarded. Its age is read
  from the file, so it never restarts.
- Only one agent cycle runs at a time, so releases cut over one after another.

A new handler needs a versioned entry in `scripts/release_operations.py`, a fixed
dispatcher in `scripts/release_operation_worker.py`, and tests for authorization,
resource claims, limited execution, retries, verification and recovery. Deploy
the handler before a PR declares it. The manifest only supplies validated data.
Handler code owns commands, limits, database access and verification. The
registered `verify-migration-ledger@1` handler is read-only. New declarations
must use `AUTOMATIC` with that handler. Validation rejects `MANUAL` because a
migration ledger cannot verify data work. The two existing declarations from
PRs #395 and #534 stay in the release history and keep their operation IDs.
The worker matches each operation's merge SHA, PR and ID to its dedicated
executor.

`register-result-review-seeds@1` checks the original seed file against the
serving release, takes a verified restore point if evidence is missing, and
registers the documents through the result review service. It completes when
all three exact documents are in the database. `reviewed-fixture-kickoffs@1`
uses the PR #534 review, previews each retained occurrence, takes the same
kind of recovery point before writes, and applies the eligible batch under
the identity admission lock. It waits for verified dates, both fixture
events and downstream refresh work. Changed bindings and competing
occurrences keep the operation open and appear in its evidence file.
Interruptions resume from the committed decision and registration ledgers.

#### Command handlers

A command handler names a fixed `football.product.cli` argument list in its
registry entry. The worker starts it from the serving release as a detached job
(`scripts/release_operation_job.py`, its own session), records the job in
`.local/release-agent/operation-jobs/<operation>/job.json` and returns, so the
job may run for hours across worker runs, cutovers and service restarts.
Completion comes only from the command's run ledger
(`football.historical_recovery_runs`), never from an exit code or a queued job:

| Situation | Worker response |
| --- | --- |
| Job alive (PID and exit-file path match) | `RUNNING` with the ledger's stage statuses; nothing new starts. A failed ledger read is recorded as `observation_error` and never spends a retry; a `FAILED` operation whose job is still alive is followed again |
| Another process holds the ledger's advisory lock | `WAITING_FOR_EXECUTOR`, rechecked every 5 minutes; that executor is followed, never doubled |
| Job gone without an exit record (crash, kill, reboot) or with a nonzero exit | Retry with backoff, then relaunch; the ledger resumes at its first unfinished stage |
| Job older than the handler's limit | Stopped and retried |
| Ledger run `COMPLETED` | Verified: every stage of the programme `COMPLETED`, an after-inventory, and for a drain a final recovery pass that selected no date and reported no provider errors; else `BLOCKED` |

Verification writes `operation-evidence/<operation>/ledger-report.json` and the
before/after gap counts (`measurements`) into the checkpoint. The jobs run
beside scheduled acquisition and recovery, which use the same owners and locks;
they are not fenced by a cutover, because each runs from its own immutable
release directory, and a cutover's migrations must stay previous-build
compatible. `make services-stop` stops running jobs (SIGTERM to their process
group); they resume from the ledger when the services start again. Registered
command handlers:

| Handler | Command | Completes |
| --- | --- | --- |
| `historical-recovery@1` | `historical-recovery --execute` | `COMPREHENSIVE_HISTORY_471`, the one-time run ([One-time historical recovery](../source-acquisition.md#one-time-historical-recovery)) |
| `result-recovery-drain@1` | `historical-recovery --execute --programme result-recovery-drain --kind OPERATION_<ID>` | One drain per operation: result recovery with the deployed providers until none selects a date, external settlement, before/after inventory |

Any declaration may add `issues` (one to five GitHub issue numbers). After each
reportable outcome (`COMPLETED`, `FAILED`, `BLOCKED`, `CANCELLED`, `SUPERSEDED`)
the worker posts one comment to each issue with the verification, the
before/after table and the stage statuses. A hidden marker makes the post
idempotent, a failed post is retried on the next run, and at most five posts
are made per run. Admin shows the links.

#### Adopted operations and unfinished work

A merge cannot gain a declaration afterwards, and a declaration may name only a
handler that is already deployed. Work an earlier merge needed before its
handler existed is listed in
[`infrastructure/release/adopted-operations.json`](../../infrastructure/release/adopted-operations.json)
([schema](../../infrastructure/release/adopted-operations.schema.json)): the merge
SHA, its PR, the reviewed reason and the operation, which must name its issues.
The agent reads the list from the serving release, checks that the release
contains the merge and that the merge's recorded PR matches, binds the operation
to that merge and PR, adds it to that release's rollout (which returns to
`SERVICE_DEPLOYED` until the operation is verified) and activates it. An
operation already registered is never re-registered or reset. A dependency may
name an operation declared by another PR.

A release whose `scripts/release_operations.py` no longer registers the handler
of an unfinished operation (anything not `COMPLETED`, `CANCELLED` or
`SUPERSEDED`) is `BLOCKED` at assessment until the operation finishes or an owner
disposition settles it, so a newer release cannot silently abandon earlier
work. A worker on a release without the handler (a manual rollback) reports
`BLOCKED` instead of skipping it.

Audit on 23 November 2026, at the change that added these handlers:

| Operation | State then | Integration |
| --- | --- | --- |
| `external-contextual-v4` (#369) | `COMPLETED` 19 Nov | none needed |
| `verify-external-collection-publication-migration` | `COMPLETED` 22 Nov | none needed |
| `release-performance-validation-465` | `WAITING_FOR_RESOURCES` since 22 Nov (host below 6,144 MB free) | unchanged; it runs in the next idle window |
| `result-review-cases` | `FAILED` after three `TimeoutExpired` attempts, retry token issued | `MANUAL` by its declaration: the owner-authorized `result-review --apply` stays an owner step; a retry from Admin re-runs its ledger check |
| One-time historical recovery (#471, #486) | Declared `NONE`; started by hand on 22 Nov and still `RUNNING` | adopted as `historical-recovery-486`; the running executor is followed |
| Soccerway backlog (#492, PR #498) | Declared `NONE`; reached only six competition pages per scheduled run, and the comprehensive run predates Soccerway | adopted as `soccerway-recovery-492`, after `historical-recovery-486` |

The `release-performance-validation@1` handler (#465) is `AUTOMATIC`, takes no
migrations, declares database `none` and never connects to the operating
database. It finds the latest web-only, API-only and mixed merge among the
last 40 first-parent commits and runs `scripts/benchmark_release_build.py` on
each one right after its first parent, so each warm build measures that change
alone (the first build of the run is cold). It then runs `scripts/benchmark_release_rehearsal.py
--server-settings` on a disposable container, all in a scratch directory under
the agent state directory. It starts only when the release agent is idle, at
least 6,144 MB of memory is available and the 1-minute load average is at most
three quarters of the CPUs. Until then it reports `WAITING_FOR_RESOURCES` with
the reason and rechecks every 10 minutes. A release that starts during a run
stops the benchmarks (SIGTERM to their process group, so they remove their
containers and scratch files) within about 10 s, and the operation waits for the
next idle window. A run has a 40-minute budget; an overrun retries with the
usual backoff. With no idle window in 7 days it fails with a retry token. It
never delays a deployment: open operations do not block later releases, and the
handler has no conflict paths. Results are written to
`.local/release-agent/performance-validation/<release-id>.json` and summarised
in the operation's verification text. The V4 backfill limits
each batch to 25 predictions collected by the verified deployment cutoff. It
uses the existing per-prediction transaction and rechecks eligibility under the
prediction lock. Already evaluated unmatched predictions leave the cohort.

For an approval-required operation, record the owner's decision in an owner-only
JSON file next to the trusted runtime environment at
`operation-approvals/<operation-id>.json`. Use these fields:

- `operation` set to `EXECUTE_POST_DEPLOYMENT_OPERATION`
- `declaration_sha256` from Admin, binding the declaration, source commit and cutoff
- `database` with the approved database `name`, `oid` and `system_identifier`
- `reference` identifying the exact owner decision
- `expires_at` as an ISO 8601 timestamp with a UTC offset

The worker confirms the primary `football` database against the Compose
transport and authoritative storage protection record. For V4 it takes a
checksum-verified, isolated-restore-tested operation point using the existing
Restic procedure. The point is taken by a detached job under
`operation-jobs/<operation-id>.backup/` that holds the backup repository lock and
writes a receipt, because a verified restore of the operating database can outlast
one worker run. Later worker runs follow the job, adopt only a receipt with a
verified checksum and a passing restore, and retry a job that ends without one with
bounded backoff; the operation then fails with an Admin retry. R08 starts this
job while it is still planning, once the plan holds a pair to merge. Planning
writes nothing, so the point still precedes every merge of the batch. Before the
batch the worker requires the same checksum and passing restore, and takes a new
point if this one is over two hours old (`EARLY_BACKUP_MAX_AGE`) or predates a
migration. No job may reuse a recent point captured before the operation's last
batch. The operation reuses the point for subsequent batches while its repository
identity, checksum, restore receipt and retention remain valid. A release's
checksum-only backup cannot satisfy the V4 restore gate. Remove the approval
file to revoke future writes. The worker rechecks it before each prediction transaction. Use
`VERIFY_MANUAL_POST_DEPLOYMENT_OPERATION` for an operator's manual verification
receipt. A separately authorized cancellation or supersession goes under
`operation-dispositions/<operation-id>.json` with `declaration_sha256`, a
`reference`, and `status` equal to `CANCELLED` or `SUPERSEDED`. Supersession
also names a registered `superseded_by` operation. These dispositions retain the
audit and leave the original rollout incomplete.

Operation statuses and audit receipts are owner-only files under
`.local/release-agent/operation-status/` and `operation-evidence/`. An interrupted
batch resumes from the same recorded IDs. Committed V4 decisions are already
ineligible, and append-only audit IDs identify prior effects. Completion records
a read-only eligibility check, including when earlier work has already exhausted
the cohort. Operational evidence can show a remaining unresolved prediction count
different from the count still eligible for processing.

For the external fixture replay, confirm the `v3-external-fixture-resolution`
operation from #705 is `COMPLETED` before merging a follow-up that changes its
worker or schema when #705 was deployed separately. The release compatibility
check stops an activated replay if the serving release changes those dependencies.
The follow-up operation requires the predecessor's completion receipt and uses
its own verified backup and case census.

Prerequisites and approval are checked each cycle. Transient database failures
retry with bounded exponential backoff. An exhausted transient retry can be
requested from Admin using the agent's token. The worker validates the request
and repeats every gate. Permanent database or integrity failures require operator
review. A failure keeps committed batches and the operating database in place.
Investigate the failed batch and its recovery point before taking corrective
action. Restore only into an isolated environment under the existing recovery
runbook.

PR #369 predates mandatory declarations. The agent adopts its pinned source
merge and checks live V4 eligibility before requesting an approval or a backup.
The 156-prediction rehearsal is comparison evidence. Operating eligibility and
retained verification establish the remaining work.

### One-time setup

1. Keep the operating workspace, releases root, runtime environment and local
   backup repository outside `~/Desktop`, `~/Documents`, `~/Downloads` and
   iCloud Drive. macOS privacy protection stops launchd jobs reading files
   there (verified on the operating Mac: `Operation not permitted`), and
   `install` and `render-launchd` refuse such paths. The workspace and
   releases root must also contain no whitespace, because `make build` passes
   them unquoted; the configuration loader refuses them.
   Copy `infrastructure/release/release-agent.example.json` to an owner-only
   file outside any checkout and fill in absolute paths. The runtime
   environment is the trusted owner-only file the services source.
2. Create the local repository: an owner-only directory outside every protected
   path, an owner-only password file outside it, `restic init`, and its ID in
   the config. Add the NTC enrollment as a `copy` destination.
3. Run `python -m scripts.release_agent --config CONFIG install --baseline SHA`
   from a trusted checkout with a merged, CI-passing `main` commit. It prepares
   that release and points `current` at it.
4. Run `render-launchd --output DIR`, copy the API, web and agent property lists
   to `~/Library/LaunchAgents`, stop the development watchers that serve the
   operating ports, and bootstrap the jobs once with `launchctl bootstrap`. It
   also renders `com.matchforge.operations`; the agent installs and loads that
   one itself ([The operations service](#the-operations-service)).
5. The first cycle verifies that both services report the baseline SHA. Later
   releases need no further action.

The operating Mac was set up this way on 17 November 2026
([installation record](../evidence/release-agent-installation-2026-11-17.json)):

| Item | Location |
| --- | --- |
| Operating workspace | `~/Developer/match-forge` (moved from `~/Desktop`; the old path is a symlink) |
| Releases root | `~/.local/share/matchforge/releases` |
| Agent config, runtime environment, backup password | `~/.config/matchforge/` (owner-only) |
| Local backup repository | `~/Library/Application Support/MatchForge/release-backups/restic` |
| launchd jobs | `com.matchforge.api`, `com.matchforge.web`, `com.matchforge.release-agent`, and `com.matchforge.operations` (installed by the agent since the universal operations change) |

To stop automated releases, run `launchctl bootout gui/$(id -u)/com.matchforge.release-agent`;
the services keep serving the current release and the operations service keeps
executing activated operations.

To turn everything off, run `make services-stop`. It waits up to 15 minutes for a
running release cycle to finish and stops nothing if the cycle is still going.
It then unloads and disables the release agent, the operations service (stopping
its detached jobs, which resume from their ledgers later), API and web jobs, so
they stay off after login and reboot. `make services-start` enables and loads
them again (services first, then the agent and the operations service) and waits
until both services report their release.
Both commands leave the property lists, releases, backups and database unchanged.
Stopping the services does not lift the `make dev` refusal below.

After setup, `make dev` refuses to run in the operating workspace. Develop in a
separate worktree whose `.env` uses its own database and ports
(`MATCHFORGE_DEV_ISOLATED=true`). Git pulls in any checkout do not affect the
services, which run from immutable per-SHA copies.

## Change-aware builds and risk-based backup protection

Each release compares the deployed commit against the candidate commit (`scripts/release_impact.py`) and reuses verified unchanged artifacts from the running release (`scripts/prepare_release.sh`):

- **Incremental preparation:** unaffected Python `.venv`, Go binaries, `web/node_modules`, and Next.js `.next` builds are cloned from the verified running release and checksum-verified in `.build/sha256`. Any missing baseline or unclassified change falls back to a full build.
- **Selective service restarts:** `step_deploy` restarts only services affected by the change (`api`, `web`, or neither for documentation-only releases).
- **Risk-based backup classification (`scripts/release_agent.py`):**
  - **NONE (no migrations):** no deployment backup required.
  - **LOW (`ADDITIVE_MIGRATION` / compatible `BEHAVIOR_CHANGE` without immediate data mutation):** reuses a verified routine recovery point captured within `backup_schedule_hours` (24h); automatically escalates to a full checksum-verified backup if stale.
  - **MODERATE (`DATA_MUTATION` or incompatible `BEHAVIOR_CHANGE`):** reuses a verified point captured within `moderate_backup_reuse_minutes` (60m) for the same applied migrations, or captures a targeted table backup (`TARGETED_TABLES`, including `public.goose_db_version` and FK-related tables) when 1–10 concrete tables are affected and every write is accounted for; otherwise runs a full verified backup. Function calls, `DO` blocks, unqualified names, a new trigger beside a data change, and targets that are missing, partitioned, inherited or have rules all count as unaccounted. Existing triggers are followed instead of escalating (`scripts/trigger_closure.py`): the backup adds every table that a trigger function, a function called by a column default or CHECK constraint, or any project function they call writes, then follows those tables' foreign key actions and triggers until no table is added (at most 20 rounds). Dynamic SQL (`EXECUTE`), a language other than SQL or PL/pgSQL, a write whose table depends on the caller's `search_path`, and a write whose table cannot be read still fall back to a full backup. A targeted point is recorded only after its [restore rehearsal](#restoring-a-targeted-point) passes; if the rehearsal fails, the archive is forgotten and a full backup is taken instead, and if that fails too the backup gate blocks the release.
  - **HIGH (`DESTRUCTIVE` or `irreversible`):** requires `VERIFIED_RESTORE` (reusing an identical `VERIFIED_RESTORE` point within `high_risk_backup_reuse_minutes` if available).
- **Background retention and priority:** Restic retention (`forget` / `prune` / `check`) runs in `maintain(idle=True)` between releases, and background operation backups yield the `release-backups` lock when a release is active.

### Restoring a targeted point

A targeted point (`TARGETED_TABLES`) holds the rows of the tables a migration writes, the tables their triggers and foreign key actions reach, and `public.goose_db_version`. It does not hold the schema, other tables, roles or extensions, so it can only put those rows back into an existing database whose schema is the pre-migration one. To recover the whole database, use a complete point (`DATABASE_ONLY` or `CLUSTER`); scheduled complete points and NTC copies continue alongside targeted ones.

**How the agent proves it restores.** The agent:

1. Starts a disposable rehearsal server first: the operating image, `--network none`, a random password and the agent's rehearsal label. The cluster-identity guard refuses to check a server that is the operating cluster.
2. Opens a read-only `REPEATABLE READ` transaction on the operating database and exports its snapshot. In that snapshot it counts every targeted table's rows and lists the sequences the tables own (serial and identity).
3. Dumps the targeted tables with `pg_dump --snapshot` into Restic. It also streams a schema-only dump of the same snapshot into the rehearsal server.
4. Reads the stored archive back from Restic: checksum and table of contents.
5. Restores its rows with `pg_restore --data-only --disable-triggers --single-transaction`, as a rollback would.
6. Checks the restore:
   - every table's row count against the snapshot, and the migration ledger against the applied migrations;
   - each owned sequence is at or above its column's maximum;
   - every foreign key between restored tables is re-added (which re-checks every row);
   - every dependent view can be queried and every dependent materialized view refreshes.

The point's `restore_rehearsal` records the result, what was checked and how long it took. Admin shows the point as "Targeted · N tables" or "Complete", with the rehearsal result. Targeted points taken before this rehearsal existed show "Restore not rehearsed".

**Procedure, after a failed or reverted migration:**

1. Pause deployment in Admin and stop writers to the affected tables (the operations worker and API writes to them).
2. Return the schema to the point's `applied_migrations` with the migration's down step. If the schema cannot be returned exactly, use a complete point instead.
3. In one transaction, truncate every table in the point's `target_tables`, without `CASCADE`. This includes `public.goose_db_version`, which the point restores to the ledger of step 2, as the rehearsal does. If `TRUNCATE` refuses because another table references one of them, stop and use a complete point. Then restore. Here `<snapshot>` and `<file>` are the point's `snapshot_id` and `filename`; `--data-only --disable-triggers` needs a superuser:

   ```bash
   restic --repo <repository> dump <snapshot> /<file> | pg_restore --data-only --disable-triggers --single-transaction --dbname football
   ```
4. Run the same checks as the rehearsal: row counts, sequences, foreign keys and views. Then resume deployment.
