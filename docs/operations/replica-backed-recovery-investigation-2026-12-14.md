# Replica-backed recovery investigation, 14 December 2026

Investigation only (task #1258). Nothing here is enabled or approved. Production was read
with `make operating-sql` (read-only role), `docker inspect` and the release agent's own
state and ledger. Every experiment ran on disposable `mfbench-*` containers on an
internal-only Docker network, removed afterwards. No production setting, backup,
retention rule, lock or gate changed. Figures are in the
[benchmark evidence](../evidence/replica-recovery-benchmark-2026-12-14.json); the
existing physical-backup proposal this builds on is
[Physical backups and PITR](../recovery.md#physical-backups-and-pitr).

## 1. Executive summary

- **The bottleneck is the logical restore rehearsal, not the dump.** A release whose
  migration needs `VERIFIED_RESTORE` held its backup gate for 61–108 minutes on
  13–14 December; the isolated `pg_restore` of a 71–73 GB uncompressed dump took 41–73 of
  those minutes. Releases also queue behind operation recovery points on the shared
  `release-backups` lock (about 22 minutes on 13 December, before their own backup).
- **A physical standby is feasible without restarting production.** PostgreSQL 18.6
  already runs with `wal_level=replica`, `max_wal_senders=10`,
  `max_replication_slots=10` and data checksums. A standby needs a replication role and
  one `pg_hba.conf` line (reload). The OrbStack VM has 4 vCPUs and 3 GiB of memory,
  which is the tightest resource.
- **Copy-on-write snapshots are viable, at file level.** Docker volumes are on btrfs.
  An online backup-API snapshot of the running standby with `cp --reflink` took
  7.2 s at 3.2 GB and booted as an isolated read-only
  server in 43.4 s. btrfs subvolume snapshots need privileged
  access to the VM and were not tested.
- **A local snapshot is not disaster recovery.** Standby, snapshots and production share
  one btrfs filesystem in one VM disk image on the Mac's internal SSD. Today's release
  points share the SSD too, but sit outside the VM image in an encrypted Restic
  repository. The design keeps an encrypted Restic copy of every accepted point.
- **Recommendation:** one standby container on the same host, online reflink snapshots
  of it before migrations, each copied as a physical archive into the existing
  internal-SSD Restic repository and booted in isolation before the migration may run.
  Projected `VERIFIED_RESTORE` gate: about 15–25 minutes instead of 61–108 (estimate
  from components measured at 3.2 GB). Run it in shadow mode beside the current gate first.
  PITR (WAL archiving from the standby) and incremental backups are later, optional
  steps. Independent disaster recovery still needs a second failure domain, which only
  the owner can provide.

## 2. Current backup and release architecture

| Component | Implementation | State on 14 December 2026 |
| --- | --- | --- |
| Operating database | Container `football-forecasting-postgres-1`, image `postgres:18.6-bookworm` (aarch64), one named volume `football-forecasting_postgres-data` at `/var/lib/postgresql` | 28.4 GB cluster (`football` 25.4 GB, three retained databases 3.0 GB); volume 30.0 GB; default tablespaces only; `system_identifier` `7679328148388241450` matches [operating-cluster.json](../../infrastructure/release/operating-cluster.json) |
| Storage | Docker volumes on btrfs `/dev/vdb1` (434 GB, 8% used) inside the OrbStack VM; the VM disk is a file on the internal APFS SSD (926 GiB, 422 GiB free) | OrbStack VM: 4 vCPU, 3 GiB memory; Mac: 8 CPUs, 16 GB |
| WAL | `wal_level=replica`, `max_wal_size=1GB`, `wal_compression=off`, `summarize_wal=off`, `archive_mode=off` | 277.0 GB generated in 22.0 days since 22 November (12.6 GB/day mean); [recovery.md](../recovery.md#bounded-archive-and-storage-guard-inactive) measured 15.1 GB/day and a 3.6 GB peak hour. No slots, no replicas, archiver never ran |
| Release points | `scripts/release_agent.py` `step_backup` → `ResticBackups.create`: `pg_dump -Fc -Z0` streamed into Restic on the internal SSD, checksum read-back or staged isolated `pg_restore` | Repository 20.0 GB, 21 points; protects against `DATABASE_CORRUPTION` and `OPERATIONAL_MISTAKE`, not `DISK_FAILURE` or `DEVICE_LOSS` |
| Copies | Same agent copies points to the enrolled NTC drive | NTC `DISCONNECTED`; copy `PENDING` |
| Operation points | `scripts/release_operation_worker.py` detached backup jobs | Same repository and lock; latest verified 13 December 21:28Z with restore `PASS` |
| Admin backups | `football.backup_jobs`, `backup_attempts`, `backup_events` (Go API) with a `MANUAL_BACKUP` sync run in the bulk lane; Restic to the NTC drive; checkpoints, heartbeat lease, retries at 1/5/15 minutes | Separate from release points; owner-selected 30-day schedule ([recovery.md](../recovery.md#manual-encrypted-external-backups)) |
| PITR | pgBackRest 2.60.0 proposal ([compose.pitr.yaml](../../infrastructure/pitr/compose.pitr.yaml), `scripts/pitr_*.py`, `make pitr-rehearsal`) | `INACTIVE`, [not approved](../recovery.md#pitr-activation-not-approved); needs a primary restart for `archive_mode=on` |

The backup gate depends on the release's migration classification
(`classify_backup_decision`):

| Requirement | Trigger | What blocks the release |
| --- | --- | --- |
| `NOT_REQUIRED` | No migration (73 of 108 releases since 22 November) | Nothing |
| `ROUTINE_PROTECTION` | Additive, compatible schema change | Reuses a verified point under 24 h old (13 releases), else a full `VERIFIED_CHECKSUM` point |
| `TARGETED_OR_REUSED` | Reversible data change on 1–10 named tables | Targeted dump, seconds (3 releases) |
| `VERIFIED_CHECKSUM` | Broad data change without restore effects | Full dump, upload, checksum read-back |
| `VERIFIED_RESTORE` | Destructive, irreversible, or data mutation with unanalysable scope (for example a `DO` block) | Full dump, upload, staged read-back and complete isolated restore (6 releases) |

Rehearsal, operation points, scheduled release points, retention and the PITR
maintainer all take the `release-backups` lock. A release that cannot take it raises
`Block("Waiting for an operation recovery point to finish.")` and retries each cycle.

## 3. Confirmed bottlenecks

Measured backup-gate phases from the release ledger (`backup_progress.completed`):

| Release | Method | Dump + upload | Stage/checksum | Restore rehearsal | Gate |
| --- | --- | --- | --- | --- | --- |
| `r20261212T085924` | `FULL_VERIFIED_CHECKSUM`, 66.4 GB | 1,161 s | 304 s | — | 24.5 min |
| `r20261213T113226` | `FULL_VERIFIED_RESTORE`, 70.6 GB | 1,339 s | 777 s | 4,384 s | 108.6 min |
| `r20261213T140117` | `FULL_VERIFIED_RESTORE`, 70.9 GB | 950 s | 295 s | 2,441 s | 61.5 min |
| `r20261213T233808` | `FULL_VERIFIED_RESTORE`, 72.5 GB | 1,868 s | 456 s | 2,690 s | 83.6 min |
| `r20261212T233335` | `TARGETED_TABLE_BACKUP`, 16 kB | 3 s | 3 s | — | 7 s |

1. **Restore rehearsal is 54–67% of a `VERIFIED_RESTORE` gate.** A logical restore
   reloads every row and rebuilds every index and constraint (`split_rows` alone took
   1,675–3,175 s for the JSON-checked `product_read_reports`).
2. **The logical dump is 2.5 times the physical cluster** (71 GB against 28.4 GB),
   because `-Z0` stores TOAST-compressed values expanded so Restic can deduplicate them.
3. **Lock contention.** Releases `c2d885d7`, `4e147b6c` and `ee207a8b` (merged
   23:15–23:37Z, 13 December) were assessed `VERIFIED_RESTORE` because migration line 130
   is a `DO` block, then waited from 23:21 to 23:43Z for an operation recovery point that
   took the lock at 22:55Z. `ee207a8b` began its own full backup at 23:43:46Z and
   started migrating at 01:07:21Z, 90 minutes after its merge. The disposable smoke tests
   for this investigation overlapped about 30 minutes of its dump and staging.
4. **No reuse across this gap.** Moderate reuse needs a point under 60 minutes old with
   identical applied migrations; the 20:28Z operation point was three hours old.

## 4. PostgreSQL and infrastructure capability

| Capability | Finding |
| --- | --- |
| Streaming replication | Supported now: `wal_level=replica`, 10 senders, 10 slots, `hot_standby=on`. Needs a `REPLICATION` role (superuser to create) and a `pg_hba.conf` entry (reload, no restart) |
| `pg_rewind` for failback | Possible: data checksums are on (`wal_log_hints` is not needed) |
| WAL summaries / incremental backup | PostgreSQL 18 supports `pg_basebackup --incremental` and `pg_combinebackup`; `summarize_wal` is a reload-time setting, off today |
| Archive from a standby | `archive_mode=always` on the standby archives received WAL without restarting the primary |
| Snapshot technology | btrfs (CoW) under Docker volumes. Reflink copies work unprivileged inside a container. Subvolume snapshots need `CAP_SYS_ADMIN` in the VM: not tested, not proposed. APFS snapshots do not apply: the cluster lives inside the VM image file. No LVM, ZFS or cloud block storage |
| Independent failure domain | None always attached. NTC drive is monthly and disconnected; S3 is dormant ([recovery.md](../recovery.md#s3-destination-optional-off)); no second host |

## 5. Replica architecture

Benchmark: a disposable primary at pgbench scale 200 (3.2 GB) under a
throttled write load (33.4 MB of WAL a minute, 3.2 times production's daily
mean of 10.5 MB a minute and 0.56 times its measured peak hour).

| Measurement | Result |
| --- | --- |
| Initial copy (`pg_basebackup -X stream -R -C -S`) | 43.1 s (74 MB/s); projected for 28.4 GB: 6.4 min at that rate; the existing rehearsal tool caps reads from production at 100 MB/s (at least 4.7 min) |
| Replay lag under load | median 0.009 s, max 0.070 s; median 31,784 bytes behind |
| Standby resources under load | about 50% of one vCPU and 146 MiB (primary 67% and 147 MiB) |
| Standby stopped 60 s | slot retained 221 MB on the primary; caught up 41.7 s after start |
| Identity | standby `system_identifier` equals the primary's; `pg_is_in_recovery()` true |

Asynchronous replication is the right mode: synchronous replication would make every
production commit wait for the standby, and the standby protects recovery points, not
committed transactions. A physical slot keeps WAL on the primary while the standby is
down; set `max_slot_wal_keep_size` (reload) so a dead standby cannot fill the disk: the
slot is then invalidated and the standby is rebuilt with `pg_basebackup`. At 15.1 GB a
day, a 16 GB limit covers about a day of standby outage.

**Placement.** Production and standby in the same VM share CPU, memory, the btrfs
filesystem, the VM image and the SSD. A separate storage device or host would add an
independent copy but no such device is always attached. The same-host standby is the
minimum: it makes fast recovery points, not disaster recovery. Memory is the constraint:
production used about 760 MB of the VM's 3 GiB during the release dump; a standby with
128 MB `shared_buffers` used 146 MiB in the benchmark. Raising the OrbStack
allocation to 4–6 GiB (of 16 GB) is an owner decision.

**Split brain.** The standby is read-only while `standby.signal` exists. It publishes no
port and joins only the compose network; no tooling calls `pg_promote()` or removes the
signal file. Promotion is a manual runbook step that first stops the old primary
container. Because physical copies keep the same `system_identifier`, identity checks
compare it and also the container name, volume and timeline. Every clone runs with
`--network none`, reusing `isolation_problems` from
[pitr_restore.py](../../scripts/pitr_restore.py).

## 6. Copy-on-write recovery snapshots

| Method | Standby | Time | Result |
| --- | --- | --- | --- |
| Stop, reflink copy, start | stopped 0.5 s | copy 1.3 s; 25.7 s with restart | No measurable filesystem growth for a 3.2 GB copy (smoke test: 0.55 MB for 119 MB): shared extents |
| Online: `pg_backup_start`, reflink copy, `pg_backup_stop` | kept replaying | 7.2 s | consistent with `backup_label`; WAL from the standby's archive |
| Isolated boot of the online snapshot | `--network none`, hot standby from the archive only | 43.4 s to read queries | 20,000,000 rows, same `system_identifier`, in recovery |

Answers to the questions in the brief:

1. Reflink copies are copy-on-write per file: they share extents until either side
   writes.
2. The online method needs no stop of the standby and none of the primary. On a
   standby `pg_backup_start` cannot force a checkpoint: it waits for the next
   restartpoint, which follows the primary's next checkpoint (`checkpoint_timeout`
   300 s). A snapshot can therefore take up to about five minutes unless the release
   agent first issues `CHECKPOINT` on the primary (superuser or the `pg_checkpoint`
   role). Shadow mode measures both.
3. A reflink copy is not atomic across files. Consistency comes from PostgreSQL's
   backup API plus the WAL between start and stop, exactly as for any file-level base
   backup. The cluster has one volume and no extra tablespaces, so one copy covers it.
4. No coordinated multi-volume snapshot is needed today; a future tablespace would
   need one.
5. The snapshot is independent of later standby changes (CoW), but shares its
   filesystem: a btrfs error, VM image loss, `docker volume prune` or OrbStack reset
   removes both.
6. Deletion protection is procedural only (labels, an owner-only catalogue entry and a
   retention guard that never removes the newest verified point). The copy into Restic
   is what protects against deleting the local snapshot.
7. Creation takes seconds; restore is starting a server on a further reflink copy.
8. Each snapshot grows by the blocks later changed: up to 19.4 GB a day at the measured
   churn. Keep at most the newest verified and one candidate snapshot.
9. Snapshots are ordinary files and survive container, VM and host restarts.
10. Yes: the benchmark booted each snapshot in an isolated container. A verifier must
    pause replay at the snapshot's stop LSN before running checks: at 3.2 GB,
    `pg_amcheck` on a verifier still replaying archived WAL was cancelled by a recovery
    conflict (it passed at the 0.1 GB smoke scale). This is not evidence of corruption,
    and `pg_amcheck` at scale remains unmeasured.

Snapshotting production directly is possible with the same backup API but would place
the copy, CPU work and I/O on the production server; snapshotting the standby keeps
production writes untouched.

## 7. Continuous WAL archiving and PITR

Streaming replication is not PITR: a deletion replays to the standby within a second.
PITR needs a base backup plus every WAL segment since it. The benchmark archived WAL
from the standby (`archive_mode=always`) and recovered an online standby snapshot to a
named restore point created before a `DELETE` on the primary: 200 of 200 deleted rows present, primary at 0 in
27.2 s. This is a route to PITR that needs no restart of production; the
existing pgBackRest proposal needs one.

| Item | Value |
| --- | --- |
| WAL generated | 12.6 GB/day mean over 22 days; 15.1 GB/day recent; 3.6 GB peak hour |
| Seven-day window, zstd ratio 2.35 | about 45 GB of WAL plus fulls; existing ceiling 128 GB ([recovery.md](../recovery.md#bounded-archive-and-storage-guard-inactive)) |
| Gap detection | pgBackRest `verify` misses whole missing segments; `pitr_storage` checks continuity itself |
| Timelines | Each promotion or PITR restore starts a new timeline; archives keep `.history` files; a restore names its timeline |
| Retention | Only the guarded `pitr_storage expire`; never removes WAL needed by a retained base |
| Independence | Same SSD unless moved to a second repository (`repo2`) |

Open question: pgBackRest's support for `archive-push` from a standby with
`archive_mode=always` was not tested; the benchmark used a plain copy command. Prove it
before choosing pgBackRest for this route.

## 8. Incremental physical backups

The first incremental attempt from the standby failed with PostgreSQL's
`manifest requires WAL from final timeline 1 ... but this backup starts at` error: a
standby can start an incremental backup only after a restartpoint newer than the full
backup's end, so it needs a primary checkpoint in between. After one, PostgreSQL 18.6
took the incremental backup: full
3,203 MB in 54.8 s, incremental 20.7 MB in
19.5 s after 90 s of rate-limited writes and a primary checkpoint; `pg_combinebackup`
with `--clone` (reflinks) took 1.6 s, and `pg_verifybackup` passed. On production 19.4 of
28.9 GB of data files changed within one day (13 December), so a daily incremental
would save about a third. Restic already deduplicates repeated physical copies at chunk
level, so incrementals add a second chain to manage for little gain. Not recommended now.

## 9. Architecture comparison

| Option | Pre-migration wait | Independent of the VM image | Point in time | New moving parts | Production restart |
| --- | --- | --- | --- | --- | --- |
| A. Current logical dump, Restic, logical restore | 61–108 min (`VERIFIED_RESTORE`), 25 min (`VERIFIED_CHECKSUM`) | Yes (APFS) | No | None | No |
| B. Standby plus local reflink snapshot only | seconds | **No** | No | Standby | No |
| B+. Standby, snapshot, physical Restic copy, isolated boot | est. 15–25 min | Yes (APFS) | No | Standby, snapshot catalogue | No |
| C. Standby plus WAL archive (PITR) | as B+ | Yes if archived outside the VM | Yes, within the window | Archive, monitor, expiry | No (from standby) |
| D. Incremental physical backups | below B+ only by deduplication Restic already does | As B+ | No | Backup chain | No |
| E. B+ then C | as B+ | Yes | Yes | All of the above | No |

## 10. Recommendation

Adopt **B+ now, consider C after**. It reuses the Restic repository, catalogue,
`release-backups` lock, isolation checks, ledger and Admin → Releases. It changes no
policy until shadow evidence supports an owner decision. Skip D. Keep the logical dump:
it remains the only format that survives a PostgreSQL major upgrade and rebuilds every
index and constraint, so it still detects logical corruption a physical copy carries
forward. Move it from the critical path to an asynchronous follow-up that the next
release cannot overtake.

```mermaid
flowchart LR
  subgraph Mac["Mac internal SSD (one failure domain)"]
    subgraph VM["OrbStack VM, btrfs volume filesystem"]
      P[(Production primary)]
      S[(Physical standby, read-only)]
      SN[[Reflink recovery snapshots]]
      W[(WAL archive, option C)]
      V[Isolated verifier, no network]
      P -- "async streaming, slot" --> S
      S -- "backup API + cp --reflink" --> SN
      S -. "archive_mode=always" .-> W
      SN --> V
    end
    R[(Encrypted Restic repository, APFS)]
    RA[Release agent step_backup]
    SN -- "tar stream, deduplicated" --> R
    W -. "repo copy" .-> R
    RA -- "1 check replay LSN" --> S
    RA -- "2 snapshot" --> SN
    RA -- "3 copy + read back" --> R
    RA -- "4 boot + checks" --> V
    RA -- "5 migrate" --> P
  end
  N[(NTC drive, monthly, often disconnected)]
  X[(Second failure domain: owner decision)]
  R -. "existing copy job" .-> N
  R -. "future" .-> X
```

## 11. Release-agent and backup-worker integration

No second worker or queue: the snapshot is a new capture method behind
`ResticBackups.create`, under the same lock and catalogue.

1. `ASSESS` is unchanged. At the start of the gate `step_backup` records
   `target_lsn = pg_current_wal_lsn()` on the primary; as with today's dump, writes after
   the point are not in it.
2. Wait (bounded, recorded) until the standby's `pg_last_wal_replay_lsn() >= target_lsn`.
   Lag beyond the limit, a missing slot, or a different `system_identifier` falls back to
   the current method.
3. Take the online reflink snapshot; record its LSN, timeline and catalogue entry as
   `UNVERIFIED`.
4. Copy it into Restic as a physical point (`scope: CLUSTER_PHYSICAL`), read it back by
   checksum, restore it to a fresh volume and boot it with `--network none`, recovery
   paused at the snapshot's stop LSN (`recovery_target_lsn`, `recovery_target_action=pause`). Check
   `pg_is_in_recovery`, the Goose ledger, table count, `pg_amcheck` on catalogues and
   the migration's target tables, and that replay reached `target_lsn`.
5. Only then mark the point `VERIFIED` and pass the gate. A failed step leaves the
   previous verified point untouched and falls back to the current method.
6. The logical dump and its rehearsal run afterwards as an operation-style job; their
   failure raises an alert and blocks the next migration release, not the deployed one.

Shadow mode first: run steps 2–4 after the existing gate passes, record
`backup_decision.snapshot` like `backup_decision.pitr`, and decide only on the evidence.

### Proposed policy (owner approval required)

| Release | Accepted recovery point |
| --- | --- |
| Code only | None (unchanged) |
| Additive, compatible schema | Verified point under 24 h (unchanged) or a new verified snapshot point |
| Targeted reversible data change | Targeted dump (unchanged) |
| Broad data mutation | Verified snapshot point: Restic copy read back and booted in isolation |
| Destructive or irreversible | As above, plus `pg_amcheck` with `--heapallindexed` on the target tables, and a logical rehearsal that is current for the deployed schema |
| Owner-designated high risk | As above, plus an NTC (or second-domain) copy verified before the migration |

A replica's existence or a submitted snapshot request never passes a gate.

## 12. Failure and recovery matrix

| Event | Behaviour |
| --- | --- |
| Primary fails | Recover from the newest verified point; standby may be promoted only by the manual runbook after the old primary is stopped |
| Standby fails or lags beyond limit | Gate falls back to the current logical method; alert; rebuild with `pg_basebackup` |
| Replication connection lost | Slot retains WAL up to `max_slot_wal_keep_size`; then slot invalidated, rebuild |
| WAL archive gap (option C) | `pitr_storage` continuity check fails; PITR claim withdrawn; snapshot gate unaffected |
| Full storage | Existing 85% guard refuses new snapshots and backups; never deletes the newest verified point |
| Snapshot interrupted | Catalogue entry stays `UNVERIFIED`; its directory is removed on the next cycle; gate falls back |
| Snapshot restore fails | Point rejected; gate falls back; evidence retained |
| Restic transfer fails or data corrupt | Point not verified; Restic `check --read-data` in maintenance as today |
| Verification fails | Point marked `FAILED`; never replaces the last verified point |
| Host restart or container recreation | Snapshots persist; unfinished entries are cleaned and retried idempotently by release ID |
| Accidental deletion or bad migration | Restore the pre-migration point; with option C, recover to a time before the deletion |
| Promotion and failback | New timeline; old primary rejoined with `pg_rewind` or rebuilt; never both writable |
| Divergent timelines | Restores name their timeline; archive keeps history files |
| Deployment interrupted after the point | Existing forward-recovery rules; the point stays protected |
| Recovery interrupted | Restore target is a fresh volume; restart from the verified point |

## 13. Measured baseline and projected improvement

| Step | Current (production, measured) | Proposed (benchmark at 3.2 GB; 28.4 GB is a linear estimate) |
| --- | --- | --- |
| Wait for standby replay | — | under 0.1 s lag (measured) |
| Create recovery point | 950–1,868 s dump and upload | 7.2 s online snapshot (measured); up to about 5 min if waiting for a restartpoint |
| Durable copy into Restic | (included above) | 72 s first, 104 s repeat (measured) → 11–16 min (estimate) |
| Read-back | 295–777 s | restore from Restic verifies every chunk: 19.6 s → 3 min (estimate) |
| Isolated restore and verification | 2,441–4,384 s logical restore | boot as read-only standby 39–43 s (measured; depends on WAL to replay), plus ledger and `pg_amcheck` checks after pausing replay (not yet measured at scale) |
| **Gate** | **61–108 min** | **about 15–25 min (estimate)** |

The Restic copy dominates. The benchmark streamed a tar file, so each copy reread every
byte; backing up the snapshot directory itself would let Restic skip unchanged files and
may shorten repeat copies. That is untested.

Limits: the benchmark database is 3.2 GB of pgbench tables, not MatchForge's
schema; production's own release backup was running beforehand and its PostgreSQL showed
about 500% CPU in `docker stats` (the VM has four vCPUs), so the disposable timings
were taken after that gate closed to avoid slowing it. The small database caches better
than 28 GB would. Projections scale linearly by bytes. Only a shadow-mode run on the operating
standby measures the real gate.

Cost: no new spending. About 30 GB for the standby, up to about 40 GB for two retained
snapshots at a day's churn, up to about 7 GB per full physical copy in Restic (zstd ratio 4.1 measured on operating
data files) and less after deduplication, and
roughly 200–400 MB of VM memory.

## 14. Implementation plan

Independent PRs; 1 and 3 can run concurrently.

| PR | Scope | Acceptance |
| --- | --- | --- |
| 1. Standby and replication monitoring | Compose service (inactive by default), replication role migration, `pg_hba` entry, slot with `max_slot_wal_keep_size`, lag and identity status in Admin → Releases | Disposable integration test builds, lags, disconnects and rebuilds a standby; production untouched until owner activation |
| 2. Snapshot recovery point (shadow) | Online reflink snapshot, physical Restic point, isolated boot verifier with ledger and `pg_amcheck`, catalogue states, cleanup | Integration test on a disposable cluster; shadow records on releases; existing gate unchanged |
| 3. Asynchronous logical rehearsal | Move the logical dump and rehearsal after the gate as an operation-style job that blocks the next migration release on failure | Unit tests for ordering and blocking; no change to which points exist |
| 4. Gate switch | Use the snapshot point for `VERIFIED_CHECKSUM` and `VERIFIED_RESTORE` after the owner decision | Shadow evidence from at least ten migration releases and one full restore drill |
| 5. PITR from the standby (optional) | Archive from the standby into the existing pgBackRest design or a plain archive; reuse `pitr_storage` | Seven-day window proven on the operating standby; restore drill |

## 15. Risks and owner decisions

Decisions needed before any activation:

1. Run a standby in the OrbStack VM and raise its memory from 3 GiB to 4–6 GiB.
2. Create the replication role and `pg_hba` entry (no restart) and set
   `max_slot_wal_keep_size` (reload).
3. Accept the policy table in section 11, after shadow evidence.
4. Whether to provide a second failure domain (an always-attached drive, a second host,
   or the dormant S3 destination). Without it, a Mac SSD loss still loses everything
   except the monthly NTC copy.
5. Whether to pursue PITR from the standby instead of the restart-based pgBackRest plan.

Residual risks: shared failure domain; a physical copy carries forward physical
corruption that checksums and `pg_amcheck` do not catch; a misconfigured standby could
be promoted by hand; reflink snapshots depend on btrfs inside OrbStack, which an
OrbStack change could alter; existing RPO and RTO objectives are unchanged.

**Answer.** Replica-backed recovery is worth implementing as B+: a same-host standby
with online reflink snapshots, copied into Restic and booted in isolation. It costs no
money, about 70 GB of disk and some VM memory. It should cut a `VERIFIED_RESTORE` gate
from 61–108 minutes to about 15–25 (estimate; shadow mode will measure it). Every
release point still has an encrypted Restic copy outside the VM image, still verified
before the migration runs. Protection against losing the Mac remains the monthly NTC
copy until the owner provides a second failure domain.
