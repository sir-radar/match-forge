# Storage lifecycle management

Storage reviews collect managed resource usage, budget alerts and proposed
retention actions. The Admin view uses the existing Work Orchestrator and backup
workflow. Operating activation requires the matching release and an explicit policy.

## Registry and ownership

SQL migrations own `storage_resources`, immutable `storage_reviews` and
`storage_approvals`, and job-owned `storage_reservations`. These describe storage
and reference the existing `work_items`; they do not replace provider, source,
forecast or model registrations. Discovery never removes protection or infers
reconstructability from a filename or age. Managed rehearsal ownership matches
the PostgreSQL system identifier, database OID and parent work record, not its
name alone.

Daily reviews use `STORAGE_LIFECYCLE` in the existing `CommandSyncRunner`, BULK
exclusion and Work Orchestrator. Publication checks the current shared lease
before and after its transaction. A work ID cannot bind a different review on
retry. Reviews retain the actual policy, its hash, resource observations,
capacity, alerts and proposed actions. Bounded scans report incomplete measurements
as lower bounds; missing paths and unreadable resources block eligibility. Review
scans count symbolic links the way Storage Management does (see below), and the
review measures each worktree with the same measurement and cache, so both views
report the same bytes and link counts.
Worktree discovery retains dirty, unmerged, unpushed or otherwise unverified work.
Caches outside explicitly managed project roots are not touched.

Capacity admission serializes reservations by backing device, rereads free capacity
while holding that lock, and preserves recovery headroom. Release uses the same
lock. Expired reservations remain charged until their exact owner releases them;
an expired lease never proves that files or databases disappeared. PostgreSQL
admission checks both the host and the verified Docker/PostgreSQL volume, including
the cluster budget and other unreleased reservations.

The fixture launcher creates only a fresh random database, sets the existing
persistent experimental marker, records ownership before starting its child and
pins both database environment variables. It checks the original OID before
teardown and releases only that new fixture target, including after child failure.
It never adopts an old database. A crash leaves a charged resource for review.
Use this launcher only for disposable fixtures or reconstructable test replays;
unique acquisitions, authoritative evaluation results and durable evidence must
not be placed in a disposable target. The launcher grants no scientific or provider
authorization. Children must consume the supplied URLs and must not reload `.env`.

## Capacity policy and activation

Copy the [policy template](../../infrastructure/storage-policy.example.json) to
a durable location and replace the placeholder paths and zero capacities. Set
disjoint canonical roots, measured subsystem warning and critical limits, and
headroom for verified recovery. Derive the PostgreSQL budget from measured
cluster usage and the peak size of one expected rehearsal. The template cannot
be activated until all required capacities are set.

