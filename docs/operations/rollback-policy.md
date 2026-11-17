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
`DATA_MUTATION` or `DESTRUCTIVE`. Leave unresolved paths unclassified.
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

`scripts/release_agent.py` releases every merge into `main` without manual
approval, commands or restarts. A launchd job runs one cycle a minute. A file
lock serializes cycles, and the state, append-only ledger and logs live in
`.local/release-agent/` of the operating workspace.

Each cycle fetches `main` into a private mirror and records every new
first-parent commit, so release history is never lost. It deploys the newest
commit whose required CI checks passed for that exact SHA and marks older
pending commits superseded. Newer merges queue until the running release
finishes. GitHub or network outages are recorded and retried. A release
interrupted by a crash or host restart resumes at its recorded step because
every step is idempotent.

| Step | What runs | On failure |
| --- | --- | --- |
| CI | Required check runs for the merged SHA (`required_checks`) | Waits while pending; a failed check fails that commit |
| Prepare | `prepare_release.sh` from the mirror; writes `.build/authorization.json` | Sets an incomplete build aside and retries with backoff, then fails |
| Assess | `release_risk` with the merged PR as the code review; migration ledger check | Undeclared data changes fail; an unexplained ledger blocks |
| Backup | Encrypted, checksum-verified release point when migrations exist | Blocks while no destination is reachable or a capacity limit holds |
| Migrate | Goose from the release copy. If work is running, the API is stopped first so its scheduled syncs drain (`drain_timeout_seconds`, 300) | Keeps or restarts the previous release; fails the commit. Work outside the API that outlasts the drain restarts the API and blocks until the next cycle |
| Deploy | Points `current` at the release and restarts both services | Retries, then recovers as below |
| Verify | `/readyz`, API `/version` and web `/api/version` report the SHA and release ID | Rolls back when safe, otherwise requires a forward fix |

Each build starts from a fresh clone of the merged commit. The uv, Go module
and Go build caches and the Cargo target directory are shared by every
release in `RELEASES_ROOT/.cache` (`MATCHFORGE_CACHE_ROOT`). pnpm and Cargo
already download into their global stores. A build therefore downloads and
compiles only new or changed dependencies, as each lockfile (`uv.lock`,
`go.sum`, `pnpm-lock.yaml`, `Cargo.lock`) requires, and verifies every
download against it. Go and Cargo key cached builds by their inputs, so a
shared cache cannot change what is built. The Next.js build cache is not
shared. Webpack keys it to absolute paths, and each release builds in its own
directory, so a seeded cache missed: a rehearsal compiled in 6.2 s cold and
5.9 s seeded. After the build the release drops `.next/cache/webpack`, `swc`
and `.tsbuildinfo`, about 133 MB the server never reads, and keeps
`.previewinfo` and `.rscinfo`, which hold the build's keys. Development
checkouts keep their own caches in `.local/`, `target/` and `web/.next/`.

The shared caches are not pruned automatically. Admin → Releases → Build
caches shows their sizes, measured every ten minutes, and can clear any of
them after a confirmation. The API only records the request
(`POST /v1/admin/releases/build-cache/prune`). The agent clears the caches
under its lock in its next cycle with no release open, reports the space freed,
and writes `BUILD_CACHE_PRUNED` to the ledger. A cleared cache costs the next
release build its downloads and compilation again, and affects no data.

A failed or blocked step is never recorded as successful. Admin → Releases
streams the state over Server-Sent Events: running version, latest merge,
gate results, retries, rollback outcomes, backup points and recovery readiness.
Admin is for investigation only; releases do not wait for it.

### Migrations

The merge authorizes the migrations it contains. Each new Goose file declares
its effect in a reviewed comment before `-- +goose Up`:

```sql
-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds a nullable reporting column."}
```

`effect` is `ADDITIVE_MIGRATION`, `DATA_MUTATION` or `DESTRUCTIVE`;
`DESTRUCTIVE` also needs `"irreversible": true`. A single nullable column needs
no declaration. SQL inspection still applies: a data-changing statement cannot
be declared additive, and data changes without a declaration fail closed.
New versions must sort after every applied version.

- Additive migrations need a checksum-verified release point. Data mutation and
  destructive migrations also need an isolated restore rehearsal in a
  network-less PostgreSQL container that matches tables and the migration ledger.
- Scheduled syncs run inside the API most of the time (91 % of one measured
  hour), so a migration never waits for a quiet moment. When work is running,
  the agent stops the API, which interrupts its runs as every deploy does (they
  run again on schedule), waits for the database to be quiet, migrates and then
  deploys, which starts the API on the new release. The API is down for the
  drain, the migration and the restart; the web app stays up. Before this, a
  release waited 52 minutes at the migrate step on 17 November 2026 until the
  API was stopped by hand.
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

### Backups and recovery readiness

Code-only releases need no new backup: application rollback restores code and
keeps every write. Before any migration, the agent streams a `pg_dump` into an
encrypted Restic snapshot tagged `matchforge-release-point`. It then reads the
snapshot back, compares its SHA-256 and lists the archive, which must include
the Goose ledger. The point covers the database only and records the governed
recovery point and its documented exclusions for files.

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
  secondary: after each verified point, and every idle cycle while the drive is
  mounted, `restic copy` brings it up to date with the points it lacks. A
  disconnected drive is reported as waiting and never blocks a release.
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

Admin → Releases shows each destination: availability, latest point and its
rehearsal, retained points, usage against the allocation and floor, the
retention policy and what the store does not protect against.

Keep a copy of the local repository password
(`~/.config/matchforge/release-backup-password`) in the owner's password
manager. Without it the internal-SSD points cannot be read; NTC copies stay
readable with the NTC enrollment's own key.

Each cycle samples the WAL position, archive counters and the latest governed
recovery point, and publishes the measured WAL rate. Archive mode is not
changed by the agent.

PITR is a separately governed enhancement and never blocks a release. Enabling
it still needs:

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
4. Run `render-launchd --output DIR`, copy the three property lists to
   `~/Library/LaunchAgents`, stop the development watchers that serve the
   operating ports, and bootstrap the jobs once with `launchctl bootstrap`.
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
| launchd jobs | `com.matchforge.api`, `com.matchforge.web`, `com.matchforge.release-agent` |

To stop automated releases, run `launchctl bootout gui/$(id -u)/com.matchforge.release-agent`;
the services keep serving the current release.

After setup, `make dev` refuses to run in the operating workspace. Develop in a
separate worktree whose `.env` uses its own database and ports
(`MATCHFORGE_DEV_ISOLATED=true`). Git pulls in any checkout do not affect the
services, which run from immutable per-SHA copies.
