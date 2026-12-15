# Recovery and integrity evidence

`IntegrityVerificationReportV1` is the machine-readable recovery record. It
keeps PostgreSQL backup and isolated restore evidence separate, and requires
both before the report can be `PASS`. It also records raw/object checksum
verification, dataset-manifest verification, model-artifact verification, and
forecast/evaluation registration integrity. Any failed check makes the report
`FAIL`; an unrun check keeps it `NOT_RUN`.

Reports bind a policy version, code Git SHA, and dependency-lock checksum. They
are evidence, not a backup implementation: operators must populate them from
an actual restore and integrity run, and historical artifacts remain immutable.

Recovery across providers follows the standing [research acquisition policy](source-acquisition.md#project-use-policy),
its [hybrid provider acquisition standard](source-acquisition.md#hybrid-provider-acquisition-standard)
for multi-path verification and cross-path reconciliation, and its source-specific access register. Search retained resources before new
requests. New factual evidence cannot replace a missing checksum-registered
original or backdate a newly recovered observation. Use existing identity,
fixture and file-recovery owners for evidence-complete cases. Before cleanup,
check registrations, dependencies, retention and verified rollback bytes; retain
historical decisions, unresolved evidence and published model/source artifacts.

## Release recovery baseline

The operating audit on 17 November 2026 used read-only PostgreSQL sessions and
the mounted-volume inventory. PostgreSQL 18.6 was primary, with migrations
through `202611190300`. The running API's `/version` returned an unknown build
SHA; the checkout and GitHub main are not proof of what is deployed. CI rehearses
migrations on disposable databases. `make migrate` refuses
the operating database, whose migrations only the release agent applies
([V3 database roles](architecture.md#v3-database-roles)); normal dev and sync
entry points refuse pending migrations. An owner
decision remains necessary for operating deployment and consequential changes.

- The latest encrypted Admin point was captured 12 November at 19:18:53 UTC,
  verified at 20:23:16 UTC and [restored in isolation](evidence/governed-backup-verification-2026-11-12.json)
  in 1,647.9 seconds, with global-role restore measured separately. It verified
  governed scope with 159 exclusions and zero unexplained gaps. The NTC drive
  was disconnected at the audit: the result remains verified, but repository
  access and present integrity could not be checked. The
  [16 November pre-change dump](evidence/gate-ae-operating-2026-11-17/README.md#backup-and-restore-rehearsal)
  restored and verified PostgreSQL in 11 minutes 26 seconds; it does not prove
  recovery of registered files or artifacts.
  The next P06 logical dump was captured after deployment on 17 November. Its
  isolated restore verified the database scope. The watcher supplied no build
  SHA through the API, and this dump did not cover registered files. See the
  [P06 release record](https://github.com/sir-radar/match-forge/blob/8e785d5a/docs/architecture/unified-redesign-2026-11-10/p06-admin-tables-and-markets.md#phase-8--operating-deployment-record-17-november-2026).
- Keep the approved 30-day NTC schedule and the existing Admin worker,
  encrypted Restic repository, shared work exclusion and daily maintenance
  reports. The encrypted capture was about four days old. It does not meet the
  earlier proposed 24-hour objective for governed recovery, and neither drill
  establishes an end-to-end RTO. No new RPO or RTO is adopted here.
- At 02:11:18 UTC the cluster held 9 WAL segments (144 MiB), with about 219 GiB
  free on its mounted filesystem. The cumulative counter was 328.94 GB since
  12 November at 06:49:40 UTC (mean 2.85 GB/hour, 68.4 GB/day). A second sample
  about 17 seconds later added 304,171 bytes with no segment-count change.
  Neither sample measures a peak or predicts archive growth. The counter
  tracks WAL generation; segment bytes measure current retained storage.
  Checkpoint counters recorded 7,604 completed checkpoints since the same
  reset, but there is no comparable historical retained-size series.
- `wal_level=replica`, `min_wal_size=80MB`, `max_wal_size=1GB`,
  `wal_keep_size=0`, checkpoint timeout five minutes and
  `max_slot_wal_keep_size=-1`. There were no slots or streaming replicas.
  Archiving was off with no archive mechanism; zero recorded archive failures
  does not establish archive health or PITR coverage. The
  [PostgreSQL WAL settings](https://www.postgresql.org/docs/18/runtime-config-wal.html)
  define `max_wal_size` as a soft checkpoint target. PostgreSQL alone manages
  active WAL; no release or cleanup command may remove its segments.

The missing controls are a verified deployed revision, a release-specific
compatibility and risk decision, reuse of qualified recovery evidence, and
routine WAL measurements. Close these gaps before relying on automation in
an operating release. See [storage maintenance](operations/storage-lifecycle.md#scheduled-maintenance)
and the [rollback policy](operations/rollback-policy.md).

## Immutable byte verification

`football integrity raw <source_resource_id>`, `football integrity dataset <dataset_id>`,
and `football integrity model <model_artifact_id>` inspect only registered files beneath the
configured data root. Each command compares the stored SHA-256 and byte size with the actual file.
Dataset checks also compare its database registration, manifest, Parquet bytes, and logical checksum.
Model checks compare its registration, manifest, every registered file, and the portable model-state
checksum. A missing, unreadable, changed, or contradictory registration fails; the command never
repairs or changes stored data.

## Retained test-only forecast and evaluation lineage

`artifact_retirement_events` is append-only. It can retain approved synthetic forecast and
evaluation rows while excluding only their explicit IDs from the production hard-gate population.
It never changes forecast or evaluation bytes, artifact links, or dependency edges. Record approved
events with:

```text
football --code-commit-sha <git-sha> retire approved-test-forecast-lineage \
  --evidence-reference <decision-reference>

football --code-commit-sha <git-sha> retire approved-test-evaluation-lineage \
  --evidence-reference <decision-reference>
```

Then run `football integrity hard-gate`. Its output reports production failures separately from
retired forecast and evaluation physical failures, plus retained artifact-link and lineage counts.
No source kind, timestamp, missing-byte pattern, or other heuristic can exclude a forecast or
evaluation.

## Local PostgreSQL restore proof

Run `make postgres-restore-test` to prove local PostgreSQL recovery. It creates
a fresh integration source database, applies all migrations, writes only test
records, creates a PostgreSQL custom-format dump in temporary storage, and
restores that exact dump into a new `football_restore_test_*` database.

The test rejects source and restore databases outside their temporary namespaces
and rejects a restore target equal to its source. It checks the dump is non-empty and readable, then
compares migration state, required relations and constraints, registration
counts, selected IDs and checksums, append-only history, and fixture isolation.
It also proves a corrupt dump fails, a restored-only mutation is detected, and
the source manifest remains unchanged. The temporary dump and restore database
are removed after each run; neither database URLs nor passwords are emitted.

This is local recovery evidence only. It does not replace the separate
raw-file, dataset, model-artifact, or forecast/evaluation integrity checks, and
it is not a production disaster-recovery design.

## Complete snapshot-bound recovery capture

`scripts.capture_architecture_v2_baseline --complete-recovery --output <new-private-directory>
--data-root <operating-data-root>` extends the existing exported repeatable-read
snapshot mechanism. It captures a custom PostgreSQL dump, global roles/tablespaces,
all registered raw/manifests, datasets, models, observations, capabilities,
coverage, forecasts/evaluations, runtime model references and required retained
parity/recovery evidence. Every physical file reference has a relative root,
checksum, size and original modification time. Unknown file-reference columns,
contradictory registrations, absent originals, changed globals and symlinks fail
closed. Inline database records are preserved by the dump rather than exported
into a second registry. Sync diagnostic logs are excluded: run state, work leases,
decisions and summaries are authoritative database records, and the log reader is
not needed to reconstruct football facts or issued forecasts.

The private capture includes `application.tar` from the exact Git commit:
application code, migrations, schemas, locks and example configuration. Local
credentials are not included in that application archive. Retain separate database,
provider and backup credential recovery instructions; configure fresh credentials
after a disaster. Custom runtime artifact roots must be reconciled before capture;
the registry's repository-relative champion path uses the repository root.
Unregistered experimental runs/caches and unrelated `.local` directories are not
part of the selected operating recovery scope. Nothing is deleted.

`recovery.json` starts INCOMPLETE. CAPTURED means snapshot/file capture and
checksums completed, not that an external backup or restore drill passed.
Source files are copied without repair or rewriting. Raw files remain original
bytes; pg_dump is uncompressed so the encrypted destination can deduplicate and
compress its chunks. The exporter stays alive until pg_dump finishes. Global
metadata is checked before and after capture because pg_dumpall does not import
the database snapshot. Administrative role/tablespace changes must not run during
a capture. No GC/cleanup is enabled; a missing file interrupts capture.

For an explicitly requested drill:

```sh
uv run --locked python -m scripts.backup_recovery verify-restore \
  --capture <verified-capture> --destination <new-empty-directory>
```

This always creates a random `football_restore_test_*` database; it accepts no
operating target and removes only its own database afterward. It restores files
into new roots, compares every table's ordered row hashes and historical eligible
history cutoff, checks extensions and re-enumerates file references from the
restored database. It never runs globals against the existing cluster. The
destination must be outside both operating and captured source data roots, with
enough estimated space for the registered files and database. Restored datasets
and models must also pass their existing registered artifact readers. The
integration test separately replays globals and ownership into a new networkless
PostgreSQL container. Interrupted drills may leave a disposable database/root;
inspect their exact ownership before removing them. A failed/incomplete capture
or corrupt bytes cannot be used as passing recovery evidence.
When multiple registrations name one file, every known checksum and byte-size
requirement is retained regardless of registration order; deduplication cannot
discard a stricter requirement.

Thirty-day manual backups are the owner-selected policy. They may leave roughly
a month of changes without an external recovery point; they do not guarantee the
previously desired 24-hour RPO. Measure full operating restore time before adopting
an RTO. The current external drive and missing original-file dependencies must be
verified before claiming complete operating recovery.

## Manual encrypted external backups

Admin → **Backup & Recovery** starts, follows, pauses and cancels backups, and manages
their schedule and retention. The external drive is the default destination. **Back up
now** runs a read-only preflight and shows the recovery policy, size and exclusions
before anything starts. The confirmed request binds a UUID to that reviewed scope, so
sending it twice starts one backup.

### How a backup job works

`football.backup_jobs` owns one backup from request to result; `backup_attempts` and
`backup_events` keep its history. Each attempt is an ordinary `MANUAL_BACKUP` sync run
in the existing bulk lane, so a backup and other bulk work never run together and
provider live lanes stay independent. The database allows one unfinished job.

| Stage | Work | After a pause, crash or restart |
| ----- | ---- | ------------------------------- |
| Preparing | Destination, files and space | Runs again |
| Copying the database | One consistent snapshot, its files and checksums | Starts again: `pg_dump` cannot continue half-way |
| Encrypting and storing | Restic upload | Continues from the saved copy. Stored data is reused; up to about 80 MB in transit is sent again |
| Reading back | Full read and checksum of every file in the backup | Runs again from its start; nothing is uploaded again |
| Test restore | Isolated restore with row, cutoff, globals and ownership checks | Runs again from its start |

The API completes a job only after the worker's verified receipt is stored; until then
the page shows at most 99%. The overall percentage is an estimate weighted by stage.
Processed bytes, stored bytes and speed are measured.

- **Pause** stops the worker and keeps its checkpoint for three days. A paused job
  still blocks another backup. **Cancel** removes its temporary files and unfinished data.
- A worker that sends no heartbeat loses its lease, and the job continues from its checkpoint.
  Passing failures such as a lost network connection are retried after 1, 5 and 15 minutes.
  A cause that needs a person, such as a disconnected drive, fails the job at once.
  **Retry** continues a failed job from any valid checkpoint.
- Progress reaches the page over one event stream (`/v1/admin/backup/events`). A status
  read never starts Restic or inspects the drive.

### Schedule and retention

The API starts scheduled backups, so it must be running. Until a schedule is saved in
Admin, the storage policy's `backup_interval_seconds` applies. A start that is not
possible, for example without the drive, is recorded with its reason and tried again
every hour.

Retention is off until the owner approves a policy on the page, which first shows what it
would delete. Cleanup runs at the end of each verified backup and counts only backups
already recorded as complete, so one more than the policy can remain until the next run. It never deletes the newest
verified backup, a protected backup, or anything that has no job: backups from before
migration `20261212115817`, operator backups and release points. Removing protection also
needs the owner.

### S3 destination (optional, off)

`MATCHFORGE_BACKUP_DESTINATION=S3` stores the same encrypted repository in an existing
AWS S3 or compatible bucket. It is tested only against a local S3 server, never AWS.
To enable it, set the `MATCHFORGE_BACKUP_S3_*` values from `.env.example`, keep the access
keys in an owner-only file, run `python -m scripts.backup_destination --s3
--recovery-key-retained` with the password option, and record the returned repository ID.
Bucket encryption, versioning and lifecycle rules are not inspected; an expiry rule on the
prefix would destroy backups.

### Activation

Activation defaults to disabled. Deploy the migrations before enabling it. Normal
ingestion, forecasting and browsing do not depend on the drive.

Install tested Restic 0.19.1 with `uv run --locked python scripts/install_restic.py`
(also called by bootstrap and CI). Its Homebrew bottles are checksum-pinned for
Apple Silicon and Linux test runners. Restic repository format 2 supplies
encryption, deduplication and compression. See the primary
[repository/key documentation](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html),
[integrity checks](https://restic.readthedocs.io/en/stable/045_working_with_repos.html)
and [restoration](https://restic.readthedocs.io/en/stable/050_restore.html).

### Enroll without changing existing drive files

1. Connect the owner's drive. Use `diskutil info -plist <mount>` to inspect the
   actual external volume UUID, mount point, filesystem, encryption and writable
   state. A display name is insufficient. APFS Encrypted is recommended when
   suitable; do not reformat an existing drive to use this workflow. Restic
   encryption is mandatory even when filesystem encryption is unavailable.
2. Retain a strong recovery password independently of the Mac and drive. For NTC,
   create a generic password in Keychain Access with the current macOS account
   (`$USER`) and service `matchforge-restic-ntc`. The entry is checked without
   displaying its password. Restic retrieves it through `RESTIC_PASSWORD_COMMAND`,
   using `/usr/bin/security find-generic-password -a <current-user> -s
   matchforge-restic-ntc -w`. The command contains no password; the password is not
   placed in arguments, environment values, configuration, Git or logs.
3. Explicitly initialize a new dedicated repository:

   ```sh
   uv run --locked python -m scripts.backup_destination \
     --mount <external-volume-mount> --volume-uuid <verified-volume-uuid> \
     --keychain-service matchforge-restic-ntc --recovery-key-retained
   ```

   Enrollment checks the exact registered-file estimate and available capacity
   before creating the directory. Unresolved originals block enrollment as well
   as backup. Existing `MatchForgeBackup` directories are never reinitialized.
   Record the returned repository ID separately; it is checked after authentication.
4. Set the `MATCHFORGE_BACKUP_*` settings in local `.env` from the example,
   preserving all existing values. Use the NTC Keychain service, leaving the
   password-file setting empty. Set
   `RECOVERY_KEY_RETAINED=true` only after retaining the independent password.
   `ENABLED=true` remains a separate operating activation, not an enrollment side
   effect. The password itself is never a configuration value.
5. After activation approval, open Admin, refresh status, run preflight and confirm.
   Wrong drive, repository or key, read-only storage, and insufficient space
   block either scope. Full recovery also requires every original. Recoverable-only
   requires exact agreement with the reviewed gap manifest. Less than the recommended 20%
   free headroom is disclosed as a planning warning, not a passing guarantee.

Repository writes use open directory descriptors and `fchdir` in an exec child,
not a mount-path fallback. Device identity is rechecked. Initialization creates
only the dedicated child directory through the verified volume descriptor. No
format, rename or erase is performed.
The [Python descriptor APIs](https://docs.python.org/3.13/library/os.html#os.fchdir)
and [subprocess descriptor inheritance](https://docs.python.org/3.13/library/subprocess.html#subprocess.Popen)
support this; substitution tests exercise the actual Restic executable.

One dump worker and two Restic CPUs/readers run at reduced process priority.
Preflight estimates local staging/read-back and external capacity; dump expansion
and growth can exceed estimates, so a write/verification failure remains explicit.
Original Parquet, gzip and source bytes are preserved. Successful completion
requires full repository data checks, restored byte and manifest verification, and
an isolated database and file restore. The worker checks relation hashes, historical
cutoffs, extensions and registered artifact readers. Full recovery additionally
replays globals and ownership in a network-isolated PostgreSQL cluster. Only the
newly verified point receives the scope-specific Restic tag. Restic tagging replaces
metadata for that snapshot. Prior verified snapshots stay in the repository.

Backup age starts at capture. The reminder starts at verification of the latest
successful backup of the configured policy; failed or cancelled attempts do not reset it.
Reminders appear only in the application. The page shows when the drive is in use; always
use macOS Eject. Only Restic locks whose process has ended are cleared.

### Restore after losing the original Mac

Keep the independent password, volume/repository IDs, these instructions and tool
versions accessible without the original Keychain. Losing every decryption key
makes encrypted backups unrecoverable. A password-file path or Keychain service
name by itself is not a recovery key.

On the new Mac, install the tested Restic and PostgreSQL tools. Authenticate the
existing repository with the separately retained password; do not initialize it.
List complete points with `restic snapshots --tag matchforge-verified --json`.
For the verified NTC recoverable point, use `restic snapshots --tag
matchforge-recoverable-verified --json`. Run `check --read-data` and select an
exact snapshot ID. Read its `paths` entry from snapshot metadata and
restore `<snapshot-id>:<captured-payload-path>` with `--target <new-empty-root>
--verify`. This is a path inside the snapshot; the original working directory is
not needed. Verify `recovery.json`, all listed checksums and the full file set.
Extract `application.tar` into a new application directory. Accept only regular
files and directories with validated relative paths; reject links and special
entries. Install the locked dependencies and configure fresh local credentials.
The capture records exact Git/schema/lock identity and non-secret capture-process
settings; it does not claim an unknown running build was identified.

Run the explicit isolated `verify-restore` command above first; add
`--allow-recoverable` for the declared recoverable point. For complete
cluster recovery, replay `globals.sql` and the dump only in a newly provisioned
isolated PostgreSQL cluster, preserving owners/ACLs/extensions. Never replay
globals over an operating cluster as a test. Keep provider schedules/workers
disabled until separately approved adoption. The integration test restores using
the archived application from a different directory, rechecks every table and
historical cutoff, and independently tests global-role/ownership replay. The
first operating recoverable drill and measured times are in
`docs/evidence/operating-recovery-scope.json`; they do not establish full recovery
or guarantee an RTO.

Retain the latest verified point and at least one earlier independently verified
point when capacity permits. Measure actual initial and incremental repository
growth before choosing additional monthly retention. Capacity pressure never permits
dropping required files or deleting the only complete point.

## Provider fixture recovery

The operational scheduler polls yesterday through tomorrow in Africa/Lagos time
so matches still awaiting a final status continue receiving provider updates
after midnight, and tomorrow's fixtures are available a day ahead. A final
status requires provider evidence.

Existing exact-kickoff reconciliation uses explicit provider ID crosswalks and
compatible teams, competition, season and result context. The verified fixture
writers also check nearby occurrences before allocating a fixture UUID. A shared
round can surface a candidate beyond the nearby window. When the source does
not establish which occurrence it describes, the writer records a decision for
review and continues the rest of the feed.

A supported FotMob kickoff revision can reuse a trusted native binding. The
league snapshot supplies the season and round when the daily response omits
season. The retained observations must agree on ordered teams, competition and
occurrence. An older retained schedule cannot reverse an accepted revision.
For an already split pair, Resolution Center can resolve the early scheduled
row when a trusted API-Football row independently corroborates the revised
kickoff and round. The dated mapping and resolution keep the original fixture,
observations and forecast references. Serving uses the existing representative
view.

### Fixtures split by an unlinked team

When one provider knows a team under another name (OL Lyonnes and Lyon,
Newcastle and Newcastle United FC) and that team has no admitted mapping, the
provider gets its own team and therefore its own fixture next to the verified
one. A provider-scoped fixture can also repeat both canonical teams of a
verified one (Como-Cagliari, 21 November 2026). The exact matchers compare both
team IDs, so they never pair these fixtures.

`ProductFixtureSameEventV2` (Issue #496) resolves them. One team cannot play
twice at once, so fixtures of one canonical competition at the same exact
kickoff describe one match when each side holds the same team. A side matches
when its two team IDs are:

- `IDENTICAL`: the same effective team;
- `CORROBORATED`: both IDs have fixtures at three other kickoffs of one
  competition with the same side and final score, against an opponent no
  provider lists under a different ID, and never a kickoff where they disagree
  on side, score or opponent. Names play no part; two clubs cannot share a
  schedule;
- `SLOT_ONLY`: different, and linked only because the other side is
  identical at this kickoff.

Every pair of members must match on both sides, both `IDENTICAL` or
`CORROBORATED`, or one `IDENTICAL` with the other `SLOT_ONLY`. Links are never
chained, so a triplicate resolves only when all three pairs are linked. A
`SLOT_ONLY` side keeps the V1 guards: the shared team trusted for every provider
registered on the two members, and at most one of them VERIFIED. A cluster
resolves automatically only when, in addition:

- every kickoff is exact and there are at most eight members;
- the differing teams have never met, play nowhere else at that kickoff and are
  not listed by one provider under two IDs. A provider that lists the shared
  team in both fixtures contradicts itself and proves nothing; neither do the
  name-keyed archives (Football-Data.co.uk, OpenFootball);
- women's, youth and reserve markers agree on each side, competition markers
  included;
- final scores agree, a non-final score never exceeds the final one, round
  numbers agree, and the representative is final whenever another member is.

A two-member cluster can also resolve when the only hold is missing trust
for the provisional provider's shared team. Both native bindings must retain
independent, agreeing regulation finals in the same season at the exact
kickoff. Their ordered team names must agree after transliteration. The
verified representative must be served, have matching qualified history
and come from a source that trusts the shared team.
An unbound final must name the same native competition and teams as an earlier
observation linked to that member. The resolution records both observation
and snapshot IDs and the qualified history snapshot. It changes fixture
visibility without admitting a team mapping. Existing result quarantines,
source conflicts and contradictory fixture context keep the case held.

The representative is the member an earlier decision already serves, otherwise
the VERIFIED member with a final result, then history, then most providers,
then the lowest fixture ID. Quarantined, date-only, unsettled and previously
reversed clusters stay `REVIEW_REQUIRED`; evidence that the teams are distinct
is a `CONFLICT`. Resolving writes `DUPLICATE_RESOLVED` rows for the other
members and supersedes a member's active `UNIQUE` row. Fixtures, provider
mappings, observations, forecasts and history rows stay as they are; history,
form, H2H, settlement and serving already exclude duplicate members.

API-Football and football-data.org resolve each stored chunk, and FotMob,
PitchAPI and official sources each created fixture, in the transaction that
stores it, so a duplicate is never served. Every provider sync also runs the
pass over kickoffs from 21 days ago to 60 days ahead, after the explicit
crosswalk pass and under the same locks. The canonical history audit keeps
decisions other policies made. The `fixture-same-event` command classifies the
whole inventory, or a `--start` and `--end` kickoff range, into JSON lines with
a summary and the link proof of each cluster. It reads only, unless `--apply`
is given; then it resolves `AUTO_ELIGIBLE` clusters in transactions of
`--batch-size` clusters, classifying each batch again under the locks.
Rerunning resumes: resolved members are reported `RESOLVED` and not written
again. `--reverse FILE` deactivates the V1 and V2 rows of the listed member
fixtures and restores the `UNIQUE` rows they superseded. A reversed cluster is
held for review and never resolved again automatically. Resolution Center shows
each fixture record's cluster (`AUTO_RESOLVED`, `AUTO_ELIGIBLE`,
`NEEDS_EVIDENCE` or `CONFLICT`), its members, link proof and the reversal.

```sh
uv run --locked python -m football.product.cli fixture-same-event \
  --output .local/tmp/same-event-dry-run.jsonl
```

### Postponed and stale copies of a replayed match

A provider can keep a postponed match as its own fixture and list the replay
under a new native ID (PitchAPI does), or stop updating a fixture whose date left
its request window while another provider records the result at the revised
kickoff. `ProductFixtureRescheduleV1`
([fixture_reschedule.py](../python/football/src/football/product/fixture_reschedule.py))
resolves such a `POSTPONED` or stale `SCHEDULED` copy into the final of the same
match. Each result-recovery run that changes results applies it, and the same
module's CLI gives a read-only report.

The rule never infers a second meeting away. It applies to one home and one away
team (merge roots) in one competition and season, and only when:

- no other fixture of that orientation is served within 150 days;
- outside a `LEAGUE`, or in a league that played one orientation twice in a season
  more than 7 days apart, positive proof exists: a provider native of the copy now
  sits at the final's kickoff, or both fixtures name the same structured round;
- round evidence (number, stage, group, leg, replay) does not conflict;
- a postponed copy's final follows it within 30 days or precedes its nominal date
  within 7 days (an undated round placeholder), and a stale copy's final is within
  7 days either side of it;
- no provider shows the copy as live, upcoming or finished with another score;
- no provider binds both fixtures under different native IDs, unless it declared
  the copy's native postponed, cancelled or abandoned.

`reverse` restores the copy.

```sh
uv run --locked python -m football.product.fixture_reschedule
```

### Inventory and reviewed rollout

Run the fixture inventory with the application database configuration and the
configured retained data root. It reads a repeatable database snapshot and
writes one JSON object per candidate cluster followed by a coverage summary.
The inventory includes all product fixture statuses, effective team
corrections, season mismatches near kickoff, same-round candidates across dates
and reused native mappings. The summary records discovery windows and gaps. A
candidate without corroborated links stays open for review.

The inventory also emits `round_candidate` records for same-edition structured
round matches outside the existing pair rules. Each record carries the rule
version, the original descriptors and the parsed fields. These links are
counted separately from the clusters used by the existing occurrence proof
checks.

```sh
set -a
. ./.env
set +a
. scripts/toolchain.sh
uv run --locked python -m football.product.fixture_duplicate_audit \
  --output .local/tmp/fixture-duplicate-before.jsonl
```

1. Record the release and migration, serving route, all serving fixture UUIDs for
   the affected dates, current and historical provider bindings, and dependant
   rows. Verify the raw sources against their registered digests. Prepare a
   verified backup and restore it into a disposable database before approving
   operating changes. [Operating backup and restore](#complete-snapshot-bound-recovery-capture)
2. Select each representative using the verified schedule and existing history,
   forecast and settlement references. For the November 15 Portugal and Ghana
   cases, the API-Football UUIDs already carry the corroborated kickoff. The
   earlier FotMob UUIDs and their forecast references are retained. Hold a
   cluster with unproven links, additional members or conflicting results.
3. Preview each independent `RESOLVE_DUPLICATE` case using the native case key,
   representative `fixture_id` and verified `source_snapshot_id`. Start with
   the five seeded cases. Preview any further confirmed cases in independent
   batches of at most 20. The API body is `{"requests":[…]}`. Save each returned
   `evidence_version` with the proposed binding changes.

   ```sh
   curl --fail-with-body --json @fixture-preview-requests.json \
     "$MATCHFORGE_API_URL/v1/admin/resolution/batch-preview"
   ```

4. After the owner approves the release and repair together, let active ingest
   and result recovery runs finish. Pause those lanes while deploying the fix
   and applying the freshly previewed cases. This change uses the existing
   schema. For each approved request, submit its preview `evidence_version`,
   a persistent `request_id`, and `approved: true`. Repeat the same request IDs
   when checking an interrupted batch. Review any stale evidence response
   against a new preview before approving it again.

   ```sh
   curl --fail-with-body --json @fixture-approved-requests.json \
     -H "Authorization: Bearer $MATCHFORGE_ADMIN_CLI_TOKEN" \
     "$MATCHFORGE_API_URL/v1/admin/resolution/batch-apply"
   ```

5. Verify that the two native IDs each point to the representative and that
   earlier validity intervals, retained observations and published forecasts
   remain queryable. Drain the existing Resolution Center follow-up and
   dependant refresh queues. Refresh the fixture read model only when the
   active route uses it. On `LEGACY`, the serving view reads committed
   resolutions directly.
6. Replay the bounded original inputs and rerun the audit. Compare the full
   fixture UUID set against the baseline for the affected Lagos dates. Confirm
   the only removals are reviewed members. On November 15, the two Portugal
   matches should render at 12:00 and 19:00 Lagos time and the three Ghana
   matches at 16:00. The original 11-row Portugal group should have nine rows.
   Verify the operating API and home page before resuming the paused lanes.

If a batch fails, keep its request IDs and recheck the committed decisions.
Uncommitted case changes roll back together. For an incorrect applied decision,
keep the affected lanes paused and prepare a reviewed correction from the
retained evidence. If database recovery is required, validate the captured
backup in isolation and use the operating recovery approval before switching
traffic. A code rollback may restore the writer that created the split, so it
requires the same paused-lane checks. [Git delivery](git-delivery.md)

The 15 November rehearsal applied and replayed six reviewed repairs in a
restored database, including a cross-date move in Poland. The five seeded
Portugal and Ghana fixtures each rendered once on the home page. The rerun
found zero confirmed clusters and kept 924 unproven clusters open for review.
[Fixture repair rehearsal evidence](evidence/fixture-schedule-repair-2026-11-15.json)

On the same day, with owner approval, PR 257 was merged as `97657ee9` and the
five Portugal and Ghana cases were applied to the operating database through
`batch-apply`. A fresh preview matched the rehearsal for every case. All five
succeeded, and repeating the same request IDs returned identical events. Old
FotMob bindings were closed, not deleted. Lanes were not paused, because no
pause endpoint exists. In-flight old-code runs finished first, and every later
worker spawns from the updated checkout. The Lagos fixture list for November 15
went from 838 to 833 rows, and the only removals were the five members. A later
FotMob sync changed no bindings. The Polish case (FotMob `5862758`) awaits its
own approval, and the 924 unresolved clusters remain open for review.
[Fixture repair rollout evidence](evidence/fixture-schedule-repair-rollout-2026-11-15.json)

The operating API spawns workers from the main checkout. Do not switch branches
there while operating lanes run: on 15 November, a PR branch checked out in it
ran in operating sync for about an hour and appended mapping-decision rows.

### Historical source checksum meanings

Legacy historical snapshots may store a hash of their pathname as
`manifest_sha256`; this is a pathname identity, not a checksum of the referenced
CSV/ZIP bytes. Original source-resource hashes and sizes still verify those bytes.
The frozen Football-Data acquisition receipt bundle uses its existing canonical
reader and logical digest; its trailing-newline representation has a distinct
physical checksum. Recovery preserves both identities and never rewrites a legacy
registration or source to make a checksum appear valid.

The 47 Football-Data.co.uk snapshots with path digests, a proposed append-only binding to
their resource checksums and a guard against new path digests are described in
[Football-Data.co.uk manifest path digests](operations/fduk-manifest-path-digests-2026-11-12.md).

When `source_manifest_raw_file_bindings` holds a row for a snapshot, recovery capture
records that snapshot's `manifest_path` with the bound resource checksum and size
(`checksum_kind = BOUND_RESOURCE`, with the `source_resource_id`) instead of a path
identity, so the copied bytes are verified against the snapshot's own binding. The binding
must still match the registration, its revision and the current resource row; a binding
that differs is reported as unresolved rather than ignored. Snapshots without a binding,
and databases before migration `202611120300`, keep the `PATH_IDENTITY` behaviour.

Migrations `202611120300` and `202611120400` and the 47 bindings were rehearsed one
migration at a time on a restored copy on 12 November 2026
([evidence](evidence/fduk-binding-rehearsal-2026-11-12.json)): 47 rows inserted and
re-verified, a conflicting decision rejected, new path-digest snapshots rejected while
`manifest-v1:` snapshots and legacy status updates were accepted, registrations and the
721,931 dependent rows unchanged, and all 47 snapshots captured as `BOUND_RESOURCE`. Each
migration and the binding insert needs its own owner decision; current operating state is
in the [status summary](status/current-state.md).

## Recovery when original dependencies are unavailable

`MATCHFORGE_BACKUP_SCOPE=FULL_RECOVERY` is the default. It fails closed if
required originals are unavailable and only records `VERIFIED` after both isolated
restore checks pass. Choose `RECOVERABLE_ONLY` in the local service configuration
only after the owner reviews and accepts the missing dependencies. Admin shows
the configured policy and requires confirmation for each backup.

`python -m scripts.recovery_scope` can inspect every registration in one
read-only snapshot and retain all unavailable identifiers. Its private inventory binds
the database name/OID and exact unavailable registrations. Explicit retained-file
locations are accepted only when the original registered checksum and size match;
original files and database registrations are never repaired in place.

### Recovery-scope dispositions

Two append-only tables can take an unavailable dependency out of the recovery scope
without deleting or editing its registration and without supplying a file or checksum:

- `recovery_scope_retirements` records that one registration is synthetic test lineage.
  The database accepts a row only when the registration exists, its path and checksum
  equal the row, and its lineage reaches only `example/open-data` snapshots with a
  repeated-character placeholder manifest checksum. A model artifact needs every input
  snapshot to qualify. A baseline forecast or Sprint 2 evaluation also needs its existing
  `TEST_ONLY_HARD_GATE_EXCLUSION` artifact retirement event.
- `source_manifest_corrections` records that a snapshot's manifest checksum is the
  SHA-256 of its path and no manifest file was written. The database checks that digest
  and rejects `manifest-v1:` revisions. The snapshot's resources stay in scope.

Each row binds its evidence file and SHA-256, the owner decision reference and the code
commit. The recovery inventory moves a gap to `excluded` only when every registration
owning that path has a disposition bound to the same registered checksum, and it binds
the excluded list with `excluded_sha256`. Exclusion never makes a capture `CAPTURED`:
`RECOVERABLE_ONLY` captures still report `full_recovery: false`.

### Recovery classifications

Three backup policies are kept apart in configuration, receipts, Restic tags and Admin:

| Policy (`MATCHFORGE_BACKUP_SCOPE`) | Verified status | Restic tag | `full_recovery` | Accepts |
| --- | --- | --- | --- | --- |
| `FULL_RECOVERY` | `VERIFIED` | `matchforge-verified` | `true` | Every registered file present. Unchanged by dispositions. |
| `GOVERNED_SCOPE` | `VERIFIED_GOVERNED_SCOPE` | `matchforge-governed-verified` | `false` | Zero unavailable dependencies; missing files only where every owning registration has a recorded disposition. |
| `RECOVERABLE_ONLY` | `VERIFIED_RECOVERABLE` | `matchforge-recoverable-verified` | `false` | The owner-reviewed list of unavailable dependencies. |

`FULL_RECOVERY` stays strict: it ignores dispositions, so a missing excluded file still
fails it. A governed scope is the honest description of a store whose only gaps are
approved synthetic registrations:

- Exclusions apply only to files that are missing. Every present original, including a
  file owned by a retired registration, is still captured, read back and checksummed.
- The reviewed inventory carries `governed_sha256`, which binds each excluded dependency
  to the recorded disposition (evidence file and SHA-256, decision reference, code commit)
  of every registration that owns it. A shared path is governed only when all of its
  owners are. Capture recomputes the binding and stops if anything changed: a new gap,
  a different checksum, a different or later approval, or a missing owner.
- Restore is as strict as full recovery: encrypted read-back, an isolated database and
  file restore, row hashes and cutoffs, every remaining file re-hashed against the
  restored registrations, globals and ownership in a network-isolated cluster, and the
  same exclusions and approvals recomputed from the restored database. Only datasets or
  models retired as synthetic lineage may fail their registered reader.
- Receipts record `excluded_dependencies` and `governed_sha256`. Admin labels the scope
  "Governed scope (approved exclusions)" and states that excluded files are not recovered.

Use `python -m scripts.manual_backup run --governed --recoverable-inventory <reviewed>
--restore-destination <new-directory>` for an explicitly authorized command-line run, or
set `MATCHFORGE_BACKUP_SCOPE=GOVERNED_SCOPE` with the reviewed inventory for Admin. Both
are operating configuration changes and need owner approval.

`python -m scripts.recovery_dispositions --decision-reference <ref> --code-commit-sha <sha>`
validates the pinned evidence (`docs/evidence/storage-recovery-gaps-2026-11-12.json`
and its shared-owner supplement) and prints the counts. Adding `--apply` writes to
`DATABASE_URL`, which for the operating database needs its own owner decision. A retry
with the same decision verifies the existing rows; a different one fails.
The 161 reviewed dispositions were rehearsed on a restored copy on 12 November 2026
([evidence](evidence/recovery-disposition-rehearsal-2026-11-12.json)): 0 unavailable and
159 excluded afterwards, registrations unchanged. They are not applied to the operating
database until an owner decision authorizes it.

Set `MATCHFORGE_BACKUP_RECOVERABLE_INVENTORY` to the protected inventory path
inside the service checkout. Use `--recoverable-inventory` for an explicitly
authorized CLI operation. Admin preview uses the reviewed inventory size and
current database size for its estimate. The worker rechecks the exact bindings and
hashes during capture. Newly available registrations are included. If an approved
gap is resolved or a new gap appears, review a new inventory and confirm again.
Unexpected copy or checksum failures still fail the capture. The capture contains all
database rows and recoverable file dependencies, exact missing registrations, observed
artifact-reader results, application code, globals and checksum manifests.

A recoverable capture is `CAPTURED_RECOVERABLE`, never `CAPTURED`. The default verifier
rejects it; an isolated drill requires `--allow-recoverable`. Restoration extracts
regular application files into the new repository, checks all database rows/cutoffs,
re-enumerates files using only restored roots, and compares missing registrations and
artifact-reader results with capture. Application links, path escapes and conflicting
retained bytes are rejected. No unavailable source is fabricated.

The standalone manual command requires `--restore-destination`. Admin uses
disposable restore storage automatically during the confirmed run. Recoverable-only
records `VERIFIED_RECOVERABLE` and tags the snapshot
`matchforge-recoverable-verified` only after encrypted read-back and the isolated
database and file drill pass. Its manifest contains the exact unavailable entries
and the receipt records their count and digest. Complete historical and model
artifact recovery remains unavailable while required originals are missing.

Current operating gaps, exact identifiers, search limits and capacity evidence are in
`docs/evidence/operating-recovery-scope.json`. Recovery of those missing originals
requires an external copy or evidence resolving the original registration.

## Activating the NTC Admin workflow

Before the 11 November 2026 activation, the operating API returned `unknown` for
Git SHA, lock hash and worktree state. Its Go development build identified the
module and toolchain without a VCS revision. The operating database was at
`202611100200`, with all 13 routes on `LEGACY`. Migration history also
contains `202610220100`, whose source SQL is absent from this checkout. Preserve
that history and compare it with the recorded backup before proceeding.

The [verified activation record](evidence/admin-backup-activation-2026-11-11.json)
records the deployed release, current-schema recovery point, retained earlier
point, declared gaps and operating checks. Current activation state is tracked in
[`project-status.json`](project-status.json).

If Admin reports HTTP 404, compare the running API's `/version` and
`GET /v1/admin/backup` with the approved release. Send the configured
`WEB_ORIGIN` on the Admin GET. A compatible API returns HTTP 200 with
`MIGRATION_PENDING` until migration 300 is applied. A 404 from the running
API means the route is missing. Retry status after correcting the API address
or starting the compatible release.

1. Obtain owner approval for the operating migration, replacement build, enabling
   Admin, and the first manual Admin run. Confirm CI is green for the exact release
   revision. Save the previous API binary, web build, launch commands and protected
   configuration before replacing a service. Record the artifact checksums and
   known release identities for rollback.
2. In the clean release checkout, install the locked dependencies and source the
   local configuration with `MATCHFORGE_BACKUP_ENABLED=false`. Run
   `make build web-build` from the root. Record `git rev-parse HEAD`,
   `shasum -a 256 uv.lock` and `shasum -a 256 .local/bin/football-api`.
   Start this binary for deployment. The development watcher produces no release
   provenance. Keep the Go API, Python worker checkout and Next build at the same
   revision.
3. Record the current operating schema and active work with the read-only release
   diagnostic. Quiesce sync-run and work transactions in the approved maintenance
   window. Check that migration 300 is the only pending forward migration. Verify
   that an encrypted NTC recovery point covers the current operating schema and
   data. Compare its captured migration list and isolated restore evidence with the
   quiesced operating state. Snapshot `42ada89cd1bc` captured schema
   `202611100100` and predates `202611100200`. A newer verified recovery point must
   cover the current schema and data before the targeted migration. Source the
   approved operating configuration:

   ```sh
   set -a
   . ./.env
   set +a
   . ./scripts/toolchain.sh
   PGOPTIONS="${PGOPTIONS:-} -c lock_timeout=5000" \
     goose -dir infrastructure/migrations postgres "$DATABASE_URL" up-to 202611100300
   ```

   On a lock failure, confirm migration 300 rolled back and let existing work finish
   before retrying. Recheck the applied version, stage routes and service readiness.
   Use a forward fix if required. The down migration deliberately preserves history
   by refusing to run.
4. Start `.local/bin/football-api` with the sourced release environment from the
   release root and run `pnpm --dir web start --hostname 127.0.0.1 --port 3000`
   for the local web build. Confirm `/version` matches the recorded Git SHA and lock
   hash and reports a clean worktree. Check `/readyz`, forecasting reads and the
   authenticated Admin page with backup disabled.
5. Keep the enrolled NTC UUID, repository ID and Keychain service. Point the
   recoverable inventory at
   `.local/foundation/scope-investigation/operating-inventory.json` and, if prepared,
   the prior receipt at `.local/foundation/ntc-admin-prior-receipt.json`. These
   ignored files must be available beneath the release root. Set the approved
   `RECOVERABLE_ONLY` policy and `MATCHFORGE_BACKUP_ENABLED=true` and restart the
   API with the same verified binary. Confirm the displayed 159 gaps, repository
   identity, separate full-recovery status and reminder before submitting.
6. Confirm **Back Up Now** in Admin. Record the new exact snapshot ID, encrypted
   read-back, isolated database and file restore, gap digest, and actual storage
   measurements. Verify the receipt independently, check that the due date is 30
   days from its verification time, and confirm `42ada89cd1bc` still exists.
   Compare the new packed bytes, repository file bytes and volume allocation with
   the initial 4,215,537,664 allocated bytes. Check idle work and Restic locks
   before using macOS Eject.
7. To suspend the workflow, set `MATCHFORGE_BACKUP_ENABLED=false` and restart the
   compatible API. Keep migration 300 and its backup history. Keep both verified
   recovery points and the independently retained password. Before migration 300,
   an application rollback can restart the saved API and web pair with their saved
   configuration. After migration 300, use a release that can read the migrated
   schema and backup records. Check `/version`, `/readyz`, forecasting reads and
   the Admin page after restarting. If a hard interruption leaves a disposable
   restore database, container or staging directory, inspect the exact failed run
   and verify its identity before any separately approved cleanup.

## Standby physical release points

The release agent can take its pre-migration recovery point from a streaming
standby instead of a full logical dump. The implementation is in
`scripts/replica_recovery.py` (standby, snapshot, archive, isolated restore) and
`scripts/release_physical.py` (gate, maintenance, release-catalogue entry);
settings are in `infrastructure/replica/production.json`.

**Topology.** The standby `matchforge-standby` shares the primary container's
network namespace and replicates over `127.0.0.1` through the stock trust rule,
so no role, password, `pg_hba` or compose change and no primary restart is
needed. It listens on its socket only. Its slot `matchforge_standby` is bounded
by `max_slot_wal_keep_size` (16 GB), set with `ALTER SYSTEM` and a reload: a
standby that falls that far behind loses its slot and is rebuilt; the primary
never fills its disk for it.

**A point.** `pg_backup_start` on the standby, a reflink copy of its data
directory, `pg_backup_stop`, then the WAL it needs, with its manifest
`matchforge-snapshot.json`. Restic then backs the copy up to the internal
repository under the tag `matchforge-physical-point`, running in a network-less
container on the Docker VM (the checksum-pinned Linux build from
`python scripts/install_restic.py --docker-vm`) with the point mounted read-only at
`/point`. Because every point has that path, Restic finds the previous point and
skips files whose size and mtime are unchanged; at least once every 24 hours a
point re-reads every file. The point's checksum is the Restic root tree ID, which
binds every file's content. It is then restored into a network-less
container, recovered to the stop LSN, promoted and checked with `pg_amcheck`, its
system identifier and migration ledger compared. Only then is it recorded.

**Acceptance.** On a 31 GB test cluster a point reached a verified state in 373 s
(first), 518 s (after writes across every file) and 610 s (after production's
measured write pattern), against the 35-minute production logical median; restore
took 68 to 84 s against 704 s for `pg_restore`. All 18 scenarios passed, including
machine loss from the drive copy
([evidence](evidence/replica-standby-acceptance-2026-12-15.json)).

**Gate.** `mode` is `OFF`, `STANDBY` (keep the standby and take scheduled points,
never use them for a release) or `GATE`. In `GATE` a release that needs a
verified restore uses a physical point only when the standby is `HEALTHY` and a
physical point of the operating cluster itself (same system identifier) passed
the isolated restore within `evidence_days`. The release's migrations are
rehearsed on the promoted clone, which must be network-less, publish no port
and carry the verifier label. Otherwise, or on any failure, the agent records
`BACKUP_FALLBACK` with the reason and takes the logical point as before.

**Maintenance and retention.** Between releases, under the `release-backups`
lock, the agent restarts or rebuilds a stopped, disconnected or slot-less
standby and takes a scheduled physical point every `point_interval_hours`, once
the standby is `HEALTHY`; until then the point waits (`WAITING`) for a later
cycle. The
newest `keep_archives` physical archives and every one the release catalogue
references are kept. Logical scheduled points, operation backups and their
retention are unchanged.

**Copies.** Physical release points are copied to the enrolled drive newest
first like logical ones. A copy counts only when the copied snapshot has the same
root tree and a full read-back decrypts every blob and lists `backup_label`,
`global/pg_control` and the manifest.

**Restore.** Restore the snapshot's `/point` directory (`restic restore
<snapshot>:/point --target <empty data directory>`) and start it with
`recovery_target = 'immediate'`, which stops where the copy becomes consistent
(the manifest's stop LSN) without needing later WAL, then promote it;
`python -m scripts.replica_recovery restore` does this into an isolated container.

## Physical backups and PITR

Keep logical dumps and encrypted Restic snapshots as the operating recovery
method. Do not activate PITR yet. There is no approved shorter recovery window,
independent always-available archive, or representative
restore-time measurement for a physical chain. Compressed sizes and a storage
ceiling are in [Bounded archive](#bounded-archive-and-storage-guard-inactive).
Neither keeping the archive in the same
Docker VM nor depending on the disconnected monthly NTC drive meets the
independent availability requirement.
The [replica-backed recovery investigation](operations/replica-backed-recovery-investigation-2026-12-14.md)
(14 December 2026, proposal) measures a physical standby, reflink snapshots and archiving
from the standby as a faster pre-migration recovery point.

| Method | Database recovery | MatchForge dependencies |
| --- | --- | --- |
| Logical dump plus Restic | Restore exactly the captured transaction snapshot. Existing drills verify the declared scope. | Capture includes the registered file closure for that snapshot and verifies checksums and artifact readers during isolated restore. |
| pgBackRest physical base and WAL | Restore the matching PostgreSQL cluster and replay an uninterrupted WAL chain on the correct timeline to a verified target. Can recover to before a mistaken delete or corruption detected while the chain is still retained. | WAL cannot reconstruct raw files, model bytes or credential material. Recover the files referenced at the chosen target and verify every one before claiming MatchForge recovery. |

A logical dump cannot be a physical base backup. Run PostgreSQL and pgBackRest
inside the compatible Linux image on macOS; test the exact PostgreSQL major,
extension binaries, locale, encryption/decryption and target host before
adoption. Keep credentials separate and retain a reachable recovery key.
A remote repository adds ongoing cost, archive failure handling, check and
expiration coordination, and regular target restores. A stopped archive can
both break PITR continuity and fill the primary filesystem.

The disposable proof uses PostgreSQL 18.6 and the PGDG Bookworm arm64 package
`pgbackrest=2.60.0-1.pgdg12+1`. Build a temporary image from the pinned
PostgreSQL image in `compose.yaml` with that package installed, then run:

```sh
docker run --rm --network none --tmpfs /tmp:rw,size=1g,mode=1777 \
  --user postgres --entrypoint sh -i matchforge-pitr-rehearsal:18.6 \
  -s < scripts/rehearse_pitr.sh
```

This test uses a new encrypted repository, an isolated cluster and a named
restore target before a simulated delete. It has no operating or host mounts.
The restored rows included the insert after the physical backup and excluded
the delete. The scratch repository used 8,516 KiB; restore and promotion took
3 seconds on the memory-backed fixture. The proof measures a small fixture; it does not establish operating RPO, RTO,
capacity or restore closure. See the
[PostgreSQL continuous archive guide](https://www.postgresql.org/docs/18/continuous-archiving.html)
and [pgBackRest configuration reference](https://pgbackrest.org/configuration.html).

### Archive retention proposal (inactive)

Only the backup manager may expire physical backups or their archived WAL.
Start with pgBackRest automatic expiration disabled. An approved retention plan
must map each retained base or dependent backup to its timeline and continuous
WAL range. Preserve the entire approved recovery window and any independently
required replication or recovery dependency. Keep at least the approved number
of separately verified chains; a backup count alone is not proof of coverage.

Use the existing Storage Lifecycle scheduling and shared work exclusion. After
a verified backup, compare the last passing isolated restores, repository
verification and archive continuity with the proposed manager dry run. Block
on unavailable or contradictory evidence, failed archiving, gaps, incomplete
backup, interrupted restore, consumer dependencies, or another active mutation.
Require a separate decision for the exact repository and retention policy before
running pgBackRest expiration. Reverify both retained chains, their earliest and
latest recoverable targets, and actual reclaimed bytes afterward. On failure,
stop, retain the receipts, inspect and reverify; do not manually delete or infer
continuity. Storage pressure never permits deleting active WAL or sole recovery
copies. No physical archive, automatic expiration, or PITR claim is enabled by
the WAL monitor.


Pass `-s -- --retention` to the scratch container's shell to rehearse the
retention proposal. The rehearsal started with three full backups. A stopped
manager rejected expiration, and the dry run left all three backups intact.
Successful expiration reclaimed 8,444 KiB. Both retained backups restored to
targets after their base backups, and retry preserved them. A separate scratch
copy hit a forced archive write error during expiration. Both retained chains
still restored from that copy. Another copy with a missing WAL segment could
not return the segment. PostgreSQL recycled segments after checkpoints and
retained needed WAL while archiving failed and a slot was inactive. Active WAL
exceeded the configured soft checkpoint target.

### Bounded archive and storage guard (inactive)

The proposal is [pgbackrest.conf.example](../infrastructure/pitr/pgbackrest.conf.example)
and [storage-policy.example.json](../infrastructure/pitr/storage-policy.example.json).
They stay inactive until [PITR activation](#pitr-activation-not-approved).

Sizes use measurements of the operating cluster on 13 December 2026: 28.9 GB of
data files, 15.1 GB of WAL a day over 27 hours (11.6 GB since 22 November, at most
3.6 GB in an hour), and zstd level 1 ratios of 4.10 on 1.6 GB of sampled data files
and 2.35 on 117 MB of WAL.

| Schedule | Most fulls held | Most WAL held | Repository ceiling |
| --- | --- | --- | --- |
| Daily full (proposed) | 10 × 7.05 GB | 9 days × 6.43 GB | about 128 GB |
| Weekly full, daily incremental | 3 × 7.05 GB | 15 days × 6.43 GB | 137–179 GB |

WAL is kept back to the oldest retained full, so a longer interval between fulls
holds more WAL. The incremental size is a range because only its upper bound, the
19.4 GB of files changed in a day, was measured. These are projections: no physical
backup of the operating cluster exists.

`python -m scripts.pitr_storage status` reads both volumes, `pg_wal`, the archiver,
replication slots and the repository. It warns at 60%, 75% and 85% of either the
filesystem or the 180 GB allocation, and when the five-minute recovery point, the
seven-day window, WAL continuity or the daily backup is missed. At 85% it refuses
nonessential work. It refuses a scheduled backup only when the backup does not fit,
because old WAL cannot expire before a newer full exists. It never proposes deleting
recovery data.

`python -m scripts.pitr_storage expire` runs pgBackRest's retention. It first requires
a verified newest full with continuous WAL, then compares the repository before and
after. A failed comparison leaves `expiration-hold.json`, which refuses later runs
until someone reviews it. Two pgBackRest 2.60.0 behaviours matter here:

- `verify` reports `ok` when a whole WAL segment is missing, so the guard checks
  continuity itself.
- `stop` also stops WAL archiving. Do not use it to pause expiration.

If archiving fails, PostgreSQL keeps every segment in `pg_wal`. From the measured
free space, the VM disk reaches 85% after about 11 days at the average rate, or 46
hours at the peak rate. Dropping WAL with `archive-push-queue-max` would protect the
disk by breaking the recovery chain, so it needs an owner decision.

To move to independent storage, add the new volume as `repo2` and run `stanza-create`
and a full backup to it. pgBackRest then archives to both. Remove `repo1` only after
`repo2` covers seven days and a restore from it passes. Until then the archive shares
the Mac's internal SSD and does not protect against its loss.

The [disposable test](../tests/test_pitr_rehearsal.py) runs this
configuration on a simulated clock.

Archive synchronously and keep an init process as the container's process 1. With
asynchronous archiving and PostgreSQL as process 1, a failing archive restarted every
database session about every 10 seconds in a disposable container on 13 December 2026,
and each restart reset the archive failure counters.

### Full-size restore rehearsal

`make pitr-rehearsal` is an owner command. It copies the operating cluster once with
`pg_basebackup`, which only reads and needs no restart, at 100 MB/s or less. On the
copy it turns archiving on with the proposed configuration, takes a full backup,
writes for 15 minutes, kills the server without warning and restores twice from the
archive alone: to its end, and to a point in time. It counts every row of every table
in the copy and in both restores.

It passes only when both restores match and:

- each restore, including the row counts, takes at most 60 minutes;
- at most five minutes of writes are lost;
- the projected recovery with a whole day of WAL to replay (15.1 GB) also takes at
  most 60 minutes.

It refuses to start unless Docker's disk stays under 85% with about 2.5 times the
cluster size plus 10 GB added. Its report always lists the seven-day window as not
proven: only seven days of archiving on the operating cluster can show it.

A physical restore keeps the operating cluster's `system_identifier`, so an identity
check cannot tell the copy from the original. Each rehearsal server therefore has no
network, no published port and no writable mount except its own volumes. The tool
checks this on the created container and does not start one that fails. Restored
servers run with archiving off. Only the copying step joins the operating container's
network, and it runs no server.

### PITR activation (not approved)

With `"pitr": {"enabled": true}` in the release agent's configuration, two launchd
jobs run [pitr_archive.py](../scripts/pitr_archive.py). `com.matchforge.pitr-monitor`
reads the archive every minute and shows alerts in Admin → Releases.
`com.matchforge.pitr-maintain` takes the daily full backup and then runs the guarded
expiration, under the same lock as the other backups. A failure is retried after an
hour and alerted.

Releases and post-deployment operations read that status:

| Archive state | Migration release | New operation backup | Code-only release |
| --- | --- | --- | --- |
| Usable | Takes its own backup as before | As before | Proceeds |
| Failing, incomplete or unread | Takes its own backup as before; alert | As before | Proceeds |
| Storage at 85% or more | Waits | Waits | Proceeds |

Each migration release also records whether the archive would have covered it
(`backup_decision.pitr`). Nothing relies on that record. Reducing the existing backups
needs a separate owner decision after the archive is proven on the operating cluster.

**Approvals needed first**, recorded in `docs/project-status.json`:

1. enabling PITR with a seven-day window, a five-minute recovery point and a 60-minute
   recovery time;
2. the archive's location. On the internal SSD it does not survive loss of the Mac;
3. disk space. On 13 December 2026 the Mac's disk was 76% used, including a temporary
   67 GB release dump. The archive's 128 GB ceiling would take it to about 89%, which
   makes migrations wait;
4. a PostgreSQL restart window, and a second one if activation is rolled back.

**Procedure.** Stop at the first step that fails.

1. Run `make pitr-rehearsal` and keep its passing report.
2. Confirm a verified restore point from the last 24 hours and no release or operation
   in progress.
3. Create the archive directory, readable only by its owner. Copy
   `pgbackrest.conf.example` to an owner-only file outside every checkout, add a
   generated `repo1-cipher-pass`, and store that key in the owner's password manager.
   Without it the archive cannot be read. Copy the storage policy beside it.
4. Run `make pitr-image`.
5. In the operating settings file set `MATCHFORGE_PITR_ARCHIVE=on`,
   `MATCHFORGE_PITR_IMAGE`, `MATCHFORGE_PITR_REPOSITORY` and `MATCHFORGE_PITR_CONFIG`.
   Keep them there: without them the next `up` recreates PostgreSQL without archiving.
6. Run `make services-stop`, then `./scripts/compose.sh up -d --wait postgres`. **This
   restarts PostgreSQL.** Check that `SHOW archive_mode` returns `on`.
7. In the PostgreSQL container run `pgbackrest --stanza=operating stanza-create`, then
   `pgbackrest --stanza=operating check`. Run `make services-start`.
8. Add the `pitr` block (`enabled`, `policy`, `database_user`) to the release agent's
   configuration, write the launchd jobs with `python -m scripts.release_agent
   --config <file> render-launchd --output <directory>`, and load the two PITR jobs.
9. Run `python -m scripts.pitr_archive maintain <agent configuration>` for the first
   full backup. `NO_FULL_BACKUP` and `ARCHIVE_FAILING` must clear.
10. Restore the operating archive with `python -m scripts.pitr_restore archive` and
    write its report to `pitr/restore-evidence.json` in the agent's state directory.
    `RESTORE_UNPROVEN` clears. Repeat it at least every 31 days.
11. After seven days `WINDOW_BUILDING` must clear by itself. Restore to a target almost
    seven days old. Only then is the window proven.

**Rollback.** Unload the two PITR jobs, set `enabled` to `false`, remove
`MATCHFORGE_PITR_ARCHIVE`, and run step 6 again. Keep the archive until the owner
decides. Every existing backup runs throughout, so recovery never depends on the
archive.

### Official kickoff corrections

A dated fixture response can contain the wrong kickoff even when every row falls
inside the requested day. Use an official schedule to review the occurrence and
the new kickoff. Record the competition, season, ordered teams, round, native
binding, rejected kickoff and retained source checksum. Record the official
local time and timezone with the official source URL and checksum.

The [25 November 2026 review](evidence/fixture-kickoff-review-2026-11-25.json)
contains eight Cyprus senior Cup fixtures and six Paraguay Clausura fixtures.
API-Football supplied November 25 at 16:00 UTC for all eight Cyprus fixtures.
FotMob supplied November 25 at 00:00 UTC for all six Paraguay fixtures. Its
scheduled rows also carried 0–0 placeholders. The Cyprus Football Association
schedule places the ties from December 9 through January 27. The Paraguayan
Football Association schedule places round 21 from November 27 through
November 29 in Asunción.

The operating worker runs this review as `fixture-date-integrity` after
deployment. It checks the operating database identity and migrations, verifies
the exact reviewed input, previews all cases, and takes a restore-tested
backup before applying eligible corrections. It updates the kickoff in place
under the identity admission lock and records an append-only decision.
Published forecasts stay immutable. A scheduled 0–0 placeholder is cleared
when the official schedule establishes the new kickoff.

For other reviewed batches, use the following read-only preview against the
approved target connection. Recheck the official schedule if it has changed.

```sh
uv run --locked python -m scripts.reviewed_fixture_kickoffs   docs/evidence/fixture-kickoff-review-2026-11-25.json
```

The worker records per-fixture checks in
`operation-evidence/fixture-date-integrity/kickoff-review.json` under the
release state directory. It verifies the serving kickoff and native binding,
the committed events for the old and new Lagos dates, forecast and context
report refresh, and affected external comparison and settlement work. A
changed identity or competing occurrence needs a new Resolution Center
preview. A governed duplicate decision with the reviewed representative
kickoff, both identity events and completed recovery can satisfy the case.
The FotMob schedule-move proof behind that decision still qualifies after
the match is played. The stale copy must be untouched and scheduled. FotMob's
own retained final must report the representative's kickoff and exact score.
Daily listings without a season, calendar-year seasons and round labels that
differ only by the word "Round" are accepted. The FotMob competition and
team mappings must still be trusted. Earlier recorded decisions are safe to
replay. Apply later official
reschedules as a new reviewed decision.

When idle, the operating worker records a daily read-only census in
`operation-evidence/fixture-date-census.json`. It checks product and history
kickoffs against recorded season bounds, groups same-round fixtures on
different UTC dates, and reports serving/history date mismatches and
scheduled or final states on the opposite side of the current time. Use the
[duplicate inventory](#inventory-and-reviewed-rollout) to qualify suspected
shared occurrences against retained source evidence.

The date-scoped API-Football, football-data.org, FotMob, PitchAPI and Soccerway
ingestion paths check the kickoff against the requested UTC day. Raw responses
remain available, and rejected rows stay out of canonical admission through
those paths. Recovery must fetch the actual UTC day for a row reported across
a calendar boundary. API-Football league history also checks the requested
league and season, plus a finished status and a kickoff before acquisition.

### Evidence-driven kickoff reassessment

A provider schedule that is never refreshed keeps its provisional slot (for
example the Saturday 15:00 placeholder before broadcast picks), and a final then
freezes provider kickoff writes. The kickoff authority
(`football.product.fixture_kickoff_authority`) therefore excludes a scheduled
report read before another provider reported the match in play or finished at a
different kickoff (`OUTDATED_SCHEDULE`, #910). A fixture-row vote is never
excluded this way.

Every operational sync reassesses kickoffs from three days back to two days
ahead. The nightly Resolve Duplicates run reassesses every served fixture. A
fixture is a candidate when its newest live correction is `UNRESOLVED`, or when
all of its in-play and final reports name one kickoff other than the served
one. A correction is applied only when the authority accepts a kickoff and no
final at that kickoff reports a different score. The change is recorded in
`football.fixture_kickoff_corrections` as `KickoffReassessmentV1`. The ledger's
rejected kickoffs stop a later provider re-sync from restoring the old slot.
Run a read-only census first, then `--apply` it on the approved target:

```sh
uv run --locked python -m football.product.fixture_kickoff_authority
```