After the matching release and migrations are deployed, set
`MATCHFORGE_STORAGE_POLICY` to the reviewed file and restart the existing API.
An empty setting disables scheduled submission. Verify a completed dry-run
review and the existing backup preflight. Scheduled backup attempts use the
same preview, encrypted capture, readback and isolated restore as manual backups.
The configured interval and existing shared work exclusion control dispatch until a
schedule is saved in Admin, which then replaces the interval
([schedule and retention](../recovery.md#schedule-and-retention)).

## Archive and fixture commands

`make build` produces `.local/bin/matchforge-storage`. Allocation commands require
the producing job's active common work ID, owner, original claim token, generation
and explicit capacity policy. The worker must keep its normal heartbeats. Use the
original lease from the job that is allocating storage.

```sh
.local/bin/matchforge-storage -action pack \
  -policy "$MATCHFORGE_STORAGE_POLICY" -work-id "$WORK_ID" -owner "$WORK_OWNER" \
  -lease-token "$LEASE_TOKEN" -generation "$WORK_GENERATION" \
  -source "$EVIDENCE_ROOT" -destination "$NEW_ARCHIVE" \
  -retain-until "$MINIMUM_HOLD_UNTIL" -file-list "$MEMBERS_JSON"

.local/bin/matchforge-storage -action verify -source "$NEW_ARCHIVE"
.local/bin/matchforge-storage -action read -source "$NEW_ARCHIVE" original/path.json

.local/bin/matchforge-storage -action restore \
  -policy "$MATCHFORGE_STORAGE_POLICY" -work-id "$WORK_ID" -owner "$WORK_OWNER" \
  -lease-token "$LEASE_TOKEN" -generation "$WORK_GENERATION" \
  -source "$NEW_ARCHIVE" -destination "$NEW_EMPTY_DESTINATION"

.local/bin/matchforge-storage -action rehearse-fixtures \
  -policy "$MATCHFORGE_STORAGE_POLICY" -work-id "$WORK_ID" -owner "$WORK_OWNER" \
  -lease-token "$LEASE_TOKEN" -generation "$WORK_GENERATION" \
  -estimated-bytes "$PEAK_ADDITIONAL_BYTES" -- command-with-explicit-fixture-inputs
```

Member lists are bounded JSON arrays of original relative paths. For large trees,
use bounded batches rather than one unbounded manifest. The container stores each
SHA-256 blob once in a streaming gzip/tar payload and preserves every original
pathname, size, hash, modification time and mode in its versioned manifest. The
reader verifies payload, member lengths/hashes, gzip checksum and complete member
coverage. Unsupported metadata, traversal, symlinks and ownership failures are
rejected. Publication commits when the verified manifest is linked into an
exclusive new destination after syncing its payload. Retries verify the exact
published bytes. The registry records the producing work, retention deadline,
manifest hash and verified logical, unique and packed sizes. Compression that
does not reduce representation size is rejected.

Restore always creates a new directory, writes owner-only files and retains the
original modes as metadata. A minimum hold deadline does not remove the independent
protected flag. Expiration is not deletion permission. Failed or interrupted staging
is protected until ownership and dependencies are verified; there is no blanket TTL.

## Database hygiene and Admin

A new trigger skips `product_competitions` updates when every field except
`updated_at` is unchanged. Observation/source timestamps remain in their own
registrations. Real read-model changes still write, and invalid values still face
their normal constraints. No existing row is rewritten and no vacuum, repack,
table rewrite or bloat maintenance runs.

Read reports follow the same rule. The `skip_unchanged_read_report` trigger does
not store a report when the newest report for the same kind, scope and horizon
already has the same source fingerprint and record bytes. Before this trigger,
running the projection again under a new code commit stored an identical copy and
a new `READ_MODEL_PROJECTION` work item. The scheduled `PUBLIC_REPORTS` job removes
those copies with `football.retire_redundant_read_reports_step`, one batch of 5,000
examined reports per run, resuming from a cursor in `read_report_retirement_state`
and resting for a day after each full pass. This runs under the
[data-integrity authorization](../evidence/owner-decision-data-integrity-programme-2026-11-29.json).
Each batch is bounded and idempotent. It deletes a report only
when an identical newer report exists in both reader orders. It keeps the first
identical `COMPARISON` report and every report listed in
`read_report_retention_holds`, which holds the reports that tracked evidence cites.
It also deletes the copy's work item, after adding that item's attempt counters to
`work_attempt_metric_rollups` so that `work_metrics` totals stay the same. Outside
the retirement routine, reports and work items cannot be deleted. Plain `DELETE` marks the
space as reusable but does not shrink the files.

`/admin/storage` follows the existing Backup Admin layout and Tailwind tokens.
It shows capacity, accounting by subsystem, protected resources, blockers, alerts,
history, archive savings, manifest identity and review receipts. Archive receipts
show the verified representation sizes and observation time. Backup storage and
recovery are an independent server resource,
so a disconnected drive does not hide storage observations. Existing Data Sync
and shared-work views show lifecycle attempts and cancellation. Read failures retain
previous measurements and provide retry. Resource actions are described in
[Resource management](#resource-management) below.

An owner receipt binds an exact immutable manifest, resource IDs and expiration.
`REVIEWED` and `REJECTED` are audit dispositions, not deletion permissions.
SQL rejects `QUARANTINED` and `DELETED` transitions on review records. Dry-run
plans include blockers, recovery coverage, a minimum grace deadline and rollback
requirements. Unknown physical savings remain null. A review receipt never turns
into deletion permission; resource actions use their own approval below.

## Resource management

Migration `202611120100_storage_resource_management` adds append-only
`storage_protections`, `storage_database_evidence` and `storage_dispositions`,
and the durable `storage_operations` history. Storage Management lists every
database in the API's cluster, every Git worktree and, when the policy declares
`managed_roots`, the direct children of those roots. Each resource has a
server-computed class:

| Class | Meaning | Actions |
| --- | --- | --- |
| Protected | Authoritative or required database, active consumers, managed rehearsal lease, primary or locked worktree, protected path, existing owner protection, or an unverifiable authoritative identity | None. Not selectable. No override exists. |
| Review required | Not yet compared, stale evidence, unique rows, uncommitted or unpushed work, unknown ignored files, incomplete or pending measurement, a resource that is itself a symlink | None until remediated or resolved by an owner disposition |
| Eligible | Database with current evidence of no unique canonical identities; worktree that is clean, pushed and holds only regenerable ignored output; child of an owner-declared disposable root | Delete; Quarantine (databases and files) |

The inventory, preview, submission, comparison start and disposition requests
use a size measured in the last 15 minutes. When no recent size is available,
they queue the tree for a background worker and report the size as pending
(`measurement_state` `PENDING`, no byte counts). A pending resource stays review
required, cannot be previewed for an action and cannot take a disposition until
a later reload shows a complete measurement. Only sizes are reused: Git status,
protections and process directories are observed again on every request.
Execution always revalidates with fresh blocking observations, and each
executor measures its target again immediately before removing it. A worktree
operation re-observes only its target (Git listing, protections, process
directories, status, remote containment, ignored files and measurement) instead
of every worktree; database and file operations revalidate against a full
inventory. Most of a worktree removal is the file system unlinking its files
(about 4.5 seconds for 60,000 files on the development Mac), which no check can
shorten.
`refresh=1` drops every cached size; an action drops only the sizes of the trees
it touched (the target, trees inside it and trees containing it). Either
discards a measurement of an affected tree that started before it.
`GET /v1/admin/storage/measurements/events` streams the number of pending
measurements as Server-Sent Events and ends with `complete`; Storage Management
reloads its inventory once at that point instead of polling.

Page loads share one inventory observation. Each observation runs dozens of
Git commands, an `lsof` scan and a PostgreSQL size query, and under load on
18 November it took longer than the 30-second request deadline, so every load
failed with 504 and started the work again. Now concurrent loads wait for one
observation that runs detached from the request. A load reuses it for up to 15
seconds unless something changed after it started: an action, a measurement, a
comparison, a disposition or a lifecycle check. If the observation is still
running after 25 seconds the API answers 503 with `Retry-After`, and the next
load returns the finished result. Only this display view is shared. Previews,
submissions, execution and lifecycle checks observe again every time. The
database size query also evaluates `pg_database_size` once per database
instead of twice.

Resources and Databases filter by type, protection, measured size (100 MB, 1 GB
or 5 GB and more) and cleanup ("Can be deleted" when Delete or Permanently
delete is offered, "Deletion blocked" otherwise). An unmeasured resource matches
only "Any size". The selection bar shows the measured size of the filtered view.

Inside a measured tree a symbolic link counts as the link entry itself. Its
target is never followed, measured or removed, so a link does not make a
measurement incomplete. The resource reports how many links it holds, how many
point outside the tree and how many are broken. Unreadable directories, the
entry limit and the time budget still make a measurement incomplete. A resource
that is itself a symbolic link stays review required. A worktree may hold a
symbolic link in place of a regenerable ignored directory (for example `.tools`
or `web/node_modules` linked to a shared copy); a regular file or directory of
that name, or a link anywhere else among ignored files, still needs review.

Git lists an ignored `.local/` as one entry, so Storage Management judges its
children one by one. The toolchain caches that `scripts/toolchain.sh` places
there (`go-cache`, `go-mod-cache`, `uv-cache`, `golangci-lint-cache`,
`tool-build-cache`, `tool-mod-cache`), `.local/venv`, `.local/bin` and
`.local/dist` are regenerable. Everything else under `.local/` (for example
`logs`, `tmp`, `sync-runs`, `reports` and `backup-staging`) still needs review.
A worktree `.env` that is byte-identical to the primary checkout's `.env` is a
copy, not unique content; a `.env` that differs still needs review.
Go makes its module cache read-only, so removal first restores owner write
permission on the directories of the worktree's own `.local/go-mod-cache`,
without following links; otherwise `git worktree remove` fails part-way. Linked
worktrees now use the primary checkout's caches (`scripts/toolchain.sh`), so new
worktrees no longer hold their own copies.

A worktree measurement has a three-minute budget. The API runs as a background
launchd process with throttled I/O, and a worktree with a full pnpm
`node_modules` holds about 90,000 entries, which the earlier 30-second budget
could not finish when several trees were measured together. A measurement that
still ends incomplete reports its errors in `details.measurement_errors`.

Identity is immutable: databases by cluster system identifier and OID (renaming
keeps protection), files by device and inode, worktrees by their Git directory.
The API registers the database it is connected to as the authoritative
operating database on first use. If the connected database later differs, all
database actions are disabled until the identity is verified again. Changing
the authoritative database needs a separately governed forward migration.

Storage Management can no longer grant permanent protection or record a new
`PRESERVE` disposition. Required operating and recovery resources are protected
by verified identity, the protection registry and the reviewed storage policy.
Existing protection records and evidence-bound dispositions still apply under
their original rules.

Workflow for an existing resource:

1. **Compare** a database with the operating database. The read-only comparison
   records which canonical identities exist only in the candidate.
2. **Resolve review.** Reconcile valid unique data through the normal admission
   controls, or record the owner disposition `UNIQUE_DATA_NOT_REQUIRED`
   bound to that exact evidence digest. New evidence voids it.
   The digest covers the comparison result and a content fingerprint of the
   candidate: schemas, relations and their storage files, column definitions,
   cumulative row-write counters, sequence positions, functions and large
   objects. It excludes physical size, which PostgreSQL changes without any
   content change; large size drift still makes the evidence stale. A
   statistics reset or crash recovery changes the fingerprint, so a disposition
   lapses and must be recorded again.
3. **Preview** the action. The plan lists exact resources, blocked resources
   with reasons, unique expected savings and consequences. Blocked resources do
   not stop independent eligible ones.
4. **Approve and execute** with the owner credential (the `MATCHFORGE_ADMIN_CLI_TOKEN`
   Bearer value) and, for Delete and Permanently delete, the typed phrase
   `DELETE <n>`. The server recomputes the plan and rejects any change.
5. **Execution** runs one resource at a time. Each operation is re-assessed just
   before it runs; a database trigger rejects any protected identity. Databases
   are fenced with `ALLOW_CONNECTIONS false` and dropped without `FORCE`; files
   are removed through an `os.Root` handle bound to the managed root; worktrees
   are removed with `git worktree remove` without `--force`, keeping the branch.
6. **Measurement.** A deletion is recorded as succeeded only after the resource
   is verified absent, with its measured size and the host free space before
   and after. Database bytes are released inside the PostgreSQL volume; the
   host gains space only when the Docker VM returns freed blocks.

Quarantine renames a database to `matchforge_quarantine_<oid>` with connections
disabled, or moves a file tree into the root's `.matchforge-quarantine`
directory on the same device. Restore reverses it when the original name or
path is free. Quarantine frees no space; Permanently delete does. A restart
cancels pending operations and marks interrupted ones failed unless the exact
resource is verifiably absent.

### Policy-managed automation

Scheduled work stays read-only unless the policy file declares an
`automatic_cleanup` rule. Two rule kinds exist, and both apply only to direct
children of a `managed_roots` entry with class `disposable`:

```json
"managed_roots": [{ "path": "/abs/cache-root", "class": "disposable", "description": "regenerable build cache" }],
"protected_paths": ["/abs/cache-root/keep"],
"automatic_cleanup": [{ "action": "DELETE_DISPOSABLE", "root": "/abs/cache-root",
  "min_age_seconds": 604800, "max_per_run": 20,
  "approved_by": "owner", "approval_record": "docs/governance/decision-events/<file>" }]
```

`PURGE_EXPIRED_QUARANTINE` permanently deletes quarantined items from that root
after the quarantine retention. Validation refuses rules without an approval
record, with more than 100 items per run, with less than one day of age, or on a
root that is not disposable. Databases, worktrees, review roots and protected
paths are never selected. Each run is limited to the policy's
`interval_seconds`, goes through the same preview, revalidation, database
protection trigger and measurement as a manual action, and is recorded with the
actor `policy:<approval_record>:<approved_by>`.

Deploying these controls authorizes nothing. Each existing-resource deletion
still needs the owner's resource-specific approval through this workflow.

### Five-hour lifecycle cleanup

Migration `202611130100_storage_lifecycle_tracking` adds durable lifecycle state
(`storage_lifecycle_resources`) and an append-only audit trail
(`storage_lifecycle_events`). The policy's `lifecycle_cleanup` block enables it:

```json
"lifecycle_cleanup": { "inactivity_seconds": 18000, "check_interval_seconds": 900, "max_per_run": 10,
  "test_databases": true,
  "worktrees": { "target_ref": "refs/remotes/origin/main", "roots": ["/abs/repo/.claude/worktrees"] },
  "approved_by": "owner", "approval_record": "docs/evidence/<owner decision>.json" }
```

Validation refuses less than five hours of inactivity, a check interval outside
15–30 minutes, more than 20 deletions per run, a missing approval record and
worktree roots that overlap a protected path. Only two classes are tracked:

| Class | Registered by | Complete when | Activity (restarts the window) | Never deleted while |
| --- | --- | --- | --- | --- |
| `TEST_DATABASE` | The integration harness (`database_isolation prepare`) records the run database's cluster, OID, name, marker digests and owning shell (host, PID, start time). Databases carrying the run's ownership marker are linked to it. Restore verification (`backup_recovery.py verify-restore`) registers each `football_restore_test_<32 hex>` database the same way as owner kind `RESTORE_VERIFICATION` (migration `20261118082359_storage_lifecycle_restore_owner`), owned by the verifying process, so a killed run's copy is dropped once that process is gone. It registers only when its `DATABASE_URL` is the authoritative operating database. | The owning process is verifiably gone on this host (PID absent, or reused by a process with another start time) | Client sessions, session time, row writes, temporary files or a statistics reset in `pg_stat_database`; any open session | A session is open; the comment differs from the recorded marker; the database was renamed; it is protected, reserved, owner-preserved or authoritative; the owner is on another host |
| `WORKTREE` | Discovery of direct children of a declared root, by Git directory | HEAD is contained in `target_ref` **and** GitHub reports a merged pull request for the branch whose head is exactly HEAD into the target branch | HEAD, branch, status (including staged and untracked files) or the reflog changes; a process has its working directory inside; a Git lock or in-progress merge, rebase, cherry-pick or bisect | It is the primary checkout or locked; it has uncommitted, untracked or unpushed work; it holds ignored files that are not regenerable output; the merge cannot be confirmed |

A resource is `ELIGIBLE` only when, at the same check, its lifecycle is
complete, nothing uses it, no blocker holds, five hours have passed since the
later of its last activity and its completion, and Storage Management offers
Delete for it. Any activity restarts the window; withdrawn completion (for
example new commits after a merge) returns it to `ACTIVE`. The decision depends
only on the stored record and a fresh observation, so a restart reproduces the
same deadline. Transaction and read counters are deliberately excluded: idle
databases gain about two transactions per minute from autovacuum workers.

Each check runs from the existing storage schedule. A cluster advisory lock
admits one worker; an expiring claim on the row admits one deletion. The
deletion is a normal storage operation by `policy:<approval_record>:<approved_by>`:
the plan is rebuilt from a fresh inventory, the SQL guard rejects protected
identities, databases are fenced and dropped without `FORCE` (a new session makes
the drop fail; nothing is terminated), and worktrees are removed with
`git worktree remove` without `--force`, keeping the branch. A test database is
offered for deletion only while its activity counters still equal those of the
eligibility decision, so use between decision and execution rejects it. Measured
bytes are recorded on the operation and the lifecycle row. A restart settles an
interrupted deletion from the operation: verified absence becomes `DELETED`,
anything else `BLOCKED` with the reason, and the next check re-derives the state.

#### Deployed pull requests

The release agent lists each pull request whose merge runs in a verified
release in `.local/release-agent/released-pulls.json`
([automated releases](rollback-policy.md#automated-releases)). The owner asked
on 18 November 2026 for that pull request's worktree, everything Git ignores
in it, its Docker containers and its temporary dumps to be removed after
deployment. Set `released_inactivity_seconds` in `lifecycle_cleanup` to turn
this on. Validation accepts 15 minutes up to the policy's
`inactivity_seconds`. Without it, released resources wait the normal window.

```json
"lifecycle_cleanup": { "inactivity_seconds": 18000, "released_inactivity_seconds": 900, "...": "..." }
```

A worktree counts as released when its branch and HEAD equal a listed pull
request's branch and final commit. Then:

- Storage Management offers Delete for it, with or without the policy setting,
  even though it holds ignored files (logs, `.local/tmp` dumps, notes, a
  differing `.env`). Uncommitted or untracked work, a running process, a Git
  lock and protection still keep it.
- With the setting, the five-hour check tracks it in any folder Git lists, not only the policy's
  worktree roots. The listed merge is the proof of merge, so GitHub is not
  asked. HEAD must still be contained in `target_ref`.
- It is deleted once it has been unused for `released_inactivity_seconds`.
  Any activity restarts that window.
- Before `git worktree remove`, cleanup verifies ownership of the
  [Compose project](../../README.md#compose-projects). Its name must match the
  `mf-wt-…` name that `scripts/compose-project.sh` derives from the physical
  worktree path. Every container in that project must have been started from
  the worktree or a folder inside it. Cleanup removes stopped containers with
  their anonymous volumes, then unused named volumes with the project label
  and name prefix. The operating and shared projects stay intact.
- A running Compose service started from the worktree blocks its removal.
  Docker also refuses container removal if a service starts after the check.
  If Docker cannot list or remove the containers, cleanup stops before
  removing the worktree and retries at the next check.
- Worktree removal is blocked when it overlaps the operating data root or a
  policy `protected_paths` entry.

#### Deployed and abandoned worktrees

`scripts/worktree_cleanup.py` retires every worktree of a branch whose pull request is
deployed, with its development database. It runs after `make agent-merge` and, for merges
made any other way or while this machine was off, after each release-agent cycle (at most
once a minute, two worktrees a pass). The deployed pull request rules above cover what it
leaves, such as `.local/tmp/` directories.

A merge counts only once it is deployed (#1247): the release agent lists the pull request
in `.local/release-agent/released-pulls.json`, which it writes only after the release
passed its health, readiness and commit checks, and the merge commit is part of the
running release in `state.json`. A merge still deploying, a failed or rolled-back release,
and a later rollback to an older release all keep the worktree; a retirement that has not
started removing it is withdrawn and planned again once the merge is served. A merge is a
pull request GitHub reports as merged, so squash and rebase merges and deleted branches
count.

Worktrees with no deployed merge follow a retention policy, checked at most hourly:

| Condition | Action |
| --- | --- |
| Pull request open | Kept |
| Merged, deployment not verified | Kept |
| Merged and deployed | Retired as above |
| Pull request closed without merging | Retired 7 days after the later of the closing and the last activity |
| No pull request, no activity for 14 days | Retired |
| Processes running in it, or locked | Kept, whatever its age |
| Branch unknown (detached) or pull requests unreadable | Kept and reported as `WORKTREE REVIEW` |

Activity is the newest commit, checkout or reflog entry and the newest changed or untracked
file; the index is left out because status commands rewrite it. Nothing is retired within
7 days of activity. Abandoned worktrees are archived the same way, always with a manifest
recording the path, branch, commit, pull request, reason and last activity, and every
commit `main` does not hold is bundled; the branch itself is kept. The branch each
worktree is on is recorded while it is open, so a later detached checkout still belongs
to it. In order, it:

1. writes a `RETIRING` record in `.local/worktree-cleanup/retirements/`;
2. waits up to an hour while an agent, editor or interactive shell works in the worktree
   (these are never stopped), then stops the other processes there;
3. archives uncommitted, untracked and unique ignored files, and commits the pull request
   does not hold, in `.local/recovery/worktrees/<name>-pr<number>-<key>/` (or
   `<name>-closed-<key>/` and `<name>-abandoned-<key>/`), reads the
   archive back and compares checksums. `.env` is never archived, because an old copy
   may hold a credential. Archives are deleted after 30 days;
4. drops the database, its role and the Redis namespace, and the worktree's own
   dedicated Compose stack if it has one;
5. removes the worktree, keeping the branch;
6. marks the record `COMPLETED` only when the database and the worktree are both gone.

Every step can be repeated, so an interrupted or failed cleanup continues at a later pass
(after 2 minutes, then up to 30). After three failures it is reported by
`make services-status`, `make agent-status` and every agent session start. So is a `HELD`
worktree: one that is locked, contains another worktree, or has commits newer than the
merge. A database whose worktree was removed by hand is dropped at once when its branch is
merged, otherwise after 24 hours. The primary checkout, the shared servers, the migration
templates and the operating project are never selected.

A pass yields like release-directory pruning (`scripts/maintenance_budget.py`): after its
first retirement it stops once two minutes are spent or a merge is waiting to deploy, and
the next pass resumes.

`make worktree-cleanup` shows the state, `ACTION=audit` lists what a pass would do without
changing anything (each worktree as `RETIRE`, `HOLD`, `KEEP` or `REVIEW`, with the reason
and its database), and `ACTION=reconcile` runs one now.

#### Idle worktree services

Worktrees now share the development servers, project `mf-dev`
([Compose projects](../../README.md#compose-projects)), which this job never stops.
It covers the dedicated stacks that remain: local CI checkouts, and worktrees that
have not merged `main` since the change.

A running Compose service blocks worktree removal, and before Issue #468 nothing
stopped one: stacks stayed up for days and filled swap on the 16 GB host. After
each cycle the release-agent supervisor runs `scripts/worktree_services.py reap`,
at most every 15 minutes. It runs only `docker stop`. Containers, volumes and
the worktree stay, and `./scripts/compose.sh up -d --wait` brings the stack
back. Once a stack is stopped, the five-hour check above can remove its merged
worktree.

It selects only `mf-wt-…` projects whose name equals the one derived from the
working directory Compose recorded. The operating project, release rehearsal
containers and CI projects are never selected. A stack is stopped when it was
seen at least twice and nothing used it for the policy's `inactivity_seconds`
(never under five hours). Use means any of these: an open PostgreSQL client
session, a process working in or naming the worktree, a container start, a
change to HEAD or the reflog, a newer file, or a change in PostgreSQL's
inserted, updated or deleted row counters. Immediately before stopping a
stack, the reaper checks its containers and activity again. An unreadable
check keeps the stack running. The reaper attempts at most ten stops per run
and continues with other eligible stacks after a stop times out. Decisions are
appended to `.local/worktree-services/events.jsonl`.
`python -m scripts.worktree_services audit` prints the evidence and decision
for every stack without changing anything.

Worktree stacks also load `compose.worktree.yaml`. It checks health every 30
seconds instead of every 2, with a 1-second start interval so `up --wait` stays
fast. The operating stack keeps `compose.yaml` unchanged, so this never
recreates its containers.

Temporary dumps in the primary checkout belong to a pull request by name: a
directory directly in `.local/tmp/` named `pr-<number>`, `pr-<number>-<purpose>`
or exactly the task branch with `/` replaced by `-` (for example
`ft-release-worktree-cleanup`). Each such directory of a listed pull request is
tracked as a `DISPOSABLE_PATH` and removed like the paths below once no process
uses it for `released_inactivity_seconds`. Files and directories with other
names in `.local/tmp/` are never selected.

#### Build outputs, caches and temporary directories

Migration `202611130300_storage_lifecycle_paths` adds the class `DISPOSABLE_PATH`.
The policy lists each directory with its kind and consumer processes:

```json
"paths": [
  { "path": "/abs/repo/target", "kind": "BUILD_OUTPUT", "consumers": ["cargo", "rustc", "rust-analyzer"] },
  { "path": "/abs/repo/.local/go-cache", "kind": "DEPENDENCY_CACHE", "consumers": ["go", "gopls", "golangci-lint"] },
  { "path": "/abs/repo/.local/go-mod-cache", "kind": "DEPENDENCY_CACHE", "consumers": ["go", "gopls"], "min_idle_seconds": 1209600 },
  { "path": "/abs/repo/.local/tmp", "kind": "TEMPORARY" }
]
```

A path is tracked by device, inode and a digest of its path, plus a generation:
some filesystems reuse a deleted directory's inode at once, so a rebuilt directory
always gets a new record instead of inheriting a deleted one.
One `ps` and one `lsof` call per check establish use: a running consumer, a file
open inside the directory, or a process working inside it. Completion
(`CONSUMERS_IDLE`) starts when none remains. Activity is a bounded fingerprint of
the first two directory levels (at most 20,000 entries), so a check never walks
millions of files; with live use it restarts the window. `min_idle_seconds` gives
frequently reused caches a longer window (never shorter than five hours).

At run time a path must be strictly inside the repository, must not overlap
`.git`, `FOOTBALL_DATA_ROOT` or a protected path, and must not contain any file Git
tracks (checked with `git ls-files`; if Git cannot answer, the path is blocked);
otherwise it is `BLOCKED`. Tracked documentation is retired by pull request, never
by this policy.

`.local/tmp` is for disposable scratch output. The example shows a
`TEMPORARY` declaration for the whole directory. The operating policy leaves it
out; only directories of a deployed pull request are removed
([deployed pull requests](#deployed-pull-requests)). Enable it only under a new owner decision and after an isolated rehearsal:

1. Inventory the exact repository-relative path and its contents. Move any
   durable evidence to its governed store and verify its path, checksums and
   recovery before enabling cleanup. Keep raw sources, evaluation corpora,
   restore inputs and required reports outside this tree. Reject any overlap
   with Git-tracked files, a protected path or a registered evidence dependency.
2. Enumerate every producer and consumer, including subprocesses and jobs that
   release file handles between steps. Require path ownership for the full job
   lifetime. Validate active work and storage leases before eligibility and
   again under a fence at deletion. A held lease, an incomplete inventory or
   unknown ownership blocks deletion. A process scan or an expired lease alone
   cannot establish that the directory is disposable.
3. In an isolated repository and database, verify that open files, working
   directories, active jobs and leases, tracked files and protected evidence
   each prevent deletion. Check that a new writer resets the clock, a new
   lease during the deletion attempt blocks it, and unowned disposable output
   becomes eligible only after five idle hours. Check restart recovery and the
   audit record for the exact directory generation.
4. After approval, add only the exact `.local/tmp` path as `TEMPORARY`, with
   the verified consumers and the approved policy record. Confirm the first
   lifecycle observations before permitting deletion. To roll back, remove the
   declaration and confirm the policy no longer offers the path for deletion.

The current generic path cleaner scans processes and checks Git and protected
paths. It does not bind jobs or work leases to this directory. Implement and
verify that fence before proposing operating activation.

Deletion re-observes the path, records a storage operation (the SQL guard rechecks
protection), renames the directory to `<path>.matchforge-deleting-<operation>` on
the same device, measures its allocated bytes, removes it and verifies absence.
Restart recovery marks the operation failed when the same inode is still at the
original location; a staging directory is removed on a later check only when its
operation is this policy's own. Do not list `.venv`, `.tools`, `web/node_modules`,
`.local/bin` or `.local/releases`: they are the running services' installations.

Databases with a test marker but no registration (runs before this change, or a
registration that failed) are listed as unregistered and never deleted
automatically; dispose of them through the resource workflow above. Fixture
launcher rehearsals keep their reservation protection and stay outside this policy.
`GET /v1/admin/storage/lifecycle` reports the policy, tracked resources with
deadlines and blockers, the last 100 events, the unregistered databases and the
latest 20 run reports.
Failed or blocked deletions are logged as errors and recorded as
`DELETE_FAILED` or `REJECTED` events.

#### Dry runs, disk pressure and run history

Migration `20261118092736_storage_lifecycle_runs` adds the append-only
`storage_lifecycle_runs`. Each check builds one plan from its decisions:

- **Selected:** resources decided `ELIGIBLE` at this check, in deletion order,
  up to the per-run limit. Each has an estimated size (inventory allocation for
  databases and worktrees, a recent measurement for declared paths; otherwise
  "measured at deletion").
- **Deferred:** eligible resources over the limit. A later check takes them.
- **Excluded:** every other tracked resource, with its reasons. These are its
  blockers and live use, the inactivity deadline, or a deletion already running.

Only `ELIGIBLE` resources can be selected, so a plan never includes a
protected, active, unmerged or unverified resource, or one that holds unique
ignored files. A database with unique rows is never tracked by this policy. The
three databases with unique historical records
(`football_phase3a_serie_a_20260922`, `football_liga_f_recovery_20260910` and
`football_v4_access_r04_20261102`) stay `REVIEW_REQUIRED` in the resource
workflow above.

An executed check deletes the selected resources one at a time through the
claim, fresh-inventory revalidation, SQL guard and measurement described above.
It records each outcome (`DELETED` with verified bytes, `FAILED`, `REJECTED`
when revalidation refused it, `PENDING`). A scheduled check is recorded only when
it selects or defers something. Its excluded resources are counted, and their
reasons stay on the tracked resource rows.

**Manual dry run.** `POST /v1/admin/storage/lifecycle/dry-run` (Run dry run on
the Five-hour cleanup tab) evaluates every tracked resource now with fresh
observations and the same rules, ordering and limit as the next check. It
registers no candidate, saves no decision, takes no claim, removes no staging
directory and deletes nothing. It records the full plan, including every
excluded resource and its reasons. Unmeasured sizes are queued and shown as
unknown. Resources not yet registered appear after the next scheduled check.
One dry run runs at a time. A dry run that outlasts 25 seconds keeps running,
and its plan appears in the run history.

**Dry-run mode.** `"dry_run": true` in `lifecycle_cleanup` makes every scheduled
check record its plan with outcome `WOULD_DELETE` and delete nothing. Tracking
and decisions continue, so turning it off resumes deletion at the next check
without restarting any inactivity window. Use it after enabling a new resource
class or root, to confirm the first plans before permitting deletion.

**Disk pressure.** An optional `pressure` block prioritizes cleanup when the
repository's disk runs low:

```json
"pressure": { "free_bytes_below": 107374182400, "max_per_run": 20 }
```

When host free space at the check is below `free_bytes_below`, the selected
resources are ordered largest estimated size first (unmeasured last). Up to
`pressure.max_per_run` are deleted per check, between `max_per_run` and 20.
Otherwise the stable identity order and `max_per_run` apply. Pressure changes
nothing else. It never makes a resource eligible, shortens an inactivity or
released window, or relaxes a blocker or protection, and there is no emergency
deletion. Unknown free space is not pressure. The plan records the free space,
the threshold and whether pressure applied.

The Five-hour cleanup tab shows the deployment inactivity window and the count
of pull requests recorded by the release agent. Always protected lists the
operating Compose project, reserved paths and registered protections with
their reasons. The latest scheduled check shows eligible resources, deletions,
failures, reclaimed bytes and why a check stopped. It includes checks that
selected nothing and resets when the API restarts. The durable run history shows selected
resources with estimates and outcomes, deferred resources, and exclusions
with their reasons. Run dry run previews the next cleanup plan.

### Scheduled maintenance

Migration `202611130200_storage_maintenance_runs` stores one report per cadence
and slot (`DAILY` by UTC date, `WEEKLY` by ISO week, `MONTHLY` by month). The
unique slot admits one worker; a report still `RUNNING` after an hour is retried,
at most ten times. Finished reports are immutable. The policy's `maintenance`
block sets the thresholds:

```json
"maintenance": { "growth_warning_bytes_per_day": 5000000000, "max_non_operating_databases": 4, "stale_after_days": 30 }
```

| Cadence | Checks |
| --- | --- |
| Daily | Host free space against `warning_free_bytes` and `reserve_bytes`; the PostgreSQL cluster against its budgets; each accounting root in `roots` against its `warning_bytes` and `critical_bytes`, within `scan_seconds` (an incomplete scan is a lower bound and warns); growth per day since the previous daily report, attributed to PostgreSQL databases, Docker volumes and files; every Docker volume with its size and the containers that mount it; unregistered test databases, lifecycle resources stuck in `BLOCKED`, more non-operating databases than allowed (the operating database and PostgreSQL's own `postgres` database do not count), and anonymous Docker volumes no container uses; the latest verified backup against `backup_interval_seconds`, and failed attempts after it |
| Weekly | Managed-root children unchanged for `stale_after_days` (logs, caches, generated artifacts) with their class; verified bytes reclaimed in the last seven days |
| Monthly | Verified backups with isolated restore in the last month and their recorded status; every non-operating database with its classification, evidence and disposition |

Docker volumes are read with `docker system df -v` and `docker ps -a` in the
current Docker context (`orbstack` on this host). PostgreSQL's `pg_database_size`
does not see them, so orphaned anonymous volumes used to appear only as falling
host free space. The daily report lists each volume (name, anonymous or named,
size, the running or stopped containers that mount it) under `docker_volumes`,
and an `abandoned` warning names every anonymous volume no container mounts.
Sizes are the engine's rounded figures. The `growth` finding lists per-day change
for `postgres`, `docker_volumes`, `files` (worktrees and managed roots) and
`host_used`. Docker volumes include the one holding the PostgreSQL cluster, so
Docker growth well above PostgreSQL growth points at other volumes. An unreadable
engine is a `docker_volumes` warning, not a failed report. Nothing removes a
volume; inspect it and run `docker volume rm` only with owner approval.

Reports only measure and alert. `WARNING` and `CRITICAL` findings are logged as
errors and shown in Storage Management. Deletion still happens only through the
approved `automatic_cleanup` rules, the five-hour policy, or a resource-specific
owner approval. A backup status is reported exactly as recorded; maintenance never
turns `VERIFIED_GOVERNED_SCOPE` into `FULL_RECOVERY`.
`GET /v1/admin/storage/maintenance` returns the thresholds and the latest 60 reports.
Storage Management shows both views as the "Five-hour cleanup" and "Maintenance" tabs.

## Recovery and approval

For each existing resource, record its exact identity, dependencies, active use,
verified independent recovery, expected unique physical savings, retention and
rollback. Obtain resource-specific approval before a destructive action. A review
receipt records an audit disposition only. Backups are not pruned and no
physical database maintenance runs.

Recover archived evidence into a new directory and verify the manifest and all
original hashes before changing readers. Preserve original registrations for
unavailable dependencies and use the existing governed correction process.

Verification covers repository checks, disposable PostgreSQL migrations,
archive integrity, shared-work ownership, and dashboard browser behavior.

Release eligibility is evaluated separately by [release preflight](rollback-policy.md#classify-the-exact-release).
It reads this policy's existing recovery reserve and may require a larger
owner-approved reserve for a release. The release policy has no effect on
`backup_interval_seconds`, due slots, manual backup, or shared-work leases.
A failed or interrupted attempt cannot replace a successful restore point.
New verified runs bind the PostgreSQL identity and the checksums of the
read-back recovery manifest and its files. No release check schedules
capture, verifies a new restore, changes retention, or prunes Restic.

The daily report samples PostgreSQL WAL once, with a short query timeout. It
records allocated segment bytes, configuration limits, cumulative generation,
archive activity and backlog, and retained WAL for replication slots. The
second comparable sample provides generation and active disk growth per day.
The archive command or library name, slot names and filesystem paths are not
published. Backup & Recovery reads the last stored sample and identifies its
measurement time; status polling does not inspect WAL directories.

Warnings can use owner-approved `maintenance.wal_active_warning_bytes`,
`maintenance.wal_slot_warning_bytes` and
`maintenance.wal_generation_warning_bytes_per_day`. Absent or zero values add no
numeric warning. Inactive retaining slots, recent archive failures or missing
archive destinations are reported independently of these thresholds. Existing
storage reserve warnings still apply. Active bytes can exceed `max_wal_size`;
it is a soft checkpoint target. The PostgreSQL role needs permission to use
`pg_ls_waldir()` and, with archiving on, `pg_ls_archive_statusdir()`. An
unavailable sample produces a warning and leaves the other storage checks
available.
