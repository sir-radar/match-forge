# Worktree storage cleanup, 17 November 2026

Dated record. The owner asked, in the Claude Code session, for a fresh verified
encrypted backup before any deletion, removal of three verified safe worktrees,
an archived and verified copy of the two large worktrees before their removal, and
an audit of the rest without deletion. Evidence:
[storage-cleanup-2026-11-17.json](../evidence/storage-cleanup-2026-11-17.json).

## Backup before deletion

- Governed-scope backup `929132e4`, captured 07:56 UTC and verified 09:56 UTC on
  the enrolled NTC repository. The isolated database and file restore passed
  (`PASS_GOVERNED_SCOPE`, 133,337 files, 159 approved exclusions, 0 unavailable).
- The Admin page could not reach the API from the in-app browser (cross-origin
  request to `127.0.0.1:8080` failed), so the run used
  `scripts.manual_backup run --governed` with the configured inventory. It is the
  same capture, read-back and restore path; it does not add a history row in Admin.

### Six registered files restored

The first preflight failed closed: six registered files were missing. The
[13 November cleanup](local-storage-cleanup-2026-11-13.md) deleted
`.local/remediation/matchforge-architecture-v2/phase-22`, `phase-26` and
`phase-33`, which held them. That record states every location of backup
`02376823` was still present; for these six files it was not. They were restored
from `02376823` to their registered paths and match their registered SHA-256. No
existing file was overwritten.

## Deleted

| Worktree | Size | Head | How it was protected |
| --- | ---: | --- | --- |
| `.claude/worktrees/storage-lifecycle` | 0.67 GB | `76762afd` (PR 220, merged) | Clean, in `origin/main`, branch kept |
| `.local/worktrees/worktree-per-task` | 0.08 GB | `6110b5f5` (PR 298, merged) | Clean, in `origin/main`, branch kept |
| `.claude/worktrees/resolution-center-redesign-0a961f` | 16.24 GB | `25e847a4` (detached) | Archive `b8eb2102`, 144,922 files restored and matched |
| `.claude/worktrees/identity-mapping-evidence-529dd9` | 15.57 GB | `19adb403` (detached) | Archive `df8f386b`, 144,983 files restored and matched |

32.5 GB of allocated space was deleted. Each removal rechecked, at the moment of
removal, that the worktree was clean, its head was in `origin/main` and no process
had a working directory inside it. The two large worktrees were also checked for
any file changed after their manifest.

The archives are Restic snapshots tagged `matchforge-worktree-archive-2026-11-17`.
They hold the whole worktree, including ignored files such as the 11.5 GB data-root
copy (about 16,400 files in each copy differed from the operating data root),
`.local/identity-mapping` and `.env`. They exclude rebuildable caches: `.venv`,
`web/node_modules`, `target`, `web/.next`, `.tools`, the Python tool caches and
`.local/{uv,go,go-mod,golangci-lint}-cache`. Each archive was restored into a
temporary directory and its SHA-256 manifest matched the original exactly.
To recover one, restore its snapshot and run `git worktree add` at its head.

Not deleted: `score-integrity` became active during the task, and
`p06-release-record` had already been removed by another process.

## Disk measurement

Host free space read 269.5 GB before the first removal and 268.9 GB after the last.
Other sessions wrote to the same volume throughout, and this backup's restore drill
had left a 20 GB root, so that reading does not isolate the cleanup. No APFS local
snapshots were present.

Under AGENTS.md "Clean up temporary dumps and backups", the drill root
(`.local/storage-cleanup/2026-11-17/restore-drill`) was then deleted; its result is
recorded above and snapshot `929132e4` holds the backup. Free space rose from
265.7 GB to 285.6 GB with that deletion.

## Checks after cleanup

`git fsck --no-dangling` passed; no worktree is missing or prunable; both removed
heads are in `origin/main`. API `/healthz` returned `ok` and `/readyz` `ready`; the
web app and Admin storage page returned 200.

## Second batch: twelve archived worktrees

The owner then approved archiving and removing the twelve clean worktrees whose head
is in `origin/main`, whose PR is merged (or, for `p06-01`, whose head is in main) and
which had been idle for 12 hours or more: `p06-admin-ssr-cache-markets`,
`p04-event-delivery`, `forecast-interpretation`, `p05-live-sync-settlement`,
`global-identity-recovery`, `result-recovery`, `p03-operating-rollout`,
`p06-02-market-standings`, `pitchapi-live`, `identity-admissions`, `p06-01` and the
Codex worktree `external-prediction-settlement`.

Each was archived the same way, restored into a temporary directory with an exact
SHA-256 manifest match, rechecked and removed. Their branches are kept. 27.5 GB of
allocated space was deleted, and host free space rose from 283.0 GB to 300.3 GB.
The archives hold 55,334 non-cache files (2.8 GB); the rest was rebuildable caches.

The first scripted run archived and verified all twelve but removed none: with
`pipefail`, `grep -v` exits 1 when no file has changed, and `set -e` then stopped
the script. Removal ran afterwards against the verified archives with the same
rechecks. `p06-01` has two identical archive snapshots because a diagnostic rerun
archived it again.

After this batch `git fsck` passed, 25 worktrees remain registered with none
missing, API `/healthz` and `/readyz` passed, and the web app returned 200.

## Proposed, not deleted

- Database `football_restore_test_3d5804190c6e4a4087f25e8f84802938` (12 GB, no
  connections). This backup did not create it; confirm its owner first.

Not candidates: `p03-backend-synchronization` and `p03-requeue-fix` have
uncommitted changes; `release-recovery-readiness` and the open-PR worktrees for
PRs 277, 278, 281, 282 and 283 have commits on no remote branch; the rest were
used in the last 12 hours or back open work.
