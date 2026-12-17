"""Unattended merge-to-release agent for the local operating environment.

A merge into main is the authorization to release that commit. Each cycle
records every merged commit, waits for its required CI checks, then builds,
backs up, migrates, deploys and verifies the newest validated commit. Automated
gates decide whether each step may run; a missing guarantee blocks only the
step that needs it and never marks it successful.

Run ``cycle`` from a supervisor (launchd ``StartInterval``). Only one cycle can
hold the agent lock, and every step is idempotent so an interrupted release
resumes after a host restart.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any, Protocol
from urllib.parse import urlencode

from scripts import maintenance_budget, pitr_archive
from scripts import release_operations as operations
from scripts.actions_attempt import actions_budget_refusal
from scripts.backup_destination import BackupError, Restic
from scripts.cluster_identity import operating_identifier
from scripts.pr_assessment import REPOSITORY
from scripts.pr_ci_window import Verification
from scripts.pr_policy import GitTree
from scripts.release_backup_store import (
    COPY_OVERDUE_INTERVAL_MINUTES,
    LOCAL_DOES_NOT_PROTECT_AGAINST,
    LOCAL_PROTECTS_AGAINST,
    StorePolicy,
    capacity_problem,
    copy_retry_delay,
    directory_bytes,
    location_problem,
    restic_error_line,
    retention_plan,
    volume_identity,
)
from scripts.release_environment import (
    CONTRACT_PATH,
    ContractError,
    build_environment,
    fingerprint,
    load_contract,
    validate,
)
from scripts.release_impact import analyze_impact
from scripts.release_physical import (
    FORMAT as PHYSICAL_FORMAT,
)
from scripts.release_physical import (
    PhysicalPoints,
    require_isolated_clone,
    verify_physical_copy,
)
from scripts.release_risk import SHA, classify, merge_review, migration_blobs

# Seconds a release waits in one cycle for a running operation step to yield.
FENCE_WAIT_SECONDS = 50
ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 3
DEPLOYMENT_PAUSE = "deployment-paused.json"
EXEMPTION_DIR = "undeclared-exemptions"
EXEMPTABLE_DECLARATION_CODES = {
    "MISSING_OPERATION_DECLARATION",
    "INVALID_OPERATION_DECLARATION",
}
BACKUP_CAPTURE_TIMEOUT_SECONDS = 3600
HISTORY_LIMIT = 100
# Release directories beyond the protected set: keep this many newest, and never
# remove one younger than the minimum age (#1241).
RELEASE_DIR_KEEP = 10
RELEASE_DIR_MIN_AGE = timedelta(days=2)
# Pruning yields to deployment: it stops after this long in one cycle, or as soon
# as a merge newer than the fetched branch head is waiting, and resumes next idle
# cycle. One directory can take minutes under memory pressure (#1244).
RELEASE_DIR_PRUNE_BUDGET = timedelta(minutes=3)
RELEASE_DIR_MERGE_CHECK_SECONDS = 20.0
WAL_SAMPLE_SECONDS = 900
WAL_SAMPLE_LIMIT = 96
APPLIED_ONLY_PATH = "infrastructure/release/applied-only-migrations.json"
STEPS = ("CI", "PREPARE", "ASSESS", "BACKUP", "MIGRATE", "DEPLOY", "VERIFY")
STEP_STATE = {
    "CI": "CI_PENDING",
    "PREPARE": "PREPARING",
    "ASSESS": "ASSESSING",
    "BACKUP": "BACKING_UP",
    "MIGRATE": "MIGRATING",
    "DEPLOY": "DEPLOYING",
    "VERIFY": "VERIFYING",
}
TERMINAL = {"SUCCEEDED", "FAILED", "ROLLED_BACK", "SUPERSEDED"}
# Shared release build caches under RELEASES_ROOT/.cache (scripts/toolchain.sh).
BUILD_CACHES = {
    "uv": "uv-cache",
    "go-build": "go-cache",
    "go-modules": "go-mod-cache",
    "cargo-target": "cargo-target",
    # Persistent Next.js build directory: its dependencies and compiler caches.
    "next-build": "web-build",
}
BUILD_CACHE_REQUEST = "requests/build-cache-prune.json"
# Pull requests whose merge runs in a verified release. Storage cleanup reads it
# (go/api/internal/storage/released.go) to remove their worktrees and dumps.
RELEASED_PULLS = "released-pulls.json"
RELEASED_PULLS_LIMIT = 500
BUILD_CACHE_SAMPLE_SECONDS = 600
RETRY_TOKEN = re.compile(r"[0-9a-f]{32}")
GATES = ("ci", "backup", "migration", "service", "recovery")
RESTORE_EFFECTS = {"DATA_MUTATION", "DESTRUCTIVE"}
STAGE_BUDGETS_SECONDS = {
    "CI": 30,
    "PREPARE": 300,
    "ASSESS": 15,
    "BACKUP": 300,
    "MIGRATE": 300,
    "DEPLOY": 60,
    "VERIFY": 60,
}
DEFAULT_MODERATE_BACKUP_REUSE_MINUTES = 60
DEFAULT_HIGH_RISK_BACKUP_REUSE_MINUTES = 30
# The rehearsal server is thrown away after one restore, so it is tuned for a
# bulk load (PostgreSQL manual, "Populating a Database" and "Non-Durable
# Settings"): no fsync or full-page images, minimal WAL and few checkpoints.
# Memory settings stay at their defaults: a measured 256 MB
# maintenance_work_mem slowed the staged rehearsal. What it proves is unchanged:
# pg_restore --exit-on-error must load every object of the verified archive,
# and the table count and Goose ledger must match the operating database.
REHEARSAL_SERVER_SETTINGS = tuple(
    argument
    for setting in (
        "fsync=off",
        "synchronous_commit=off",
        "full_page_writes=off",
        "wal_level=minimal",
        "max_wal_senders=0",
        "archive_mode=off",
        "max_wal_size=4GB",
        "checkpoint_timeout=1h",
        "autovacuum=off",
    )
    for argument in ("-c", setting)
)
# pg_restore loads one table on one connection. This table's CHECK constraints parse
# every row's JSON several times, so it alone held a four-job restore for about 25 of
# 49 minutes (12 December 2026). The staged rehearsal divides its rows over the same
# number of jobs; every row and every constraint is still loaded and checked.
SPLIT_RESTORE_TABLE = "product_read_reports"
# $1 archive, $2 list naming only that table, $3 user, $4 database, $5 jobs. The shell
# reads up to the COPY statement; ``split`` deals the rows that follow to one COPY each.
# Any failing part fails the pipeline, and so does a row count that differs from the
# archive's; the rehearsal then starts again serially.
SPLIT_RESTORE_SCRIPT = r"""
set -euo pipefail
export PGUSER="$3" PGDATABASE="$4" PGCLIENTENCODING=UTF8 PGOPTIONS="-c search_path=" COPY_SQL=
pg_restore --data-only --no-owner --no-acl --use-list="$2" --file=- "$1" | {
    while IFS= read -r COPY_SQL; do
        case "$COPY_SQL" in "COPY football."*) break ;; esac
    done
    [ -n "$COPY_SQL" ] || { echo "The archive holds no rows for the split table." >&2; exit 1; }
    awk '$0 == "\\." { ended = 1 } !ended { print; rows++ }
         END { printf "%d\n", rows > "/tmp/split.sent" }' |
        split --number="r/$5" \
            --filter='psql --no-psqlrc --set=ON_ERROR_STOP=1 --command="$COPY_SQL"' - |
        awk '/^COPY / { rows += $2 } END { printf "%d\n", rows }' > /tmp/split.loaded
}
cmp /tmp/split.sent /tmp/split.loaded >&2
"""
# Parallel index builds use dynamic shared memory; Docker's default is 64 MB.
REHEARSAL_SHM = "1g"
# WAL the rehearsal server may keep between checkpoints (max_wal_size).
REHEARSAL_WAL_BYTES = 4 * 1024**3


class Retry(Exception):
    """A transient failure; the step runs again after a backoff, up to a limit."""


class ParallelRestoreFailed(Retry):
    """The staged archive needs one retry with a fresh, serial restore."""


class Block(Exception):
    """A missing prerequisite; the step is re-evaluated every cycle, never skipped."""


class ExemptableBlock(Block):
    """A missing or invalid operation declaration that an owner can exempt in Admin."""

    def __init__(self, message: str, *, code: str, merge_sha: str, pull_request: int) -> None:
        super().__init__(message)
        self.code = code
        self.merge_sha = merge_sha
        self.pull_request = pull_request


class Fail(Exception):
    """A permanent failure for this commit; a newer merge can supersede it."""


class CIWait(Exception):  # noqa: N818 - a control signal, not an error
    """CI or merge identity could not be verified before deployment."""


class Reselect(Exception):  # noqa: N818 - a control signal, not an error
    def __init__(self, target: dict[str, Any]) -> None:
        super().__init__()
        self.target = target


class EnvironmentBlock(Block):
    """Required configuration is missing or malformed. Nothing has changed: the
    previous release keeps serving and the check runs again every cycle."""


class Rebuild(Exception):  # noqa: N818 - a control signal, not an error
    """Build-time configuration changed before migrating; build the release again."""


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def owner_only(path: Path) -> Path:
    info = path.lstat()
    if (
        not path.is_absolute()
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError(f"{path} must be an absolute, owner-only regular file.")
    return path


def write_private(path: Path, value: Any) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def resource_lock(directory: Path, resource: str) -> Iterator[bool]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    owner_path = directory / f"{resource}.lock.owner.json"
    with (directory / f"{resource}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        with contextlib.suppress(OSError):
            write_private(
                owner_path,
                {"pid": os.getpid(), "acquired_at": iso(utcnow()), "resource": resource},
            )
        try:
            yield True
        finally:
            with contextlib.suppress(OSError):
                owner_path.unlink(missing_ok=True)
            fcntl.flock(handle, fcntl.LOCK_UN)


def read_lock_owner(directory: Path, resource: str) -> dict[str, Any] | None:
    owner_path = directory / f"{resource}.lock.owner.json"
    if not owner_path.exists():
        return None
    try:
        data = json.loads(owner_path.read_text())
        pid = int(data["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    alive = True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        alive = False
    except PermissionError:
        alive = True
    return {
        "lock_name": resource,
        "holder_pid": pid,
        "holder_alive": alive,
        "acquired_at": data.get("acquired_at"),
    }


def remove_tree(path: Path) -> None:
    """Delete a tree, including Go's read-only module cache files."""

    def writable(function: Callable[..., Any], name: str, _: Any) -> None:
        os.chmod(name, stat.S_IRWXU)
        parent = os.path.dirname(name)
        os.chmod(parent, stat.S_IRWXU)
        function(name)

    for directory, _, _ in os.walk(path):
        os.chmod(directory, stat.S_IRWXU)
    shutil.rmtree(path, onexc=writable)


def point_symlink(link: Path, target: Path) -> None:
    temporary = link.with_name(f".{link.name}.{os.getpid()}.tmp")
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()
    temporary.symlink_to(target, target_is_directory=True)
    os.replace(temporary, link)


def load_environment(path: Path) -> dict[str, str]:
    """Read the trusted owner-only runtime file the services also source."""
    owner_only(path)
    output = subprocess.run(
        ["/bin/sh", "-c", 'set -a; . "$1"; set +a; env -0', "sh", str(path)],
        capture_output=True,
        check=True,
        timeout=15,
        env={"PATH": "/usr/bin:/bin"},
    ).stdout
    values = dict(item.split("=", 1) for item in output.decode().split("\0") if "=" in item)
    return {key: value for key, value in values.items() if key not in {"PATH", "PWD", "SHLVL", "_"}}


@dataclass(frozen=True)
class Config:
    repository: str
    remote_url: str
    workspace: Path
    releases_root: Path
    runtime_env: Path
    services: dict[str, dict[str, Any]]
    required_checks: tuple[str, ...] = ()
    branch: str = "main"
    verify_timeout_seconds: int = 240
    drain_timeout_seconds: int = 300
    max_attempts: int = 3
    retry_seconds: int = 300
    restore_reserve_bytes: int = 20 * 1024**3
    # Parallel restore workers for rehearsals; 1 keeps the serial streamed restore.
    restore_jobs: int = 4
    # Migrations are rehearsed on the verified restore of each release point before any
    # writer stops. A release whose rehearsed migrations fail, or take longer than the
    # budget after the safety factor (the rehearsal server runs bulk-load settings), is
    # blocked with the API serving. The live run is capped by a server-side timeout.
    migration_budget_seconds: int = 300
    migration_rehearsal_factor: float = 2.0
    migration_statement_timeout_seconds: int = 900
    # A migration statement waits at most this long for a lock, so it can never queue
    # behind a long reader (a pg_dump holds every table) while blocking all later
    # queries. Goose runs each file in one transaction, so a timeout rolls the file back.
    migration_lock_timeout_seconds: int = 10
    # pg_control_system().system_identifier of the operating cluster, pinned in
    # infrastructure/release/operating-cluster.json. Every migration and backup
    # connection must reach it; unset, migrations and backups are blocked.
    database_system_identifier: str | None = None
    backup_destinations: tuple[dict[str, Any], ...] = ()
    backup_role_env: Path | None = None
    protected_paths: tuple[Path, ...] = ()
    # The point-in-time archive (scripts/pitr_archive.py); inactive unless enabled here.
    pitr: dict[str, Any] | None = None
    backup_schedule_hours: int = 24
    # Once the oldest point missing from a copy destination is this old, busy
    # cycles copy the newest pending point (at most hourly) instead of waiting
    # for an idle cycle that a steady stream of merges may never leave.
    copy_overdue_hours: int = 6
    restore_rehearsal_days: int = 7
    integrity_check_days: int = 7
    ci_window: Path | None = None
    moderate_backup_reuse_minutes: int = DEFAULT_MODERATE_BACKUP_REUSE_MINUTES
    high_risk_backup_reuse_minutes: int = DEFAULT_HIGH_RISK_BACKUP_REUSE_MINUTES

    @property
    def state_dir(self) -> Path:
        return self.workspace / ".local" / "release-agent"

    @classmethod
    def load(cls, path: Path) -> Config:
        value = json.loads(owner_only(path).read_text())
        config = cls(
            repository=value["repository"],
            remote_url=value["remote_url"],
            workspace=Path(value["workspace"]),
            releases_root=Path(value["releases_root"]),
            runtime_env=Path(value["runtime_env"]),
            services=value["services"],
            required_checks=tuple(value.get("required_checks", ())),
            branch=value.get("branch", "main"),
            verify_timeout_seconds=int(value.get("verify_timeout_seconds", 240)),
            drain_timeout_seconds=int(value.get("drain_timeout_seconds", 300)),
            max_attempts=int(value.get("max_attempts", 3)),
            retry_seconds=int(value.get("retry_seconds", 300)),
            restore_reserve_bytes=int(value.get("restore_reserve_bytes", 20 * 1024**3)),
            restore_jobs=max(1, int(value.get("restore_jobs", 4))),
            backup_destinations=tuple(value.get("backup_destinations", ())),
            backup_role_env=Path(value["backup_role_env"])
            if value.get("backup_role_env")
            else None,
            protected_paths=tuple(Path(p) for p in value.get("protected_paths", ())),
            pitr=value.get("pitr"),
            backup_schedule_hours=int(value.get("backup_schedule_hours", 24)),
            copy_overdue_hours=max(1, int(value.get("copy_overdue_hours", 6))),
            restore_rehearsal_days=int(value.get("restore_rehearsal_days", 7)),
            integrity_check_days=int(value.get("integrity_check_days", 7)),
            ci_window=Path(value["ci_window"]) if value.get("ci_window") else None,
            migration_lock_timeout_seconds=max(
                1, int(value.get("migration_lock_timeout_seconds", 10))
            ),
            database_system_identifier=operating_identifier(),
            moderate_backup_reuse_minutes=max(
                0,
                int(
                    value.get(
                        "moderate_backup_reuse_minutes", DEFAULT_MODERATE_BACKUP_REUSE_MINUTES
                    )
                ),
            ),
            high_risk_backup_reuse_minutes=max(
                0,
                int(
                    value.get(
                        "high_risk_backup_reuse_minutes", DEFAULT_HIGH_RISK_BACKUP_REUSE_MINUTES
                    )
                ),
            ),
        )
        paths = (
            config.workspace,
            config.releases_root,
            config.runtime_env,
            *config.protected_paths,
            *((config.backup_role_env,) if config.backup_role_env else ()),
            *((config.ci_window,) if config.ci_window else ()),
        )
        if not all(p.is_absolute() for p in paths) or set(config.services) != {"api", "web"}:
            raise ValueError("Configure absolute paths and exactly the api and web services.")
        if any(re.search(r"\s", str(p)) for p in (config.workspace, config.releases_root)):
            # make build passes these paths to the Go and web builds unquoted.
            raise ValueError("The workspace and releases root must not contain whitespace.")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", config.repository):
            raise ValueError("repository must be OWNER/NAME.")
        return config


# ---------------------------------------------------------------------------
# Adapters. Each talks to one external system so tests can replace it.


@dataclass(frozen=True)
class CIResult:
    status: str
    detail: str
    run_id: int | None = None
    attempt: int | None = None
    local: Verification | None = None


# Issue #448: the owner's manual GitHub merge authorizes release; CI is advisory.
OWNER_MERGE = "OWNER_MANUAL_MERGE"
OWNER_MERGE_POLICY = f"{OWNER_MERGE} issue-448/v1"


def ci_source(record: dict[str, Any]) -> str:
    local = (record.get("ci_workflow") or {}).get("local")
    if not local:
        return "GITHUB_ACTIONS"
    if str(local.get("policy", "")).startswith(f"{OWNER_MERGE} "):
        return "owner_manual_merge"
    return "nonblocking_owner_window" if local.get("policy") else "LOCAL"


def ci_policy(record: dict[str, Any]) -> dict[str, Any]:
    """Issue #410: name the signed policy, merge tree and expiry instead of a CI result."""
    local = (record.get("ci_workflow") or {}).get("local") or {}
    if not local.get("policy"):
        return {}
    if str(local["policy"]).startswith(f"{OWNER_MERGE} "):
        return {
            "ci_policy": local["policy"],
            "merged_at": local["checked_at"],
            "tree": local["tree"],
        }
    return {
        "ci_policy": local["policy"],
        "ci_policy_until": local["checked_at"],
        "tree": local["tree"],
    }


class GitHub(Protocol):
    def checks(self, sha: str) -> CIResult: ...
    def pull_request(self, sha: str) -> dict[str, Any] | None: ...


class GitHubCLI:
    """Read the main-branch CI workflow with the operator's gh authentication."""

    def __init__(self, repository: str, required: tuple[str, ...], branch: str = "main") -> None:
        self.repository = repository
        self.required = required or ("Deterministic checks",)
        self.branch = branch
        self.passed_attempts: dict[tuple[str, int, int], CIResult] = {}
        self._agent_tasks_cache: list[dict[str, Any]] | None = None

    attempts = 3
    timeout_seconds = 15

    def api(self, path: str) -> Any:
        # A cycle makes several calls and gives up on the first failure, so
        # one dropped connection would otherwise discard the whole cycle.
        # Retrying each call lets a flaky link still finish a cycle.
        error: Exception | None = None
        for _ in range(self.attempts):
            try:
                result = subprocess.run(
                    ["gh", "api", "-H", "Accept: application/vnd.github+json", path],
                    capture_output=True,
                    check=True,
                    text=True,
                    timeout=self.timeout_seconds,
                )
            except (OSError, subprocess.SubprocessError) as failure:
                error = failure
                continue
            try:
                return json.loads(result.stdout)
            except ValueError as failure:
                error = failure
        raise Retry("GitHub is unavailable; CI status will be checked again.") from error

    def checks(self, sha: str) -> CIResult:
        base = f"repos/{self.repository}/actions"
        query = urlencode(
            {"head_sha": sha, "branch": self.branch, "event": "push", "per_page": 100}
        )
        runs = self.api(f"{base}/workflows/ci.yml/runs?{query}")
        latest = max(
            (r for r in runs["workflow_runs"] if self.matches_run(r, sha)),
            key=lambda r: r["run_number"],
            default=None,
        )
        if latest is None:
            latest = self.recovery_run(sha, base)
        if latest is None:
            return CIResult("PENDING", "Waiting for the CI workflow on the merged commit.")
        return self.check_run(sha, base, latest)

    def check_run(self, sha: str, base: str, latest: dict[str, Any]) -> CIResult:
        run_id, attempt = latest["id"], latest["run_attempt"]
        if latest["status"] != "completed":
            return CIResult(
                "PENDING", "The latest CI workflow attempt is still running.", run_id, attempt
            )
        identity = (sha, run_id, attempt)
        if identity in self.passed_attempts:
            return self.passed_attempts[identity]
        path = f"{base}/runs/{run_id}"
        jobs = self.api(f"{path}/attempts/{attempt}/jobs?per_page=100")
        exact = [j for j in jobs["jobs"] if j.get("head_sha") == sha and j.get("run_id") == run_id]
        status, detail = check_outcome(exact, self.required)
        # A rerun can start between the run lookup and the jobs lookup.
        current = self.api(path)
        if not self.matches_run(current, sha, latest["event"]) or (
            current["run_attempt"],
            current["status"],
        ) != (
            attempt,
            "completed",
        ):
            return CIResult(
                "PENDING",
                "CI changed while checking results. Checking again next cycle.",
                run_id,
                current["run_attempt"],
            )
        if status != "SUCCESS" and actions_budget_refusal(
            exact,
            lambda job_id: self.api(
                f"repos/{self.repository}/check-runs/{job_id}/annotations?per_page=100"
            ),
        ):
            return CIResult(
                "PENDING", "CI_BUDGET_BLOCKED: GitHub Actions refused to start.", run_id, attempt
            )
        if status == "PENDING" and latest.get("conclusion") in {
            "failure",
            "cancelled",
            "timed_out",
            "startup_failure",
            "action_required",
        }:
            return CIResult(
                "FAILURE",
                f"CI workflow concluded {latest['conclusion']}. {detail}",
                run_id,
                attempt,
            )
        result = CIResult(status, detail, run_id, attempt)
        if status == "SUCCESS":
            # The completed attempt's jobs are immutable. Each lookup still
            # asks GitHub for the latest run and sees a rerun or replacement.
            self.passed_attempts[identity] = result
        return result

    def recovery_run(self, sha: str, base: str) -> dict[str, Any] | None:
        # A commit merged while hosted CI was off has no push run; an operator can
        # dispatch the same workflow on ci-recovery/<sha> once Actions are back.
        if self.repository != REPOSITORY or self.branch != "main":
            return None
        event = "workflow_dispatch"
        query = urlencode(
            {"head_sha": sha, "branch": f"ci-recovery/{sha}", "event": event, "per_page": 100}
        )
        runs = self.api(f"{base}/workflows/ci.yml/runs?{query}")["workflow_runs"]
        return max(
            (run for run in runs if self.matches_run(run, sha, event)),
            key=lambda run: run["run_number"],
            default=None,
        )

    def matches_run(self, run: dict[str, Any], sha: str, event: str = "push") -> bool:
        branch = self.branch if event == "push" else f"ci-recovery/{sha}"
        return (run.get("head_sha"), run.get("head_branch"), run.get("event")) == (
            sha,
            branch,
            event,
        )

    def pull_request(self, sha: str) -> dict[str, Any] | None:
        pulls = self.api(f"repos/{self.repository}/commits/{sha}/pulls")
        for pull in pulls:
            if (
                pull.get("merged_at")
                and pull.get("merge_commit_sha") == sha
                and pull.get("base", {}).get("ref") == self.branch
            ):
                head = pull["head"]
                result: dict[str, Any] = {
                    "number": pull["number"],
                    "merged_at": pull["merged_at"],
                    "url": pull["html_url"],
                    "head_ref": head["ref"],
                    "head_sha": head["sha"],
                }
                if title := pull.get("title"):
                    result["title"] = title
                if body := pull.get("body"):
                    result["body"] = body
                if labels := sorted(
                    label["name"]
                    for label in (pull.get("labels") or ())
                    if isinstance(label, dict) and label.get("name")
                ):
                    result["labels"] = labels
                return result
        return None

    def agent_task_registrations(self) -> list[dict[str, Any]]:
        """Read open/recent agent-task registrations; missing metadata never blocks."""
        if self._agent_tasks_cache is not None:
            return self._agent_tasks_cache
        from scripts import agent_tasks

        try:
            issues = self.api(
                f"repos/{self.repository}/issues?labels=agent-task&state=all&per_page=100"
            )
        except (Retry, OSError, ValueError, KeyError, TypeError):
            return []
        registrations: list[dict[str, Any]] = []
        for issue in issues if isinstance(issues, list) else ():
            if not isinstance(issue, dict):
                continue
            parsed = agent_tasks.parse(issue.get("body"))
            if parsed is not None:
                registrations.append(parsed | {"issue_number": issue.get("number")})
        self._agent_tasks_cache = registrations
        return registrations


def check_outcome(runs: list[dict[str, Any]], required: tuple[str, ...]) -> tuple[str, str]:
    """Summarize the latest run of each check; required names must all succeed."""
    latest: dict[str, dict[str, Any]] = {}
    for run in runs:
        name = run["name"]
        if name not in latest or run["id"] > latest[name]["id"]:
            latest[name] = run
    names = required or tuple(latest)
    if not names:
        return "PENDING", "No CI checks have been reported for this commit yet."
    missing = [name for name in names if name not in latest]
    if missing:
        return "PENDING", f"Waiting for required check {missing[0]!r}."
    unfinished = [name for name in names if latest[name]["status"] != "completed"]
    if unfinished:
        return "PENDING", f"Required check {unfinished[0]!r} is still running."
    failed = [
        name
        for name in names
        if latest[name]["conclusion"]
        not in ({"success"} if required else {"success", "skipped", "neutral"})
    ]
    if failed:
        return (
            "FAILURE",
            f"Required check {failed[0]!r} concluded {latest[failed[0]]['conclusion']}.",
        )
    return "SUCCESS", f"{len(names)} required check(s) passed."


class Git:
    """A bare mirror of the remote; release copies are fetched from it."""

    def __init__(self, mirror: Path, remote_url: str, branch: str) -> None:
        self.mirror, self.remote_url, self.branch = mirror, remote_url, branch

    def run(self, *args: str, timeout: int = 120) -> str:
        return subprocess.check_output(
            ["git", "--git-dir", str(self.mirror), *args],
            text=True,
            timeout=timeout,
            stderr=subprocess.PIPE,
            env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"},
        ).strip()

    def fetch(self) -> None:
        try:
            if not self.mirror.exists():
                subprocess.run(
                    ["git", "clone", "--bare", "--quiet", self.remote_url, str(self.mirror)],
                    check=True,
                    timeout=900,
                    capture_output=True,
                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                )
            self.run(
                "fetch",
                "--quiet",
                "--prune",
                self.remote_url,
                f"+refs/heads/{self.branch}:refs/heads/{self.branch}",
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise Retry("The Git remote is unreachable; merges will be fetched again.") from error

    def new_merge_waiting(self) -> bool:
        """Whether the remote branch head differs from the fetched one.

        An unreachable remote or a missing mirror reports no waiting merge, so a
        network fault never stops maintenance; the next fetch decides.
        """
        return maintenance_budget.merge_waiting(self.mirror, self.remote_url, self.branch)

    def merged_since(self, base: str) -> list[str]:
        """First-parent commits on the branch after ``base``, oldest first."""
        head = self.run("rev-parse", f"refs/heads/{self.branch}")
        try:
            self.run("merge-base", "--is-ancestor", base, head)
        except subprocess.CalledProcessError as error:
            raise Block("The running release is not an ancestor of the branch head.") from error
        commits = self.run("rev-list", "--first-parent", "--reverse", f"{base}..{head}")
        ordered = commits.split()
        if ordered and self.run("rev-parse", f"{ordered[0]}^1") != base:
            raise Block("The running release is outside the first-parent history of the branch.")
        return ordered

    def on_branch(self, sha: str) -> bool:
        head = self.run("rev-parse", f"refs/heads/{self.branch}")
        return sha in self.run("rev-list", "--first-parent", head).split()

    def show(self, sha: str, path: str) -> str | None:
        try:
            return self.run("show", f"{sha}:{path}")
        except subprocess.CalledProcessError:
            return None


class Builder(Protocol):
    def prepare(self, sha: str, log: Path, build_env: dict[str, str]) -> Path: ...


class ScriptBuilder:
    def __init__(self, config: Config, mirror: Path) -> None:
        self.config, self.mirror = config, mirror

    def prepare(
        self,
        sha: str,
        log: Path,
        build_env: dict[str, str],
        *,
        reuse_release: Path | None = None,
        affected_components: str | None = None,
    ) -> Path:
        # Compile exactly the validated build variables into the web bundle;
        # nothing inherited from the agent's own environment.
        inherited = {k: v for k, v in os.environ.items() if not k.startswith("NEXT_PUBLIC_")}
        extra_env: dict[str, str] = {}
        if reuse_release is not None:
            extra_env["MATCHFORGE_REUSE_RELEASE"] = str(reuse_release)
        if affected_components is not None:
            extra_env["MATCHFORGE_AFFECTED_COMPONENTS"] = affected_components
        with (
            log.open("ab") as output,
            subprocess.Popen(
                [
                    str(ROOT / "scripts/prepare_release.sh"),
                    sha,
                    str(self.config.releases_root),
                    str(self.config.workspace),
                ],
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={
                    **inherited,
                    **build_env,
                    **extra_env,
                    "MATCHFORGE_RELEASE_SOURCE": str(self.mirror),
                    "MATCHFORGE_RELEASE_TOOLS": str(self.config.workspace / ".tools"),
                    # A change to the build variables starts the web build cold.
                    "MATCHFORGE_BUILD_FINGERPRINT": fingerprint(build_env),
                },
            ) as process,
        ):
            try:
                status = process.wait(timeout=3600)
            except BaseException as error:
                # A timed-out or interrupted shell may still own Go or Next.js
                # workers. Stop the whole build before releasing the agent lock.
                kill_process_group(process)
                if isinstance(error, subprocess.TimeoutExpired):
                    raise Retry(f"Build timed out after one hour; see {log.name}.") from error
                raise
        if status != 0:
            raise Retry(f"Build failed with exit status {status}; see {log.name}.")
        return self.config.releases_root / sha


def object_problem_message(problems: list[str]) -> str:
    """Name the first problems and the read-only command that lists the rest."""
    more = f" (and {len(problems) - 3} more)" if len(problems) > 3 else ""
    return (
        f"Database objects are outside the governed ownership: {'; '.join(problems[:3])}{more}."
        " Run python -m scripts.v3_roles objects-check --operating; see docs/architecture.md,"
        " V3 database roles."
    )


class IncompleteTargets(Exception):
    """The tables a migration can change cannot all be named, so a targeted backup is unsafe."""


# One archive entry: "3462; 0 16385 TABLE DATA football competitions matchforge".
TABLE_DATA = re.compile(r"^\d+; \d+ \d+ TABLE DATA (\S+) (\S+) ", re.MULTILINE)


# A targeted rehearsal restores at most the targeted tables; this bounds each step.
REHEARSAL_TIMEOUT = 3 * 3600
SNAPSHOT_COUNT_TIMEOUT = 3600
# Sequences owned by (serial) or attached to (identity) the targeted tables.
OWNED_SEQUENCES = """
SELECT 'sequence|' || sn.nspname || '.' || s.relname || '|' || tn.nspname || '.' || t.relname
    || '|' || a.attname
FROM pg_depend d
JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
JOIN pg_namespace sn ON sn.oid = s.relnamespace
JOIN pg_class t ON t.oid = d.refobjid
JOIN pg_namespace tn ON tn.oid = t.relnamespace
JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
    AND d.deptype IN ('a', 'i') AND tn.nspname || '.' || t.relname = ANY(%(tables)s)
ORDER BY 1;
"""
# Foreign keys whose both sides were restored.
TARGETED_FOREIGN_KEYS = """
SELECT n.nspname || '.' || c.relname || '|' || k.conname || '|' || pg_get_constraintdef(k.oid)
FROM pg_constraint k
JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_class f ON f.oid = k.confrelid JOIN pg_namespace fn ON fn.oid = f.relnamespace
WHERE k.contype = 'f' AND n.nspname || '.' || c.relname = ANY(%(tables)s)
    AND fn.nspname || '.' || f.relname = ANY(%(tables)s)
ORDER BY 1;
"""
# Views and materialized views that read the restored tables, directly or through
# other views, innermost first.
TARGETED_VIEWS = """
WITH RECURSIVE base(oid) AS (
    SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname || '.' || c.relname = ANY(%(tables)s)
), dependent(oid, depth) AS (
    SELECT r.ev_class, 1 FROM pg_rewrite r
    JOIN pg_depend d ON d.objid = r.oid AND d.classid = 'pg_rewrite'::regclass
        AND d.refclassid = 'pg_class'::regclass
    WHERE d.refobjid IN (SELECT oid FROM base) AND r.ev_class NOT IN (SELECT oid FROM base)
    UNION
    SELECT r.ev_class, dependent.depth + 1 FROM pg_rewrite r
    JOIN pg_depend d ON d.objid = r.oid AND d.classid = 'pg_rewrite'::regclass
        AND d.refclassid = 'pg_class'::regclass
    JOIN dependent ON d.refobjid = dependent.oid
    WHERE r.ev_class <> dependent.oid AND dependent.depth < 20
)
SELECT c.relkind::text || '|' || n.nspname || '.' || c.relname
FROM dependent JOIN pg_class c ON c.oid = dependent.oid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('v', 'm')
GROUP BY c.relkind, n.nspname, c.relname
ORDER BY max(dependent.depth), 1;
"""


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def quote_table(name: str) -> str:
    schema, _, table = name.partition(".")
    return f"{quote_ident(schema)}.{quote_ident(table)}"


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def sql_array(values: Iterable[str]) -> str:
    return "ARRAY[" + ",".join(sql_literal(v) for v in values) + "]::text[]"


def snapshot_script(tables: list[str]) -> str:
    """psql input that exports a snapshot and reads every fact the rehearsal checks in it."""
    counts = "".join(
        f"SELECT 'rows|' || {sql_literal(t)} || '|' || count(*) FROM {quote_table(t)};\n"
        for t in tables
    )
    return (
        "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
        "SET LOCAL statement_timeout = 0;\n"
        "SELECT 'snapshot|' || pg_export_snapshot();\n"
        + counts
        + OWNED_SEQUENCES.replace("%(tables)s", sql_array(tables))
        + "SELECT 'end';\n"
    )


def parse_snapshot(lines: list[str], tables: list[str]) -> dict[str, Any]:
    facts: dict[str, Any] = {"snapshot": "", "rows": {}, "sequences": []}
    for line in lines:
        kind, _, rest = line.partition("|")
        if kind == "snapshot":
            facts["snapshot"] = rest
        elif kind == "rows":
            table, _, count = rest.rpartition("|")
            facts["rows"][table] = int(count)
        elif kind == "sequence":
            sequence, table, column = rest.split("|", 2)
            facts["sequences"].append((sequence, table, column))
    if not re.fullmatch(r"[0-9A-F]+-[0-9A-F]+-[0-9]+", facts["snapshot"]):
        raise Retry("The operating database did not export a snapshot.")
    if missing := sorted(set(tables) - set(facts["rows"])):
        raise Retry(f"Rows of {', '.join(missing)} were not counted in the snapshot.")
    return facts


def missing_table_data(listing: str, expected: Iterable[str]) -> list[str]:
    """Tables in ``expected`` whose rows ``pg_restore --list`` does not show."""
    stored = {f"{schema}.{table}" for schema, table in TABLE_DATA.findall(listing)}
    return sorted(set(expected) - stored)


class Database(Protocol):
    def applied(self) -> list[int]: ...
    def busy(self) -> bool: ...
    def migrate(self, release: Path) -> None: ...
    def reconcile_grants(self, release: Path) -> dict[str, Any]: ...
    def object_problems(self, release: Path | None = None) -> list[str]: ...
    def observe(self) -> dict[str, Any]: ...
    def backup_tables(self, tables: list[str]) -> list[str]: ...
    def lock_holders(self, tables: list[str] | None) -> list[str]: ...
    def system_identifiers(self) -> dict[str, str]: ...


def with_statement_timeout(url: str, seconds: int, lock_seconds: int = 0) -> str:
    """Add a server-side statement_timeout, and lock_timeout when given, to a connection."""
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    params = conninfo_to_dict(url)
    options = str(params.get("options") or "").strip()
    setting = f"-c statement_timeout={int(seconds) * 1000}"
    if lock_seconds > 0:
        setting += f" -c lock_timeout={int(lock_seconds) * 1000}"
    params["options"] = f"{options} {setting}".strip()
    return make_conninfo("", **params)


def goose_up_sql(text: str) -> str:
    """The Up section of a Goose migration, as psql runs it."""
    up = text.split("-- +goose Down", 1)[0]
    if "-- +goose NO TRANSACTION" in up:
        raise ValueError("NO TRANSACTION migrations cannot be rehearsed in one transaction.")
    return up


# "changed" follows ON DELETE/UPDATE CASCADE and SET NULL/DEFAULT from the given tables to any
# depth. The result adds one step of foreign key relatives, so the archive restores on its own.
BACKUP_TABLES = """
WITH RECURSIVE changed(oid) AS (
    SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname || '.' || c.relname = ANY(%(tables)s)
    UNION
    SELECT k.conrelid FROM pg_constraint k JOIN changed ON k.confrelid = changed.oid
    WHERE k.contype = 'f' AND (k.confdeltype IN ('c', 'n', 'd') OR k.confupdtype IN ('c', 'n', 'd'))
), related(oid) AS (
    SELECT oid FROM changed
    UNION SELECT k.conrelid FROM pg_constraint k JOIN changed ON k.confrelid = changed.oid
        WHERE k.contype = 'f'
    UNION SELECT k.confrelid FROM pg_constraint k JOIN changed ON k.conrelid = changed.oid
        WHERE k.contype = 'f'
)
SELECT n.nspname || '.' || c.relname AS name,
    c.relkind = 'r' AND NOT c.relispartition
        AND NOT EXISTS (SELECT FROM pg_inherits i WHERE c.oid IN (i.inhparent, i.inhrelid))
        AS plain,
    EXISTS (SELECT FROM changed WHERE changed.oid = c.oid) AS changed,
    EXISTS (SELECT FROM pg_rewrite r WHERE r.ev_class = c.oid) AS rules,
    c.oid AS oid
FROM related JOIN pg_class c ON c.oid = related.oid JOIN pg_namespace n ON n.oid = c.relnamespace
"""
# Functions that run when rows of the given tables change: user triggers, and the
# functions their column defaults and CHECK constraints call.
CHANGE_FUNCTIONS = """
SELECT t.tgfoid AS oid FROM pg_trigger t WHERE t.tgrelid = ANY(%(oids)s) AND NOT t.tgisinternal
UNION
SELECT d.refobjid FROM pg_depend d JOIN pg_attrdef a ON a.oid = d.objid
WHERE d.classid = 'pg_attrdef'::regclass AND d.refclassid = 'pg_proc'::regclass
    AND a.adrelid = ANY(%(oids)s)
UNION
SELECT d.refobjid FROM pg_depend d JOIN pg_constraint k ON k.oid = d.objid
WHERE d.classid = 'pg_constraint'::regclass AND d.refclassid = 'pg_proc'::regclass
    AND k.conrelid = ANY(%(oids)s)
"""
# Every function outside the system schemas, and whether an extension ships it.
PROJECT_FUNCTIONS = """
SELECT p.oid, n.nspname AS schema, p.proname AS name, l.lanname AS language,
    COALESCE(pg_get_function_sqlbody(p.oid), p.prosrc, '') AS source, p.proconfig AS config,
    EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
            AND d.objid = p.oid AND d.deptype = 'e') AS extension
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
JOIN pg_language l ON l.oid = p.prolang
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_(toast|temp)'
"""
RELATIONS = """
SELECT n.nspname AS schema, c.relname AS name FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
    AND n.nspname NOT IN ('information_schema') AND n.nspname !~ '^pg_(toast|temp)'
"""
# Sessions a migration's locks would queue behind: any lock on a target table (any table
# when the targets are unknown), and transactions left idle for over %(idle)s seconds.
LOCK_HOLDERS = """
SELECT DISTINCT a.pid, a.application_name, a.state,
    EXTRACT(EPOCH FROM clock_timestamp() - a.xact_start) AS age_seconds,
    n.nspname || '.' || c.relname AS relation, l.mode
FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
JOIN pg_class c ON c.oid = l.relation JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE l.locktype = 'relation' AND l.granted AND a.pid <> pg_backend_pid()
    AND a.datname = current_database() AND a.backend_type = 'client backend'
    AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
    AND (%(any_table)s OR n.nspname || '.' || c.relname = ANY(%(tables)s))
UNION
SELECT a.pid, a.application_name, a.state,
    EXTRACT(EPOCH FROM clock_timestamp() - a.xact_start), NULL, NULL
FROM pg_stat_activity a
WHERE a.pid <> pg_backend_pid() AND a.datname = current_database()
    AND a.backend_type = 'client backend' AND a.state LIKE 'idle in transaction%%'
    AND a.state_change < clock_timestamp() - make_interval(secs => %(idle)s)
ORDER BY 1
"""
IDLE_TRANSACTION_SECONDS = 30
# Application names of dumps. Stopping the API never ends one, so a release does not
# pause the API to wait for it.
DUMP_APPLICATIONS = ("pg_dump", "matchforge-release-backup")
# Rounds of "triggers write more tables" before the closure is declared unknown.
MAX_TRIGGER_ROUNDS = 20


class PostgresDatabase:
    """Read-only observations plus Goose for the migrations a release carries."""

    def __init__(
        self,
        environment: dict[str, str],
        tools: Path,
        statement_timeout_seconds: int = 900,
        lock_timeout_seconds: int = 10,
    ) -> None:
        self.environment, self.tools = environment, tools
        self.statement_timeout_seconds = statement_timeout_seconds
        self.lock_timeout_seconds = lock_timeout_seconds

    def connect(self) -> Any:
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(
            self.environment.get("MATCHFORGE_RELEASE_READ_DATABASE_URL")
            or self.environment["DATABASE_URL"],
            row_factory=dict_row,
            connect_timeout=5,
            options="-c default_transaction_read_only=on -c statement_timeout=15000",
            application_name="matchforge-release-agent",
        )

    def applied(self) -> list[int]:
        from scripts.foundation_release import QUERIES

        with self.connect() as conn:
            rows = conn.execute(QUERIES["migrations"]).fetchall()
        return [row["version_id"] for row in rows if row["version_id"] != 0]

    def busy(self) -> bool:
        from scripts.release_preflight import BLOCKING_WORK

        with self.connect() as conn:
            row = conn.execute(BLOCKING_WORK).fetchone()
        return row is None or bool(row["busy"])

    def migrate(self, release: Path) -> None:
        try:
            subprocess.run(
                [
                    str(self.tools / "bin/goose"),
                    "-dir",
                    str(release / "infrastructure/migrations"),
                    "postgres",
                    # V3 role split: the migrate role owns schema changes when configured.
                    # The server cancels a runaway statement itself, so a slow migration
                    # rolls back instead of holding locks after the client gives up.
                    with_statement_timeout(
                        self.environment.get("MATCHFORGE_MIGRATION_DATABASE_URL")
                        or self.environment["DATABASE_URL"],
                        self.statement_timeout_seconds,
                        self.lock_timeout_seconds,
                    ),
                    "up",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=3600,
            )
        except subprocess.CalledProcessError as error:
            output = error.stderr or error.stdout or ""
            detail = output.strip().splitlines()
            if "lock timeout" in output:
                raise Fail(
                    f"Migration stopped after waiting {self.lock_timeout_seconds} s for a lock;"
                    " Goose rolled that file back. Earlier files of this release stay applied."
                    " Find the session holding the lock before retrying."
                ) from error
            raise Fail(
                "Migration failed: " + (detail[-1][:300] if detail else "no output")
            ) from error
        except (OSError, subprocess.SubprocessError) as error:
            raise Fail("Migration command could not complete.") from error

    def reconcile_grants(self, release: Path) -> dict[str, Any]:
        """Re-derive runtime table write grants from the release's ownership matrix.

        Only with the V3 role split (a migration URL): the migrate role belongs to the
        owner, so it can grant on owner objects. Returns the drift it repaired.
        """
        url = self.environment.get("MATCHFORGE_MIGRATION_DATABASE_URL")
        if not url:
            return {}
        import psycopg

        from scripts.v3_roles import load_matrix, reconcile_write_grants

        try:
            matrix = load_matrix(release / "config/v3-ownership-matrix.json")
            with psycopg.connect(
                url,
                autocommit=True,
                connect_timeout=5,
                options="-c lock_timeout=5000 -c statement_timeout=60000",
                application_name="matchforge-release-agent-grants",
            ) as conn:
                return reconcile_write_grants(conn, matrix, "")
        except (OSError, ValueError, psycopg.Error) as error:
            raise Fail(f"Runtime grant reconciliation failed: {str(error)[:300]}") from error

    def object_problems(self, release: Path | None = None) -> list[str]:
        """Objects without the governed owner, reads or matrix entry. Read-only.

        With ``release``, also the tables its migrations create but its matrix omits.
        """
        if not self.environment.get("MATCHFORGE_MIGRATION_DATABASE_URL"):
            return []
        import psycopg

        from scripts import v3_roles

        try:
            matrix = v3_roles.load_matrix((release or ROOT) / v3_roles.MATRIX_FILE)
            with psycopg.connect(
                self.environment.get("MATCHFORGE_RELEASE_READ_DATABASE_URL")
                or self.environment["DATABASE_URL"],
                connect_timeout=5,
                options="-c default_transaction_read_only=on -c statement_timeout=15000",
                application_name="matchforge-release-agent-objects",
            ) as conn:
                problems = v3_roles.object_drift(conn, matrix, "").problems()
        except (OSError, ValueError, psycopg.Error) as error:
            raise Retry(f"Could not check object ownership: {str(error)[:300]}") from error
        if release is not None:
            problems += [
                f"football.{table} is missing from {v3_roles.MATRIX_FILE}"
                for table in v3_roles.undeclared_tables(release, matrix)
            ]
        return list(dict.fromkeys(problems))

    def observe(self) -> dict[str, Any]:
        with self.connect() as conn:
            wal = conn.execute(
                "SELECT pg_current_wal_lsn() - '0/0'::pg_lsn AS lsn_bytes,"
                " current_setting('archive_mode') AS archive_mode,"
                " archived_count, failed_count, last_failed_time"
                " FROM pg_stat_archiver"
            ).fetchone()
            size = conn.execute(
                "SELECT pg_database_size(current_database()) AS bytes,"
                " (SELECT count(*) FROM pg_tables WHERE schemaname='football') AS tables"
            ).fetchone()
            governed = conn.execute(
                "SELECT summary->>'snapshot_id' AS snapshot_id, summary->>'scope' AS scope,"
                " summary->>'captured_at' AS captured_at, summary->>'verified_at' AS verified_at,"
                " (summary->>'excluded_dependencies')::int AS excluded_dependencies"
                " FROM football.product_sync_runs WHERE sync_type='MANUAL_BACKUP'"
                " AND status='SUCCEEDED' AND summary->>'verified'='true'"
                " ORDER BY finished_at DESC LIMIT 1"
            ).fetchone()
        return {
            "wal": {
                "lsn_bytes": int(wal["lsn_bytes"]),
                "archive_mode": wal["archive_mode"],
                "archived_count": wal["archived_count"],
                "failed_count": wal["failed_count"],
                "last_failed_at": iso(wal["last_failed_time"]) if wal["last_failed_time"] else None,
            },
            "database_bytes": int(size["bytes"]),
            "football_tables": int(size["tables"]),
            "governed_point": dict(governed) if governed else None,
        }

    def lock_holders(self, tables: list[str] | None) -> list[str]:
        """Other sessions a migration on ``tables`` would queue behind. Read-only.

        A session holding any lock on a target table, and any session idle in a
        transaction for over IDLE_TRANSACTION_SECONDS. ``None`` means the targets could
        not all be named, so a lock on any table counts. PostgreSQL hides other roles'
        sessions from the read role, so this uses the migration connection and blocks
        when that one cannot see them either.
        """
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(
            with_statement_timeout(
                self.environment.get("MATCHFORGE_MIGRATION_DATABASE_URL")
                or self.environment["DATABASE_URL"],
                15,
            ),
            row_factory=dict_row,
            connect_timeout=5,
            application_name="matchforge-release-agent-locks",
        ) as conn:
            conn.read_only = True
            seen = conn.execute(
                "SELECT pg_has_role(current_user, 'pg_read_all_stats', 'USAGE') AS visible"
            ).fetchone()
            if seen is None or not seen["visible"]:
                raise Block(
                    "The migration login cannot see other sessions (pg_read_all_stats), so the"
                    " locks a migration would wait for are unknown."
                )
            rows = conn.execute(
                LOCK_HOLDERS,
                {
                    "tables": tables or [],
                    "any_table": tables is None,
                    "idle": IDLE_TRANSACTION_SECONDS,
                },
            ).fetchall()
        return [
            f"pid {row['pid']} ({row['application_name'] or 'unnamed'}, {row['state']},"
            f" transaction {int(row['age_seconds'] or 0)} s)"
            + (f" holds {row['mode']} on {row['relation']}" if row["relation"] else "")
            for row in rows
        ]

    def system_identifiers(self) -> dict[str, str]:
        """The cluster each operating connection reaches, by connection role. Read-only."""
        import psycopg

        from scripts.cluster_identity import IDENTITY_SQL

        urls = {
            "read": self.environment.get("MATCHFORGE_RELEASE_READ_DATABASE_URL")
            or self.environment["DATABASE_URL"],
            "migration": self.environment.get("MATCHFORGE_MIGRATION_DATABASE_URL")
            or self.environment["DATABASE_URL"],
        }
        found: dict[str, str] = {}
        for role, url in urls.items():
            try:
                with psycopg.connect(
                    url,
                    connect_timeout=5,
                    options="-c default_transaction_read_only=on -c statement_timeout=15000",
                    application_name="matchforge-release-agent-identity",
                ) as conn:
                    row = conn.execute(IDENTITY_SQL).fetchone()
            except psycopg.Error as error:
                raise Retry(
                    f"Could not read the {role} connection's cluster identity: {str(error)[:200]}"
                ) from error
            found[role] = str(row[0]) if row else ""
        return found

    def backup_tables(self, tables: list[str]) -> list[str]:
        """Return ``tables``, every table their writes can reach, and their FK relatives.

        Writes are followed through foreign key actions, user triggers, and the functions
        triggers, column defaults and CHECK constraints call (``scripts.trigger_closure``),
        until no new table appears. Raises ``IncompleteTargets`` when a write could reach a
        table this cannot name: an unknown table, a rule, dynamic SQL, an unreadable function
        body, a partitioned or inherited table, or a closure that does not settle.
        """
        import psycopg

        try:
            with self.connect() as conn:
                return self._backup_closure(conn, tables)
        except psycopg.Error as error:
            raise IncompleteTargets(
                f"Could not read the tables this migration affects: {str(error)[:200]}"
            ) from error

    @staticmethod
    def _backup_closure(conn: Any, tables: list[str]) -> list[str]:
        from scripts import trigger_closure

        functions = {
            row["oid"]: trigger_closure.Function(
                oid=row["oid"],
                schema=row["schema"],
                name=row["name"],
                language=row["language"],
                source=row["source"],
                search_path=trigger_closure.search_path(row["config"]),
                extension=row["extension"],
            )
            for row in conn.execute(PROJECT_FUNCTIONS).fetchall()
        }
        relations: dict[str, set[str]] = {}
        for row in conn.execute(RELATIONS).fetchall():
            relations.setdefault(row["schema"], set()).add(row["name"])
        frozen = {schema: frozenset(names) for schema, names in relations.items()}
        targets = list(dict.fromkeys(tables))
        for _ in range(MAX_TRIGGER_ROUNDS):
            rows = conn.execute(BACKUP_TABLES, {"tables": targets}).fetchall()
            if unknown := sorted(set(targets) - {row["name"] for row in rows}):
                raise IncompleteTargets(f"Not existing tables: {', '.join(unknown)}.")
            changed = [row for row in rows if row["changed"]]
            if ruled := sorted(row["name"] for row in changed if row["rules"]):
                raise IncompleteTargets(f"Rules may write other tables from {', '.join(ruled)}.")
            roots = [
                row["oid"]
                for row in conn.execute(
                    CHANGE_FUNCTIONS, {"oids": [row["oid"] for row in changed]}
                ).fetchall()
            ]
            found = trigger_closure.closure(roots, functions, frozen)
            if found.gaps:
                raise IncompleteTargets(
                    "Triggers may write tables that cannot be named: " + found.gaps[0]
                )
            new = sorted(found.tables - set(targets))
            if not new:
                if unsafe := sorted(row["name"] for row in rows if not row["plain"]):
                    raise IncompleteTargets(f"Not plain tables: {', '.join(unsafe)}.")
                return sorted(row["name"] for row in rows)
            targets += new
        raise IncompleteTargets(
            f"Trigger writes did not settle within {MAX_TRIGGER_ROUNDS} rounds."
        )


class Services(Protocol):
    def restart(self, name: str) -> None: ...
    def stop(self, name: str) -> None: ...
    def probe(self, name: str) -> dict[str, Any] | None: ...


class CommandServices:
    """Run the configured supervisor commands (launchd by default) and probe HTTP."""

    def __init__(self, services: dict[str, dict[str, Any]]) -> None:
        self.services = services

    def command(self, name: str, action: str) -> None:
        try:
            subprocess.run(self.services[name][action], check=True, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as error:
            raise Retry(f"Could not {action} the {name} service.") from error

    def restart(self, name: str) -> None:
        self.command(name, "restart")

    def stop(self, name: str) -> None:
        self.command(name, "stop")

    def probe(self, name: str) -> dict[str, Any] | None:
        service = self.services[name]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            for url in service.get("ready_urls", []):
                with opener.open(url, timeout=5) as response:
                    if response.status != 200:
                        return None
            with opener.open(service["version_url"], timeout=5) as response:
                value = json.loads(response.read(8192))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None


class Backups(Protocol):
    def create(
        self,
        record: dict[str, Any],
        requirement: str,
        kind: str = "RELEASE",
        progress: Callable[[str], None] | None = None,
        migrations: list[Path] | None = None,
    ) -> dict[str, Any]: ...
    def maintain(self, idle: bool, publish: Callable[[dict[str, Any]], None]) -> dict[str, Any]: ...


@dataclass
class ResticDestination:
    name: str
    repository: str
    environment: dict[str, str]
    repository_id: str
    kind: str = "RESTIC_REPOSITORY"
    policy: StorePolicy | None = None
    enrolled: Restic | None = None
    copy: bool = False

    @property
    def path(self) -> Path | None:
        return Path(self.repository) if self.repository.startswith("/") else None


class ResticBackups:
    """Encrypted, checksum-verified logical database points in Restic repositories.

    Destinations are tried in order. The primary is normally a ``LOCAL_REPOSITORY``
    on the internal disk, which is always attached; it has a capacity allocation, a
    free-space floor and a retention policy that can never remove the newest
    verified point. Other available destinations marked ``copy`` (the external
    drive) receive a copy of each verified point and catch up when reattached; a
    missing copy target never blocks a release.

    A point is database-only. Application files and registered originals stay
    covered by the governed recovery point; the record states that scope.
    """

    TAG = "matchforge-release-point"
    CATALOG_LIMIT = 500

    def __init__(
        self,
        config: Config,
        environment: dict[str, str],
        database: Database,
        deployment_waiting: Callable[[], bool] | None = None,
    ) -> None:
        self.config, self.environment, self.database = config, environment, database
        self.restic = str(config.workspace / ".tools/bin/restic")
        self.clock: Callable[[], datetime] = utcnow
        self.deployment_waiting: Callable[[], bool] = deployment_waiting or (lambda: False)

    def _yield_checker(self, idle: bool) -> Callable[[], bool]:
        """Yield idle maintenance once a waiting merge is seen; busy cycles never yield."""
        yielded = False

        def stop() -> bool:
            nonlocal yielded
            if not idle:
                return False
            if not yielded and self.deployment_waiting():
                yielded = True
            return yielded

        return stop

    def compose(self, program: str, *args: str) -> list[str]:
        from scripts.capture_architecture_v2_baseline import compose_command

        os.environ.setdefault("POSTGRES_USER", self.environment["POSTGRES_USER"])
        return compose_command(program, *args)

    def scratch(self) -> IO[bytes]:
        directory = self.config.state_dir / "tmp"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return tempfile.TemporaryFile(dir=directory)  # noqa: SIM115 - closed by the caller's process

    # -- destinations --------------------------------------------------------

    def protected_paths(self) -> list[Path]:
        return [self.config.workspace, self.config.releases_root, *self.config.protected_paths]

    def resolve(self, spec: dict[str, Any]) -> ResticDestination:
        """Return a reachable destination or raise ``Block`` with the reason."""
        name = spec["name"]
        copy = spec.get("copy") is True
        environment = {k: v for k, v in self.environment.items() if not k.startswith("RESTIC_")}
        if spec["kind"] == "LOCAL_REPOSITORY":
            return self.resolve_local(spec, environment)
        if spec.get("independent") is not True:
            raise Block(f"{name} is not an independent destination.")
        if spec["kind"] == "ENROLLED_DRIVE":
            from scripts.backup_destination import BackupConfig, destination

            saved = os.environ.copy()
            os.environ.update(self.environment)
            try:
                enrolled = BackupConfig.load()
                restic, _ = destination(enrolled, read_only=False)
            except BackupError as error:
                raise Block(f"{name}: {error.code} — {error}") from error
            finally:
                os.environ.clear()
                os.environ.update(saved)
            return ResticDestination(
                name,
                str(restic.repository),
                restic.environment,
                enrolled.repository_id,
                kind="ENROLLED_DRIVE",
                copy=copy,
                enrolled=restic,
            )
        if spec["kind"] != "RESTIC_REPOSITORY":
            raise Block(f"{name} has an unsupported destination kind.")
        repository = spec["repository"]
        if repository.startswith("/"):
            path = Path(repository)
            if not path.exists():
                raise Block(f"{name}: repository path is unavailable.")
            if path.stat().st_dev == self.config.workspace.stat().st_dev:
                raise Block(f"{name} shares a filesystem with the operating workspace.")
        environment["RESTIC_PASSWORD_FILE"] = str(owner_only(Path(spec["password_file"])))
        target = ResticDestination(name, repository, environment, spec["repository_id"], copy=copy)
        return self.identify(target)

    def resolve_local(self, spec: dict[str, Any], environment: dict[str, str]) -> ResticDestination:
        name, path = spec["name"], Path(spec["repository"])
        if not path.is_absolute() or not path.is_dir():
            raise Block(f"{name}: local repository directory is unavailable.")
        try:
            policy = StorePolicy.from_spec(spec)
            password = owner_only(Path(spec["password_file"]))
        except (KeyError, ValueError) as error:
            raise Block(f"{name}: {error}") from error
        problem = location_problem(path, self.protected_paths())
        if problem or path.resolve() in password.resolve().parents:
            raise Block(
                f"{name}: {problem or 'the password file must live outside the repository'}."
            )
        environment["RESTIC_PASSWORD_FILE"] = str(password)
        target = ResticDestination(
            name,
            str(path),
            environment,
            spec["repository_id"],
            kind="LOCAL_REPOSITORY",
            policy=policy,
            copy=spec.get("copy") is True,
        )
        return self.identify(target)

    def identify(self, target: ResticDestination) -> ResticDestination:
        try:
            identity = json.loads(self.run(target, "cat", "config", timeout=60))["id"]
        except (ValueError, KeyError) as error:
            raise Block(f"{target.name}: repository configuration is unreadable.") from error
        if identity != target.repository_id:
            raise Block(f"{target.name}: repository identity differs from enrollment.")
        return target

    def clear_stale_locks(self, target: ResticDestination) -> None:
        """Remove only locks whose process has exited or that Restic deems stale."""
        self.run(target, "unlock", timeout=120)

    def restic_cache_args(self, target: ResticDestination) -> list[str]:
        if target.kind == "LOCAL_REPOSITORY":
            cache_dir = self.config.state_dir / "restic-cache"
            cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            return ["--cache-dir", str(cache_dir)]
        return ["--no-cache"]

    def run(self, target: ResticDestination, *args: str, timeout: int = 600) -> str:
        try:
            if target.enrolled is not None:
                return target.enrolled.run(*args, timeout=timeout)
            return subprocess.run(
                [self.restic, "--repo", target.repository, *self.restic_cache_args(target), *args],
                env=target.environment,
                capture_output=True,
                text=True,
                check=True,
                timeout=timeout,
            ).stdout
        except BackupError as error:
            raise Block(f"{target.name}: {error.code} — {error}") from error
        except subprocess.CalledProcessError as error:
            cause = restic_error_line(error.stderr or "")
            raise Block(f"{target.name}: Restic exited {error.returncode}: {cause}") from error
        except subprocess.TimeoutExpired as error:
            raise Block(f"{target.name}: Restic {args[0]} timed out after {timeout}s.") from error
        except OSError as error:
            raise Block(f"{target.name}: repository is unreachable ({error.strerror}).") from error

    def reachable(self) -> tuple[list[ResticDestination], dict[str, str]]:
        found, reasons = [], {}
        for spec in self.config.backup_destinations:
            try:
                found.append(self.resolve(spec))
            except Block as reason:
                reasons[spec["name"]] = str(reason)
        return found, reasons

    def available(self) -> tuple[ResticDestination, list[str]]:
        reasons: list[str] = []
        for spec in self.config.backup_destinations:
            try:
                return self.resolve(spec), reasons
            except Block as reason:
                reasons.append(str(reason))
        raise Block(
            "No backup destination is available ("
            + ("; ".join(r.rstrip(".") for r in reasons) or "none configured")
            + "). Releases without migrations continue."
        )

    # -- capacity, catalog and retention ------------------------------------

    @property
    def catalog_path(self) -> Path:
        return self.config.state_dir / "backup-catalog.json"

    def catalog(self) -> dict[str, Any]:
        if not self.catalog_path.exists():
            return {"points": [], "checks": {}}
        value: dict[str, Any] = json.loads(self.catalog_path.read_text())
        return value

    def save_catalog(self, catalog: dict[str, Any]) -> None:
        catalog["points"] = catalog["points"][-self.CATALOG_LIMIT :]
        self.config.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(self.catalog_path, catalog)

    def usage(self, target: ResticDestination) -> tuple[int, int]:
        assert target.path is not None
        return directory_bytes(target.path), shutil.disk_usage(target.path).free

    def estimate(self, target: ResticDestination, observed: dict[str, Any]) -> int:
        """Bytes the next point may add: the largest recent growth, else the database size."""
        grown = [
            p.get("added_bytes", 0)
            for p in self.catalog()["points"][-5:]
            if p.get("repository_id") == target.repository_id
        ]
        if grown:
            return max(int(1.5 * max(grown)), 256 * 1024**2)
        return int(observed["database_bytes"])

    def ensure_capacity(self, target: ResticDestination, estimate: int) -> int:
        """Return the repository size, applying retention first if a limit is near."""
        if target.policy is None:
            return 0
        used, free = self.usage(target)
        if capacity_problem(target.policy, used, free, estimate) is None:
            return used
        self.apply_retention(target, set())
        used, free = self.usage(target)
        problem = capacity_problem(target.policy, used, free, estimate)
        if problem:
            raise Block(f"{target.name}: {problem}.")
        return used

    def protected(self, target: ResticDestination, extra: set[str]) -> set[str]:
        """The newest verified point, the newest rehearsed point and the newest release point."""
        points = [
            p
            for p in self.catalog()["points"]
            if p.get("repository_id") == target.repository_id and p.get("verified_at")
        ]
        keep = set(extra)
        for path in (self.config.state_dir / "operation-status").glob("*.json"):
            status = operations.read_status(self.config.state_dir, path.stem)
            point = status.get("backup_evidence") or {}
            if (
                status["status"] != "COMPLETED"
                and point.get("repository_id") == target.repository_id
            ):
                keep.add(point["snapshot_id"])
        rehearsed = [
            p for p in points if (p.get("restore_rehearsal") or {}).get("status") == "PASS"
        ]
        released = [p for p in points if p.get("kind") == "RELEASE"]
        for matches in (points, rehearsed, released):
            if matches:
                keep.add(matches[-1]["snapshot_id"])
        state_path = self.config.state_dir / "state.json"
        if state_path.exists():
            with contextlib.suppress(OSError, ValueError, TypeError):
                state = json.loads(state_path.read_text())
                for rel in state.get("releases", [])[-20:]:
                    reused_id = (rel.get("backup_decision") or {}).get("reused_snapshot_id")
                    if reused_id:
                        keep.add(reused_id)
        return keep

    def apply_retention(self, target: ResticDestination, extra: set[str]) -> dict[str, Any]:
        """Forget points outside the policy, then prune and check the repository.

        Only local repositories with a policy are pruned here, only snapshots with
        this agent's tag are considered, and nothing is forgotten unless a verified
        point is present and kept.
        """
        if target.policy is None:
            return {"status": "NOT_MANAGED"}
        snapshots = json.loads(
            self.run(target, "snapshots", "--json", "--tag", self.TAG, timeout=300) or "[]"
        )
        keep, forget = retention_plan(snapshots, target.policy, self.protected(target, extra))
        if not forget:
            return {"status": "NOTHING_TO_FORGET", "kept": len(keep)}
        self.clear_stale_locks(target)
        self.run(target, "forget", *forget, timeout=900)
        self.run(target, "prune", timeout=7200)
        self.run(target, "check", timeout=3600)
        catalog = self.catalog()
        for point in catalog["points"]:
            if (
                point["snapshot_id"] in forget
                and point.get("repository_id") == target.repository_id
            ):
                point["forgotten_at"] = iso(self.clock())
        self.save_catalog(catalog)
        return {"status": "PRUNED", "kept": len(keep), "forgotten": len(forget)}

    # -- points --------------------------------------------------------------

    def create(
        self,
        record: dict[str, Any],
        requirement: str,
        kind: str = "RELEASE",
        progress: Callable[[str], None] | None = None,
        migrations: list[Path] | None = None,
    ) -> dict[str, Any]:
        """Capture, verify and (when required) rehearse one point.

        ``migrations`` are applied to the rehearsal restore and timed before it is removed.

        ``progress`` is called with each phase name as it starts, so a long
        gate shows where it is instead of only BACKING_UP.
        """
        phase = progress or (lambda _: None)
        target, skipped = self.available()
        started = time.monotonic()
        phase("CLEANUP")
        self.clean_up(target)
        timings: dict[str, Any] = {"cleanup_seconds": elapsed(started)}
        observed = self.database.observe()
        if requirement == "VERIFIED_RESTORE":
            needed = 2 * observed["database_bytes"] + self.config.restore_reserve_bytes
            if shutil.disk_usage(self.config.workspace).free < needed:
                raise Block("Not enough free space for an isolated restore rehearsal.")
        before = self.ensure_capacity(target, self.estimate(target, observed))
        filename = f"matchforge-{record['release_id']}.dump"
        database = self.environment.get("POSTGRES_DB", "football")
        applied = self.database.applied()
        captured_at = utcnow()
        started = time.monotonic()
        phase("DUMP_AND_UPLOAD")
        digest, size, snapshot = self.capture(target, database, filename, record["release_id"])
        timings["dump_and_upload_seconds"] = elapsed(started)
        point = {
            "kind": kind,
            "destination": target.name,
            "destination_kind": target.kind,
            "repository_id": target.repository_id,
            "skipped_destinations": skipped,
            "snapshot_id": snapshot,
            "filename": filename,
            "sha256": digest,
            "bytes": size,
            "encrypted": True,
            "scope": "DATABASE_ONLY",
            "scope_note": (
                "Pre-migration logical database point. Application files and registered"
                " originals remain covered by the governed recovery point"
                + (
                    f" {observed['governed_point']['snapshot_id']} with"
                    f" {observed['governed_point']['excluded_dependencies']} documented exclusions."
                    if observed["governed_point"]
                    else ", which is not recorded."
                )
            ),
            "applied_migrations": applied,
            "captured_at": iso(captured_at),
            "verified_at": None,
            "toc_entries": None,
            "restore_rehearsal": None,
            "retention": "POLICY_PROTECTS_NEWEST_VERIFIED"
            if target.policy
            else "NO_AUTOMATIC_EXPIRY",
            "timings": timings,
        }
        if target.kind == "LOCAL_REPOSITORY":
            point["protects_against"] = list(LOCAL_PROTECTS_AGAINST)
            point["does_not_protect_against"] = list(LOCAL_DOES_NOT_PROTECT_AGAINST)
        if requirement == "VERIFIED_RESTORE":
            point["restore_rehearsal"] = self.verify_and_rehearse(
                target, point, observed, phase, migrations or []
            )
        else:
            started = time.monotonic()
            phase("CHECKSUM_READ")
            point["toc_entries"] = self.verify(target, snapshot, filename, digest)
            point["verified_at"] = iso(utcnow())
            timings["checksum_read_seconds"] = elapsed(started)
        if target.policy is not None:
            point["added_bytes"] = max(0, self.usage(target)[0] - before)
        catalog = self.catalog()
        catalog["points"].append({**point, "release_id": record["release_id"], "copies": {}})
        self.save_catalog(catalog)
        # Retention (forget + prune + check) runs in maintain(idle=True) between releases
        # so it never delays a deployment on the critical path.
        point["retention_result"] = {"status": "DEFERRED_TO_MAINTENANCE"}
        return point

    def physical(self) -> PhysicalPoints | None:
        """Standby points, when infrastructure/replica/production.json enables them."""
        try:
            target, _ = self.available()
        except (Block, Retry, OSError, ValueError):
            return None
        if target.kind != "LOCAL_REPOSITORY":
            return None
        try:
            return PhysicalPoints.for_agent(
                self.config.state_dir,
                self.environment,
                target.repository,
                target.environment["RESTIC_PASSWORD_FILE"],
                self.config.database_system_identifier,
                tools=self.config.workspace / ".tools",
            )
        except (OSError, ValueError, KeyError):
            return None

    def physical_release_point(
        self,
        record: dict[str, Any],
        migrations: list[Path],
        progress: Callable[[str], None],
    ) -> tuple[dict[str, Any] | None, str]:
        """A verified physical release point, or None and why the logical one is taken."""
        physical = self.physical()
        if physical is None:
            return None, "Physical release points are off."
        opened, reason = physical.gate()
        if not opened:
            return None, reason
        target, _ = self.available()
        user = self.environment.get("POSTGRES_USER", "postgres")
        database = self.environment.get("POSTGRES_DB", "football")

        def rehearse(name: str) -> dict[str, Any] | None:
            if not migrations:
                return None
            return self.rehearse_migrations(
                name,
                user,
                database,
                migrations,
                guard=lambda: require_isolated_clone(name, physical.settings.primary_container),
            )

        try:
            point = physical.release_point(
                record,
                self.database.applied(),
                rehearse,
                {"name": target.name, "kind": target.kind, "repository_id": target.repository_id},
                progress,
            )
        except Exception as error:  # noqa: BLE001 - any failure falls back to the logical point
            return None, f"Physical point failed ({type(error).__name__}: {str(error)[:300]})."
        catalog = self.catalog()
        catalog["points"].append({**point, "copies": {}})
        self.save_catalog(catalog)
        return point, "Physical point verified."

    def maintain_physical(self, idle: bool) -> dict[str, Any] | None:
        physical = self.physical()
        if physical is None:
            return None
        catalog = self.catalog()
        referenced = {
            p["snapshot_id"]
            for p in catalog["points"]
            if p.get("format") == PHYSICAL_FORMAT and not p.get("forgotten_at")
        }
        newest_releases = [
            p["snapshot_id"]
            for p in catalog["points"]
            if p.get("format") == PHYSICAL_FORMAT and not p.get("forgotten_at")
        ][-physical.settings.keep_archives :]
        status = physical.maintain(idle, keep=set(newest_releases))
        dropped = set(status.pop("forgotten_ids", []))
        if dropped & referenced:
            for point in catalog["points"]:
                if point.get("snapshot_id") in dropped:
                    point["forgotten_at"] = iso(self.clock())
            self.save_catalog(catalog)
        return status

    def recent_verified_point(
        self,
        *,
        max_age_seconds: int,
        require_restore: bool = False,
        applied_migrations: list[int] | None = None,
    ) -> dict[str, Any] | None:
        """Return the newest verified database-wide point within ``max_age_seconds``, if any."""
        now = self.clock()
        for point in reversed(self.catalog().get("points", [])):
            if not point.get("verified_at") or point.get("forgotten_at"):
                continue
            # A physical point holds the whole cluster, so it covers the database too.
            if point.get("scope", "DATABASE_ONLY") not in {"DATABASE_ONLY", "CLUSTER"}:
                continue
            if require_restore and (point.get("restore_rehearsal") or {}).get("status") != "PASS":
                continue
            if (
                applied_migrations is not None
                and point.get("applied_migrations") != applied_migrations
            ):
                continue
            try:
                age = (now - parse_time(point["captured_at"])).total_seconds()
            except (KeyError, ValueError, TypeError):
                continue
            if age <= max_age_seconds:
                return dict(point)
        return None

    def create_targeted(
        self,
        record: dict[str, Any],
        tables: list[str],
        progress: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Capture a targeted table-level backup for moderate-risk migrations, and record
        it only after it has been restored in isolation and checked.

        The dump, the row counts and a schema-only dump share one exported snapshot, so
        concurrent writes cannot make them disagree. Raises ``IncompleteTargets`` when the
        tables cannot all be named or the restore rehearsal fails, so the caller takes a
        full backup instead; nothing is added to the catalogue in that case.
        """
        phase = progress or (lambda _: None)
        dump_tables = sorted({"public.goose_db_version", *self.database.backup_tables(tables)})
        target, skipped = self.available()
        started = time.monotonic()
        phase("CLEANUP")
        self.clean_up(target)
        timings: dict[str, Any] = {"cleanup_seconds": elapsed(started)}
        filename = f"matchforge-targeted-{record['release_id']}.dump"
        database = self.environment.get("POSTGRES_DB", "football")
        applied = self.database.applied()
        name = f"matchforge-release-rehearsal-{secrets.token_hex(4)}"
        try:
            started = time.monotonic()
            phase("REHEARSAL_START")
            if not self.launch_rehearsal(name, self.rehearsal_image(), []):
                raise Retry("The isolated restore container could not start.")
            timings["rehearsal_start_seconds"] = elapsed(started)
            captured_at = utcnow()
            with self.exported_snapshot(database, dump_tables) as (snapshot_id, facts):
                table_args = ["--strict-names", f"--snapshot={snapshot_id}"]
                for table in dump_tables:
                    table_args.extend(["--table", table])
                timings["snapshot_count_seconds"] = facts["seconds"]
                started = time.monotonic()
                phase("DUMP_AND_UPLOAD")
                digest, size, snapshot = self.capture(
                    target,
                    database,
                    filename,
                    record["release_id"],
                    extra_dump_args=tuple(table_args),
                    extra_tags=("scope:targeted",),
                )
                timings["dump_and_upload_seconds"] = elapsed(started)
                started = time.monotonic()
                phase("REHEARSAL_SCHEMA")
                self.load_rehearsal_schema(name, database, snapshot_id)
                timings["rehearsal_schema_seconds"] = elapsed(started)
            try:
                started = time.monotonic()
                phase("CHECKSUM_READ")
                toc_entries = self.verify(target, snapshot, filename, digest, dump_tables)
                timings["checksum_read_seconds"] = elapsed(started)
                started = time.monotonic()
                phase("REHEARSAL_RESTORE")
                self.restore_targeted(name, target, snapshot, filename, database)
                timings["rehearsal_restore_seconds"] = elapsed(started)
                started = time.monotonic()
                phase("REHEARSAL_VERIFY")
                checked = self.check_targeted(name, database, dump_tables, facts, applied)
                timings["rehearsal_verify_seconds"] = elapsed(started)
            except (Retry, Block, OSError, subprocess.SubprocessError, ValueError) as error:
                with contextlib.suppress(Retry, Block, OSError, subprocess.SubprocessError):
                    self.run(target, "forget", snapshot, timeout=300)
                raise IncompleteTargets(
                    f"The targeted backup did not pass its restore rehearsal: {str(error)[:300]}"
                ) from error
        finally:
            subprocess.run(
                ["docker", "rm", "-f", "--volumes", name], capture_output=True, check=False
            )
        rehearsal_seconds = sum(
            timings[key]
            for key in (
                "rehearsal_start_seconds",
                "rehearsal_schema_seconds",
                "rehearsal_restore_seconds",
                "rehearsal_verify_seconds",
            )
        )
        point: dict[str, Any] = {
            "kind": "RELEASE",
            "destination": target.name,
            "destination_kind": target.kind,
            "repository_id": target.repository_id,
            "skipped_destinations": skipped,
            "snapshot_id": snapshot,
            "filename": filename,
            "sha256": digest,
            "bytes": size,
            "encrypted": True,
            "scope": "TARGETED_TABLES",
            "target_tables": dump_tables,
            "scope_note": (
                f"Targeted pre-migration table backup covering {len(dump_tables)} table(s)."
            ),
            "applied_migrations": applied,
            "captured_at": iso(captured_at),
            "verified_at": iso(utcnow()),
            "toc_entries": toc_entries,
            "restore_rehearsal": {
                "status": "PASS",
                "mode": "TARGETED_DATA_INTO_SCHEMA",
                "network_isolated": True,
                "applied_migrations_match": True,
                "duration_seconds": round(rehearsal_seconds, 3),
                **checked,
            },
            "retention": "POLICY_PROTECTS_NEWEST_VERIFIED"
            if target.policy
            else "NO_AUTOMATIC_EXPIRY",
            "timings": timings,
            "retention_result": {"status": "DEFERRED_TO_MAINTENANCE"},
        }
        catalog = self.catalog()
        catalog["points"].append({**point, "release_id": record["release_id"], "copies": {}})
        self.save_catalog(catalog)
        return point

    @contextlib.contextmanager
    def exported_snapshot(
        self, database: str, tables: list[str]
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Hold a read-only REPEATABLE READ transaction on the operating database and
        export its snapshot. Yields the snapshot id and, read in that snapshot, each
        table's row count and the sequences the tables own."""
        command, environment = self.database_command(
            "psql",
            ("--dbname", database, "--no-psqlrc", "--quiet", "--tuples-only", "--no-align",
             "--set", "ON_ERROR_STOP=1"),
        )  # fmt: skip
        started = time.monotonic()
        with self.scratch() as errors:
            session = subprocess.Popen(
                command,
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                env=environment,
                text=True,
                start_new_session=True,
            )
            assert session.stdin is not None and session.stdout is not None
            # A count that never returns must not hold the release forever.
            deadline = threading.Timer(SNAPSHOT_COUNT_TIMEOUT, session.kill)
            deadline.start()
            try:
                session.stdin.write(snapshot_script(tables))
                session.stdin.flush()
                lines = []
                for line in session.stdout:
                    if line.strip() == "end":
                        break
                    lines.append(line.rstrip("\n"))
                else:
                    errors.seek(0)
                    reason = errors.read().decode(errors="replace").strip()[-300:]
                    raise Retry(f"Could not export a snapshot of the release tables. {reason}")
                deadline.cancel()
                facts = parse_snapshot(lines, tables)
                facts["seconds"] = elapsed(started)
                yield facts.pop("snapshot"), facts
            finally:
                deadline.cancel()
                with contextlib.suppress(OSError, ValueError):
                    session.stdin.write("COMMIT;\n")
                    session.stdin.close()
                try:
                    session.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    session.kill()
                    session.wait(timeout=60)

    def load_rehearsal_schema(self, name: str, database: str, snapshot_id: str) -> None:
        """Copy the operating database's schema, read in the dump's snapshot, into the
        rehearsal server: the targeted data is restored into it as a rollback would."""
        dump_command, dump_environment = self.release_dump(
            database, extra_dump_args=("--schema-only", f"--snapshot={snapshot_id}")
        )
        user = self.environment["POSTGRES_USER"]
        restore = [
            "docker", "exec", "-i", name, "pg_restore", "--username", user,
            "--dbname", "postgres", "--create", "--no-owner", "--no-acl", "--exit-on-error",
        ]  # fmt: skip
        with self.scratch() as dump_errors, self.scratch() as restore_errors:
            dump = subprocess.Popen(
                dump_command,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=dump_errors,
                env=dump_environment,
                start_new_session=True,
            )
            loaded = subprocess.run(
                restore, stdin=dump.stdout, stdout=subprocess.DEVNULL, stderr=restore_errors,
                timeout=1800, check=False,
            )  # fmt: skip
            if dump.stdout is not None:
                dump.stdout.close()
            dumped = dump.wait(timeout=600)
            if dumped != 0 or loaded.returncode != 0:
                restore_errors.seek(0)
                dump_errors.seek(0)
                reason = (restore_errors.read() or dump_errors.read()).decode(errors="replace")
                raise Retry(f"The schema did not load into the rehearsal: {reason.strip()[-300:]}")

    def restore_targeted(
        self, name: str, target: ResticDestination, snapshot: str, filename: str, database: str
    ) -> None:
        """Restore the stored targeted archive's rows, read back from Restic, into the
        rehearsal schema. Triggers are off as in a rollback restore; foreign keys are
        checked afterwards."""
        user = self.environment["POSTGRES_USER"]
        reader = self.read_back(target, snapshot, filename)
        with self.scratch() as errors:
            try:
                loaded = subprocess.run(
                    [
                        "docker", "exec", "-i", name, "pg_restore", "--username", user,
                        "--dbname", database, "--data-only", "--disable-triggers",
                        "--no-owner", "--no-acl", "--exit-on-error", "--single-transaction",
                    ],
                    stdin=reader.stdout, stdout=subprocess.DEVNULL, stderr=errors,
                    timeout=REHEARSAL_TIMEOUT, check=False,
                )  # fmt: skip
            finally:
                if reader.stdout is not None:
                    reader.stdout.close()
                if reader.poll() is None:
                    reader.kill()
                reader.wait(timeout=60)
            if loaded.returncode != 0:
                errors.seek(0)
                reason = errors.read().decode(errors="replace").strip()[-300:]
                raise Retry(f"The targeted rows did not restore: {reason}")

    def check_targeted(
        self,
        name: str,
        database: str,
        tables: list[str],
        facts: dict[str, Any],
        applied: list[int],
    ) -> dict[str, Any]:
        """Compare the rehearsal with the snapshot: rows, the migration ledger, owned
        sequences, foreign keys among the restored tables, and dependent views."""
        user = self.environment["POSTGRES_USER"]

        def sql(query: str) -> list[str]:
            result = subprocess.run(
                ["docker", "exec", "-i", name, "psql", "-X", "-q", "-At", "-v",
                 "ON_ERROR_STOP=1", "-U", user, "-d", database],
                input=query, capture_output=True, text=True, timeout=REHEARSAL_TIMEOUT,
                check=False,
            )  # fmt: skip
            if result.returncode != 0:
                raise Retry(f"Rehearsal check failed: {result.stderr.strip()[-300:]}")
            return [line for line in result.stdout.splitlines() if line]

        self.require_rehearsal_cluster(name, user, database)
        restored = dict(
            line.split("|", 1)
            for line in sql(
                "".join(
                    f"SELECT {sql_literal(t)} || '|' || count(*) FROM {quote_table(t)};\n"
                    for t in tables
                )
            )
        )
        rows = {t: int(restored[t]) for t in tables}
        if differ := sorted(t for t in tables if rows[t] != facts["rows"][t]):
            raise Retry(
                "Restored rows differ from the snapshot: "
                + ", ".join(f"{t} {rows[t]} != {facts['rows'][t]}" for t in differ[:5])
            )
        ledger = sql(
            "SELECT version_id FROM (SELECT DISTINCT ON (version_id) version_id, is_applied"
            " FROM public.goose_db_version ORDER BY version_id, id DESC) v"
            " WHERE is_applied AND version_id <> 0 ORDER BY version_id;"
        )
        if [int(v) for v in ledger] != applied:
            raise Retry("The restored migration ledger differs from the operating database.")
        for sequence, table, column in facts["sequences"]:
            value, called, highest = sql(
                f"SELECT last_value, is_called, coalesce((SELECT max({quote_ident(column)})"
                f" FROM {quote_table(table)})::text, '') FROM {quote_table(sequence)};"
            )[0].split("|")
            if highest and (called != "t" or int(value) < int(highest)):
                raise Retry(
                    f"Sequence {sequence} restored at {value} below {table}.{column}"
                    f" maximum {highest}."
                )
        keys = sql(TARGETED_FOREIGN_KEYS.replace("%(tables)s", sql_array(tables)))
        for key in keys:
            table, constraint, definition = key.split("|", 2)
            # Rows were loaded with triggers off: re-adding the constraint checks every row.
            relation, key_name = quote_table(table), quote_ident(constraint)
            sql(
                f"BEGIN; ALTER TABLE {relation} DROP CONSTRAINT {key_name};"
                f" ALTER TABLE {relation} ADD CONSTRAINT {key_name} {definition}; ROLLBACK;"
            )
        views = sql(TARGETED_VIEWS.replace("%(tables)s", sql_array(tables)))
        for view in views:
            kind, relation = view.split("|", 1)
            if kind == "m":
                sql(f"REFRESH MATERIALIZED VIEW {quote_table(relation)};")
            else:
                sql(f"SELECT count(*) FROM (SELECT * FROM {quote_table(relation)} LIMIT 1) v;")
        return {
            "rows": rows,
            "sequences_checked": len(facts["sequences"]),
            "foreign_keys_checked": len(keys),
            "views_checked": len(views),
        }

    # -- restore rehearsal -----------------------------------------------------

    REHEARSAL_LABEL = "matchforge.release-rehearsal"

    @property
    def rehearsal_label(self) -> str:
        """Label rehearsal containers with this agent's state directory, so cleanup
        never touches another workspace's (or a test's) rehearsal."""
        owner = hashlib.sha256(str(self.config.state_dir).encode()).hexdigest()[:16]
        return f"{self.REHEARSAL_LABEL}={owner}"

    def rehearsal_image(self) -> str:
        """The operating PostgreSQL image, so the restore uses the same server version."""
        return subprocess.check_output(
            [
                "docker",
                "inspect",
                "-f",
                "{{.Config.Image}}",
                subprocess.check_output(
                    [str(ROOT / "scripts/compose.sh"), "ps", "-q", "postgres"],
                    cwd=ROOT,
                    text=True,
                    env={**os.environ, **self.environment},
                ).strip(),
            ],
            text=True,
        ).strip()

    @property
    def staging_dir(self) -> Path:
        return self.config.state_dir / "tmp"

    def clean_up(self, target: ResticDestination | None = None) -> list[str]:
        """Remove what an interrupted point left: staged archives, rehearsal containers, locks.

        Cycles hold the agent lock, so nothing found here belongs to running work.
        """
        removed = []
        if self.staging_dir.is_dir():
            for leftover in self.staging_dir.glob("stage-*.dump"):
                leftover.unlink(missing_ok=True)
                removed.append(leftover.name)
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            names = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"label={self.rehearsal_label}"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            ).stdout.split()
            for name in names:
                subprocess.run(
                    ["docker", "rm", "-f", "--volumes", name], capture_output=True, timeout=60
                )
                removed.append(f"container {name[:12]}")
        if target is not None:
            with contextlib.suppress(Block):
                self.clear_stale_locks(target)
        return removed

    def idle_clean_up(self, idle: bool) -> dict[str, Any]:
        removed = self.clean_up() if idle else []
        return {"cleaned_up": removed} if removed else {}

    def restore_plan(self, archive_bytes: int, observed: dict[str, Any]) -> dict[str, Any]:
        """Choose a staged parallel restore when workers, CPUs and disk all allow it.

        Staging holds the whole archive on the workspace disk while the restored
        database grows in Docker's disk on the same SSD, so both are counted with
        the configured reserve. Anything short of that keeps the verified serial
        stream, which needs no staging space.
        """
        jobs = min(self.config.restore_jobs, os.cpu_count() or 1, docker_cpus() or 1)
        self.staging_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        free = shutil.disk_usage(self.staging_dir).free
        required = (
            archive_bytes + 2 * int(observed["database_bytes"]) + self.config.restore_reserve_bytes
        )
        plan: dict[str, Any] = {
            "archive_bytes": archive_bytes,
            "free_bytes": free,
            "required_bytes": required,
            "jobs": jobs,
        }
        if self.config.restore_jobs <= 1:
            return plan | {"mode": "SERIAL_STREAM", "reason": "Parallel restore is disabled."}
        if jobs < 2:
            return plan | {"mode": "SERIAL_STREAM", "reason": "Fewer than two CPUs available."}
        if free < required:
            return plan | {
                "mode": "SERIAL_STREAM",
                "reason": f"Staging needs {required} bytes free; {free} available.",
            }
        return plan | {"mode": "STAGED_PARALLEL", "reason": None}

    def verify_and_rehearse(
        self,
        target: ResticDestination,
        point: dict[str, Any],
        observed: dict[str, Any],
        phase: Callable[[str], None] = lambda _: None,
        migrations: list[Path] | None = None,
    ) -> dict[str, Any]:
        """Verify the stored point and rehearse its restore, reading Restic once if possible.

        Staged: one read-back is hashed while it is written to an owner-only file;
        the file is restored only after its SHA-256 matches the capture. Serial:
        the original checksum read-back followed by a streamed restore.
        """
        timings = point["timings"]
        plan = self.restore_plan(point["bytes"], observed)
        timings["restore_plan"] = plan
        if plan["mode"] == "STAGED_PARALLEL":
            staged = self.staging_dir / f"stage-{secrets.token_hex(8)}.dump"
            try:
                started = time.monotonic()
                phase("STAGE_AND_CHECKSUM")
                self.stage(target, point, staged)
                timings["stage_and_checksum_seconds"] = elapsed(started)
                started = time.monotonic()
                phase("ARCHIVE_LIST")
                point["toc_entries"] = self.list_archive(staged)
                timings["archive_list_seconds"] = elapsed(started)
                point["verified_at"] = iso(utcnow())
                phase("RESTORE_REHEARSAL")
                rehearsal = self.rehearse(
                    target,
                    point,
                    observed,
                    archive=staged,
                    jobs=plan["jobs"],
                    migrations=migrations or [],
                )
            finally:
                started = time.monotonic()
                staged.unlink(missing_ok=True)
                timings["cleanup_seconds"] = round(
                    timings.get("cleanup_seconds", 0) + elapsed(started), 1
                )
        else:
            started = time.monotonic()
            phase("CHECKSUM_READ")
            point["toc_entries"] = self.verify(
                target, point["snapshot_id"], point["filename"], point["sha256"]
            )
            point["verified_at"] = iso(utcnow())
            timings["checksum_read_seconds"] = elapsed(started)
            phase("RESTORE_REHEARSAL")
            rehearsal = self.rehearse(target, point, observed, migrations=migrations or [])
        timings["restore_seconds"] = rehearsal["duration_seconds"]
        return rehearsal

    def stage(self, target: ResticDestination, point: dict[str, Any], staged: Path) -> None:
        """Read the stored point once into ``staged`` and require its full SHA-256."""
        reader = self.read_back(target, point["snapshot_id"], point["filename"])
        assert reader.stdout is not None
        try:
            descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as sink:
                digest, size = stream_digest(reader.stdout, sink)
                sink.flush()
                os.fsync(sink.fileno())
            failed = reader.wait(timeout=3600) != 0
        finally:
            if reader.poll() is None:
                reader.kill()
                reader.wait(timeout=60)
        if failed or digest != point["sha256"] or size != point["bytes"]:
            staged.unlink(missing_ok=True)
            raise Retry("The stored release point failed checksum verification.")

    def list_archive(self, staged: Path) -> int:
        """Require a readable table of contents that includes the Goose ledger."""
        with staged.open("rb") as source:
            listing = subprocess.run(
                self.compose("pg_restore", "--list"),
                cwd=ROOT,
                stdin=source,
                capture_output=True,
                timeout=600,
                env={**os.environ, **self.environment},
                check=False,
            )
        contents = listing.stdout.decode(errors="replace")
        if listing.returncode != 0:
            raise Retry("The stored release point is not a readable archive.")
        if "TABLE DATA public goose_db_version" not in contents:
            raise Retry("The stored release point is missing the migration ledger.")
        return sum(1 for line in contents.splitlines() if line and not line.startswith(";"))

    def copy_points(
        self,
        destinations: list[ResticDestination],
        idle: bool,
        publish_copy: Callable[[str, str], None],
        stop: Callable[[], bool] | None = None,
    ) -> dict[str, str]:
        """Copy verified points to each attached copy destination and verify each copy.

        Idle cycles copy everything pending until a merge is waiting. Busy cycles
        copy only the newest pending point, at most hourly, once the oldest has
        waited ``copy_overdue_hours``: a steady stream of merges must not leave the
        newest point on one disk for days. A failed attempt is recorded with its
        cause and retried after a backoff.
        """
        catalog = self.catalog()
        now = self.clock()
        sources = {d.repository_id: d for d in destinations}
        attempts = catalog.setdefault("copy_attempts", {})
        results: dict[str, str] = {}
        for spec in self.config.backup_destinations:
            if spec.get("copy") is not True:
                continue
            name = spec["name"]
            target = next((d for d in destinations if d.name == name), None)
            results[name] = "PENDING"
            if target is None:
                continue
            pending = self.pending_copies(catalog, target)
            record = attempts.setdefault(name, {})
            if not pending:
                results[name] = "COMPLETED"
                continue
            available = [point for point in pending if point["repository_id"] in sources]
            batch = self.copy_batch(available, record, idle, now)
            if not batch:
                continue
            if stop is not None and stop():
                break
            publish_copy(name, "RUNNING")
            copied = self.attempt_copy(catalog, target, sources, batch, record, idle, stop=stop)
            results[name] = (
                "FAILED" if copied is None else "COMPLETED" if copied == len(pending) else "PENDING"
            )
            self.save_catalog(catalog)
            publish_copy(name, results[name])
            if stop is not None and stop():
                break
        return results

    def attempt_copy(
        self,
        catalog: dict[str, Any],
        target: ResticDestination,
        sources: dict[str, ResticDestination],
        batch: list[dict[str, Any]],
        record: dict[str, Any],
        idle: bool,
        stop: Callable[[], bool] | None = None,
    ) -> int | None:
        """Copy and verify one batch; record the cause and the next retry on failure."""
        now = self.clock()
        record["last_attempt_at"] = iso(now)
        if not idle:
            record["last_busy_attempt_at"] = iso(now)
        try:
            # Only locks Restic itself judges stale (no refresh for 30 minutes, or a
            # dead process on this host) are removed; locks of live processes stay.
            self.run(target, "unlock", timeout=300)
            copied = self.copy_and_verify(catalog, target, sources, batch, stop=stop)
        except (Block, Retry, KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
            failures = int(record.get("failures") or 0) + 1
            record.update(
                failures=failures,
                error=str(error)[:400] or type(error).__name__,
                failed_at=iso(now),
                next_attempt_at=iso(now + timedelta(minutes=copy_retry_delay(failures))),
            )
            return None
        for key in ("failures", "error", "failed_at", "next_attempt_at"):
            record.pop(key, None)
        record["last_success_at"] = iso(self.clock())
        return copied

    def copy_batch(
        self,
        available: list[dict[str, Any]],
        record: dict[str, Any],
        idle: bool,
        now: datetime,
    ) -> list[dict[str, Any]]:
        """Points to copy this cycle, newest first: the latest state gets off the Mac first.

        The order is fixed when a batch starts; a running batch is never reordered.
        """
        if not available:
            return []
        retry = record.get("next_attempt_at")
        if retry and parse_time(retry) > now:
            return []
        newest_first = sorted(available, key=lambda p: parse_time(p["captured_at"]), reverse=True)
        if idle:
            return newest_first
        oldest = parse_time(newest_first[-1]["captured_at"])
        if now - oldest < timedelta(hours=self.config.copy_overdue_hours):
            return []
        busy = record.get("last_busy_attempt_at")
        if busy and now - parse_time(busy) < timedelta(minutes=COPY_OVERDUE_INTERVAL_MINUTES):
            return []
        return newest_first[:1]

    @staticmethod
    def pending_copies(
        catalog: dict[str, Any], target: ResticDestination | str
    ) -> list[dict[str, Any]]:
        name = target if isinstance(target, str) else target.name
        own = None if isinstance(target, str) else target.repository_id
        return [
            p
            for p in catalog["points"]
            if p.get("verified_at")
            and not p.get("forgotten_at")
            and p.get("repository_id") != own
            and (p.get("copies") or {}).get(name) != "COPIED"
        ]

    def copy_status(
        self, spec: dict[str, Any], available: bool, reason: str | None, idle: bool
    ) -> dict[str, Any]:
        """Why points are or are not on a copy destination, and what happens next."""
        catalog = self.catalog()
        now = self.clock()
        name = spec["name"]
        record = (catalog.get("copy_attempts") or {}).get(name) or {}
        pending = self.pending_copies(catalog, name)
        copied = [
            p
            for p in catalog["points"]
            if not p.get("forgotten_at") and (p.get("copies") or {}).get(name) == "COPIED"
        ]
        newest = [
            p for p in catalog["points"] if p.get("verified_at") and not p.get("forgotten_at")
        ]
        status: dict[str, Any] = {
            "pending_points": len(pending),
            "pending_logical_bytes": sum(int(p.get("bytes") or 0) for p in pending),
            "pending_since": pending[0]["captured_at"] if pending else None,
            "newest_copied_point": copied[-1]["captured_at"] if copied else None,
            "newest_point_copied": bool(newest)
            and (newest[-1].get("copies") or {}).get(name) == "COPIED",
        } | {
            key: record[key]
            for key in (
                "failures",
                "error",
                "failed_at",
                "next_attempt_at",
                "last_attempt_at",
                "last_success_at",
            )
            if record.get(key) is not None
        }
        overdue_at = (
            parse_time(pending[0]["captured_at"]) + timedelta(hours=self.config.copy_overdue_hours)
            if pending
            else None
        )
        retry = record.get("next_attempt_at")
        if not pending:
            state, detail = "COMPLETED", "Every retained verified point has a verified copy."
        elif not available:
            state = "WAITING_FOR_DESTINATION"
            detail = (
                f"{len(pending)} verified point(s) exist only on the primary repository"
                f" (oldest {pending[0]['captured_at']})."
                f" {reason or 'The destination is unavailable.'}"
                " Copies start automatically once it is attached and identified."
            )
        elif retry and parse_time(retry) > now:
            state = "RETRY_SCHEDULED"
            detail = (
                f"Attempt {record.get('failures')} failed at {record.get('failed_at')}:"
                f" {record.get('error')} Next attempt at {retry}."
            )
        elif idle or (overdue_at is not None and now >= overdue_at):
            state = "DUE"
            detail = "Copying starts in the next agent cycle that holds the backup lock."
        else:
            state = "WAITING_FOR_IDLE"
            detail = (
                "Copies run between releases; if releases keep the agent busy, the newest"
                f" point is copied anyway from {iso(overdue_at) if overdue_at else 'soon'}."
            )
        return status | {"state": state, "detail": detail}

    def copy_and_verify(
        self,
        catalog: dict[str, Any],
        target: ResticDestination,
        sources: dict[str, ResticDestination],
        pending: list[dict[str, Any]],
        stop: Callable[[], bool] | None = None,
    ) -> int:
        """Copy and verify one point at a time, in the order given.

        Each point is marked ``COPIED`` and saved only after its copy passes the
        read-back SHA-256 and archive check, so an interruption or a failure keeps
        every point already verified and the next batch carries on from there.
        Restic skips data the destination already holds.
        """
        copied_count = 0
        for point in pending:
            if stop is not None and stop():
                break
            source = sources[point["repository_id"]]
            self.run(
                target,
                "copy",
                "--from-repo",
                source.repository,
                "--from-password-file",
                source.environment["RESTIC_PASSWORD_FILE"],
                point["snapshot_id"],
                timeout=7200,
            )
            snapshots = json.loads(self.run(target, "snapshots", "--json"))
            copied = {
                snapshot.get("original") or snapshot["id"]: snapshot["id"] for snapshot in snapshots
            }
            if point.get("format") == PHYSICAL_FORMAT:
                # The root tree ID binds every file's content; the full read-back proves
                # every blob on the drive decrypts and matches its hash.
                trees = {snapshot["id"]: snapshot.get("tree") for snapshot in snapshots}
                if trees.get(copied[point["snapshot_id"]]) != point["sha256"]:
                    raise ValueError("The copied physical point's tree differs from the source.")
                verify_physical_copy(
                    self.read_back(target, copied[point["snapshot_id"]], point["filename"])
                )
            else:
                self.verify(
                    target,
                    copied[point["snapshot_id"]],
                    point["filename"],
                    point["sha256"],
                    point.get("target_tables") or (),
                )
            point.setdefault("copies", {})[target.name] = "COPIED"
            self.save_catalog(catalog)
            copied_count += 1
        return copied_count

    def scheduled_point(self, now: datetime) -> None:
        points = [
            p
            for p in self.catalog()["points"]
            if p.get("verified_at") and not p.get("forgotten_at")
        ]
        last = parse_time(points[-1]["captured_at"]) if points else None
        if last is not None and now - last < timedelta(hours=self.config.backup_schedule_hours):
            return
        rehearsed = [
            parse_time(p["captured_at"])
            for p in points
            if (p.get("restore_rehearsal") or {}).get("status") == "PASS"
        ]
        due = not rehearsed or now - rehearsed[-1] >= timedelta(
            days=self.config.restore_rehearsal_days
        )
        record = {"release_id": f"s{now:%Y%m%dT%H%M%S}"}
        try:
            self.create(record, "VERIFIED_RESTORE" if due else "VERIFIED_CHECKSUM", "SCHEDULED")
        except Block as reason:
            if not due or "isolated restore" not in str(reason):
                raise
            self.create(record, "VERIFIED_CHECKSUM", "SCHEDULED")

    def report_object_problems(self, status: dict[str, Any]) -> None:
        """Every cycle, so a migration applied by hand shows before a job or backup fails."""
        try:
            if problems := self.database.object_problems():
                status["object_problems"] = problems
                status["message"] = object_problem_message(problems)
        except (Block, Retry) as reason:
            status["message"] = status["message"] or str(reason)

    def maintain(self, idle: bool, publish: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        """Take scheduled points, check integrity and sync copies between releases."""
        now = self.clock()
        stop = self._yield_checker(idle)
        status: dict[str, Any] = {"observed_at": iso(now), "destinations": [], "message": ""}
        status |= self.idle_clean_up(idle)
        if idle and self.config.backup_destinations and not stop():
            try:
                self.scheduled_point(now)
            except (Block, Retry) as reason:
                status["message"] = str(reason)
        destinations, reasons = self.reachable()

        def publish_copy(name: str, state: str) -> None:
            status.setdefault("copies", {})[name] = state
            status["destinations"] = self.describe_destinations(destinations, reasons)
            publish(status)

        status["copies"] = self.copy_points(destinations, idle, publish_copy, stop=stop)
        available = {d.name for d in destinations}
        status["copy_status"] = {
            spec["name"]: self.copy_status(
                spec, spec["name"] in available, reasons.get(spec["name"]), idle
            )
            for spec in self.config.backup_destinations
            if spec.get("copy") is True
        }
        if idle and not stop():
            try:
                self.check_integrity(destinations)
            except Block as reason:
                status["message"] = str(reason)
            for target in destinations:
                if stop():
                    break
                if target.policy is not None:
                    try:
                        status["retention"] = self.apply_retention(target, set())
                    except Block as reason:
                        status["message"] = str(reason)
        self.report_object_problems(status)
        status["destinations"] = self.describe_destinations(destinations, reasons)
        return status

    def describe_destinations(
        self, destinations: list[ResticDestination], reasons: dict[str, str]
    ) -> list[dict[str, Any]]:
        entries = []
        catalog = self.catalog()
        for spec in self.config.backup_destinations:
            target = next((d for d in destinations if d.name == spec["name"]), None)
            entry: dict[str, Any] = {
                "name": spec["name"],
                "kind": spec["kind"],
                "role": "COPY" if spec.get("copy") else "PRIMARY",
                "available": target is not None,
                "reason": reasons.get(spec["name"]),
                "location": self.location(spec, target),
            }
            if target is not None:
                mine = [
                    p
                    for p in catalog["points"]
                    if p.get("repository_id") == target.repository_id
                    or (p.get("copies") or {}).get(target.name) == "COPIED"
                ]
                mine = [p for p in mine if not p.get("forgotten_at")]
                entry["points"] = len(mine)
                if mine:
                    latest = mine[-1]
                    entry["latest_point"] = {
                        k: latest.get(k)
                        for k in ("snapshot_id", "kind", "captured_at", "verified_at", "bytes")
                    } | {"restore_rehearsal": (latest.get("restore_rehearsal") or {}).get("status")}
                entry["last_integrity_check_at"] = catalog["checks"].get(target.repository_id)
            if target is not None and target.policy is not None:
                used, free = self.usage(target)
                entry |= {"repository_bytes": used, "free_bytes": free} | target.policy.describe()
                entry["protects_against"] = list(LOCAL_PROTECTS_AGAINST)
                entry["does_not_protect_against"] = list(LOCAL_DOES_NOT_PROTECT_AGAINST)
            entries.append(entry)
        return entries

    def location(self, spec: dict[str, Any], target: ResticDestination | None) -> dict[str, Any]:
        """Where a destination physically writes: path, volume, internal or external."""
        if target is not None and target.path is not None:
            path: Path | None = target.path
        elif spec["kind"] == "ENROLLED_DRIVE":
            mount = self.environment.get("MATCHFORGE_BACKUP_MOUNT") or os.environ.get(
                "MATCHFORGE_BACKUP_MOUNT"
            )
            path = Path(mount) / "MatchForgeBackup" if mount else None
        else:
            repository = str(spec.get("repository", ""))
            path = Path(repository) if repository.startswith("/") else None
        if path is None:
            return {"path": None, "mounted": False, "storage": "UNKNOWN"}
        if target is None and spec["kind"] == "ENROLLED_DRIVE" and not os.path.ismount(path.parent):
            # Never describe the internal disk under an unmounted /Volumes path.
            entry: dict[str, Any] = {"path": str(path), "mounted": False, "storage": "UNKNOWN"}
        else:
            entry = volume_identity(path if path.exists() else path.parent)
            entry["path"] = str(path)
        if spec["kind"] == "ENROLLED_DRIVE":
            expected = self.environment.get("MATCHFORGE_BACKUP_VOLUME_UUID") or os.environ.get(
                "MATCHFORGE_BACKUP_VOLUME_UUID"
            )
            entry["expected_volume_uuid"] = expected
            entry["identity_verified"] = (
                target is not None
                and entry.get("storage") == "EXTERNAL"
                and entry.get("volume_uuid") == expected
            )
        return entry

    def check_integrity(self, destinations: list[ResticDestination]) -> None:
        """Read a twentieth of each primary repository's data at the configured interval."""
        catalog = self.catalog()
        now = self.clock()
        for target in destinations:
            if target.policy is None:
                continue
            last = catalog["checks"].get(target.repository_id)
            if last and now - parse_time(last) < timedelta(days=self.config.integrity_check_days):
                continue
            self.clear_stale_locks(target)
            self.run(target, "check", "--read-data-subset=1/20", timeout=7200)
            catalog["checks"][target.repository_id] = iso(now)
        self.save_catalog(catalog)

    def release_dump(
        self, database: str, extra_dump_args: tuple[str, ...] = ()
    ) -> tuple[list[str], dict[str, str]]:
        dump_args = ("--dbname", database, "--format=custom", "--compress=0", *extra_dump_args)
        return self.database_command("pg_dump", dump_args)

    def dump_cluster(self, database: str) -> str:
        """The cluster pg_dump would read, through the same container, role and port."""
        from scripts.cluster_identity import IDENTITY_SQL

        command, environment = self.database_command(
            "psql",
            (
                "--dbname",
                database,
                "--no-psqlrc",
                "--tuples-only",
                "--no-align",
                "--command",
                IDENTITY_SQL,
            ),
        )
        try:
            result = subprocess.run(
                command,
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise Retry("Could not read the cluster identity of the backup source.") from error
        return result.stdout.strip()

    def require_dump_cluster(self, database: str) -> None:
        from scripts.cluster_identity import IdentityMismatch, require

        try:
            require({"backup": self.dump_cluster(database)}, self.config.database_system_identifier)
        except IdentityMismatch as error:
            raise Block(f"{error} Nothing was backed up.") from None

    def database_command(
        self, program: str, args: tuple[str, ...]
    ) -> tuple[list[str], dict[str, str]]:
        """Run ``program`` against the operating database as the backup role."""
        dump_args = args
        environment = {**os.environ, **self.environment}
        if self.config.backup_role_env is None:
            return self.compose(program, *dump_args), environment

        from scripts.capture_architecture_v2_baseline import compose_command

        try:
            password = load_environment(self.config.backup_role_env).get(
                "MATCHFORGE_DB_PASSWORD_RECOVERY"
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Block("Could not read the release backup role environment.") from None
        if not password:
            raise Block("The release backup role environment has no recovery password.")

        environment.update(PGPASSWORD=password, PGAPPNAME="matchforge-release-backup")
        command = compose_command(
            program,
            "--host",
            "127.0.0.1",
            "--port",
            "5432",
            *dump_args,
            username="matchforge_recovery",
            forward_env=("PGPASSWORD", "PGAPPNAME"),
        )
        return command, environment

    def capture(
        self,
        target: ResticDestination,
        database: str,
        filename: str,
        release_id: str,
        *,
        extra_dump_args: tuple[str, ...] = (),
        extra_tags: tuple[str, ...] = (),
    ) -> tuple[str, int, str]:
        self.require_dump_cluster(database)
        dump_command, dump_environment = self.release_dump(
            database, extra_dump_args=extra_dump_args
        )
        tag_args: list[str] = []
        for tag in extra_tags:
            tag_args.extend(["--tag", tag])
        # Buffer outputs in files: a full pipe would stall the stream being written.
        with self.scratch() as report, self.scratch() as errors, contextlib.ExitStack() as children:
            dump = children.enter_context(
                subprocess.Popen(
                    dump_command,
                    cwd=ROOT,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    env=dump_environment,
                    start_new_session=True,
                )
            )
            children.callback(stop_running_process_group, dump)
            backup = children.enter_context(
                subprocess.Popen(
                    [
                        self.restic,
                        "--repo",
                        target.repository,
                        *self.restic_cache_args(target),
                        "backup",
                        "--json",
                        "--stdin",
                        "--stdin-filename",
                        filename,
                        "--tag",
                        self.TAG,
                        "--tag",
                        f"release:{release_id}",
                        *tag_args,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=report,
                    stderr=subprocess.DEVNULL,
                    env=target.environment,
                    start_new_session=True,
                )
            )
            children.callback(stop_running_process_group, backup)
            assert dump.stdout is not None and backup.stdin is not None
            try:
                with backup_capture_deadline(dump, backup):
                    digest, size = stream_digest(dump.stdout, backup.stdin)
                    backup.stdin.close()
                    failed = (dump.wait(), backup.wait()) != (0, 0)
            except BrokenPipeError as error:
                raise Retry("The release database dump or encrypted upload failed.") from error
            report.seek(0)
            output = report.read().decode()
            errors.seek(0)
            reason = errors.read().decode(errors="replace").strip().splitlines()
        if failed or size == 0:
            # pg_dump's own reason (such as "permission denied for table x") names the repair.
            raise Retry(
                "The release database dump or encrypted upload failed."
                + (f" pg_dump: {reason[-1][:300]}" if reason else "")
            )
        summary = [json.loads(line) for line in output.splitlines() if '"summary"' in line]
        if not summary or not SNAPSHOT.fullmatch(summary[-1].get("snapshot_id", "")):
            raise Retry("Restic did not report the release snapshot.")
        return digest, size, summary[-1]["snapshot_id"]

    def read_back(
        self, target: ResticDestination, snapshot: str, filename: str
    ) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [
                self.restic,
                "--repo",
                target.repository,
                *self.restic_cache_args(target),
                "dump",
                snapshot,
                f"/{filename}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=target.environment,
        )

    def verify(
        self,
        target: ResticDestination,
        snapshot: str,
        filename: str,
        digest: str,
        tables: Iterable[str] = (),
    ) -> int:
        """Read the encrypted copy back: checksum, then a full archive table of contents.

        Every table in ``tables`` must have its rows in the stored archive.
        """
        reader = self.read_back(target, snapshot, filename)
        output = self.scratch()
        listing = subprocess.Popen(
            self.compose("pg_restore", "--list"),
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.DEVNULL,
            env={**os.environ, **self.environment},
        )
        assert reader.stdout is not None and listing.stdin is not None
        try:
            copied, _ = stream_digest(reader.stdout, listing.stdin, sink_may_stop=True)
            with contextlib.suppress(BrokenPipeError):
                listing.stdin.close()
            failed = reader.wait(timeout=3600) != 0 or listing.wait(timeout=600) != 0
        finally:
            # A reader left running keeps its repository lock after a failure.
            for process in (reader, listing):
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=60)
        output.seek(0)
        contents = output.read().decode()
        if failed or copied != digest:
            raise Retry("The stored release point failed checksum verification.")
        if "TABLE DATA public goose_db_version" not in contents:
            raise Retry("The stored release point is missing the migration ledger.")
        if missing := missing_table_data(contents, tables):
            raise Retry(f"The stored release point is missing rows of {', '.join(missing)}.")
        return sum(1 for line in contents.splitlines() if line and not line.startswith(";"))

    def rehearse(
        self,
        target: ResticDestination,
        point: dict[str, Any],
        observed: dict[str, Any],
        archive: Path | None = None,
        jobs: int = 1,
        migrations: list[Path] | None = None,
    ) -> dict[str, Any]:
        """Restore a verified point, retrying a failed parallel restore on a fresh volume."""
        started = time.monotonic()
        fallback = None
        try:
            tables, rehearsed = self.rehearse_once(
                target, point, observed, archive, jobs, migrations or []
            )
        except ParallelRestoreFailed as error:
            fallback = str(error)
            jobs = 1
            try:
                tables, rehearsed = self.rehearse_once(
                    target, point, observed, archive, jobs, migrations or []
                )
            except Retry as serial_error:
                raise Retry(f"{fallback} Serial fallback failed: {serial_error}") from serial_error
        return {
            "status": "PASS",
            "server_settings": "DISPOSABLE_BULK_LOAD",
            "football_tables": tables,
            "applied_migrations_match": True,
            "duration_seconds": elapsed(started),
            "network_isolated": True,
            "mode": (
                "STAGED_PARALLEL" if jobs > 1 else "STAGED_SERIAL" if archive else "SERIAL_STREAM"
            ),
            "jobs": jobs,
            "fallback": fallback,
            "migrations": rehearsed,
        }

    def launch_rehearsal(self, name: str, image: str, volume: list[str]) -> bool:
        """Start a disposable, network-less rehearsal server and wait for it to accept
        TCP connections. False when Docker refuses to start it."""
        user = self.environment["POSTGRES_USER"]
        started_container = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--network",
                "none",
                "--label",
                self.rehearsal_label,
                "--name",
                name,
                *volume,
                "-e",
                f"POSTGRES_USER={user}",
                "-e",
                # Only the maintenance database exists, so --create restores the original.
                "POSTGRES_DB=postgres",
                "-e",
                f"POSTGRES_PASSWORD={secrets.token_hex(16)}",
                "--shm-size",
                REHEARSAL_SHM,
                image,
                *REHEARSAL_SERVER_SETTINGS,
            ],
            capture_output=True,
            timeout=120,
            check=False,
        )
        if started_container.returncode != 0:
            return False
        # The image's initialization server listens only on its Unix socket.
        # Wait for the final server so it cannot shut down during pg_restore.
        for _ in range(60):
            if (
                subprocess.run(
                    ["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", user],
                    capture_output=True,
                ).returncode
                == 0
            ):
                return True
            time.sleep(2)
        raise Retry("The isolated restore database did not become ready.")

    def rehearse_once(
        self,
        target: ResticDestination,
        point: dict[str, Any],
        observed: dict[str, Any],
        archive: Path | None,
        jobs: int,
        migrations: list[Path] | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        """Restore and validate in a new disposable container, then rehearse migrations."""
        parallel = jobs > 1
        image = self.rehearsal_image()
        name = f"matchforge-release-rehearsal-{secrets.token_hex(4)}"
        user = self.environment["POSTGRES_USER"]
        mounted = "/rehearsal/archive.dump"
        volume = ["--volume", f"{archive}:{mounted}:ro"] if parallel else []
        try:
            if not self.launch_rehearsal(name, image, volume):
                if parallel:
                    raise ParallelRestoreFailed("Docker refused parallel restore startup.")
                raise Retry("The isolated restore container could not start.")
            free = container_free_bytes(name)
            needed = int(observed["database_bytes"]) + REHEARSAL_WAL_BYTES
            if free is not None and free < needed:
                raise Retry(
                    f"Docker has {free} bytes free for the isolated restore;"
                    f" the database and its WAL need {needed}."
                )
            restore = [
                "pg_restore",
                "--username",
                user,
                "--dbname",
                "postgres",
                "--create",
                "--no-owner",
                "--no-acl",
                "--exit-on-error",
            ]
            self.restore_archive(name, restore, target, point, archive, jobs, mounted)
            database = self.environment.get("POSTGRES_DB", "football")
            query = (
                "SELECT (SELECT count(*) FROM pg_tables WHERE schemaname='football'),"
                " (SELECT string_agg(version_id::text, ',' ORDER BY version_id) FROM"
                " (SELECT DISTINCT ON (version_id) version_id, is_applied FROM"
                " public.goose_db_version ORDER BY version_id, id DESC) v"
                " WHERE is_applied AND version_id <> 0)"
            )
            tables, versions = (
                subprocess.check_output(
                    ["docker", "exec", name, "psql", "-U", user, "-d", database, "-Atc", query],
                    text=True,
                )
                .strip()
                .split("|")
            )
            rehearsed = (
                self.rehearse_migrations(name, user, database, migrations) if migrations else None
            )
        finally:
            subprocess.run(
                ["docker", "rm", "-f", "--volumes", name], capture_output=True, check=False
            )
        restored = [int(v) for v in versions.split(",") if v]
        if int(tables) != observed["football_tables"] or restored != point["applied_migrations"]:
            raise Retry("Isolated restore differs from the operating database.")
        return int(tables), rehearsed

    def require_rehearsal_cluster(self, name: str, user: str, database: str) -> None:
        from scripts.cluster_identity import IDENTITY_SQL

        result = subprocess.run(
            [
                "docker",
                "exec",
                name,
                "psql",
                "-X",
                "-At",
                "-U",
                user,
                "-d",
                database,
                "-c",
                IDENTITY_SQL,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        found = result.stdout.strip()
        if result.returncode != 0 or not found:
            raise Retry("Could not read the rehearsal server's cluster identity.")
        if found == self.config.database_system_identifier:
            raise Block(
                f"The rehearsal container {name} reaches the operating cluster {found};"
                " no migration was rehearsed."
            )

    def rehearse_migrations(
        self,
        name: str,
        user: str,
        database: str,
        migrations: list[Path],
        guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Apply each migration's Up section to the restored copy, one transaction each.

        The copy is the release point itself, so row counts and triggers are production's.
        A migration that does not finish within the budget is stopped there. It refuses
        a container that reaches the operating cluster.
        """
        # A physical clone shares the operating cluster's identifier, so it brings its
        # own isolation guard instead of the identity check.
        if guard is not None:
            guard()
        else:
            self.require_rehearsal_cluster(name, user, database)
        budget = self.config.migration_budget_seconds
        results: list[dict[str, Any]] = []
        status = "PASS"
        started_all = time.monotonic()
        for path in sorted(migrations):
            version = int(path.name.split("_", 1)[0])
            started = time.monotonic()
            remaining = max(1.0, budget - (started - started_all))
            try:
                result = subprocess.run(
                    [
                        "docker",
                        "exec",
                        "-i",
                        name,
                        "psql",
                        "-X",
                        "-q",
                        "-U",
                        user,
                        "-d",
                        database,
                        "-v",
                        "ON_ERROR_STOP=1",
                        "--single-transaction",
                    ],
                    input=goose_up_sql(path.read_text()).encode(),
                    capture_output=True,
                    timeout=remaining,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                results.append(
                    {"version": version, "status": "TIMEOUT", "seconds": elapsed(started)}
                )
                status = "TIMEOUT"
                break
            except ValueError as error:
                results.append(
                    {"version": version, "status": "NOT_REHEARSED", "detail": str(error)}
                )
                status = "NOT_REHEARSED"
                break
            entry: dict[str, Any] = {
                "version": version,
                "status": "PASS" if result.returncode == 0 else "FAIL",
                "seconds": elapsed(started),
            }
            if result.returncode != 0:
                lines = result.stderr.decode(errors="replace").strip().splitlines()
                entry["error"] = lines[-1][:300] if lines else "no output"
                results.append(entry)
                status = "FAIL"
                break
            results.append(entry)
        return {
            "status": status,
            "budget_seconds": budget,
            "factor": self.config.migration_rehearsal_factor,
            "total_seconds": elapsed(started_all),
            "migrations": results,
        }

    def restore_archive(
        self,
        name: str,
        restore: list[str],
        target: ResticDestination,
        point: dict[str, Any],
        archive: Path | None,
        jobs: int,
        mounted: str,
    ) -> None:
        if jobs > 1:
            self.restore_in_parallel(name, restore, point, jobs, mounted)
            return
        reader: subprocess.Popen[bytes] | None = None
        source: IO[bytes]
        try:
            with contextlib.ExitStack() as resources:
                command = ["docker", "exec", "-i", name, *restore]
                if archive is not None:
                    source = resources.enter_context(archive.open("rb"))
                else:
                    reader = self.read_back(target, point["snapshot_id"], point["filename"])
                    assert reader.stdout is not None
                    source = resources.enter_context(reader.stdout)
                result = subprocess.run(
                    command, stdin=source, capture_output=True, timeout=7200, check=False
                )
                if result.returncode != 0 or (reader is not None and reader.wait(timeout=60) != 0):
                    lines = result.stderr.decode(errors="replace").strip().splitlines()
                    raise Retry(
                        "Isolated restore rehearsal failed: "
                        + (lines[-1][:200] if lines else "no output")
                    )
        except subprocess.TimeoutExpired as error:
            raise Retry("Isolated serial restore timed out.") from error
        finally:
            if reader is not None and reader.poll() is None:
                reader.kill()
                reader.wait(timeout=60)

    def restore_in_parallel(
        self, name: str, restore: list[str], point: dict[str, Any], jobs: int, mounted: str
    ) -> None:
        """Load every object of the staged archive, at most ``jobs`` at a time.

        The sections run in pg_restore's own order: definitions, rows, then indexes,
        constraints and triggers. Between them the rows of ``SPLIT_RESTORE_TABLE`` load
        over ``jobs`` connections instead of one. An archive without that table uses one
        ordinary parallel pg_restore.
        """
        deadline = time.monotonic() + 7200
        phases: dict[str, float] = {}

        def run(phase: str, arguments: list[str], stdin: bytes | None = None) -> bytes:
            started = time.monotonic()
            flags = ["-i"] if stdin is not None else []
            result = subprocess.run(
                ["docker", "exec", *flags, name, *arguments],
                input=stdin,
                capture_output=True,
                timeout=max(1.0, deadline - started),
                check=False,
            )
            phases[phase] = round(phases.get(phase, 0) + elapsed(started), 1)
            if result.returncode != 0:
                lines = result.stderr.decode(errors="replace").strip().splitlines()
                raise ParallelRestoreFailed(
                    f"Parallel pg_restore exited with status {result.returncode}"
                    f" ({phase}: {lines[-1][:200] if lines else 'no output'})."
                )
            return result.stdout

        parallel = ["--jobs", str(jobs), mounted]
        try:
            listing = run("list", ["pg_restore", "--list", mounted]).decode().splitlines()
            split = [
                line for line in listing if f" TABLE DATA football {SPLIT_RESTORE_TABLE} " in line
            ]
            if len(split) != 1:
                run("all", [*restore, *parallel])
                return
            for file, entries in (
                ("rows", [line for line in listing if line not in split]),
                ("split", split),
            ):
                content = ("\n".join(entries) + "\n").encode()
                run("list", ["sh", "-c", f"cat > /tmp/{file}.list"], content)
            user = self.environment["POSTGRES_USER"]
            database = self.environment.get("POSTGRES_DB", "football")
            into = [
                "pg_restore",
                "--username",
                user,
                "--dbname",
                database,
                "--no-owner",
                "--no-acl",
                "--exit-on-error",
            ]
            run("definitions", [*restore, "--section=pre-data", mounted])
            run("rows", [*into, "--section=data", "--use-list=/tmp/rows.list", *parallel])
            script = ["bash", "-c", SPLIT_RESTORE_SCRIPT, "split-restore", mounted]
            run("split_rows", [*script, "/tmp/split.list", user, database, str(jobs)])
            run("indexes_and_constraints", [*into, "--section=post-data", *parallel])
        except subprocess.TimeoutExpired as error:
            raise ParallelRestoreFailed("Parallel pg_restore timed out.") from error
        finally:
            point["timings"]["restore_phases"] = phases


def elapsed(started: float) -> float:
    return round(time.monotonic() - started, 1)


def docker_cpus() -> int | None:
    with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
        return int(
            subprocess.run(
                ["docker", "info", "--format", "{{.NCPU}}"],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            ).stdout.strip()
        )
    return None


def container_free_bytes(name: str) -> int | None:
    """Free bytes on the rehearsal container's data filesystem (Docker's disk)."""
    with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError, IndexError):
        output = subprocess.run(
            # The data directory's parent exists in every image version (18 moved PGDATA).
            ["docker", "exec", name, "df", "-Pk", "/var/lib/postgresql"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout
        return int(output.splitlines()[-1].split()[3]) * 1024
    return None


SNAPSHOT = re.compile(r"[0-9a-f]{64}")


@contextlib.contextmanager
def agent_heartbeat(lock: IO[str]) -> Iterator[None]:
    """Update the open lock's timestamp while a single cycle owns it."""
    stop = threading.Event()
    fd = lock.fileno()

    def refresh() -> None:
        while not stop.wait(30):
            os.utime(fd, None)

    os.utime(fd, None)
    thread = threading.Thread(target=refresh, name="release-heartbeat")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def kill_process_group(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)


def stop_running_process_group(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        kill_process_group(process)


@contextlib.contextmanager
def backup_capture_deadline(*processes: subprocess.Popen[bytes]) -> Iterator[None]:
    expired = threading.Event()

    def expire() -> None:
        expired.set()
        for process in processes:
            kill_process_group(process)

    # The pipe can block before wait() sees either process, so the deadline
    # covers the transfer itself as well as both exit statuses.
    timer = threading.Timer(BACKUP_CAPTURE_TIMEOUT_SECONDS, expire)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()
        if expired.is_set():
            raise Retry("The release database dump and encrypted upload timed out.")


def stream_digest(
    source: IO[bytes], sink: IO[bytes], sink_may_stop: bool = False
) -> tuple[str, int]:
    """Hash every byte of ``source`` while copying it to ``sink``.

    ``pg_restore --list`` stops reading once it has the table of contents; with
    ``sink_may_stop`` the rest of the stream is still read and hashed.
    """
    digest, size, open_sink = hashlib.sha256(), 0, True
    while chunk := source.read(4 << 20):
        digest.update(chunk)
        size += len(chunk)
        if open_sink:
            try:
                sink.write(chunk)
            except BrokenPipeError:
                if not sink_may_stop:
                    raise
                open_sink = False
    return digest.hexdigest(), size


# ---------------------------------------------------------------------------
# The release state machine.


def legacy_ci_failure(record: dict[str, Any]) -> bool:
    return (record["state"], record["step"], record["gates"]["ci"]) == ("FAILED", "CI", "FAIL")


@dataclass
class Agent:
    config: Config
    github: GitHub
    git: Git
    builder: Builder
    database: Database
    services: Services
    backups: Backups
    clock: Callable[[], datetime] = utcnow
    sleep: Callable[[float], None] = time.sleep
    state: dict[str, Any] = field(default_factory=dict)
    read_environment: Callable[[], dict[str, str]] | None = None
    # The agent's own config file; the operations service is started with it.
    config_path: Path | None = None
    launch_agents: Path = field(default_factory=lambda: Path.home() / "Library/LaunchAgents")
    launchctl: Callable[[list[str]], int] | None = None

    @property
    def state_path(self) -> Path:
        return self.config.state_dir / "state.json"

    @contextlib.contextmanager
    def locked(self) -> Iterator[bool]:
        self.config.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.config.state_dir / "agent.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                with agent_heartbeat(handle):
                    yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def load(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {"schema_version": SCHEMA_VERSION, "running": None, "releases": []}
        value: dict[str, Any] = json.loads(self.state_path.read_text())
        if value.get("schema_version") not in {1, 2, SCHEMA_VERSION}:
            raise ValueError("Unsupported release state version.")
        return value

    def save(self) -> None:
        self.state.update(schema_version=SCHEMA_VERSION, updated_at=iso(self.clock()))
        for record in self.state["releases"]:
            record["retry_action"] = self.retry_action(record)
        write_private(self.state_path, self.state)

    def event(
        self,
        record: dict[str, Any] | None,
        kind: str,
        detail: str,
        *,
        included_merges: list[dict[str, Any]] | None = None,
    ) -> None:
        entry: dict[str, Any] = {"at": iso(self.clock()), "event": kind, "detail": detail}
        if record is not None:
            entry |= {
                "release_id": record["release_id"],
                "sha": record["sha"],
                "state": record["state"],
            }
            record.setdefault("events", []).append(entry)
            record["events"] = record["events"][-30:]
        if included_merges is not None:
            entry = entry | {"included_merges": included_merges}
        with (self.config.state_dir / "ledger.jsonl").open("a") as ledger:
            ledger.write(json.dumps(entry, sort_keys=True) + "\n")
            ledger.flush()
            os.fsync(ledger.fileno())

    def install(self, baseline: str) -> None:
        """Adopt a merged, CI-validated commit as the release the services start from."""
        with self.locked() as acquired:
            if not acquired:
                raise SystemExit("Another release agent cycle is running.")
            self.state = self.load()
            if self.state.get("running"):
                raise SystemExit("The release agent is already installed.")
            self.git.fetch()
            if not SHA.fullmatch(baseline) or not self.git.on_branch(baseline):
                raise SystemExit("The baseline must be a full first-parent commit on the branch.")
            result = self.github.checks(baseline)
            if result.status != "SUCCESS":
                raise SystemExit(f"Baseline CI is not successful: {result.detail}")
            record = self.new_record(baseline, "BASELINE")
            # Adopting the baseline changes no data; the first cycle verifies the services.
            record["gates"].update(ci="PASS", backup="NOT_REQUIRED", migration="NOT_REQUIRED")
            self.state["releases"].append(record)
            self.step_prepare(record)
            point_symlink(
                self.config.releases_root / "current", self.config.releases_root / baseline
            )
            record.update(
                state="SUCCEEDED", step="VERIFY", outcome="Adopted as the baseline release."
            )
            self.state["running"] = {
                "sha": baseline,
                "release_id": record["release_id"],
                "verified": False,
                "migration_version": None,
                "deployed_at": None,
            }
            self.state["schema_sha"] = baseline
            self.event(record, "INSTALLED", "Baseline release prepared; start the services once.")
            self.save()

    def cycle(self) -> str:
        with self.locked() as acquired:
            if not acquired:
                return "BUSY"
            self.state = self.load()
            agent = self.state.setdefault("agent", {})
            agent.update(last_cycle_at=iso(self.clock()), deployment_pause_supported=True)
            if not self.state.get("running"):
                agent["message"] = "Install the release agent with a baseline commit first."
                self.save()
                return "NOT_INSTALLED"
            self.ensure_operation_service()
            adoption = None
            try:
                self.adopt_operations()
                self.adopt_declared()
            except Block as reason:
                adoption = str(reason)
            worked = self.process_releases()
            if adoption and not agent.get("message"):
                # process_releases resets the message; keep the adoption blocker visible.
                agent["message"] = adoption
            operations.update_milestones(self.state, self.config.state_dir)
            self.observe_recovery()
            self.publish_released_pulls()
            agent["activity"] = "WAITING"
            self.save()
            idle = not worked and (
                self.deployment_paused()
                or not any(r["state"] != "CI_FAILED" for r in self.open_records())
            )
            self.maintain_build_cache(idle)
            pruning = self.maintain_release_dirs(idle)
            if pruning.get("stopped") == maintenance_budget.DEPLOYMENT_WAITING:
                # Deploy first: the next cycle releases the merge, then maintenance resumes.
                return "OK"
            self.maintain_artifacts(idle)
            self.maintain_backups(idle)
            return "OK"

    def local_undeclared_exemptions(self) -> dict[str, dict[str, Any]]:
        """Owner-approved operation-declaration exemptions recorded via Admin (#1083)."""
        directory = self.config.state_dir / EXEMPTION_DIR
        if not directory.is_dir():
            return {}
        exemptions: dict[str, dict[str, Any]] = {}
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(owner_only(path).read_text())
                if not isinstance(data, dict):
                    continue
                sha = data.get("sha")
                pull = data.get("pull_request")
                code = data.get("code")
                reason = data.get("reason")
                exempted_by = data.get("exempted_by")
                exempted_at = data.get("exempted_at")
                if (
                    not isinstance(sha, str)
                    or not SHA.fullmatch(sha)
                    or sha != path.stem
                    or isinstance(pull, bool)
                    or not isinstance(pull, int)
                    or pull <= 0
                    or code not in EXEMPTABLE_DECLARATION_CODES
                    or not isinstance(reason, str)
                    or not reason.strip()
                    or len(reason) > 1000
                    or exempted_by != "admin-owner"
                    or not isinstance(exempted_at, str)
                ):
                    continue
                parse_time(exempted_at)
                exemptions[sha] = {
                    "sha": sha,
                    "pull_request": pull,
                    "code": code,
                    "reason": reason.strip(),
                    "exempted_by": exempted_by,
                    "exempted_at": exempted_at,
                }
            except (OSError, ValueError, TypeError):
                continue
        return exemptions

    def undeclared_merges(self, target: str) -> dict[str, int]:
        """Reviewed exemptions from the candidate being deployed (#441) and Admin (#1083).

        The candidate is the owner-merged commit this release installs, so its
        reviewed list is authoritative; the agent's own copy applies only to a
        candidate that predates the data file. Owner-approved Admin exemptions
        are merged for commits not yet exempted in git.
        """
        raw = self.git.show(target, operations.UNDECLARED_PATH)
        if raw is None:
            result = dict(operations.UNDECLARED_MERGES)
        else:
            try:
                result = operations.parse_undeclared(raw)
            except ValueError as error:
                raise Block(
                    f"Invalid undeclared-merge exemptions in {target[:12]}: {error}"
                ) from error
        for sha, entry in self.local_undeclared_exemptions().items():
            result.setdefault(sha, entry["pull_request"])
        return result

    def _agent_task_registrations(self) -> list[dict[str, Any]]:
        reader = getattr(self.github, "agent_task_registrations", None)
        if reader is None:
            return []
        try:
            return list(reader())
        except Exception:  # noqa: BLE001 - missing registration metadata falls back to PR/Git signals
            return []

    def _child_merge_count(self, sha: str) -> int:
        try:
            out = self.git.run(
                "rev-list", "--count", "--merges", "--first-parent", f"{sha}^1..{sha}^2"
            )
            return int(out)
        except (ValueError, subprocess.CalledProcessError):
            return 0

    def detect_mother_pr_for_merge(self, merge: dict[str, Any]) -> dict[str, Any]:
        return operations.detect_mother_pr(
            merge.get("pull_request"),
            self._agent_task_registrations(),
            child_merge_count=self._child_merge_count(merge["sha"]),
        )

    def _live_operation_progress(self, definitions: dict[str, Any]) -> dict[str, Any]:
        progress = dict(self.state.get("operation_progress", {}))
        for key in definitions:
            disk = operations.read_status(self.config.state_dir, key)
            if disk.get("status") in operations.SETTLED or key not in progress:
                progress[key] = disk
        return progress

    def _resolve_mother_pr_merge(
        self,
        sha: str,
        merge: dict[str, Any],
        detection: dict[str, Any],
        existing_definitions: dict[str, Any] | None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            base = self.git.run("rev-parse", f"{sha}^1")
            migrations = operations.git_migrations(self.git.run, sha)
            paths, manifest_blockers = operations.mother_pr_manifest_changes(
                self.git.run, base, sha
            )
            manifests = [(path, self.git.show(sha, path) or "") for path in paths]
        except (ValueError, subprocess.CalledProcessError) as error:
            return [], {
                "applied": False,
                "pr_number": detection["pr_number"],
                "head_ref": detection["head_ref"],
                "task_issue": detection["task_issue"],
                "detection_signals": detection["signals"],
                "reason": detection["reason"],
                "manifests_inspected": 0,
                "ignored_none_manifests": 0,
                "skipped_operations": [],
                "deferred_operations": [],
                "blockers": [
                    {"code": "GIT_INSPECTION_FAILED", "detail": str(error), "manifest": ""}
                ],
                "evaluated_at": iso(self.clock()),
            }
        known = (
            self.state.get("operations", {})
            if existing_definitions is None
            else existing_definitions
        )
        progress = self._live_operation_progress(known)
        pr_number = (merge.get("pull_request") or {}).get("number") or 0
        accepted, summary = operations.resolve_mother_pr_operations(
            sha, pr_number, manifests, migrations, known, progress, manifest_blockers
        )
        return accepted, {
            "applied": not bool(summary["blockers"]),
            "pr_number": detection["pr_number"],
            "head_ref": detection["head_ref"],
            "task_issue": detection["task_issue"],
            "detection_signals": detection["signals"],
            "reason": detection["reason"],
            **summary,
            "evaluated_at": iso(self.clock()),
        }

    def resolve_merge_operations(
        self,
        merge: dict[str, Any],
        undeclared: dict[str, int] | None = None,
        existing_definitions: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        sha = merge["sha"]
        if not self.git.show(sha, "scripts/release_operations.py"):
            return [], None
        detection = self.detect_mother_pr_for_merge(merge)
        if detection["is_mother_pr"]:
            return self._resolve_mother_pr_merge(sha, merge, detection, existing_definitions)

        exempt = operations.UNDECLARED_MERGES if undeclared is None else undeclared
        if sha in exempt:
            if exempt[sha] != merge["pull_request"]["number"]:
                raise Block(
                    f"Undeclared-merge exemption for {sha[:12]} names PR #{exempt[sha]},"
                    f" not the merged PR #{merge['pull_request']['number']}."
                )
            return [], None  # Reviewed: no post-deployment operation (#448).
        try:
            base = self.git.run("rev-parse", f"{sha}^1")
            migrations = operations.git_migrations(self.git.run, sha)
            declared = [
                operation
                for path in operations.changed_manifests(self.git.run, base, sha)
                for operation in operations.parse_manifest(
                    self.git.show(sha, path) or "", migrations
                )
            ]
            for operation in declared:
                origin = (operation["id"], sha, merge["pull_request"]["number"])
                if origin not in operations.REVIEWED_LEGACY_OPERATIONS:
                    operations.validate_new_declaration(operation)
        except ValueError as error:
            message = f"Invalid operation declaration for {sha[:12]}: {error}"
            pr_number = (merge.get("pull_request") or {}).get("number")
            if isinstance(pr_number, int) and not isinstance(pr_number, bool) and pr_number > 0:
                code = (
                    "MISSING_OPERATION_DECLARATION"
                    if str(error)
                    == "Each PR must add one uniquely named operation declaration JSON file."
                    else "INVALID_OPERATION_DECLARATION"
                )
                raise ExemptableBlock(
                    message, code=code, merge_sha=sha, pull_request=pr_number
                ) from error
            raise Block(message) from error
        except subprocess.CalledProcessError as error:
            raise Block(f"Invalid operation declaration for {sha[:12]}: {error}") from error
        return [
            operations.bind_origin(operation, sha, merge["pull_request"]["number"])
            for operation in declared
        ], None

    def operations_for_merge(
        self, merge: dict[str, Any], undeclared: dict[str, int] | None = None
    ) -> list[dict[str, Any]]:
        entries, exemption = self.resolve_merge_operations(merge, undeclared)
        if exemption is not None and exemption["blockers"]:
            first = exemption["blockers"][0]
            raise Block(
                f"Mother PR #{exemption.get('pr_number')} safeguard blocked: {first['detail']}"
            )
        return entries

    def _record_manual_undeclared_exemptions(
        self, target: dict[str, Any], applied_manual: list[dict[str, Any]]
    ) -> None:
        if not applied_manual:
            return
        existing_shas = {item.get("sha") for item in target.get("undeclared_exemptions") or []}
        target["undeclared_exemptions"] = applied_manual
        for item in applied_manual:
            if item["sha"] not in existing_shas:
                self.event(
                    target,
                    "UNDECLARED_MERGE_EXEMPTED",
                    f"Applied owner exemption for PR #{item['pull_request']} "
                    f"({item['sha'][:12]}): {item['reason']}",
                )

    def _record_mother_pr_exemptions(
        self,
        target: dict[str, Any],
        included: list[dict[str, Any]],
        exemptions: dict[str, dict[str, Any]],
    ) -> None:
        if not exemptions:
            return
        latest_exemption = exemptions.get(target["sha"]) or next(
            exemptions[merge["sha"]] for merge in reversed(included) if merge["sha"] in exemptions
        )
        target["mother_pr_exemption"] = latest_exemption
        self.event(
            target,
            "MOTHER_PR_EXEMPTION_APPLIED",
            f"Applied automatic mother PR exemption for"
            f" PR #{latest_exemption.get('pr_number')}:"
            f" {len(latest_exemption['deferred_operations'])} deferred,"
            f" {len(latest_exemption['skipped_operations'])} skipped,"
            f" {latest_exemption['ignored_none_manifests']} NONE ignored.",
        )

    def register_operations(self, target: dict[str, Any], included: list[dict[str, Any]]) -> None:
        definitions = self.state.setdefault("operations", {})
        local_exemptions = self.local_undeclared_exemptions()
        undeclared = self.undeclared_merges(target["sha"])
        working_definitions = dict(definitions)
        by_sha: dict[str, list[dict[str, Any]]] = {}
        exemptions: dict[str, dict[str, Any]] = {}
        applied_manual: list[dict[str, Any]] = []
        for merge in included:
            entries, exemption = self.resolve_merge_operations(
                merge, undeclared, existing_definitions=working_definitions
            )
            by_sha[merge["sha"]] = entries
            if merge["sha"] in local_exemptions and undeclared.get(merge["sha"]) == (
                merge.get("pull_request") or {}
            ).get("number"):
                applied_manual.append(local_exemptions[merge["sha"]])
            if exemption is not None:
                exemptions[merge["sha"]] = exemption
                if exemption["blockers"]:
                    target["mother_pr_exemption"] = exemption
                    self.event(
                        target,
                        "MOTHER_PR_EXEMPTION_BLOCKED",
                        f"Mother PR #{exemption.get('pr_number')} blocked:"
                        f" {exemption['blockers'][0]['detail']}",
                    )
                    self.save()
                    raise Block(
                        f"Mother PR #{exemption.get('pr_number')} safeguard blocked:"
                        f" {exemption['blockers'][0]['detail']}"
                    )
            for entry in entries:
                working_definitions[entry["id"]] = entry
        entries = [entry for declared in by_sha.values() for entry in declared]
        try:
            combined = operations.merge_definitions(definitions, entries)
        except ValueError as error:
            raise Block(str(error)) from error
        definitions.update(combined)
        for origin in self.state["releases"]:
            if origin["sha"] in by_sha:
                origin["operation_ids"] = [entry["id"] for entry in by_sha[origin["sha"]]]
            if origin["sha"] in exemptions:
                origin["mother_pr_exemption"] = exemptions[origin["sha"]]
        self._record_mother_pr_exemptions(target, included, exemptions)
        self._record_manual_undeclared_exemptions(target, applied_manual)
        target["operation_ids"] = [entry["id"] for entry in entries]

    def open_handlers(self) -> set[str]:
        """Handlers with registered work that is not settled (failed work may be retried)."""
        progress = self.state.get("operation_progress", {})
        return {
            operation["handler"]
            for key, operation in self.state.get("operations", {}).items()
            if progress.get(key, {}).get("status") not in operations.SETTLED
        }

    def check_open_handlers(self, sha: str) -> None:
        """A release may not silently strand an earlier release's unfinished work."""
        progress = self.state.get("operation_progress", {})
        open_operations = [
            operation
            for key, operation in self.state.get("operations", {}).items()
            if progress.get(key, {}).get("status") not in operations.SETTLED
        ]
        source = self.git.show(sha, "scripts/release_operations.py") or ""
        if stranded := operations.unregistered(open_operations, source):
            raise Block(
                f"{sha[:12]} no longer registers the handler of unfinished operation"
                f" {', '.join(stranded)}. Finish it, or record an owner disposition first."
            )

    def adopt_declared(self) -> None:
        """Register reviewed adoptions from the serving release (adopted-operations.json).

        Earlier merges that needed work their handler did not yet exist for are
        bound to their own merge and pull request, then activated on the
        serving release. An operation already registered is never reset.
        """
        running = self.state["running"]
        definitions = self.state.setdefault("operations", {})
        fresh = [entry for entry in self.adoptable(running) if entry["id"] not in definitions]
        if not fresh:
            return
        records = {record["sha"]: record for record in self.state["releases"]}
        for entry in fresh:
            pull = (records.get(entry["merge_sha"], {}).get("pull_request") or {}).get("number")
            if pull not in (None, entry["source_pr"]):
                raise Block(
                    f"Adopted operation {entry['id']} names PR #{entry['source_pr']},"
                    f" but {entry['merge_sha'][:12]} merged PR #{pull}."
                )
        try:
            definitions.update(operations.merge_definitions(definitions, fresh))
        except ValueError as error:
            raise Block(str(error)) from error
        activated = self.state.setdefault("operation_activation", {})
        for entry in fresh:
            origin = records.get(entry["merge_sha"])
            if origin is not None:
                ids = origin.setdefault("operation_ids", [])
                if entry["id"] not in ids:
                    ids.append(entry["id"])
                origin.pop("operations_completed_at", None)
            activated[entry["id"]] = {
                "serving_sha": running["sha"],
                "cutoff": running.get("deployed_at") or iso(self.clock()),
                "adopted": True,
            }
            self.event(
                origin,
                "OPERATION_ADOPTED",
                f"Adopted {entry['id']} from PR #{entry['source_pr']} and activated it.",
            )
        self.wake_worker()
        self.save()

    def adoptable(self, running: dict[str, Any]) -> list[dict[str, Any]]:
        """The serving release's reviewed adoptions, each shipped by that release."""
        if not running.get("verified"):
            return []
        raw = self.git.show(running["sha"], operations.ADOPTED_PATH)
        if raw is None:
            return []
        try:
            adopted = operations.parse_adopted(
                raw, operations.git_migrations(self.git.run, running["sha"])
            )
            for entry in adopted:
                self.git.run("merge-base", "--is-ancestor", entry["merge_sha"], running["sha"])
        except subprocess.CalledProcessError as error:
            raise Block(
                f"An adopted operation in {running['sha'][:12]} names a merge the serving"
                " release does not contain."
            ) from error
        except ValueError as error:
            raise Block(f"Invalid adopted operations in {running['sha'][:12]}: {error}") from error
        return adopted

    def ensure_operation_service(self) -> None:
        """Install and load the operations service (com.matchforge.operations) once.

        The agent never runs operations; this keeps their executor present. A
        changed property list is rewritten and the job reloaded (an interrupted
        worker step resumes from its checkpoint; detached jobs are unaffected).
        A disabled job (``make services-stop``) fails to load and is reported,
        never a reason to stop releasing.
        """
        import plistlib

        if self.config_path is None or self.launchctl is None:
            return
        job = launchd_jobs(self.config, self.config_path)["operations"]
        label, path = job["Label"], self.launch_agents / f"{job['Label']}.plist"
        domain = f"gui/{os.getuid()}"
        record = self.state.setdefault("agent", {}).setdefault("operation_service", {})
        rendered = plistlib.dumps(job)
        try:
            changed = not path.is_file() or path.read_bytes() != rendered
            loaded = self.launchctl(["print", f"{domain}/{label}"]) == 0
            if changed:
                if loaded and self.launchctl(["bootout", f"{domain}/{label}"]) != 0:
                    raise OSError("launchctl bootout failed")
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
                temporary.write_bytes(rendered)
                temporary.chmod(0o600)
                os.replace(temporary, path)
                loaded = False
            if not loaded:
                (self.config.state_dir / "logs").mkdir(mode=0o700, parents=True, exist_ok=True)
                if self.launchctl(["bootstrap", domain, str(path)]) != 0:
                    raise OSError("launchctl bootstrap failed (the job may be disabled)")
                record["loaded_at"] = iso(self.clock())
        except OSError as error:
            record.update(status="UNAVAILABLE", reason=str(error), checked_at=iso(self.clock()))
            return
        record.update(status="LOADED", reason=None, label=label, checked_at=iso(self.clock()))

    def wake_worker(self) -> None:
        """Ask the operation supervisor to start a worker now, not at its next interval."""
        (self.config.state_dir / "operation-wake").touch()

    def adopt_operations(self) -> None:
        """Reconcile the cutover that first activated this agent and historical V4."""
        if self.state.get("operation_registry_active"):
            return
        running = self.state["running"]
        if not running.get("verified") or not self.git.show(
            running["sha"], "scripts/release_operations.py"
        ):
            return
        records = {record["sha"]: record for record in self.state["releases"]}
        current = records[running["sha"]]
        incident = records.get(operations.V4_MERGE)
        if incident and incident["state"] == "SUCCEEDED":
            operation = operations.V4_DECLARATION
            self.state.setdefault("operations", {})[operation["id"]] = operations.bind_origin(
                operation, operations.V4_MERGE, 369
            )
            incident.update(
                operation_ids=[operation["id"]], service_deployed_at=incident["finished_at"]
            )
        if "operation_ids" not in current:
            self.register_operations(current, current.get("included_merges", []))
        self.mark_service_deployed(current, current["finished_at"] or running["deployed_at"])
        self.state["operation_registry_active"] = True
        self.save()

    def mark_service_deployed(self, record: dict[str, Any], at: str) -> None:
        record["service_deployed_at"] = at
        if started := record.get("deployment_started_at"):
            record["deployment_duration_seconds"] = round(
                (parse_time(at) - parse_time(started)).total_seconds(), 1
            )
        shipped = {merge["sha"] for merge in record.get("included_merges", [])} - {record["sha"]}
        activated = self.state.setdefault("operation_activation", {})
        for origin in self.state["releases"]:
            if origin["sha"] in shipped and "operation_ids" in origin:
                origin["service_deployed_at"] = at
            for key in origin.get("operation_ids", []):
                if origin.get("service_deployed_at") and key not in activated:
                    activated[key] = {
                        "serving_sha": record["sha"],
                        "cutoff": origin["service_deployed_at"],
                    }
                    self.wake_worker()
        operations.update_milestones(self.state, self.config.state_dir)
        if self.open_handlers():
            self.wake_worker()

    def deployment_paused(self) -> bool:
        # A directory entry is the hold. Even an unreadable or malformed marker holds
        # releases. Only an absent entry enables deployment.
        try:
            (self.config.state_dir / DEPLOYMENT_PAUSE).lstat()
        except FileNotFoundError:
            return False
        return True

    def hold_before_cutover(self, record: dict[str, Any]) -> bool:
        if self.in_flight(record) or not self.deployment_paused():
            return False
        record.update(state="PENDING", step_started_at=None)
        return True

    def process_releases(self) -> bool:
        agent = self.state["agent"]
        record = self.committed_release()
        worked = False
        agent.update(activity="CHECKING", target_sha=None, blocked_on_sha=None, message="")
        self.save()
        try:
            self.verify_baseline()
            # Bound consecutive deployments/reselections so maintenance and
            # supervisor handoff still happen when the branch stays busy.
            for _ in range(3):
                if record is None:
                    self.publish_released_pulls()
                    commits = self.fetch_commits()
                    self.reconcile_retry_requests(set(self.eligible_commits(commits)))
                    record = self.select(commits, self.verified_prefix(commits))
                if record is None:
                    break
                agent["target_sha"] = record["sha"]
                if not self.in_flight(record) and self.deployment_paused():
                    break
                agent["activity"] = "WORKING"
                worked = True
                try:
                    self.advance(record)
                except Reselect as change:
                    if record["gates"]["ci"] == "PASS":
                        record["state"] = "PENDING"
                    record = change.target
                    agent["target_sha"] = record["sha"]
                    continue
                if record["state"] != "SUCCEEDED":
                    break
                self.save()
                record = None
                agent.update(activity="CHECKING", target_sha=None)
        except (Block, Retry) as reason:
            agent["message"] = str(reason)
        return worked

    def fetch_commits(self) -> list[str]:
        agent = self.state["agent"]
        try:
            self.git.fetch()
        except Retry:
            agent["remote"] = "UNAVAILABLE"
            raise
        agent.update(remote="AVAILABLE", message="")
        return self.discover()

    # -- released pull requests ---------------------------------------------

    def shipped_merges(self) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        """Yield unpublished merges with the healthy release that included them."""
        shipped_by: dict[str, Any] | None = None
        included: set[str] | None = None
        for record in reversed(self.state["releases"]):
            if record["kind"] != "MERGE":
                continue
            if record["state"] == "SUCCEEDED":
                shipped_by = record
                manifest = record.get("included_merges")
                included = {merge["sha"] for merge in manifest} if manifest is not None else None
            if shipped_by is None or record.get("pull_released"):
                continue
            if included is not None:
                if record["sha"] in included:
                    yield record, shipped_by
            elif record["state"] in {"SUCCEEDED", "SUPERSEDED"} and not (
                record.get("ci_failed_at") or record["gates"]["ci"] == "FAIL"
            ):
                # Releases from the previous agent have no inclusion manifest.
                yield record, shipped_by

    def publish_released_pulls(self) -> None:
        """List each pull request whose merge now runs in a verified release.

        Storage cleanup uses the branch and final commit to remove that pull
        request's worktree, temporary dumps and Compose containers.
        """
        path = self.config.state_dir / RELEASED_PULLS
        try:
            published: list[dict[str, Any]] = json.loads(path.read_text())
        except (OSError, ValueError):
            published = []
        added = False
        published_shas = {pull["merge_sha"] for pull in published}
        for record, shipped_by in self.shipped_merges():
            if record["sha"] in published_shas:
                record["pull_released"] = True
                continue
            pull = record.get("pull_request") or {}
            if not record.get("merge_pr_verified") or not pull.get("head_sha"):
                try:
                    pull = self.github.pull_request(record["sha"]) or {}
                except (Retry, KeyError, TypeError, AttributeError):
                    break  # the rest is published on a later cycle
                record["pull_request"] = pull or None
                record["merge_pr_verified"] = bool(pull)
            if pull:
                published.append(
                    pull
                    | {
                        "merge_sha": record["sha"],
                        "release_id": shipped_by.get("release_id"),
                        "released_at": iso(self.clock()),
                    }
                )
                added = True
                record["pull_released"] = True
        if added:
            write_private(path, published[-RELEASED_PULLS_LIMIT:])

    # -- shared build caches ------------------------------------------------

    @property
    def build_cache_root(self) -> Path:
        return self.config.releases_root / ".cache"

    @property
    def build_cache_request(self) -> Path:
        return self.config.state_dir / BUILD_CACHE_REQUEST

    def maintain_build_cache(self, idle: bool) -> None:
        """Report cache sizes and carry out an Admin prune request between releases.

        The API only records the request. Clearing runs here, under the agent
        lock and with no release open, so it can never remove a cache that a
        build is using. A cleared cache is refilled by the next build.
        """
        cache = self.state.setdefault("build_cache", {})
        changed = False
        request = self.read_cache_request()
        if request is not None and idle:
            cache["last_prune"] = self.prune_build_cache(request)
            self.build_cache_request.unlink(missing_ok=True)
            cache["pending"] = None
            cache.pop("observed_at", None)
            changed = True
        else:
            new_pending = (
                request | {"waiting_for": "the release in progress"}
                if request is not None
                else None
            )
            if "pending" not in cache or cache.get("pending") != new_pending:
                cache["pending"] = new_pending
                changed = True
        observed = cache.get("observed_at")
        if (
            observed is None
            or (self.clock() - parse_time(observed)).total_seconds() >= BUILD_CACHE_SAMPLE_SECONDS
        ):
            root = self.build_cache_root
            cache.update(
                root=str(root),
                observed_at=iso(self.clock()),
                entries=[
                    {"name": name, "bytes": directory_bytes(root / folder)}
                    for name, folder in BUILD_CACHES.items()
                ],
            )
            changed = True
        if changed:
            self.save()

    def read_cache_request(self) -> dict[str, Any] | None:
        path = self.build_cache_request
        if not path.exists():
            return None
        try:
            value = json.loads(owner_only(path).read_text())
            caches = value["caches"]
            if (
                not isinstance(caches, list)
                or not caches
                or len(set(caches)) != len(caches)
                or not set(caches) <= set(BUILD_CACHES)
            ):
                raise ValueError("unknown cache")
            return {
                "request_id": str(value["request_id"]),
                "requested_at": str(value["requested_at"]),
                "caches": caches,
            }
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            self.event(None, "BUILD_CACHE_REQUEST_REJECTED", "Discarded an invalid prune request.")
            return None

    def prune_build_cache(self, request: dict[str, Any]) -> dict[str, Any]:
        started, freed, cleared = self.clock(), 0, []
        status, detail = "SUCCEEDED", ""
        for name in request["caches"]:
            folder = self.build_cache_root / BUILD_CACHES[name]
            if not folder.exists():
                cleared.append(name)
                continue
            # Rename first so no partly deleted cache is ever visible by its name.
            doomed = folder.with_name(f".pruning-{folder.name}-{secrets.token_hex(4)}")
            try:
                size = directory_bytes(folder)
                folder.rename(doomed)
                remove_tree(doomed)
            except OSError as error:
                status, detail = "FAILED", f"{name}: {error.strerror or type(error).__name__}"
                break
            freed += size
            cleared.append(name)
        result = request | {
            "status": status,
            "detail": detail,
            "cleared": cleared,
            "freed_bytes": freed,
            "started_at": iso(started),
            "finished_at": iso(self.clock()),
        }
        self.event(
            None,
            "BUILD_CACHE_PRUNED" if status == "SUCCEEDED" else "BUILD_CACHE_PRUNE_FAILED",
            f"Cleared {', '.join(cleared) or 'nothing'}; freed {freed} bytes. {detail}".strip(),
        )
        return result

    @property
    def artifacts_root(self) -> Path:
        return self.config.releases_root / ".artifacts"

    def _release_dir_if_sha(self, sha: Any) -> Path | None:
        if isinstance(sha, str) and SHA.fullmatch(sha):
            rel = self.config.releases_root / sha
            if rel.is_dir():
                return rel
        return None

    def _protected_release_dirs(self) -> list[Path]:
        """Return every active, preparing, retained, or rollback-eligible release directory."""
        root = self.config.releases_root
        candidates: list[Path] = []
        for link_name in ("current", "previous"):
            link = root / link_name
            if link.exists() or link.is_symlink():
                with contextlib.suppress(OSError):
                    candidates.append(link.resolve())
        for base, match_sha in ((root, True), (root / ".superseded", False)):
            if not base.is_dir():
                continue
            for entry in base.iterdir():
                if entry.is_dir() and (not match_sha or SHA.fullmatch(entry.name)):
                    candidates.append(entry)
        shas = [
            (self.state.get(key) or {}).get("sha") for key in ("running", "previous_running")
        ] + [record.get("sha") for record in self.state.get("releases", [])]
        for sha in shas:
            if (rel := self._release_dir_if_sha(sha)) is not None:
                candidates.append(rel)
        return list(dict.fromkeys(candidates))

    def referenced_artifacts(self) -> set[Path]:
        """Collect resolved shared artifact paths referenced by any protected release."""
        if not self.artifacts_root.is_dir():
            return set()
        resolved_root = self.artifacts_root.resolve()
        referenced: set[Path] = set()
        for release_dir in self._protected_release_dirs():
            for rel_path in ("web/node_modules", "web/.next", ".venv"):
                link = release_dir / rel_path
                if not link.is_symlink():
                    continue
                with contextlib.suppress(OSError):
                    target = link.resolve()
                    if target.is_relative_to(resolved_root):
                        referenced.add(target)
        return referenced

    def _prune_artifact_kind(self, kind_dir: Path, referenced: set[Path]) -> tuple[int, int, int]:
        removed = 0
        staging_removed = 0
        freed_bytes = 0
        if not kind_dir.is_dir():
            return removed, staging_removed, freed_bytes
        for entry in sorted(kind_dir.iterdir()):
            name = entry.name
            is_temp = name.startswith((".staging.", ".corrupt.", ".pruning."))
            if not is_temp:
                with contextlib.suppress(OSError):
                    if entry.resolve() in referenced:
                        continue
            doomed = (
                entry
                if name.startswith(".pruning.")
                else entry.with_name(f".pruning-{name}-{secrets.token_hex(4)}")
            )
            try:
                size = directory_bytes(entry) if entry.is_dir() else entry.stat().st_size
                if doomed != entry:
                    entry.rename(doomed)
                if doomed.is_dir():
                    remove_tree(doomed)
                else:
                    doomed.unlink(missing_ok=True)
            except OSError:
                continue
            freed_bytes += size
            if is_temp:
                staging_removed += 1
            else:
                removed += 1
        return removed, staging_removed, freed_bytes

    def maintain_artifacts(self, idle: bool) -> dict[str, Any]:
        """Remove unreferenced shared web artifacts and abandoned staging trees while idle."""
        previous = self.state.get("artifact_gc") or {}
        if not idle:
            return previous
        referenced = self.referenced_artifacts()
        removed_total = 0
        staging_total = 0
        freed_total = 0
        if self.artifacts_root.is_dir():
            for kind in ("web-deps", "web-build", "python-env"):
                removed, staging_removed, freed = self._prune_artifact_kind(
                    self.artifacts_root / kind, referenced
                )
                removed_total += removed
                staging_total += staging_removed
                freed_total += freed
        summary = {
            "observed_at": iso(self.clock()),
            "referenced_count": len(referenced),
            "removed_count": removed_total,
            "staging_removed_count": staging_total,
            "freed_bytes": freed_total,
        }
        self.state["artifact_gc"] = summary
        if removed_total or staging_total or not previous:
            self.save()
        return summary

    def live_release_shas(self) -> set[str]:
        """Return release SHAs named in any running process's command line."""
        listing = subprocess.run(
            ["ps", "-axww", "-o", "command="], capture_output=True, text=True, check=False
        ).stdout
        root = re.escape(str(self.config.releases_root))
        return set(re.findall(rf"{root}/([0-9a-f]{{40}})", listing))

    def _retained_release_shas(self) -> set[str]:
        """SHAs whose directories release, rollback or operations may still need."""
        root = self.config.releases_root
        keep: set[str] = set()
        for link_name in ("current", "previous"):
            link = root / link_name
            with contextlib.suppress(OSError):
                if link.is_symlink() or link.exists():
                    keep.add(link.resolve().name)
        for key in ("running", "previous_running", "previous"):
            if isinstance(sha := (self.state.get(key) or {}).get("sha"), str):
                keep.add(sha)
        for record in self.state.get("releases", []):
            unfinished = record.get("state") not in TERMINAL
            operations_open = record.get("operation_ids") and not record.get(
                "operations_completed_at"
            )
            if (unfinished or operations_open) and isinstance(record.get("sha"), str):
                keep.add(record["sha"])
        return keep | self.live_release_shas()

    def _release_dir_candidates(
        self, retained: set[str]
    ) -> tuple[list[tuple[float, Path]], list[Path]]:
        """Unprotected SHA directories, newest first, and interrupted removals."""
        candidates: list[tuple[float, Path]] = []
        leftovers: list[Path] = []
        for entry in self.config.releases_root.iterdir():
            if entry.is_symlink() or not entry.is_dir():
                continue
            if entry.name.startswith(".pruning-release-"):
                leftovers.append(entry)
            elif SHA.fullmatch(entry.name) and entry.name not in retained:
                with contextlib.suppress(OSError):
                    candidates.append((entry.stat().st_mtime, entry))
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates, leftovers

    def _remove_release_dirs(
        self, doomed: list[Path], leftovers: list[Path]
    ) -> tuple[list[str], int, int, str | None]:
        """Rename each directory aside, then delete it, until pruning must yield.

        Interrupted removals finish first. Returns removed names, bytes freed, the
        number of directories left for a later cycle and why pruning stopped.
        """
        removed: list[str] = []
        freed = 0
        queue = leftovers + doomed
        budget = maintenance_budget.Budget(
            RELEASE_DIR_PRUNE_BUDGET.total_seconds(),
            self.git.new_merge_waiting,
            RELEASE_DIR_MERGE_CHECK_SECONDS,
        )
        for index, path in enumerate(queue):
            if index and (stopped := budget.stop_reason()):
                return removed, freed, len(queue) - index, stopped
            try:
                size = directory_bytes(path)
                target = path
                if not path.name.startswith(".pruning-release-"):
                    target = path.with_name(f".pruning-release-{path.name}-{secrets.token_hex(4)}")
                    path.rename(target)
                    removed.append(path.name)
                remove_tree(target)
            except OSError:
                continue
            freed += size
        return removed, freed, 0, None

    def maintain_release_dirs(self, idle: bool) -> dict[str, Any]:
        """Remove old release directories nothing serves, rolls back to or runs from.

        Runs only while idle, before artifact collection, so shared artifacts that
        only the removed releases referenced are freed in the same cycle. It yields
        to deployment (``stopped``) and resumes from the remaining directories.
        """
        previous = self.state.get("release_dir_gc") or {}
        root = self.config.releases_root
        if not idle or not root.is_dir():
            return previous
        retained = self._retained_release_shas()
        candidates, leftovers = self._release_dir_candidates(retained)
        cutoff = (self.clock() - RELEASE_DIR_MIN_AGE).timestamp()
        doomed = [path for mtime, path in candidates[RELEASE_DIR_KEEP:] if mtime < cutoff]
        removed, freed, deferred, stopped = self._remove_release_dirs(doomed, leftovers)
        summary = {
            "observed_at": iso(self.clock()),
            "retained_count": len(candidates) - len(doomed),
            "protected_count": len(retained),
            "removed_count": len(removed),
            "removed": removed[:50],
            "freed_bytes": freed,
            "deferred_count": deferred,
            "stopped": stopped,
        }
        self.state["release_dir_gc"] = summary
        if removed or leftovers or stopped or not previous:
            self.save()
            if removed:
                self.event(
                    None,
                    "RELEASE_DIRS_PRUNED",
                    f"Removed {len(removed)} old release directories.",
                )
        return summary

    def maintain_backups(self, idle: bool) -> None:
        """Scheduled points, integrity checks and copies run only between releases."""
        if idle and self.git.new_merge_waiting():
            return
        previous = self.state.get("backups") or {}

        def publish(status: dict[str, Any]) -> None:
            self.state["backups"] = previous | status | {"activity": "MAINTAINING"}
            self.save()

        try:
            with resource_lock(self.config.state_dir, "release-backups") as acquired:
                status = self.backups.maintain(idle, publish) if acquired else previous
                maintain_physical = getattr(self.backups, "maintain_physical", None)
                if (
                    acquired
                    and maintain_physical is not None
                    and not (idle and self.git.new_merge_waiting())
                ):
                    physical = maintain_physical(idle)
                    if physical is not None:
                        status = status | {"physical": physical}
        except Exception as error:  # noqa: BLE001 - maintenance must never stop releases
            status = previous | {"message": f"Backup maintenance failed: {type(error).__name__}."}
        updated = status | {"activity": "IDLE"}
        archive = self.archive_gate()
        if archive.enabled:
            # ``status`` may be the previous one, which already carries the archive's part.
            own = str(status.get("message") or "").split("PITR: ")[0].strip()
            part = f"PITR: {archive.message}" if archive.message else ""
            updated["message"] = f"{own} {part}".strip()
        if updated != previous:
            self.state["backups"] = updated
            self.save()

    def verify_baseline(self) -> None:
        running = self.state["running"]
        if running.get("verified"):
            return
        versions = self.probe_all(running["sha"], running["release_id"])
        if versions is None:
            raise Block(
                "The services are not yet running the adopted baseline release from the"
                " release directory. Complete the one-time service setup."
            )
        running.update(verified=True, deployed_at=versions["api"].get("deployed_at"))
        for record in self.state["releases"]:
            if record["kind"] == "BASELINE" and record["sha"] == running["sha"]:
                record["gates"]["service"] = "PASS"
        running["migration_version"] = max(self.database.applied(), default=None)
        self.event(
            None,
            "BASELINE_VERIFIED",
            f"Services report {running['sha']} ({running['release_id']}).",
        )

    def new_record(self, sha: str, kind: str = "MERGE") -> dict[str, Any]:
        now = self.clock()
        return {
            "deployment_started_at": None,
            "release_id": f"r{now:%Y%m%dT%H%M%S}-{sha[:8]}",
            "sha": sha,
            "kind": kind,
            "state": "PENDING",
            "step": "CI",
            "attempts": 0,
            "discovered_at": iso(now),
            "updated_at": iso(now),
            "gates": dict.fromkeys(GATES, "PENDING"),
        }

    def discover(self) -> list[str]:
        commits = self.git.merged_since(self.state["running"]["sha"])
        known = {r["sha"]: r for r in self.state["releases"]}
        for sha in commits:
            if sha not in known:
                record = self.new_record(sha)
                known[sha] = record
                self.event(record, "MERGE_DETECTED", "Merged into the release branch.")
            elif legacy_ci_failure(known[sha]):
                record = known[sha]
                record.update(
                    state="CI_FAILED",
                    ci_failed_at=record.get("finished_at"),
                    finished_at=None,
                    outcome=None,
                    duration_seconds=None,
                )
            elif "retry_action" not in known[sha] and known[sha]["step"] == "PREPARE":
                record = known[sha]
                if record["state"] == "FAILED" or record.get("next_attempt_at"):
                    record["retry_token"] = secrets.token_hex(16)
        # Keep the entire undeployed first-parent sequence, even if a backlog
        # exceeds the retained history. Older records remain ordered for cleanup.
        pending = set(commits)
        history = [r for r in self.state["releases"] if r["sha"] not in pending]
        retained = {r["sha"] for r in history[-HISTORY_LIMIT:]}
        self.state["releases"] = [
            r
            for r in history
            if r["sha"] in retained
            or (r.get("operation_ids") and not r.get("operations_completed_at"))
        ] + [known[sha] for sha in commits]
        return commits

    def eligible_commits(self, commits: list[str]) -> list[str]:
        cursor = self.state.get("deployment_cursor")
        if cursor is None or cursor == self.state["running"]["sha"]:
            return commits
        if cursor not in commits:
            raise Block("The most recent attempted release is outside the first-parent history.")
        return commits[commits.index(cursor) :]

    def open_records(self) -> list[dict[str, Any]]:
        return [
            r for r in self.state["releases"] if r["state"] not in TERMINAL and r["kind"] == "MERGE"
        ]

    @staticmethod
    def in_flight(record: dict[str, Any]) -> bool:
        if record["state"] in TERMINAL:
            return False
        if record.get("api_pause_started") or record.get("api_stopped"):
            return True
        if "deployment_started_at" in record:
            return record["deployment_started_at"] is not None
        return record["step"] in {"DEPLOY", "VERIFY"} or (
            record["step"] == "MIGRATE" and record["state"] == "MIGRATING"
        )

    def committed_release(self) -> dict[str, Any] | None:
        return next((r for r in self.open_records() if self.in_flight(r)), None)

    def verified_prefix(self, commits: list[str]) -> list[dict[str, Any]]:
        records = {r["sha"]: r for r in self.state["releases"]}
        self.state["agent"]["blocked_on_sha"] = None
        prefix = []
        for sha in commits:
            record = records[sha]
            if not self.check_ci(record):
                self.state["agent"]["blocked_on_sha"] = sha
                break
            prefix.append(record)
        return prefix

    def select(self, commits: list[str], prefix: list[dict[str, Any]]) -> dict[str, Any] | None:
        eligible = set(self.eligible_commits(commits))
        return next(
            (r for r in reversed(prefix) if r["sha"] in eligible and r["state"] not in TERMINAL),
            None,
        )

    def check_ci(self, record: dict[str, Any]) -> bool:
        """Authorize release from the verified merged PR; no CI result is required (#448)."""
        try:
            result = self.merge_authorized_release(record)
        except (Retry, KeyError, TypeError, AttributeError) as reason:
            message = "GitHub CI or merge evidence is unavailable. The agent will check again."
            self.state["agent"].update(remote="UNAVAILABLE", message=message)
            raise Block(message) from reason
        if not self.record_ci(record, result):
            return False
        if record.get("pull_request") is None:
            if record["state"] not in TERMINAL:
                record.update(
                    state="BLOCKED", blocked_reason="Waiting for the merged PR for this commit."
                )
            return False
        return True

    def merge_authorized_release(self, record: dict[str, Any]) -> CIResult:
        """Issue #448: the owner's manual merge of a GitHub PR into main is the authorization.

        The merge commit must be GitHub's merge of that PR's head into the first
        parent. CI checks are optional developer work, so none is read or claimed.
        """
        sha = record["sha"]
        pull = self.github.pull_request(sha)
        if not pull:
            return CIResult("PENDING", "Waiting for the merged PR for this commit.")
        tree = GitTree(self.git.mirror)
        try:
            commit, base, head = tree.git("rev-list", "--parents", "-n", "1", sha).split()
            if (commit, head) != (sha, pull["head_sha"]):
                raise ValueError("merge commit disagrees with the GitHub PR parents")
            merged = tree.git("rev-parse", f"{sha}^{{tree}}").strip()
        except (OSError, ValueError, subprocess.SubprocessError) as reason:
            return CIResult("PENDING", f"Merge identity could not be verified: {reason}")
        record.update(pull_request=pull, merge_pr_verified=True)
        evidence = Verification(
            base, sha, merged, OWNER_MERGE, pull["merged_at"], (), OWNER_MERGE_POLICY
        )
        return CIResult(
            "SUCCESS",
            f"Release authorized by the owner's merge of PR #{pull['number']} at "
            f"{pull['merged_at']} ({OWNER_MERGE_POLICY}). CI is advisory and not required; "
            "no test result is claimed.",
            local=evidence,
        )

    def record_ci(self, record: dict[str, Any], result: CIResult) -> bool:
        observed = record.get("ci_workflow") or {}
        newest = (observed.get("run_id") or 0, observed.get("attempt") or 0)
        identity = (result.run_id or 0, result.attempt or 0)
        # Local evidence has no Actions run ID; the ordering guard covers hosted reruns only.
        if result.local is None and identity < newest:
            result = CIResult("PENDING", "Waiting for current CI evidence.", *newest)
        gate = {"SUCCESS": "PASS", "FAILURE": "FAIL", "PENDING": "PENDING"}[result.status]
        changed = (
            record["gates"]["ci"],
            newest,
            (observed.get("local") or {}).get("policy") if observed.get("local") else None,
        ) != (
            gate,
            (result.run_id or 0, result.attempt or 0),
            result.local.policy if result.local else None,
        )
        now = iso(self.clock())
        record["gates"]["ci"] = gate
        record.update(
            ci_detail=result.detail,
            ci_workflow={
                "run_id": result.run_id,
                "attempt": result.attempt,
                "checked_at": now,
                **({"local": asdict(result.local)} if result.local else {}),
            },
        )
        if record["state"] in TERMINAL:
            return gate == "PASS"
        if gate == "FAIL":
            record["ci_failed_at"] = record.get("ci_failed_at") or now
        if gate != "PASS":
            if record["step"] in {"MIGRATE", "DEPLOY"}:
                # CI changed after assessment. Refresh the safety checks and release point.
                record.pop("backup_point", None)
                record["gates"].update(backup="PENDING", migration="PENDING")
                record["step"] = "ASSESS"
            record.update(
                state="CI_FAILED" if gate == "FAIL" else "CI_PENDING",
                updated_at=now,
                blocked_reason=None,
            )
        elif record.pop("ci_failed_at", None):
            if (record.get("retry") or {}).get("trigger") != "ADMIN":
                record["retry"] = {"trigger": "CI_RERUN", "requested_at": now}
            record.update(state="RETRYING", finished_at=None, outcome=None, duration_seconds=None)
            self.event(record, "CI_RECOVERED", result.detail)
        if changed:
            workflow = (
                f" (workflow {result.run_id}, attempt {result.attempt})" if result.run_id else ""
            )
            event = {"FAIL": "CI_FAILED", "PASS": "CI_PASSED", "PENDING": "CI_PENDING"}[gate]
            self.event(record, event, result.detail + workflow)
        return gate == "PASS"

    def retry_action(self, record: dict[str, Any]) -> dict[str, Any]:
        if record.get("superseded_by"):
            return {"reason": f"Superseded by {record['superseded_by'][:12]}."}
        if record["state"] in {"SUCCEEDED", "SUPERSEDED"} or record["kind"] != "MERGE":
            return {"reason": "Only an unreleased merge can be retried."}
        if record["state"] in {"CI_FAILED", "CI_PENDING", "WAITING_CI"} or legacy_ci_failure(
            record
        ):
            return {"reason": "The agent automatically checks CI again for this commit."}
        if record.get("retry_token"):
            return {"token": record["retry_token"]}
        if record["state"] in {"FAILED", "ROLLED_BACK"}:
            return {"reason": "Review the failure and follow the release recovery procedure."}
        if record["state"] in {"BLOCKED", "BLOCKED_ENVIRONMENT"}:
            return {"reason": record.get("blocked_reason") or "A required safety gate is blocked."}
        return {"reason": "The agent owns this release and resumes it automatically."}

    def reconcile_retry_requests(self, commits: set[str]) -> None:
        records = {r["sha"]: r for r in self.state["releases"]}
        for path in (self.config.state_dir / "requests").glob("release-retry-*.json"):
            try:
                request = json.loads(owner_only(path).read_text())
                sha = request["sha"]
                self.accept_retry(records.get(sha), request, path, eligible=sha in commits)
            except (OSError, ValueError, KeyError, TypeError):
                self.event(None, "RETRY_REJECTED", "Invalid release retry request.")
            path.unlink(missing_ok=True)

    def accept_retry(
        self, record: dict[str, Any] | None, request: dict[str, Any], path: Path, *, eligible: bool
    ) -> None:
        token = request["request_id"]
        if not RETRY_TOKEN.fullmatch(token) or path.name != f"release-retry-{token}.json":
            raise ValueError("Invalid retry request identity.")
        if record is not None and (record.get("retry") or {}).get("request_id") == token:
            return  # Already durably accepted before an interruption.
        if (
            not record
            or record["release_id"] != request["release_id"]
            or (self.retry_action(record).get("token") != token)
        ):
            self.event(record, "RETRY_REJECTED", f"Retry {token} is no longer eligible.")
            return
        requested_at = iso(parse_time(request["requested_at"]))
        record.pop("retry_token")
        record["retry"] = {"trigger": "ADMIN", "requested_at": requested_at, "request_id": token}
        if eligible:
            record.update(
                state="RETRYING",
                step="PREPARE",
                deployment_started_at=None,
                attempts=0,
                next_attempt_at=None,
                blocked_reason=None,
                finished_at=None,
                outcome=None,
                duration_seconds=None,
                gates=dict.fromkeys(GATES, "PENDING"),
            )
            self.event(record, "RETRY_REQUESTED", f"Admin requested retry {token}.")
        else:
            reason = "The commit is outside the eligible first-parent release sequence."
            record.update(state="FAILED", outcome=reason)
            self.event(record, "RETRY_REJECTED", reason)
        self.save()

    def refresh_target(
        self, record: dict[str, Any], *, deploy_prepared: bool = False
    ) -> list[dict[str, Any]]:
        """Recheck the merge sequence; move to a newer verified target when one exists.

        ``deploy_prepared`` keeps a built and assessed code-only release when a
        newer merge arrives during its build (#465): the newer merge follows in
        the next deployment instead of discarding a finished build, which a
        steady stream of merges could otherwise repeat indefinitely. Before a
        backup or migration the agent still moves to the newest target, so one
        recovery point covers the combined release.
        """
        try:
            commits = self.fetch_commits()
            prefix = self.verified_prefix(commits)
            target = self.select(commits, prefix)
        except (Retry, Block) as reason:
            record.update(state="BLOCKED", blocked_reason=str(reason))
            raise CIWait from reason
        if target is not None and target is not record:
            eligible = set(self.eligible_commits(commits))
            if deploy_prepared and record["sha"] in eligible and any(r is record for r in prefix):
                self.event(
                    record,
                    "NEWER_MERGE_FOLLOWS",
                    f"Deploying this prepared release; {target['sha'][:12]} follows next.",
                )
                return prefix
            raise Reselect(target)
        if target is None:
            raise CIWait
        return prefix

    def begin_deployment(self, record: dict[str, Any], prefix: list[dict[str, Any]]) -> None:
        record["included_merges"] = [
            {
                "sha": included["sha"],
                "pull_request": included["pull_request"],
                "ci_workflow": included["ci_workflow"],
            }
            for included in prefix[: prefix.index(record) + 1]
        ]
        if self.git.show(record["sha"], "scripts/release_operations.py"):
            self.register_operations(record, record["included_merges"])
        self.supersede_older(record, [merge["sha"] for merge in record["included_merges"][:-1]])
        self.state["deployment_cursor"] = record["sha"]
        record["deployment_started_at"] = iso(self.clock())
        self.event(
            record,
            "MERGES_VERIFIED",
            "Recorded the merged PRs and passing CI for cutover.",
            included_merges=record["included_merges"],
        )
        self.save()

    def refresh_conflict(self, record: dict[str, Any]) -> None:
        """Judge the conflict again at cutover: operations may have settled, opened or
        been retried since the release was assessed. Older records keep theirs."""
        if "operation_paths" not in record:
            return
        record["operation_conflict"] = operations.conflicts(
            record["operation_paths"], record.get("added_migrations") or [], self.open_handlers()
        )

    def wait_for_fence(self, record: dict[str, Any], resources: contextlib.ExitStack) -> bool:
        """Wait up to FENCE_WAIT_SECONDS inside this cycle for the operation lock.

        The waiting step is saved first: the worker reads it from the state file, and
        a running step checks every CUTOVER_CHECK_SECONDS and yields at its next commit,
        so the release need not wait for the agent's next 60 s cycle."""
        for attempt in range(FENCE_WAIT_SECONDS + 1):
            if attempt == 1:
                record.update(
                    state="BLOCKED", blocked_reason="Waiting for an operation checkpoint."
                )
                record.setdefault("fence_waiting_since", iso(self.clock()))
                if owner := read_lock_owner(self.config.state_dir, "operating-operation"):
                    record["lock_contention"] = owner
                self.save()
            if attempt:
                self.sleep(1)
            lock = resource_lock(self.config.state_dir, "operating-operation")
            if lock.__enter__():
                resources.push(lock.__exit__)
                return True
            lock.__exit__(None, None, None)
        return False

    def fence_acquired(self, record: dict[str, Any]) -> None:
        """Measure how long a conflicting release waited for the operation worker."""
        since = record.pop("fence_waiting_since", None)
        if since is None:
            return
        waited = round((self.clock() - parse_time(since)).total_seconds())
        record["fence_waited_seconds"] = waited
        if contention := record.get("lock_contention"):
            contention["waited_seconds"] = waited
        self.event(
            record,
            "OPERATION_FENCE_ACQUIRED",
            f"Took the operation lock after waiting {waited} s for an operation checkpoint.",
        )

    def supersede_older(self, target: dict[str, Any], older: list[str]) -> None:
        ahead = set(older)
        for record in self.state["releases"]:
            if record["sha"] not in ahead:
                continue
            record["superseded_by"] = target["sha"]
            if record["state"] not in TERMINAL:
                self.finish(record, "SUPERSEDED", f"Superseded by {target['sha'][:12]}.")

    def advance(self, record: dict[str, Any]) -> None:
        now = self.clock()
        if record.get("next_attempt_at") and parse_time(record["next_attempt_at"]) > now:
            return
        handlers = {
            "CI": lambda r: None,
            "PREPARE": self.step_prepare,
            "ASSESS": self.step_assess,
            "BACKUP": self.step_backup,
            "MIGRATE": self.step_migrate,
            "DEPLOY": self.step_deploy,
            "VERIFY": self.step_verify,
        }
        with contextlib.ExitStack() as resources:
            self.advance_steps(record, handlers, resources)

    def advance_steps(  # noqa: C901 - one branch per release outcome
        self,
        record: dict[str, Any],
        handlers: dict[str, Callable[[dict[str, Any]], None]],
        resources: contextlib.ExitStack,
    ) -> None:
        fenced = False
        while record["state"] not in TERMINAL:
            if self.hold_before_cutover(record):
                return
            step = record["step"]
            if not fenced and step in {"MIGRATE", "DEPLOY", "VERIFY"}:
                self.refresh_conflict(record)
            if (
                not fenced
                and record.get("operation_conflict")
                and step in {"MIGRATE", "DEPLOY", "VERIFY"}
            ):
                fenced = self.wait_for_fence(record, resources)
                if not fenced:
                    return
                resources.callback(self.save)
                self.fence_acquired(record)
            if "deployment_started_at" not in record and step == "MIGRATE":
                interrupted = record["state"] == "MIGRATING"
                record["deployment_started_at"] = record["updated_at"] if interrupted else None
                if interrupted and record.get("writers_fenced"):
                    record["api_pause_started"] = True
            started = self.clock()
            record.update(
                state=STEP_STATE[step], updated_at=iso(started), step_started_at=iso(started)
            )
            self.save()
            try:
                try:
                    handlers[step](record)
                finally:
                    timings = record.setdefault("timings", {})
                    spent = (self.clock() - started).total_seconds()
                    timings[step] = round(timings.get(step, 0) + spent, 1)
            except CIWait:
                return
            except EnvironmentBlock as reason:
                # Log only changes: the check repeats every cycle until fixed.
                if record.get("blocked_reason") != str(reason):
                    self.event(record, "ENVIRONMENT_BLOCKED", str(reason))
                record.update(state="BLOCKED_ENVIRONMENT", blocked_reason=str(reason))
                return
            except Rebuild as reason:
                record.update(step="PREPARE", attempts=0, next_attempt_at=None)
                self.event(record, "REBUILD_REQUIRED", str(reason))
                self.save()
                continue
            except ExemptableBlock as reason:
                existing = record.get("exemption_action") or {}
                same = (
                    existing.get("merge_sha") == reason.merge_sha
                    and existing.get("code") == reason.code
                    and existing.get("pull_request") == reason.pull_request
                    and RETRY_TOKEN.fullmatch(str(existing.get("token", "")))
                )
                token = existing["token"] if same else secrets.token_hex(16)
                record["exemption_action"] = {
                    "token": token,
                    "code": reason.code,
                    "merge_sha": reason.merge_sha,
                    "pull_request": reason.pull_request,
                    "detail": str(reason),
                }
                record.update(state="BLOCKED", blocked_reason=str(reason))
                self.event(record, "BLOCKED", str(reason))
                return
            except Block as reason:
                record.pop("exemption_action", None)
                record.update(state="BLOCKED", blocked_reason=str(reason))
                self.event(record, "BLOCKED", str(reason))
                return
            except Retry as reason:
                record["attempts"] += 1
                failed_stages = record.setdefault("retried_stages", [])
                if step not in failed_stages:
                    failed_stages.append(step)
                if record["attempts"] >= self.config.max_attempts:
                    self.fail_step(record, f"{reason} Gave up after {record['attempts']} attempts.")
                else:
                    delay = self.config.retry_seconds * 2 ** (record["attempts"] - 1)
                    record["next_attempt_at"] = iso(self.clock() + timedelta(seconds=delay))
                    record["blocked_reason"] = str(reason)
                    if step == "PREPARE":
                        record["retry_token"] = secrets.token_hex(16)
                    self.event(record, "RETRY_SCHEDULED", str(reason))
                return
            except Fail as reason:
                self.fail_step(record, str(reason))
                return
            if record["state"] in TERMINAL:
                return
            if step in (record.get("retried_stages") or []):
                recovered = record.setdefault("recovered_stages", [])
                if step not in recovered:
                    recovered.append(step)
            record.pop("retry_token", None)
            record.pop("exemption_action", None)
            record.update(attempts=0, next_attempt_at=None, blocked_reason=None)
            if step == "VERIFY":
                return
            record["step"] = STEPS[STEPS.index(step) + 1]
            self.save()

    def fail_step(self, record: dict[str, Any], reason: str) -> None:
        if record["step"] == "PREPARE":
            record["retry_token"] = secrets.token_hex(16)
        if record["step"] in {"DEPLOY", "VERIFY"}:
            self.recover(record, reason)
            return
        gate = {"BACKUP": "backup", "MIGRATE": "migration"}.get(record["step"])
        if gate:
            record["gates"][gate] = "FAIL"
        if record["step"] == "MIGRATE":
            self.after_failed_migration(record)
        self.finish(record, "FAILED", reason)

    def update_performance_summary(self, record: dict[str, Any]) -> None:
        timings = record.get("timings") or {}
        active_seconds = round(sum(float(v) for v in timings.values()), 1)
        total_seconds = record.get("duration_seconds")
        queue_wait = (
            round(max(0.0, float(total_seconds) - active_seconds), 1)
            if total_seconds is not None
            else 0.0
        )
        slowest_stage = max(timings, key=lambda k: timings[k]) if timings else None
        slowest_seconds = round(float(timings[slowest_stage]), 1) if slowest_stage else None
        breaches = [
            {
                "stage": stage,
                "seconds": round(float(secs), 1),
                "budget_seconds": STAGE_BUDGETS_SECONDS[stage],
            }
            for stage, secs in timings.items()
            if stage in STAGE_BUDGETS_SECONDS and float(secs) > STAGE_BUDGETS_SECONDS[stage]
        ]
        bottlenecks: list[str] = []
        if breaches:
            bottlenecks.extend(
                f"{b['stage']} exceeded {b['budget_seconds']}s budget ({b['seconds']}s)"
                for b in breaches
            )
        if contention := record.get("lock_contention"):
            waited = contention.get("waited_seconds")
            if waited:
                bottlenecks.append(f"Waited {waited}s on {contention['lock_name']} lock")
        record["performance_summary"] = {
            "queue_wait_seconds": queue_wait,
            "active_execution_seconds": active_seconds,
            "backup_wait_seconds": round(float(timings.get("BACKUP", 0.0)), 1),
            "slowest_stage": slowest_stage,
            "slowest_stage_seconds": slowest_seconds,
            "budget_breaches": breaches,
            "bottlenecks": bottlenecks,
            "recovered_stages": list(record.get("recovered_stages") or []),
        }

    def finish(self, record: dict[str, Any], state: str, outcome: str) -> None:
        now = self.clock()
        record.update(state=state, outcome=outcome, finished_at=iso(now))
        record["duration_seconds"] = round(
            (now - parse_time(record["discovered_at"])).total_seconds(), 1
        )
        self.update_performance_summary(record)
        self.event(record, state, outcome)

    # -- steps --------------------------------------------------------------

    def release_dir(self, sha: str) -> Path:
        return self.config.releases_root / sha

    def prepared(self, sha: str) -> bool:
        release = self.release_dir(sha)
        marker = release / ".build/prepared.json"
        with contextlib.suppress(OSError, ValueError, AttributeError):
            stored_sha = json.loads(marker.read_text()).get("sha")
            return stored_sha == sha and self.artifacts_match(release)
        return False

    @staticmethod
    def artifacts_match(release: Path) -> bool:
        check = subprocess.run(
            ["shasum", "-a", "256", "-c", ".build/sha256"], cwd=release, capture_output=True
        )
        return check.returncode == 0

    @staticmethod
    def web_build_cache(release: Path) -> str | None:
        """WARM, COLD, RESET (a warm build failed and was redone cold), or REUSED."""
        with contextlib.suppress(OSError):
            value = (release / ".build/web-build-cache").read_text().strip()
            return value if value in {"WARM", "COLD", "RESET", "REUSED"} else None
        return None

    @staticmethod
    def preparation_mode(release: Path) -> dict[str, Any]:
        """PARALLEL or SERIAL stages, and the memory available when the build chose."""
        with contextlib.suppress(OSError, ValueError):
            mode, available = (release / ".build/preparation-mode").read_text().split()
            if mode in {"PARALLEL", "SERIAL"}:
                return {"stage_mode": mode, "available_memory_mb": int(available)}
        return {}

    @staticmethod
    def preparation_timings(release: Path) -> dict[str, int]:
        path = release / ".build/preparation.tsv"
        with contextlib.suppress(OSError, ValueError):
            return {
                stage: seconds
                for stage, value in (line.split("\t") for line in path.read_text().splitlines())
                if (seconds := int(value)) >= 0
            }
        return {}

    def built_fingerprint(self, sha: str) -> str | None:
        marker = self.release_dir(sha) / ".build/prepared.json"
        with contextlib.suppress(OSError, ValueError, AttributeError):
            value = json.loads(marker.read_text()).get("build_environment") or {}
            return value.get("fingerprint")
        return None

    def effective_environment(self) -> dict[str, str]:
        try:
            if self.read_environment is not None:
                return self.read_environment()
            return load_environment(self.config.runtime_env)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise EnvironmentBlock(
                "The runtime environment file could not be read. It must exist, be"
                " owner-only (mode 600) and be valid shell; the release resumes when fixed."
            ) from error

    def check_environment(self, record: dict[str, Any], scopes: set[str]) -> dict[str, str] | None:
        """Validate the candidate's contract against the configuration as it is now.

        Never cached: every call reads both again, so a corrected file is seen on
        the next cycle and a change is never hidden by an earlier result. Returns
        the build variables, or None for commits without a contract.
        """
        raw = self.git.show(record["sha"], CONTRACT_PATH)
        now = iso(self.clock())
        if raw is None:
            record["environment"] = {"status": "NOT_DECLARED", "checked_at": now}
            return None
        try:
            contract = load_contract(raw)
        except ContractError as error:
            raise Fail(f"{CONTRACT_PATH}: {error}") from error
        environment = self.effective_environment()
        problems = validate(contract, environment, scopes)
        build = build_environment(contract, environment)
        previous = record.get("environment") or {}
        record["environment"] = {
            "status": "BLOCKED" if problems else "READY",
            "checked_at": now,
            "scopes": sorted(scopes),
            "problems": [problem.describe() for problem in problems],
            "build_variables": sorted(build),
            "build_fingerprint": fingerprint(build),
            "retry": "Checked again every release cycle (about 60 s)." if problems else None,
        }
        if problems:
            names = ", ".join(sorted({problem.name for problem in problems}))
            raise EnvironmentBlock(
                f"Configuration needed before release: {names}. Update runtime.env or the"
                " workspace .env; the release resumes automatically."
            )
        if previous.get("status") == "BLOCKED":
            self.event(
                record, "ENVIRONMENT_READY", "Configuration corrected; the release continues."
            )
        return build

    def check_runtime(self, record: dict[str, Any]) -> None:
        """Before migrating or deploying: runtime variables, and the build still current."""
        if not self.prepared(record["sha"]):
            raise Rebuild("Prepared release files failed checksum or commit verification.")
        build = self.check_environment(record, {"runtime", "build"})
        if build is not None and self.built_fingerprint(record["sha"]) != fingerprint(build):
            raise Rebuild("Build-time configuration changed after the build; rebuilding first.")

    @staticmethod
    def reused_artifacts(release: Path) -> dict[str, str]:
        path = release / ".build/reused-artifacts.tsv"
        with contextlib.suppress(OSError, ValueError):
            return {
                key: status
                for key, status in (line.split("\t", 1) for line in path.read_text().splitlines())
                if key and status
            }
        return {}

    def compute_deployment_impact(self, sha: str, build: dict[str, str] | None) -> dict[str, Any]:
        running = self.state.get("running") or {}
        running_sha = running.get("sha")
        wanted = fingerprint(build) if build is not None else None
        if (
            not isinstance(running_sha, str)
            or not running_sha
            or not running.get("verified")
            or not self.prepared(running_sha)
        ):
            return analyze_impact([], has_verified_baseline=False)
        build_env_changed = bool(
            wanted is not None and self.built_fingerprint(running_sha) != wanted
        )
        try:
            paths = self.git.run(
                "diff", "--name-only", "-z", "--no-renames", running_sha, sha
            ).split("\0")
        except (OSError, subprocess.SubprocessError):
            return analyze_impact([], has_verified_baseline=False)
        return analyze_impact(
            paths, build_env_changed=build_env_changed, has_verified_baseline=True
        )

    def step_prepare(self, record: dict[str, Any]) -> None:
        sha, release = record["sha"], self.release_dir(record["sha"])
        build = self.check_environment(record, {"build"})
        wanted = fingerprint(build) if build is not None else None
        running = (self.state.get("running") or {}).get("sha")
        impact = self.compute_deployment_impact(sha, build)
        record["deployment_impact"] = impact
        reused = self.prepared(sha)
        if (
            wanted is not None
            and sha != running
            and reused
            and self.built_fingerprint(sha) != wanted
        ):
            # An unreleased build compiled other build-time values. Keep it for
            # provenance and build again; the serving release is never touched.
            superseded = self.config.releases_root / ".superseded"
            superseded.mkdir(exist_ok=True)
            release.rename(superseded / f"{sha}-{int(time.time())}")
            self.event(
                record,
                "BUILD_CONFIGURATION_CHANGED",
                "Build-time configuration changed; set the unreleased build aside to rebuild.",
            )
            reused = False
        if not reused:
            if sha == running:
                raise Fail("The serving release failed verification; its files cannot be replaced.")
            if release.exists() or release.is_symlink():
                quarantine = self.config.releases_root / ".incomplete"
                quarantine.mkdir(exist_ok=True)
                release.rename(quarantine / f"{sha}-{int(time.time())}")
                self.event(record, "INCOMPLETE_BUILD_SET_ASIDE", "A previous build did not finish.")
            logs = self.config.state_dir / "logs"
            logs.mkdir(mode=0o700, exist_ok=True)
            log_path = logs / f"{record['release_id']}-prepare.log"
            if (
                isinstance(self.builder, ScriptBuilder)
                and not impact["fallback_full_build"]
                and running
            ):
                affected_arg = ",".join(impact["affected_components"]) or "none"
                self.builder.prepare(
                    sha,
                    log_path,
                    build or {},
                    reuse_release=self.release_dir(str(running)),
                    affected_components=affected_arg,
                )
            else:
                self.builder.prepare(sha, log_path, build or {})
            if not self.artifacts_match(release):
                raise Retry("Prepared release files failed checksum verification.")
            pull = record.get("pull_request") or {}
            write_private(
                release / ".build/authorization.json",
                {
                    "operation": "DEPLOY_APPLICATION",
                    "candidate_sha": sha,
                    "authorized_by": "MERGE_TO_MAIN",
                    # A policy (owner merge, #448) is recorded instead of a CI result.
                    "ci": "NOT_REQUIRED" if ci_policy(record) else "SUCCESS",
                    "ci_source": ci_source(record),
                    **ci_policy(record),
                    "reference": pull.get("url") or f"{self.config.repository}@{sha}",
                    "release_id": record["release_id"],
                },
            )
            write_private(
                release / ".build/prepared.json",
                {
                    "sha": sha,
                    "release_id": record["release_id"],
                    "prepared_at": iso(self.clock()),
                    "build_environment": {
                        "variables": sorted(build or {}),
                        "fingerprint": wanted,
                    },
                },
            )
        prep_info: dict[str, Any] = {
            "reused": reused,
            "stages_seconds": self.preparation_timings(release),
            "web_build_cache": self.web_build_cache(release),
            **self.preparation_mode(release),
        }
        if reused_map := self.reused_artifacts(release):
            prep_info["reused_artifacts"] = reused_map
        record["build_preparation"] = prep_info
        action = "Reused the build for" if reused else "Built"
        self.event(record, "PREPARED", f"{action} {sha} with verified checksums.")

    def step_assess(self, record: dict[str, Any]) -> None:
        running, sha = self.state["running"]["sha"], record["sha"]
        mirror = self.git.mirror
        paths = subprocess.check_output(
            [
                "git",
                "--git-dir",
                str(mirror),
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                running,
                sha,
            ],
            text=True,
        ).split("\0")
        pull = record.get("pull_request") or {}
        reference = pull.get("url") or f"{self.config.repository}@{sha}"
        review = merge_review(running, sha, paths, reference)
        classification = classify(mirror, running, sha, review)
        record["risk"] = classification["risk"]
        if classification["risk"] == "UNKNOWN":
            blocking = [c for c in classification.get("changes", []) if c["risk"] == "UNKNOWN"]
            reason = (
                f"{blocking[0]['path']}: {blocking[0]['reason']}"
                if blocking
                else classification.get("reason", "Release effects could not be classified.")
            )
            raise Fail(reason)
        effects = classification["migration_effects"]
        added = classification["added_migrations"]
        undeclared = [v for v in added if effects[str(v)] is None]
        if undeclared:
            raise Fail(
                f"Migration {undeclared[0]} changes data without a matchforge-release declaration."
            )
        self.check_runtime(record)
        self.check_ledger(sha)
        self.check_objects(sha)
        self.check_open_handlers(sha)
        record["added_migrations"] = added
        record["operation_paths"] = sorted(paths)
        record["operation_conflict"] = operations.conflicts(paths, added, self.open_handlers())
        record["migration_analysis"] = {
            m[1]: change.get("analysis")
            for change in classification["changes"]
            if (m := re.fullmatch(r"infrastructure/migrations/([0-9]+)_[^/]+\.sql", change["path"]))
        }
        record["migration_effects"] = effects
        decision = self.classify_backup_decision(record)
        record["backup_decision"] = decision
        record["backup_requirement"] = decision["backup_requirement"]
        record["writers_fenced"] = any(
            not effects[str(v)]["previous_build_compatible"] for v in added
        )
        record["rollback"] = (
            "APPLICATION_ROLLBACK" if not record["writers_fenced"] else "FORWARD_RECOVERY_ONLY"
        )
        if not added:
            record["gates"]["migration"] = "NOT_REQUIRED"
        # Let the serving release start again on the expanded schema if it restarts.
        compatible = [v for v in added if effects[str(v)]["previous_build_compatible"]]
        self.allow_schema(self.state["running"]["sha"], compatible)
        self.event(
            record,
            "ASSESSED",
            f"Risk {record['risk']}; {len(added)} migration(s);"
            f" backup {record['backup_requirement']}.",
        )

    @staticmethod
    def classify_backup_decision(record: dict[str, Any]) -> dict[str, Any]:
        added = record.get("added_migrations") or []
        if not added:
            return {
                "risk_level": "NONE",
                "backup_requirement": "NOT_REQUIRED",
                "method": "NONE",
                "reason": "No database migrations in this release.",
                "target_tables": [],
                "escalated": False,
            }
        effects = record.get("migration_effects") or {}
        analyses = record.get("migration_analysis") or {}
        kinds = {effects[str(v)]["effect"] for v in added}
        irreversible = any(effects[str(v)].get("irreversible") for v in added)
        all_compatible = all(effects[str(v)]["previous_build_compatible"] for v in added)
        immediate_changes = any(
            (analyses.get(str(v)) or {}).get("immediate_data_change") for v in added
        )
        if "DESTRUCTIVE" in kinds or irreversible:
            return {
                "risk_level": "HIGH",
                "backup_requirement": "VERIFIED_RESTORE",
                "method": "FULL_VERIFIED_RESTORE",
                "reason": (
                    "Destructive or irreversible migration requires verified restore protection."
                ),
                "target_tables": [],
                "escalated": False,
            }
        if "DATA_MUTATION" in kinds or not all_compatible or immediate_changes:
            tables: list[str] = []
            gaps: list[str] = []
            created: set[str] = set()
            triggers = False
            for version in added:
                analysis = analyses.get(str(version)) or {}
                # An analysis without this key predates gap detection and proves nothing.
                found = analysis.get("target_gaps")
                gaps += ["Target tables were not fully analysed."] if found is None else found
                for table in analysis.get("target_tables") or []:
                    if table not in tables and table not in created:
                        tables.append(table)
                created.update(analysis.get("created_tables") or [])
                triggers = triggers or bool(analysis.get("creates_triggers"))
            if triggers and immediate_changes:
                gaps.append("A new trigger may write other tables while rows change.")
            if all_compatible and not gaps and 1 <= len(tables) <= 10:
                return {
                    "risk_level": "MODERATE",
                    "backup_requirement": "TARGETED_OR_REUSED",
                    "method": "TARGETED_TABLE_BACKUP",
                    "reason": (
                        f"Reversible data migration targeting {len(tables)} table(s);"
                        " eligible for recent recovery-point reuse or targeted table backup."
                    ),
                    "target_tables": tables,
                    "escalated": False,
                }
            requirement = "VERIFIED_RESTORE" if kinds & RESTORE_EFFECTS else "VERIFIED_CHECKSUM"
            return {
                "risk_level": "MODERATE",
                "backup_requirement": requirement,
                "method": f"FULL_{requirement}",
                "reason": (
                    "Migration modifies data or compatibility across broad/dynamic scope;"
                    " using full recovery protection." + (f" {gaps[0]}" if gaps else "")
                ),
                "target_tables": tables,
                "escalated": False,
            }
        return {
            "risk_level": "LOW",
            "backup_requirement": "ROUTINE_PROTECTION",
            "method": "ROUTINE_PROTECTION_VERIFIED",
            "reason": (
                "Additive or compatible schema change with no immediate data mutation;"
                " routine recovery protection is sufficient."
            ),
            "target_tables": [],
            "escalated": False,
        }

    def check_ledger(self, candidate: str) -> None:
        schema_sha = self.state.get("schema_sha") or self.state["running"]["sha"]
        expected = set(migration_blobs(self.git.mirror, schema_sha))
        raw = self.git.show(candidate, APPLIED_ONLY_PATH)
        dispositions = {int(entry["version"]) for entry in json.loads(raw)} if raw else set()
        applied = set(self.database.applied())
        # A failed release can leave its earlier, previous-build-compatible migrations
        # applied (Goose commits each file). They were recorded as allowed for the
        # serving build, which start_release.sh already accepts; so does this check.
        allowed = set(self.schema_allowances().get(self.state["running"]["sha"], []))
        unexplained = sorted(applied - expected - dispositions - allowed)
        missing = sorted(expected - applied)
        if unexplained or missing:
            detail = (
                f"applied-only version {unexplained[0]} has no reviewed disposition"
                f" in {APPLIED_ONLY_PATH}"
                if unexplained
                else f"version {missing[0]} from the deployed source is not applied"
            )
            raise Block(f"The migration ledger differs from the deployed source: {detail}.")

    def check_objects(self, candidate: str) -> None:
        """Refuse, with the API still serving, a schema whose objects escaped the role split.

        A disposition explains why a migration was applied outside the agent; it does not
        prove its objects were re-owned, so the catalogue is checked itself.
        """
        if problems := self.database.object_problems(self.release_dir(candidate)):
            raise Block(object_problem_message(problems))

    def schema_allowances(self) -> dict[str, list[int]]:
        path = self.config.state_dir / "schema-allowances.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def allow_schema(self, sha: str, versions: list[int]) -> None:
        path = self.config.state_dir / "schema-allowances.json"
        allowances = self.schema_allowances()
        allowances[sha] = sorted(set(allowances.get(sha, [])) | set(versions))
        write_private(path, allowances)

    def _recent_point(
        self,
        *,
        max_age_seconds: int,
        require_restore: bool = False,
        applied_migrations: list[int] | None = None,
    ) -> dict[str, Any] | None:
        finder = getattr(self.backups, "recent_verified_point", None)
        if finder is None:
            return None
        result: dict[str, Any] | None = finder(
            max_age_seconds=max_age_seconds,
            require_restore=require_restore,
            applied_migrations=applied_migrations,
        )
        return result

    def _try_reuse_backup_point(
        self, record: dict[str, Any], requirement: str, decision: dict[str, Any]
    ) -> tuple[bool, str]:
        risk_level = decision.get("risk_level")
        if requirement == "ROUTINE_PROTECTION":
            recent = self._recent_point(max_age_seconds=self.config.backup_schedule_hours * 3600)
            if recent is not None:
                decision.update(
                    method="ROUTINE_PROTECTION_VERIFIED",
                    reused_snapshot_id=recent["snapshot_id"],
                    reused_captured_at=recent["captured_at"],
                    escalated=False,
                )
                record["gates"]["backup"] = "PASS"
                self.event(
                    record,
                    "BACKUP_VERIFIED",
                    f"Routine recovery point {recent['snapshot_id'][:12]} is fresh;"
                    " skipped deployment-specific backup.",
                )
                return True, requirement
            escalation = (
                f"No verified routine recovery point within {self.config.backup_schedule_hours}h;"
                " capturing verified point."
            )
            decision.update(
                escalated=True,
                escalation_reason=escalation,
                method="FULL_VERIFIED_CHECKSUM",
            )
            self.event(record, "BACKUP_ESCALATED", escalation)
            return False, "VERIFIED_CHECKSUM"
        if risk_level == "MODERATE" and self.config.moderate_backup_reuse_minutes > 0:
            recent = self._recent_point(
                max_age_seconds=self.config.moderate_backup_reuse_minutes * 60,
                applied_migrations=self.database.applied(),
            )
            if recent is not None:
                decision.update(
                    method="REUSED_RECENT_POINT",
                    reused_snapshot_id=recent["snapshot_id"],
                    reused_captured_at=recent["captured_at"],
                )
                record["gates"]["backup"] = "PASS"
                self.event(
                    record,
                    "BACKUP_VERIFIED",
                    f"Reused recent verified point {recent['snapshot_id'][:12]}.",
                )
                return True, requirement
        if risk_level == "HIGH" and self.config.high_risk_backup_reuse_minutes > 0:
            recent = self._recent_point(
                max_age_seconds=self.config.high_risk_backup_reuse_minutes * 60,
                require_restore=True,
                applied_migrations=self.database.applied(),
            )
            if recent is not None:
                decision.update(
                    method="REUSED_RECENT_POINT",
                    reused_snapshot_id=recent["snapshot_id"],
                    reused_captured_at=recent["captured_at"],
                )
                record["gates"]["backup"] = "PASS"
                self.event(
                    record,
                    "BACKUP_VERIFIED",
                    f"Reused recent verified restore point {recent['snapshot_id'][:12]}.",
                )
                return True, requirement
        return False, requirement

    def archive_gate(self) -> pitr_archive.Gate:
        try:
            settings = pitr_archive.load_settings(self.config.pitr, self.config.state_dir)
        except (KeyError, OSError, ValueError) as error:
            detail = f"The PITR configuration is invalid: {type(error).__name__}."
            return pitr_archive.Gate(True, False, (detail,), message=detail)
        return pitr_archive.gate(settings, self.clock())

    def consult_archive(self, record: dict[str, Any]) -> None:
        """Record what the archive offers this release, and wait while its storage is critical.

        The release's own backup is always taken as before; ``would_cover`` is evidence only.
        """
        archive = self.archive_gate()
        if not archive.enabled:
            return
        record.setdefault("backup_decision", {})["pitr"] = archive.describe()
        if archive.hold:
            raise Block(archive.hold)

    def step_backup(self, record: dict[str, Any]) -> None:
        requirement = record["backup_requirement"]
        decision = record.setdefault(
            "backup_decision", {"risk_level": "HIGH", "method": requirement}
        )
        if requirement == "NOT_REQUIRED":
            record["gates"]["backup"] = "NOT_REQUIRED"
            return
        self.consult_archive(record)
        if record.get("backup_point"):
            record["gates"]["backup"] = "PASS"
            return
        self.refresh_target(record)
        self.check_environment(record, {"runtime", "build"})
        self.require_cluster("backed up")

        reused, requirement = self._try_reuse_backup_point(record, requirement, decision)
        if reused:
            return

        record["gates"]["backup"] = "PENDING"
        try:
            with resource_lock(self.config.state_dir, "release-backups") as acquired:
                if not acquired:
                    if owner := read_lock_owner(self.config.state_dir, "release-backups"):
                        record["lock_contention"] = owner
                    raise Block("Waiting for an operation recovery point to finish.")
                record["backup_point"] = self.capture_targeted(
                    record, requirement, decision
                ) or self.capture_full(record, requirement, decision)
        except Block:
            record["gates"]["backup"] = "BLOCKED"
            raise
        self.backup_phase(record, None)
        record["gates"]["backup"] = "PASS"
        point = record["backup_point"]
        detail = f"Release point {point['snapshot_id'][:12]} verified."
        if fallback := (point.get("restore_rehearsal") or {}).get("fallback"):
            detail += f" {fallback} Rehearsal passed with a fresh serial restore."
        self.event(record, "BACKUP_VERIFIED", detail)

    def capture_targeted(
        self, record: dict[str, Any], requirement: str, decision: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Back up only the affected tables, or return None when they cannot all be named."""
        if (
            requirement != "TARGETED_OR_REUSED"
            or not hasattr(self.backups, "create_targeted")
            or not decision.get("target_tables")
        ):
            return None
        try:
            point: dict[str, Any] = self.backups.create_targeted(
                record,
                decision["target_tables"],
                progress=lambda name: self.backup_phase(record, name),
            )
        except IncompleteTargets as reason:
            escalation = f"{reason} Capturing a full backup instead."
            decision.update(escalated=True, escalation_reason=escalation)
            self.event(record, "BACKUP_ESCALATED", escalation)
            return None
        decision["method"] = "TARGETED_TABLE_BACKUP"
        return point

    def capture_full(
        self, record: dict[str, Any], requirement: str, decision: dict[str, Any]
    ) -> dict[str, Any]:
        kinds = {
            (record.get("migration_effects") or {}).get(str(v), {}).get("effect")
            for v in record.get("added_migrations") or []
        }
        full_req = (
            "VERIFIED_RESTORE"
            if requirement == "VERIFIED_RESTORE" or kinds & RESTORE_EFFECTS
            else "VERIFIED_CHECKSUM"
        )
        decision["method"] = f"FULL_{full_req}"
        migrations = self.rehearsal_migrations(record)
        physical = getattr(self.backups, "physical_release_point", None)
        if physical is not None:
            outcome: tuple[dict[str, Any] | None, str] = physical(
                record, migrations, lambda name: self.backup_phase(record, f"PHYSICAL_{name}")
            )
            point, reason = outcome
            decision["physical"] = reason
            if point is not None:
                decision["method"] = "PHYSICAL_VERIFIED_RESTORE"
                return point
            if not reason.startswith("Physical release points are"):
                self.event(record, "BACKUP_FALLBACK", f"{reason} Taking the logical point.")
        return self.backups.create(
            record,
            full_req,
            progress=lambda name: self.backup_phase(record, name),
            migrations=migrations,
        )

    def backup_phase(self, record: dict[str, Any], name: str | None) -> None:
        """Record which phase of the backup gate is running, and how long each took.

        Only measured times are kept; there is no estimate of what remains.
        ``None`` closes the gate. A progress record that never closed belonged
        to an attempt that failed or was interrupted, and is kept beside the
        new one so the retry cause stays visible.
        """
        now = self.clock()
        progress = record.get("backup_progress")
        if progress is not None and (progress.get("finished_at") or name == "CLEANUP"):
            if not progress.get("finished_at"):
                record["backup_progress_interrupted"] = progress
            progress = None
        if progress is None:
            if name is None:
                return
            progress = {"started_at": iso(now), "phase": None, "completed": []}
            record["backup_progress"] = progress
        if progress["phase"]:
            spent = (now - parse_time(progress["phase_started_at"])).total_seconds()
            progress["completed"].append({"phase": progress["phase"], "seconds": round(spent, 1)})
        progress.update(phase=name, phase_started_at=iso(now) if name else None)
        if name is None:
            progress["finished_at"] = iso(now)
        self.save()

    def step_migrate(self, record: dict[str, Any]) -> None:
        added = record.get("added_migrations", [])
        if added and not record.get("deployment_started_at"):
            try:
                self.check_environment(record, {"runtime", "build"})
            except EnvironmentBlock:
                self.restore_previous_api(record)
                raise
        applied = set(self.database.applied())
        pending = [v for v in added if v not in applied]
        if pending and record.get("deployment_started_at"):
            raise Fail(
                "Interrupted migration has pending versions. Review the ledger before recovery."
            )
        if pending:
            if record["gates"]["backup"] != "PASS":
                raise Block("The migration needs a verified release backup.")
            self.apply_migrations(record, pending)
        if added:
            record["gates"]["migration"] = "PASS"
            self.state["schema_sha"] = record["sha"]
        record["migration_version"] = max(self.database.applied(), default=None)
        # Every release, not only migration releases: a matrix change alone can drift too.
        repaired = self.database.reconcile_grants(self.release_dir(record["sha"]))
        if repaired:
            self.event(
                record,
                "GRANTS_RECONCILED",
                "Runtime write grants re-derived for " + ", ".join(sorted(repaired)) + ".",
            )
        if added and (problems := self.database.object_problems(self.release_dir(record["sha"]))):
            raise Fail(object_problem_message(problems))

    def rehearsal_migrations(self, record: dict[str, Any]) -> list[Path]:
        release = self.release_dir(record["sha"]) / "infrastructure/migrations"
        added = set(record.get("added_migrations", []))
        if not added or not release.is_dir():
            return []
        return sorted(p for p in release.glob("*.sql") if int(p.name.split("_", 1)[0]) in added)

    def check_migration_rehearsal(self, record: dict[str, Any]) -> None:
        """Refuse, with the API still serving, migrations the restored copy shows unsafe."""
        rehearsal = (record.get("backup_point") or {}).get("restore_rehearsal") or {}
        result = rehearsal.get("migrations")
        if result is None:
            return
        projected = result["total_seconds"] * self.config.migration_rehearsal_factor
        if result["status"] == "PASS" and projected <= self.config.migration_budget_seconds:
            return
        record["gates"]["migration"] = "BLOCKED"
        last = result["migrations"][-1] if result["migrations"] else {}
        raise Block(
            f"Migration rehearsal on the restored release point: {result['status']}"
            f" after {result['total_seconds']} s (x{self.config.migration_rehearsal_factor}"
            f" against a {self.config.migration_budget_seconds} s budget)"
            + (
                f" at {last.get('version')}: {last.get('error', last.get('status'))}"
                if last
                else ""
            )
            + ". The API keeps serving; a faster forward migration is needed."
        )

    def require_cluster(self, action: str) -> None:
        """Block unless every operating connection reaches the configured cluster."""
        from scripts.cluster_identity import IdentityMismatch, require

        try:
            require(self.database.system_identifiers(), self.config.database_system_identifier)
        except IdentityMismatch as error:
            raise Block(f"{error} Nothing was {action}.") from None

    def apply_migrations(self, record: dict[str, Any], pending: list[int]) -> None:
        # Before anything stops: a wrong cluster leaves the serving release untouched.
        self.require_cluster("migrated")
        holders = self.migration_lock_holders(record)
        dumps = [h for h in holders if any(f"({name}," in h for name in DUMP_APPLICATIONS)]
        if dumps and not record.get("api_stopped"):
            raise Block(
                f"A database dump holds locks the migration needs: {dumps[0]}."
                " Migration retries next cycle."
            )
        self.check_migration_rehearsal(record)
        self.check_ledger(record["sha"])
        self.check_objects(record["sha"])
        self.consult_archive(record)
        try:
            self.check_runtime(record)
            # The exact commit and CI gates must pass before stopping writers.
            prefix = self.refresh_target(record)
        except (EnvironmentBlock, Rebuild, CIWait, Reselect):
            self.restore_previous_api(record)
            raise
        # Re-read after remote verification, immediately before fencing writers.
        if self.hold_before_cutover(record):
            raise CIWait
        if record["writers_fenced"] and not record.get("api_stopped"):
            self.pause_api(
                record, "WRITERS_FENCED", "Stopped the API before an incompatible migration."
            )
        if self.database.busy() or self.migration_lock_holders(record):
            self.drain_writers(record)
        try:
            self.begin_deployment(record, prefix)
        except Block:
            # Nothing has migrated yet, so the paused release can serve again (#448).
            self.restore_previous_api(record)
            raise
        self.database.migrate(self.release_dir(record["sha"]))
        if not set(pending).issubset(self.database.applied()):
            raise Fail("Goose finished but the ledger does not contain every release migration.")
        self.event(record, "MIGRATED", f"Applied {', '.join(map(str, pending))}.")

    def restore_previous_api(self, record: dict[str, Any]) -> None:
        if record.get("api_stopped") or record.get("api_pause_started"):
            self.services.restart("api")
            record.update(api_stopped=False, api_pause_started=False)

    def pause_api(self, record: dict[str, Any], event: str, detail: str) -> None:
        record["api_pause_started"] = True
        self.save()
        self.services.stop("api")
        record["api_stopped"] = True
        self.event(record, event, detail)
        self.save()

    def drain_writers(self, record: dict[str, Any]) -> None:
        """Pause the API's background work so a migration is never starved.

        Scheduled syncs run inside the API most of the time, so waiting for a
        quiet moment can wait forever. Stopping the API interrupts its runs the
        same way every deploy does, and they run again on schedule. The deploy
        step starts the API on the new release. If other work keeps the
        database busy past the drain timeout, the API is restarted on the
        current release and the step retries next cycle.
        """
        if not record.get("api_stopped"):
            self.pause_api(
                record, "WRITERS_PAUSED", "Stopped the API so running work drains before migrating."
            )
        budget = float(max(1, self.config.drain_timeout_seconds))
        waited = 0.0
        intervals = iter((0.25, 0.5))
        while waited < budget:
            if not self.database.busy() and not self.migration_lock_holders(record):
                return
            interval = min(next(intervals, 1.0), budget - waited)
            self.sleep(interval)
            waited += interval
        busy = self.database.busy()
        holders = self.migration_lock_holders(record)
        if busy or holders:
            if not record["writers_fenced"]:
                self.restore_previous_api(record)
            if busy:
                raise Block(
                    "Database work outside the API is still active"
                    f" {self.config.drain_timeout_seconds} s after pausing the API;"
                    " migration retries next cycle."
                )
            raise Block(
                f"The migration would wait for locks {self.config.drain_timeout_seconds} s"
                f" after pausing the API: {'; '.join(holders[:3])}. Migration retries next cycle."
            )

    def migration_lock_holders(self, record: dict[str, Any]) -> list[str]:
        """Sessions the pending migrations' locks would queue behind (empty if none).

        Targets come from the release's own analysis; a migration without a complete
        analysis makes a lock on any table count.
        """
        applied = set(self.database.applied())
        pending = [v for v in record.get("added_migrations") or [] if v not in applied]
        if not pending:
            return []
        analyses = record.get("migration_analysis") or {}
        tables: list[str] | None = []
        for version in pending:
            analysis = analyses.get(str(version))
            if not analysis or analysis.get("target_gaps") is None or analysis["target_gaps"]:
                tables = None
                break
            assert tables is not None
            tables += [t for t in analysis.get("target_tables") or [] if t not in tables]
        return self.database.lock_holders(tables)

    def after_failed_migration(self, record: dict[str, Any]) -> None:
        """Goose applies each file in its own transaction; restore service on what remains."""
        applied = set(self.database.applied())
        landed = [v for v in record.get("added_migrations", []) if v in applied]
        record["migrations_landed"] = landed
        effects = record.get("migration_effects", {})
        if all(effects[str(v)]["previous_build_compatible"] for v in landed):
            self.restore_previous_api(record)
            record["gates"]["recovery"] = "PREVIOUS_RELEASE_SERVING"
        else:
            self.state["schema_sha"] = record["sha"]
            record["gates"]["recovery"] = "FORWARD_RECOVERY_REQUIRED"

    def _restart_services(self, services_to_restart: list[str]) -> None:
        if len(services_to_restart) <= 1:
            for name in services_to_restart:
                self.services.restart(name)
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(services_to_restart)) as pool:
            futures = [pool.submit(self.services.restart, name) for name in services_to_restart]
            for future in futures:
                future.result()

    def step_deploy(self, record: dict[str, Any]) -> None:
        current = self.config.releases_root / "current"
        if not record.get("deployment_started_at") and (
            "deployment_started_at" in record
            or (
                record["gates"]["migration"] == "NOT_REQUIRED"
                and current.resolve() != self.release_dir(record["sha"])
            )
        ):
            self.check_runtime(record)
            prefix = self.refresh_target(record, deploy_prepared=True)
            if self.hold_before_cutover(record):
                raise CIWait
            self.begin_deployment(record, prefix)
        # A cutover stopped before #448 resumes under the owner-merge authorization.
        if (
            ci_source(record) != "owner_manual_merge"
            and current.resolve() != self.release_dir(record["sha"])
            and not self.check_ci(record)
        ):
            raise Block("The merged PR for this commit could not be verified.")
        impact = record.get("deployment_impact") or {}
        services_to_restart = list(impact.get("services_to_restart") or ["api", "web"])
        api_paused = bool(record.get("api_stopped") or record.get("api_pause_started"))
        if impact.get("docs_only") and not api_paused:
            services_to_restart = []
        elif api_paused and "api" not in services_to_restart:
            services_to_restart.insert(0, "api")
        kept = [name for name in ("api", "web") if name not in services_to_restart]
        record["restarted_services"] = services_to_restart
        record["kept_services"] = kept
        if (
            current.resolve() == self.release_dir(record["sha"])
            and self.probe_all(record["sha"], record["release_id"], expected_kept=set(kept))
            is not None
        ):
            return
        point_symlink(current, self.release_dir(record["sha"]))
        point_symlink(
            self.config.releases_root / "previous", self.release_dir(self.state["running"]["sha"])
        )
        self._restart_services(services_to_restart)
        if services_to_restart:
            self.event(
                record,
                "DEPLOYED",
                f"Restarted {', '.join(services_to_restart)} from the release directory"
                + (f" (kept {', '.join(kept)})." if kept else "."),
            )
        else:
            self.event(record, "DEPLOYED", "Updated release symlink with zero service restarts.")

    def probe_all(
        self, sha: str, release_id: str, *, expected_kept: set[str] | None = None
    ) -> dict[str, dict[str, Any]] | None:
        kept = expected_kept or set()
        versions = {}
        for name in ("api", "web"):
            version = self.services.probe(name)
            if version is None:
                return None
            observed = (version.get("code_commit_sha"), version.get("release_id"))
            if name in kept:
                if not version.get("code_commit_sha"):
                    return None
            elif observed != (sha, release_id):
                return None
            versions[name] = version
        return versions

    def probe_running(self, running: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
        """Probe the serving release, accepting a service it deliberately kept.

        A release that restarts one service leaves the other on the version recorded
        at cutover. That exact version is ready too, as is the release's own version
        once the kept service restarts. Any other version is not.
        """
        recorded = running.get("services") or {}
        own = (running["sha"], running["release_id"])
        versions = {}
        for name in ("api", "web"):
            version = self.services.probe(name)
            if version is None:
                return None
            kept = recorded.get(name) or {}
            observed = (version.get("code_commit_sha"), version.get("release_id"))
            if observed not in (own, (kept.get("sha", own[0]), kept.get("release_id", own[1]))):
                return None
            versions[name] = version
        return versions

    def wait_for(
        self, sha: str, release_id: str, *, expected_kept: set[str] | None = None
    ) -> dict[str, dict[str, Any]] | None:
        deadline = time.monotonic() + self.config.verify_timeout_seconds
        delay = 0.25
        while True:
            versions = self.probe_all(sha, release_id, expected_kept=expected_kept)
            if versions is not None or time.monotonic() >= deadline:
                return versions
            self.sleep(delay)
            delay = min(2.0, delay * 1.5)

    def step_verify(self, record: dict[str, Any]) -> None:
        kept = set(record.get("kept_services") or [])
        versions = self.wait_for(record["sha"], record["release_id"], expected_kept=kept)
        if versions is None:
            raise Fail(
                f"API and web did not both become ready with commit {record['sha']}"
                f" and release ID {record['release_id']}."
            )
        record["gates"]["service"] = "PASS"
        self.state["previous"] = self.state["running"]
        self.state["running"] = {
            "sha": record["sha"],
            "release_id": record["release_id"],
            "verified": True,
            "migration_version": record.get("migration_version"),
            "deployed_at": versions["api"].get("deployed_at"),
            "services": {
                name: {
                    "sha": version.get("code_commit_sha"),
                    "release_id": version.get("release_id"),
                }
                for name, version in versions.items()
            },
        }
        self.finish(
            record, "SUCCEEDED", "Health, readiness, running commit and release ID verified."
        )
        if "operation_ids" in record:
            self.mark_service_deployed(record, record["finished_at"])

    def recover(self, record: dict[str, Any], reason: str) -> None:
        record["gates"]["service"] = "FAIL"
        previous = self.state["running"]["sha"]
        if record.get("rollback") != "APPLICATION_ROLLBACK" or not self.prepared(previous):
            record["gates"]["recovery"] = "FORWARD_RECOVERY_REQUIRED"
            self.finish(
                record,
                "FAILED",
                f"{reason} Application rollback is unsafe on this schema; the next merged fix"
                " is released automatically.",
            )
            return
        point_symlink(self.config.releases_root / "current", self.release_dir(previous))
        try:
            for name in ("api", "web"):
                self.services.restart(name)
        except Retry:
            pass
        if self.wait_for(previous, self.state["running"]["release_id"]) is None:
            record["gates"]["recovery"] = "ROLLBACK_FAILED"
            self.state["running"]["verified"] = False
            self.finish(
                record, "FAILED", f"{reason} Rollback to {previous[:12]} did not become healthy."
            )
            return
        record["gates"]["recovery"] = "ROLLED_BACK"
        if record["gates"]["migration"] == "NOT_REQUIRED":
            record["retry_token"] = secrets.token_hex(16)
        self.finish(
            record,
            "ROLLED_BACK",
            f"{reason} Rolled back to {previous[:12]}; database writes and compatible"
            " migrations kept.",
        )
        if self.open_handlers():
            self.wake_worker()

    # -- recovery observations ----------------------------------------------

    def observe_recovery(self) -> None:
        recovery = self.state.setdefault("recovery", {"wal_samples": []})
        try:
            observed = self.database.observe()
        except Exception as error:  # noqa: BLE001 - observation must not stop releases
            recovery["observation_error"] = type(error).__name__
            return
        recovery.pop("observation_error", None)
        now = self.clock()
        samples = recovery["wal_samples"]
        if (
            not samples
            or (now - parse_time(samples[-1]["at"])).total_seconds() >= WAL_SAMPLE_SECONDS
        ):
            samples.append({"at": iso(now), "lsn_bytes": observed["wal"]["lsn_bytes"]})
            del samples[:-WAL_SAMPLE_LIMIT]
        recovery["archive"] = observed["wal"]
        recovery["governed_point"] = observed["governed_point"]
        recovery["wal_rate_bytes_per_day"] = wal_rate(samples)
        recovery["pitr"] = "DISABLED" if observed["wal"]["archive_mode"] == "off" else "ARCHIVING"


def wal_rate(samples: list[dict[str, Any]]) -> int | None:
    if len(samples) < 2:
        return None
    seconds = (parse_time(samples[-1]["at"]) - parse_time(samples[0]["at"])).total_seconds()
    generated = samples[-1]["lsn_bytes"] - samples[0]["lsn_bytes"]
    return int(generated * 86400 / seconds) if seconds > 0 and generated >= 0 else None


LAUNCHD_LABELS = {
    "agent": "com.matchforge.release-agent",
    "operations": "com.matchforge.operations",
    "api": "com.matchforge.api",
    "web": "com.matchforge.web",
    "pitr-monitor": "com.matchforge.pitr-monitor",
    "pitr-maintain": "com.matchforge.pitr-maintain",
}


def launchd_jobs(config: Config, config_path: Path) -> dict[str, dict[str, Any]]:
    """Property lists for the one-time service setup; every path is absolute."""
    current = config.releases_root / "current"
    logs = config.state_dir / "logs"
    environment = {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}

    def job(name: str, arguments: list[str], **extra: Any) -> dict[str, Any]:
        return {
            "Label": LAUNCHD_LABELS[name],
            "ProgramArguments": ["/bin/sh", *arguments],
            "EnvironmentVariables": environment,
            "StandardOutPath": str(logs / f"{name}.log"),
            "StandardErrorPath": str(logs / f"{name}.log"),
            "RunAtLoad": True,
            "ProcessType": "Background",
            **extra,
        }

    service = {"KeepAlive": True, "ThrottleInterval": 10}
    archive = {
        name: job(
            name,
            [
                "-c",
                'cd "$1" && exec ./.venv/bin/python -m scripts.pitr_archive "$2" "$3"',
                "pitr",
                str(current),
                name.removeprefix("pitr-"),
                str(config_path),
            ],
            StartInterval=seconds,
        )
        for name, seconds in (("pitr-monitor", 60), ("pitr-maintain", 900))
        if (config.pitr or {}).get("enabled") is True
    }
    return archive | {
        "agent": job(
            "agent",
            [
                str(current / "scripts/run_release_agent.sh"),
                str(config_path),
                str(config.releases_root),
            ],
            StartInterval=60,
        ),
        # Executes post-deployment operations independently of the agent.
        "operations": job(
            "operations",
            [
                str(current / "scripts/run_operation_worker.sh"),
                str(config_path),
                str(config.releases_root),
            ],
            **service,
        ),
        **{
            name: job(
                name,
                [
                    str(current / "scripts/start_release.sh"),
                    name,
                    str(current),
                    str(config.runtime_env),
                ],
                # Serving must not sit in the throttled background band; the
                # API also leaves it itself and runs its workers inside it.
                **(service | {"ProcessType": "Standard"}),
            )
            for name in ("api", "web")
        },
    }


PRIVACY_PROTECTED = ("Desktop", "Documents", "Downloads", "Library/Mobile Documents")


def privacy_problem(config: Config, home: Path | None = None) -> str | None:
    """launchd jobs cannot read files in macOS privacy-protected folders."""
    home = home or Path.home()
    folders = [(home / name).resolve() for name in PRIVACY_PROTECTED]
    paths = [config.workspace, config.releases_root, config.runtime_env]
    paths += [
        Path(d["repository"])
        for d in config.backup_destinations
        if d.get("kind") == "LOCAL_REPOSITORY"
    ]
    for path in paths:
        resolved = path.resolve()
        for folder in folders:
            if resolved == folder or folder in resolved.parents:
                return (
                    f"{path} is inside {folder}, which macOS privacy protection hides from"
                    " launchd jobs. Move it outside Desktop, Documents and Downloads first."
                )
    return None


def render_launchd(config: Config, config_path: Path, output: Path) -> None:
    import plistlib

    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    (config.state_dir / "logs").mkdir(mode=0o700, parents=True, exist_ok=True)
    for job in launchd_jobs(config, config_path).values():
        path = output / f"{job['Label']}.plist"
        path.write_bytes(plistlib.dumps(job))
        path.chmod(0o600)
        print(path)


def launchctl_run(arguments: list[str]) -> int:
    try:
        return subprocess.run(
            ["launchctl", *arguments], capture_output=True, timeout=30, check=False
        ).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def build_agent(config: Config) -> Agent:
    environment = load_environment(config.runtime_env)
    mirror = config.state_dir / "mirror.git"
    database = PostgresDatabase(
        environment,
        config.workspace / ".tools",
        config.migration_statement_timeout_seconds,
        config.migration_lock_timeout_seconds,
    )
    git = Git(mirror, config.remote_url, config.branch)
    return Agent(
        config=config,
        github=GitHubCLI(config.repository, config.required_checks, config.branch),
        git=git,
        builder=ScriptBuilder(config, mirror),
        database=database,
        services=CommandServices(config.services),
        backups=ResticBackups(
            config, environment, database, deployment_waiting=git.new_merge_waiting
        ),
    )


def terminate(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("cycle", help="run one release cycle")
    install = commands.add_parser("install", help="adopt a merged baseline commit once")
    install.add_argument("--baseline", required=True)
    commands.add_parser("status", help="print the recorded release state")
    launchd = commands.add_parser("render-launchd", help="write the launchd jobs for setup")
    launchd.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config = Config.load(args.config)
    if args.command in {"install", "render-launchd"} and (problem := privacy_problem(config)):
        raise SystemExit(problem)
    if args.command == "render-launchd":
        render_launchd(config, args.config.resolve(), args.output)
        return
    if args.command == "status":
        path = config.state_dir / "state.json"
        print(path.read_text() if path.exists() else "{}")
        return
    # launchd stops jobs with SIGTERM. Raise instead of dying so cleanup in
    # finally blocks runs: readers are killed, staged archives and rehearsal
    # containers removed, and the agent lock released.
    signal.signal(signal.SIGTERM, terminate)
    agent = build_agent(config)
    agent.config_path = args.config.resolve()
    agent.launchctl = launchctl_run
    if args.command == "install":
        agent.install(args.baseline)
        print(f"Installed baseline {args.baseline}.")
        return
    print(agent.cycle())


if __name__ == "__main__":
    main()
