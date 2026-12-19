"""Run one registered operation batch independently of the release lock."""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from football.product import (
    competition_redirects,
    competition_rehoming,
    competition_standardization,
    pair_failures,
    provider_admission,
    provider_assessed_admission,
    provider_integrity_holds,
    provider_kickoff_corrections,
    result_review,
    season_identity,
    team_admission,
)
from football.product import external_fixture_reconciliation as external_fixtures
from football.product import fixture_matchday_duplicates as matchday_duplicates
from football.product import team_identity_reconciliation as team_identity
from football.product.domain import sha256_json
from football.product.external_prediction_matching import POLICY_VERSION
from football.product.external_prediction_recovery import (
    contextual_backfill_plan,
    process_contextual_backfill_batch,
)
from football.product.fixture_date_audit import fixture_date_census
from football.product.prediction_integrity import prediction_integrity_census
from football.product.provider_admission import ProviderDecisionError
from football.product.provider_integrity import impact as integrity_impact
from football.product.provider_integrity import openfootball as integrity_assessment
from football.product.provider_integrity import policies as integrity_policies
from football.product.provider_integrity import policy as integrity_policy
from football.product.provider_integrity import remediation as integrity_remediation
from football.product.resolution_errors import ResolutionError
from football.rivalries.registry import refold_club_aliases

from scripts import release_operation_reports as reports
from scripts import release_operation_resume as resumes
from scripts import release_operations as operations
from scripts.release_operation_progress import ProgressTracker, assess_stall
from scripts.release_operation_scheduler import DEFAULT_LEASE_SECONDS, OperationScheduler
from scripts import release_performance_validation as performance
from scripts.backup_recovery import _SELF_AUTHORITATIVE_SQL, require_compose_database
from scripts.release_agent import (
    Agent,
    Block,
    Config,
    ResticBackups,
    Retry,
    build_agent,
    iso,
    load_environment,
    owner_only,
    parse_time,
    remove_tree,
    resource_lock,
    terminate,
    write_private,
)
from scripts.release_risk import migration_blobs
from scripts.reviewed_fixture_kickoffs import correct_kickoffs, preview_kickoffs, verify_kickoff

TEAM_BATCH_BUDGET = timedelta(minutes=30)
JOB_STOP_GRACE_SECONDS = 60
# A verified-restore operation backup runs as a detached job; past this it is stopped
# and retried. Observed: 30-90 minutes for the 52 GB operating database.
BACKUP_JOB_LIMIT = timedelta(hours=6)
# The job's exit code when another backup holds the repository lock (EX_TEMPFAIL).
BACKUP_LOCK_BUSY = 75
REHOMING_BUDGET = timedelta(minutes=15)
ADMISSION_BUDGET = timedelta(minutes=20)
HOLD_BATCH_BUDGET = timedelta(minutes=20)
# A result published wrong at full time is usually corrected by the provider's next recheck.
REASSESS_AFTER = timedelta(hours=6)
# One planning transaction loads every candidate fixture for a batch's prediction
# days; on a busy host that takes up to a minute. SET LOCAL ends with the transaction.
PLANNING_STATEMENT_TIMEOUT = "SET LOCAL statement_timeout = '5min'"
TIMEOUT_SETTING = re.compile(r"[1-9][0-9]*(ms|s|min)")
TEAM_PLAN_MAX_AGE = timedelta(hours=6)
# The R08 cycle's stages as Admin shows them, and how often a long step saves progress.
TEAM_STAGES = ("prepare", "plan", "backup", "batch")
TEAM_PROGRESS_SECONDS = 15
# How often a running step rereads release state to see a cutover waiting on it.
CUTOVER_CHECK_SECONDS = 10
# A replan a cutover cancelled this many times in a row gives way to the saved plan
# (each merge rebuilds and checks its own evidence), so releases cannot starve R08.
PLAN_YIELD_LIMIT = 3
# The plan stops itself this long before the worker's time limit, with everything it
# evaluated saved; the next run continues after the normal interval.
PLAN_TIME_RESERVE = timedelta(minutes=10)
# Connections the read-only plan may use, and the active queries (its own included)
# it lets the database reach before it uses fewer. The operating PostgreSQL has 4 CPUs.
PLAN_LANES = int(os.environ.get("MATCHFORGE_PLAN_LANES", "3"))
PLAN_DATABASE_LOAD = int(os.environ.get("MATCHFORGE_PLAN_DATABASE_LOAD", "4"))
# A backup started while its plan is computed is used only this soon after capture; an
# older one is replaced by a new one before anything merges.
EARLY_BACKUP_MAX_AGE = timedelta(hours=2)
# Completed stages kept with their durations.
STAGE_HISTORY_LIMIT = 60
# Duplicate days reassessed per worker step after team merges (#900).
DUPLICATE_SWEEP_BUDGET = timedelta(minutes=20)
DUPLICATE_DAY_ATTEMPTS = 3
# The whole history is swept again after this long (nightly reassessment).
DUPLICATE_RESWEEP_AFTER = timedelta(hours=24)
# Between sweeps the operation checks this often for days R08 requested.
DUPLICATE_IDLE_CHECK = timedelta(minutes=15)
DUPLICATE_SWEEP_ID = "duplicate-history-sweep"
# A member once hidden by a duplicate decision that is no longer active, served again
# at the same kickoff and pairing as that decision's representative (a recreation).
RECREATED_DUPLICATES = """
WITH superseded AS MATERIALIZED (
    SELECT DISTINCT r.member_fixture_id AS member,r.representative_fixture_id AS rep
    FROM football.fixture_identity_resolutions r
    WHERE NOT r.active AND r.resolution_status='DUPLICATE_RESOLVED'
      AND r.member_fixture_id<>r.representative_fixture_id
), slots AS MATERIALIZED (
    SELECT s.member,s.rep FROM superseded s
    JOIN football.product_fixtures m ON m.fixture_id=s.member
    JOIN football.product_fixtures k ON k.fixture_id=s.rep
    WHERE m.kickoff_at=k.kickoff_at AND m.home_team_id=k.home_team_id
      AND m.away_team_id=k.away_team_id
)
SELECT count(DISTINCT member) FROM slots
WHERE EXISTS (SELECT 1 FROM football.product_serving_fixtures v WHERE v.fixture_id=slots.member)
  AND EXISTS (SELECT 1 FROM football.product_serving_fixtures v WHERE v.fixture_id=slots.rep)
"""
R08_OPERATION_ID = "v3-r08-id-team-reconciliation"
TRANSIENT_SQLSTATES = {"40001", "40P01", "55P03", "57014", "57P01", "57P03"}
# lock_not_available: waited for as resources (backoff up to 30 min) before retries count.
LOCK_NOT_AVAILABLE = "55P03"
LOCK_WAIT_SECONDS = 120
LOCK_WAIT_LIMIT = 24
# Worker connections wait this long for the database to accept them. A verified
# backup and its restore rehearsal load the host, and 5 seconds was exceeded
# (R08_ID backup stage, 13 December 2026).
CONNECT_TIMEOUT_SECONDS = 20
# A standing operation that failed is restarted once by each later serving release, at
# most this many times in a row without progress; then it waits for the owner.
AUTO_RECOVERY_LIMIT = 3
# Blocks that a later release resolves on its own: the worker that raised them could not
# finish work it had already recorded, and newer workers finish it from the receipt.
RELEASE_HEALED_BLOCKS = ("The pending team identity batch already has counts for its backup.",)
V4_POLICY = "EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V4"
# How often an operation waiting for another executor of its ledger rechecks.
EXECUTOR_RECHECK_SECONDS = 300
LEDGER_SQL = """
    SELECT run_id::text, status, stages, inventory_before, inventory_after, error,
           started_at, finished_at, updated_at
    FROM football.historical_recovery_runs WHERE kind=%s
    ORDER BY (status='COMPLETED') DESC, created_at DESC LIMIT 1
"""
# The advisory lock every ledger programme takes (historical_recovery.LOCK_KEY).
LOCK_HOLDER_SQL = """
    SELECT activity.pid, activity.application_name,
           to_char(activity.backend_start AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
    FROM pg_locks locks JOIN pg_stat_activity activity USING (pid)
    WHERE locks.locktype='advisory' AND locks.granted AND locks.classid=0
      AND locks.objid=%s AND locks.objsubid=1
"""


class Prerequisite(Block):
    """A recoverable gate outside the operation's control."""


class ReviewRequired(Block):
    """A stop only the owner may end. The operation becomes FAILED with a retry token:
    no worker run, automatic restart or new release resumes it until the owner selects
    Retry. A BLOCKED status, by contrast, is a condition each run checks again."""


# Owner reviews of quarantined R08 merges, one file per reversal decision.
TEAM_MERGE_REVIEWS = "team-merge-reviews"


# Statuses a step can return without an exception that are not yet progress.
WAITING_AGAIN = {"WAITING_FOR_EXECUTOR", "WAITING_FOR_RESOURCES"}
PAUSED_REASON = (
    "Paused from Admin. Other operations run first; resume to continue from the saved checkpoint."
)
# Plain explanations of recorded failures. Only the error class and SQLSTATE are
# kept: database messages can quote row data or connection details.
SQLSTATE_SUMMARIES = {
    "57014": "A database statement ran past its time limit, usually because the host was busy.",
    "55P03": "A database lock was held by other work.",
    "40P01": "Two database transactions deadlocked.",
    "40001": "A concurrent change conflicted with this transaction.",
    "57P01": "The database was shut down or restarted.",
    "57P03": "The database was starting up and not accepting connections yet.",
    "53100": "The database ran out of disk space.",
    "53200": "The database ran out of memory.",
    "53300": "The database had too many open connections.",
    "23505": "A write would have duplicated an existing record.",
    "23503": "A write referenced a record that does not exist.",
    "23514": "A write broke a database check constraint.",
}
SQLSTATE_CLASS_SUMMARIES = {
    "08": "The database connection failed or dropped.",
    "53": "The database ran out of resources.",
    "23": "A write broke a database integrity rule.",
    "42": "A database statement was invalid for the current schema.",
}


def failure_summary(error: Exception, reason: str) -> str:
    """One plain sentence for Admin; Block and Retry messages are already plain."""
    if isinstance(error, (Block, Retry)):
        return reason
    if isinstance(error, psycopg.Error):
        code = error.sqlstate or ""
        if code in SQLSTATE_SUMMARIES:
            return SQLSTATE_SUMMARIES[code]
        if code[:2] in SQLSTATE_CLASS_SUMMARIES:
            return SQLSTATE_CLASS_SUMMARIES[code[:2]]
        if isinstance(error, psycopg.OperationalError):
            return "The database could not be reached."
        return "The database rejected a statement."
    if isinstance(error, subprocess.TimeoutExpired):
        return "A command took too long and was stopped."
    if isinstance(error, subprocess.SubprocessError):
        return "A helper command failed."
    if isinstance(error, OSError):
        return "A local file, directory or process could not be used."
    if isinstance(error, ValueError):
        return "Recorded data was not in the expected form."
    return "The operation stopped with an unexpected error."


def operating_identity(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    if connection.execute("SELECT current_database(),pg_is_in_recovery()").fetchone() != (
        "football",
        False,
    ):
        raise Block("The operation connection is outside the operating primary database.")
    identity = require_compose_database(connection, "football")
    if connection.execute(_SELF_AUTHORITATIVE_SQL, (identity["system_identifier"],)).fetchone() != (
        True,
    ):
        raise Block("The database identity is absent from operating storage protection.")
    return identity


def check_v4_protections(connection: psycopg.Connection[Any]) -> None:
    protected = connection.execute("""
        SELECT count(*)
        FROM pg_trigger
        WHERE tgname='external_immutable' AND tgenabled IN ('O','A')
          AND tgrelid IN ('football.external_prediction_bindings'::regclass,
                         'football.external_prediction_context_matches'::regclass,
                         'football.external_prediction_result_revisions'::regclass)
    """).fetchone()
    if protected != (3,):
        raise Block("V4 binding, review or result immutability protection is unavailable.")


def retryable(error: psycopg.Error) -> bool:
    code = error.sqlstate or ""
    return (
        code in TRANSIENT_SQLSTATES
        or code.startswith("08")
        or (not code and isinstance(error, psycopg.OperationalError))
    )


def connection_failure(error: psycopg.Error) -> bool:
    """The connection could not be opened or dropped; no statement was refused."""
    code = error.sqlstate or ""
    return code.startswith("08") or (not code and isinstance(error, psycopg.OperationalError))


def declaration_digest(operation: dict[str, Any], activation: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps({"operation": operation, "activation": activation}, sort_keys=True).encode()
    ).hexdigest()


class Worker:
    def __init__(
        self, agent: Agent, environment: dict[str, str], config_path: Path | None = None
    ) -> None:
        self.agent = agent
        self.config_path = config_path
        self.environment = environment
        self.directory = agent.config.state_dir
        self.now = agent.clock
        # run_operation_worker.sh stops a worker after MATCHFORGE_WORKER_TIMEOUT.
        self.started = time.monotonic()
        self._noted = 0.0
        self._cutover_checked = float("-inf")
        self._cutover_waiting = False
        # When the waiting release began to wait (the agent's fence_waiting_since), so a
        # yield is timed from the release's view, detection delay included.
        self._waiting_since: datetime | None = None
        self.timeout = float(os.environ.get("MATCHFORGE_WORKER_TIMEOUT", "3600"))
        self._save_lock = threading.Lock()
        self._active_operation_keys: set[str] = set()
        self.scheduler = OperationScheduler(
            self.directory, db_connect=self._scheduler_db_connect, clock=lambda: self.now()
        )

    def _scheduler_db_connect(self) -> Any:
        if not self.agent.config.runtime_env.is_file():
            return None
        return self.connect(read_only=False, statement_timeout="30s", lock_timeout="5s")

    def tracker(self, operation: dict[str, Any], progress: dict[str, Any]) -> ProgressTracker:
        return ProgressTracker(operation, progress, save_fn=self.save, clock=self.now)

    def save(self, key: str, progress: dict[str, Any]) -> None:
        with self._save_lock:
            directory = self.directory / "operation-status"
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            payload = dict(progress)
            payload["updated_at"] = iso(self.now())
            payload["stall_assessment"] = assess_stall(payload, self.now())
            write_private(directory / f"{key}.json", payload)

    def cycle(self) -> None:
        with resource_lock(self.directory, "operating-operation") as acquired:
            if not acquired:
                return
            # A child forked before cutover can acquire this lock after it.
            active = (self.agent.config.releases_root / "current").resolve()
            if Path(__file__).resolve().parents[1] != active:
                return
            state = self.agent.load()
            self.run_next(state)
            self.publish_reports(state)

    def publish_reports(self, state: dict[str, Any]) -> None:
        """Post each linked issue's evidence once; a failed post retries next run."""
        repository = getattr(self.agent.config, "repository", None)
        if not repository:
            return
        budget = [reports.MAX_POSTS]
        for key, operation in state.get("operations", {}).items():
            if not operation.get("issues"):
                continue
            progress = operations.read_status(self.directory, key)
            if progress.get("invalid_checkpoint"):
                continue
            if reports.publish(self.github_api, repository, operation, progress, budget):
                self.save(key, progress)

    @staticmethod
    def github_api(method: str, path: str, payload: dict[str, Any] | None) -> Any:
        return reports.gh_api(method, path, payload)

    def run_next(self, state: dict[str, Any]) -> None:
        running = state.get("running")
        if not running or not running.get("verified"):
            return
        if (
            self.agent.release_dir(running["sha"])
            != (self.agent.config.releases_root / "current").resolve()
        ):
            return
        self.agent.state = state
        # Clear any stale active-operation marker left by a killed worker before
        # applying pause requests.
        self.clear_active_operation()
        definitions = state.get("operations", {})
        previous = state.get("operation_progress", {})
        # Pauses apply every cycle, even while a cutover defers the work itself.
        self.apply_pause_requests(state)
        if self.defer_to_cutover(state):
            self.suspend_for_cutover(state)
            return
        self.resume_after_cutover(state)
        self._adopt_legacy_running_claims(definitions, previous)

        open_items: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        waiting_queue: list[dict[str, Any]] = []
        for key, operation in definitions.items():
            activation = state.get("operation_activation", {}).get(key)
            if activation is None or previous.get(key, {}).get("status") == "COMPLETED":
                continue
            progress = operations.read_status(self.directory, key)
            if progress.get("invalid_checkpoint"):
                continue
            ProgressTracker.ensure_initialized(operation, progress, self.now())
            open_items.append((key, operation, activation, progress))
            if progress.get("status") == "WAITING_FOR_RESOURCES":
                contract = operations.effective_operation_contract(operation)
                waiting_queue.append(
                    {
                        "operation_id": key,
                        "read": contract["resources"]["read"],
                        "write": contract["resources"]["write"],
                        "waiting_since": (progress.get("scheduling") or {}).get("waiting_since")
                        or progress.get("updated_at")
                        or "",
                    }
                )
        waiting_queue.sort(key=lambda item: item["waiting_since"])

        # Fair ordering: operations waiting for resources longest are evaluated first.
        def _sort_key(item: tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]) -> tuple[int, str, str]:
            key, _op, _act, prog = item
            ws = (prog.get("scheduling") or {}).get("waiting_since")
            if prog.get("status") == "WAITING_FOR_RESOURCES" and ws:
                return (0, str(ws), key)
            return (1, str(previous.get(key, {}).get("updated_at", "")), key)

        runnable: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]] = []
        for key, operation, activation, progress in sorted(open_items, key=_sort_key):
            if progress["status"] == operations.PAUSED:
                with contextlib.suppress(Block, OSError, ValueError):
                    self.reconcile_disposition(operation, activation, progress)
                continue
            if not self._preflight_ready(operation, activation, progress, running):
                continue
            # Fair queue: only waiters strictly ahead of this operation count against it.
            ahead = [
                w
                for w in waiting_queue
                if w["operation_id"] != key
                and (
                    progress.get("status") != "WAITING_FOR_RESOURCES"
                    or w["waiting_since"]
                    < ((progress.get("scheduling") or {}).get("waiting_since") or "")
                )
            ]
            acq = self.scheduler.evaluate_and_acquire(
                operation,
                execution_token=(progress.get("scheduling") or {}).get("execution_token"),
                waiting_queue=ahead,
            )
            if not acq.acquired:
                self.tracker(operation, progress).record_waiting(
                    acq.blocking_operations, acq.conflicting_resources, self.now()
                )
                continue
            assert acq.execution_token is not None
            self.tracker(operation, progress).clear_waiting(acq.held_resources)
            sched = progress.setdefault("scheduling", {})
            sched["execution_token"] = acq.execution_token
            sched["lease_expires_at"] = iso(
                self.now() + timedelta(seconds=DEFAULT_LEASE_SECONDS)
            )
            runnable.append((operation, activation, progress, acq.execution_token))

        if len(runnable) == 1:
            op, act, prog, tok = runnable[0]
            self._execute_with_lease(op, act, prog, running, tok)
        elif len(runnable) > 1:
            max_workers = min(4, len(runnable))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [
                    pool.submit(self._execute_with_lease, op, act, prog, running, tok)
                    for op, act, prog, tok in runnable
                ]
                for fut in futures:
                    fut.result()

        if self.agent.config.runtime_env.is_file() and not runnable:
            self.audit_fixture_dates()

    def _adopt_legacy_running_claims(
        self, definitions: dict[str, Any], previous: dict[str, Any]
    ) -> None:
        for key, operation in definitions.items():
            if previous.get(key, {}).get("status") == "COMPLETED":
                continue
            prog = operations.read_status(self.directory, key)
            if self.live_detached_job(key) is not None and prog.get("status") == "RUNNING":
                sched = prog.setdefault("scheduling", {})
                if not sched.get("execution_token"):
                    acq = self.scheduler.evaluate_and_acquire(operation)
                    if acq.acquired and acq.execution_token:
                        sched["execution_token"] = acq.execution_token
                        sched["held_resources"] = acq.held_resources
                        sched["lease_expires_at"] = iso(
                            self.now() + timedelta(seconds=DEFAULT_LEASE_SECONDS)
                        )
                        self.save(key, prog)

    def _preflight_ready(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        """Run non-mutating dependency/disposition/retry checks before acquiring resource locks."""
        key = operation["id"]
        try:
            if operation["handler"] not in operations.HANDLERS:
                raise Block(
                    f"The serving release does not register {operation['handler']};"
                    " the operation stays open until a release that does is serving."
                )
            if self.reconcile_disposition(operation, activation, progress):
                return False
            self.resume_reviewed_operation(operation, progress)
            self.accept_retry(key, progress)
            self.auto_recover(operation, progress, running)
            self.resume_live_job(operation, progress)
            if progress["status"] in operations.TERMINAL:
                return False
            if (
                progress.get("next_attempt_at")
                and parse_time(progress["next_attempt_at"]) > self.now()
            ):
                return False
            self.require_dependencies(operation)
            return True
        except (Block, Retry, Prerequisite, psycopg.Error, OSError, ValueError) as error:
            standing = operations.HANDLERS.get(operation["handler"])
            self.record_failure(
                key, progress, error, standing=bool(standing and standing.follows_release)
            )
            return False

    def _execute_with_lease(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
        execution_token: str,
    ) -> bool:
        try:
            return self.run_operation(operation, activation, progress, running)
        finally:
            # Detached jobs that are still running keep their resource claims until finished/stopped.
            keep_claim = bool(
                operations.HANDLERS.get(operation["handler"])
                and operations.HANDLERS[operation["handler"]].command
                and self.live_detached_job(operation["id"]) is not None
                and progress.get("status") == "RUNNING"
            )
            if not keep_claim:
                self.scheduler.release_and_wake(operation, execution_token)
                if sched := progress.get("scheduling"):
                    sched.pop("execution_token", None)
                    sched.pop("held_resources", None)
                    sched.pop("lease_expires_at", None)
                    self.save(operation["id"], progress)

    def pause_requests(self, definitions: dict[str, Any]) -> set[str]:
        """Operation IDs with a valid Admin pause request; stale requests are removed."""
        directory = self.directory / operations.PAUSE_DIRECTORY
        requested: set[str] = set()
        try:
            paths = sorted(directory.glob("*.json"))
        except OSError:
            return requested
        for path in paths:
            key = path.stem
            if key not in definitions or not operations.IDENTIFIER.fullmatch(key):
                path.unlink(missing_ok=True)
                continue
            try:
                form = json.loads(owner_only(path).read_text())
            except (OSError, ValueError):
                # Admin shows such a file as no request too; leave it for review.
                continue
            if isinstance(form, dict) and form.get("operation_id") == key:
                requested.add(key)
        return requested

    def apply_pause_requests(self, state: dict[str, Any]) -> None:
        """Pause or resume each open operation to match the owner's Admin choice.

        Pausing keeps every checkpoint and only stops scheduling, so the worker
        gives its cycles to the other operations. A detached command job is
        stopped; its run ledger resumes at the first unfinished stage later.
        """
        definitions = state.get("operations", {})
        previous = state.get("operation_progress", {})
        requested = self.pause_requests(definitions)
        for key, operation in definitions.items():
            progress = operations.read_status(self.directory, key)
            settled = (
                previous.get(key, {}).get("status") == "COMPLETED"
                or progress["status"] in operations.SETTLED
            )
            if settled:
                if key in requested:
                    (self.directory / operations.PAUSE_DIRECTORY / f"{key}.json").unlink(
                        missing_ok=True
                    )
                continue
            if progress.get("invalid_checkpoint"):
                continue
            if key in requested:
                self.pause(operation, progress)
            elif progress["status"] == operations.PAUSED:
                self.resume(key, progress)

    def pause(self, operation: dict[str, Any], progress: dict[str, Any]) -> None:
        key = operation["id"]
        handler = operations.HANDLERS.get(operation["handler"])
        try:
            job = self.current_job(key) if handler is not None and handler.command else None
            alive = job is not None and self.job_alive(job)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            # The job could not be checked: pause scheduling now, report the job
            # as still stopping and check again next cycle.
            job, alive = None, True
        unchecked = alive and job is None
        if alive and job is not None:
            # Repeated while it is alive: SIGTERM is idempotent and the job may
            # have been between stages when the first one arrived; escalate to
            # SIGKILL once the grace period from paused_at has elapsed.
            self.stop_paused_job(job, progress)
        if alive and job is not None and "stopped_job_id" not in progress:
            progress["stopped_job_id"] = job["job_id"]
        backup_alive, backup_unchecked = self.stop_backup_for_pause(key, progress)
        unchecked = unchecked or backup_unchecked
        alive = alive or backup_alive
        if alive and job is not None and progress.get("job"):
            # The stopped job is no longer the operation's current job.
            progress["last_job"] = progress.pop("job") | {"stopped_for_pause": True}
        reason = PAUSED_REASON
        if progress.get("paused_status", progress["status"]) == "WAITING_FOR_EXECUTOR":
            reason += " Another executor holds the run ledger and keeps running."
        if unchecked:
            reason += (
                " The job record could not be read, so a running job may not have been"
                " stopped; check the operation's job directory."
            )
        if progress["status"] == operations.PAUSED:
            if progress.get("job_stopping", False) != alive or progress.get("reason") != reason:
                progress.update(job_stopping=alive, reason=reason)
                self.save(key, progress)
            return
        paused = {"paused_status": progress["status"], "paused_at": iso(self.now())}
        if progress.get("reason"):
            paused["paused_reason"] = progress["reason"]
        progress.update(paused, status=operations.PAUSED, reason=reason, job_stopping=alive)
        progress.pop("resumed_at", None)
        if token := (progress.get("scheduling") or {}).get("execution_token"):
            self.scheduler.release_and_wake(operation, token)
            progress["scheduling"].pop("execution_token", None)
            progress["scheduling"].pop("held_resources", None)
            progress["scheduling"].pop("lease_expires_at", None)
        self.save(key, progress)

    def stop_backup_for_pause(self, key: str, progress: dict[str, Any]) -> tuple[bool, bool]:
        """Stop the operation's backup job; return whether it is alive and whether unchecked.

        The job holds the backup repository and loads the host for an hour, so a pause
        that left it running kept other work waiting until it was killed by hand
        (multilingual-competition-identity, 14 December 2026), and its end then counted
        as a failed attempt. ``adopt_backup`` relaunches a job stopped this way.
        """
        try:
            backup = self.current_job(f"{key}.backup")
            alive = backup is not None and self.job_alive(backup)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return True, True
        if alive and backup is not None:
            self.stop_paused_job(backup, progress)
            progress.setdefault("stopped_backup_job_id", backup["job_id"])
        return alive, False

    def resume(self, key: str, progress: dict[str, Any]) -> None:
        """Restore the paused status exactly; a due retry or batch runs at once."""
        status = progress.pop("paused_status", None)
        reason = progress.pop("paused_reason", None)
        if not isinstance(status, str) or status in {operations.PAUSED, *operations.SETTLED}:
            status = "PENDING"
        if status == "FAILED" and "stopped_job_id" in progress:
            # A failed command whose job was still alive would have been adopted
            # again; the pause stopped it, so continue instead of needing a retry.
            status, reason = "RUNNING", None
            progress.pop("retry_token", None)
        paused_at = progress.pop("paused_at", None)
        if isinstance(paused_at, str) and isinstance(progress.get("waiting_since"), str):
            # Time spent paused does not count against an idle-host wait limit.
            paused_for = self.now() - parse_time(paused_at)
            progress["waiting_since"] = iso(parse_time(progress["waiting_since"]) + paused_for)
        progress.update(status=status, reason=reason, resumed_at=iso(self.now()))
        progress.pop("job_stopping", None)
        self.save(key, progress)

    def audit_fixture_dates(self) -> None:
        """Keep the latest daily censuses using the operating worker's idle cycles."""
        self.daily_census("fixture-date-census.json", fixture_date_census)
        self.daily_census("prediction-integrity-census.json", prediction_integrity_census)

    def daily_census(self, name: str, census: Callable[[Any], dict[str, Any]]) -> None:
        path = self.directory / "operation-evidence" / name
        try:
            previous = json.loads(owner_only(path).read_text())
        except FileNotFoundError:
            previous = {}
        now = self.now()
        if previous.get("date") == now.date().isoformat():
            return
        try:
            with self.connect() as db:
                db.autocommit = True
                operating_identity(db)
                report = census(db)
        except (Block, psycopg.Error, OSError, ValueError, subprocess.SubprocessError) as error:
            # Do not make releases or operations back off for a read-only census.
            self.record_census(path, now, {"error": type(error).__name__})
            return
        self.record_census(path, now, {"counts": report})

    @staticmethod
    def record_census(path: Path, now: datetime, outcome: dict[str, Any]) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(path, {"date": now.date().isoformat(), **outcome})

    def cutover_waiting(self) -> bool:
        """Deployment precedes operations: a running step asks this between its
        committed units and stops there, releasing the lock to a conflicting release
        instead of holding it until its time budget ends."""
        now = time.monotonic()
        if now - self._cutover_checked >= CUTOVER_CHECK_SECONDS:
            self._cutover_checked = now
            with contextlib.suppress(OSError, ValueError):
                state = self.agent.load()
                self._cutover_waiting = self.defer_to_cutover(state)
                waiting = [
                    parse_time(record["fence_waiting_since"])
                    for record in state["releases"]
                    if record.get("fence_waiting_since")
                    and record["state"] not in {"SUCCEEDED", "FAILED", "ROLLED_BACK", "SUPERSEDED"}
                ]
                if self._cutover_waiting and self._waiting_since is None:
                    self._waiting_since = min(waiting, default=self.now())
        return self._cutover_waiting

    def is_pause_requested(self, key: str) -> bool:
        """Return True when a valid Admin pause request exists for ``key``."""
        if not operations.IDENTIFIER.fullmatch(key):
            return False
        path = self.directory / operations.PAUSE_DIRECTORY / f"{key}.json"
        if not path.is_file():
            return False
        try:
            form = json.loads(owner_only(path).read_text())
        except (OSError, ValueError):
            return False
        return isinstance(form, dict) and form.get("operation_id") == key

    def step_should_stop(self, key: str) -> bool:
        """Yield an in-process operation step when a cutover or Admin pause waits."""
        return self.cutover_waiting() or self.is_pause_requested(key)

    def write_active_operation(self, key: str) -> None:
        """Record which operation(s) this worker process is currently executing."""
        with self._save_lock:
            self._active_operation_keys.add(key)
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_private(
                self.directory / operations.ACTIVE_OPERATION_FILE,
                {
                    "operation_id": key,
                    "operation_ids": sorted(self._active_operation_keys),
                    "pid": os.getpid(),
                    "started_at": iso(self.now()),
                },
            )

    def clear_active_operation(self, key: str | None = None) -> None:
        """Remove the active-operation marker for this worker when all active steps finish."""
        with self._save_lock:
            if key is not None:
                self._active_operation_keys.discard(key)
            else:
                self._active_operation_keys.clear()
            if self._active_operation_keys:
                remaining_key = sorted(self._active_operation_keys)[0]
                write_private(
                    self.directory / operations.ACTIVE_OPERATION_FILE,
                    {
                        "operation_id": remaining_key,
                        "operation_ids": sorted(self._active_operation_keys),
                        "pid": os.getpid(),
                        "started_at": iso(self.now()),
                    },
                )
            else:
                with contextlib.suppress(OSError):
                    (self.directory / operations.ACTIVE_OPERATION_FILE).unlink(missing_ok=True)

    def stop_paused_job(self, job: dict[str, Any], progress: dict[str, Any]) -> None:
        """Stop a detached job for a paused operation, escalating after stop grace."""
        if self.pause_stop_grace_elapsed(progress):
            self.force_stop_job(job)
        else:
            self.stop_job(job)

    def pause_stop_grace_elapsed(self, progress: dict[str, Any]) -> bool:
        """Return True when a paused operation's detached job has exceeded stop grace."""
        paused_at = progress.get("paused_at")
        if not isinstance(paused_at, str):
            return False
        try:
            elapsed = (self.now() - parse_time(paused_at)).total_seconds()
        except ValueError:
            return False
        return elapsed >= JOB_STOP_GRACE_SECONDS

    @contextlib.contextmanager
    def cancel_on_cutover(
        self,
        db: psycopg.Connection[Any],
        enabled: bool = True,
        lanes: Sequence[psycopg.Connection[Any]] = (),
    ) -> Iterator[threading.Event]:
        """Cancel a read-only query once a release waits for the operation lock.

        Only for read-only connections: a mutation is never interrupted, it stops at
        its next committed unit instead. The event says the cancel was this one."""
        done, cancelled = threading.Event(), threading.Event()
        if not enabled:
            yield cancelled
            return

        def watch() -> None:
            while not done.wait(CUTOVER_CHECK_SECONDS):
                if self.cutover_waiting():
                    cancelled.set()
                    for connection in (db, *lanes):
                        connection.cancel_safe()
                    return

        watcher = threading.Thread(target=watch, name="cutover-watch", daemon=True)
        watcher.start()
        try:
            yield cancelled
        finally:
            done.set()
            watcher.join()

    def partial_plan(self, path: Path) -> tuple[dict[str, Any], str]:
        """Evaluated components of a cancelled plan and when it began; none once the
        partial plan is older than a plan may be (its age never restarts).

        The first line says when the plan began; each later line is one component. A
        line a stopped run left incomplete is skipped and that component evaluated again."""
        done: dict[str, Any] = {}
        try:
            header, *lines = path.read_text().split("\n")
            started = str(json.loads(header)["started_at"])
            current = self.now() - parse_time(started) <= TEAM_PLAN_MAX_AGE
        except (OSError, ValueError, KeyError, TypeError):
            current = False
        if current:
            for line in lines:
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    saved = json.loads(line)
                    done[saved["key"]] = saved["records"]
            return done, started
        path.unlink(missing_ok=True)
        return {}, iso(self.now())

    @staticmethod
    def append_partial_plan(path: Path, started: str, components: dict[str, Any]) -> None:
        """Add evaluated components. Rewriting the whole file every 10 s cost a 92 MB
        write each time and most of the plan's CPU (12 December 2026)."""
        lines = [
            json.dumps({"key": k, "records": v}, sort_keys=True) for k, v in components.items()
        ]
        if not path.exists():
            lines.insert(0, json.dumps({"started_at": started}))
        else:
            # Ends a line that a stopped run left incomplete.
            lines.insert(0, "")
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a") as handle:
            handle.write("\n".join(lines) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def plan_saver(
        self, path: Path, started: str, saved: dict[str, Any], merges_expected: Callable[[], None]
    ) -> Callable[[dict[str, Any]], None]:
        """Saves what is new in a plan's checkpoint, and reports once it can merge a pair."""
        written = set(saved)

        def save(done: dict[str, Any]) -> None:
            new = {name: records for name, records in done.items() if name not in written}
            if new:
                self.append_partial_plan(path, started, new)
                written.update(new)
            if any(r["status"] == "ELIGIBLE" for records in done.values() for r in records):
                merges_expected()

        return save

    @contextlib.contextmanager
    def plan_connections(
        self, key: str, checkpoint: team_identity.PlanCheckpoint, cancellable: bool
    ) -> Iterator[tuple[psycopg.Connection[Any], threading.Event, team_identity.PlanLanes]]:
        """The plan's read-only connections: one for the shared reads, ``PLAN_LANES`` to
        evaluate components. A waiting cutover cancels all of them."""

        def out_of_time() -> bool:
            spent = time.monotonic() - self.started
            return spent > self.timeout - PLAN_TIME_RESERVE.total_seconds()

        with contextlib.ExitStack() as stack:
            db = stack.enter_context(self.connect(statement_timeout="45min"))
            lanes = [
                stack.enter_context(self.connect(statement_timeout="45min"))
                for _ in range(max(PLAN_LANES, 1))
            ]
            cancelled = stack.enter_context(self.cancel_on_cutover(db, cancellable, lanes))
            checkpoint.stop = lambda: cancelled.is_set() or out_of_time()
            checkpoint.lanes = team_identity.PlanLanes(
                lanes, lambda: self.plan_lanes_allowed(key, db, lanes)
            )
            yield db, cancelled, checkpoint.lanes

    def plan_lanes_allowed(
        self, key: str, db: psycopg.Connection[Any], lanes: Sequence[psycopg.Connection[Any]]
    ) -> int:
        """Lanes the plan may use now, given the database's other active queries. A
        backup job's restore shares the same host CPUs, so it counts as one more."""
        own = [connection.info.backend_pid for connection in lanes]
        # One transaction otherwise keeps seeing its first view of the activity.
        db.execute("SELECT pg_stat_clear_snapshot()")
        row = db.execute(
            """SELECT count(*) FROM pg_stat_activity
               WHERE backend_type='client backend' AND state='active'
                 AND wait_event_type IS DISTINCT FROM 'Lock'
                 AND pid <> pg_backend_pid() AND pid <> ALL(%s)""",
            (own,),
        ).fetchone()
        job = self.current_job(f"{key}.backup")
        busy = (int(row[0]) if row else 0) + bool(job and self.job_alive(job))
        return max(1, min(len(own), PLAN_DATABASE_LOAD - busy))

    def record_yield(self, key: str, progress: dict[str, Any]) -> None:
        """Evidence that a step gave the lock to a waiting release (Admin shows it): how
        long the release had waited when the step returned, and any contract breach."""
        yields = dict(progress.get("cutover_yields") or {})
        since = self._waiting_since or self.now()
        latency = round((self.now() - since).total_seconds(), 1)
        yields.update(
            count=int(yields.get("count", 0)) + 1,
            last_at=iso(self.now()),
            last_seconds=latency,
            max_seconds=max(latency, float(yields.get("max_seconds", 0))),
        )
        if latency > operations.YIELD_LIMIT_SECONDS:
            yields["breaches"] = int(yields.get("breaches", 0)) + 1
            # Recurring breaches (every third) surface as Admin's "Last problem".
            if yields["breaches"] % 3 == 0:
                progress["failure"] = {
                    "at": iso(self.now()),
                    "summary": f"Gave way to a release {latency:.0f} s after seeing it"
                    f" (limit {operations.YIELD_LIMIT_SECONDS} s);"
                    f" {yields['breaches']} late yields so far.",
                    "stage": "cutover",
                }
        progress["cutover_yields"] = yields
        self.save(key, progress)

    @staticmethod
    def defer_to_cutover(state: dict[str, Any]) -> bool:
        return any(
            record.get("operation_conflict")
            and record["state"] not in {"SUCCEEDED", "FAILED", "ROLLED_BACK", "SUPERSEDED"}
            and record["step"] in {"MIGRATE", "DEPLOY", "VERIFY"}
            for record in state["releases"]
        )

    def suspend_for_cutover(self, state: dict[str, Any]) -> None:
        """Give release cutover priority by suspending interruptible work and stopping live jobs."""
        definitions = state.get("operations", {})
        activated = state.get("operation_activation", {})
        for key, operation in definitions.items():
            if key not in activated:
                continue
            status_path = self.directory / "operation-status" / f"{key}.json"
            if not status_path.exists():
                self.save(
                    key,
                    {
                        "status": "WAITING_FOR_CUTOVER",
                        "reason": "A release that conflicts with post-deployment"
                        " operations is cutting over; the worker resumes after it.",
                    },
                )
                continue
            progress = operations.read_status(self.directory, key)
            if progress.get("invalid_checkpoint") or progress["status"] in {
                operations.PAUSED,
                "WAITING_FOR_CUTOVER",
                *operations.SETTLED,
            }:
                continue
            handler = operations.HANDLERS.get(operation["handler"])
            if handler is None or not handler.command:
                continue
            try:
                job = self.current_job(key)
                alive = job is not None and self.job_alive(job)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                job, alive = None, False
            if not alive or job is None:
                continue
            self.stop_job(job)
            stopped = progress.pop("job") if progress.get("job") else dict(job)
            progress["last_job"] = stopped | {"stopped_for_cutover": True}
            progress.update(
                suspended_for_cutover=True,
                suspended_status=progress["status"],
                suspended_at=iso(self.now()),
                status="WAITING_FOR_CUTOVER",
                reason="Suspended to give priority to release cutover; resumes automatically"
                " after deployment.",
            )
            if token := (progress.get("scheduling") or {}).get("execution_token"):
                self.scheduler.release_and_wake(operation, token)
                progress["scheduling"].pop("execution_token", None)
                progress["scheduling"].pop("held_resources", None)
                progress["scheduling"].pop("lease_expires_at", None)
            self.save(key, progress)

    def resume_after_cutover(self, state: dict[str, Any]) -> None:
        """Automatically resume operations suspended or waiting for a finished cutover."""
        definitions = state.get("operations", {})
        for key in definitions:
            progress = operations.read_status(self.directory, key)
            if progress.get("invalid_checkpoint") or progress["status"] != "WAITING_FOR_CUTOVER":
                continue
            if progress.pop("suspended_for_cutover", False):
                prior = progress.pop("suspended_status", None)
                progress.pop("suspended_at", None)
                if not isinstance(prior, str) or prior in {
                    operations.PAUSED,
                    "WAITING_FOR_CUTOVER",
                    *operations.SETTLED,
                }:
                    prior = "PENDING"
                progress.update(
                    status=prior,
                    reason=None,
                    resumed_after_cutover_at=iso(self.now()),
                )
            else:
                progress.update(status="PENDING", reason=None)
            self.save(key, progress)

    def run_operation(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        if progress.get("invalid_checkpoint"):
            return False
        if progress["status"] == operations.PAUSED:
            # An owner disposition still settles a paused operation; anything
            # wrong with it is reported once the operation resumes.
            with contextlib.suppress(Block, OSError, ValueError):
                self.reconcile_disposition(operation, activation, progress)
            return False
        try:
            if operation["handler"] not in operations.HANDLERS:
                # The agent refuses such a release; this covers a manual rollback.
                raise Block(
                    f"The serving release does not register {operation['handler']};"
                    " the operation stays open until a release that does is serving."
                )
            if self.reconcile_disposition(operation, activation, progress):
                return True
            self.resume_reviewed_operation(operation, progress)
            self.accept_retry(key, progress)
            self.auto_recover(operation, progress, running)
            self.resume_live_job(operation, progress)
            if progress["status"] in operations.TERMINAL:
                return False
            if (
                progress.get("next_attempt_at")
                and parse_time(progress["next_attempt_at"]) > self.now()
            ):
                return False
            self.require_dependencies(operation)
            self.check_release(operation, activation, progress, running)
            progress.pop("next_attempt_at", None)
            step_started = time.monotonic()
            self.write_active_operation(key)
            try:
                done = self.execute(operation, activation, progress, running)
            finally:
                self.clear_active_operation(key)
            # Measured, not assumed from the declared batch size (Admin, #929).
            spent = round(time.monotonic() - step_started, 1)
            longest = max(spent, float((progress.get("step_seconds") or {}).get("max", 0)))
            progress["step_seconds"] = {"last": spent, "max": longest}
            if self._cutover_waiting:
                self.record_yield(key, progress)
            else:
                self.save(key, progress)
            self.clear_recovered(key, progress)
            return done
        except (
            Block,
            Retry,
            psycopg.Error,
            OSError,
            ValueError,
            subprocess.SubprocessError,
        ) as error:
            standing = operations.HANDLERS.get(operation["handler"])
            self.record_failure(
                key, progress, error, standing=bool(standing and standing.follows_release)
            )
            return progress["status"] in {"RETRY_SCHEDULED", "FAILED"}

    def require_dependencies(self, operation: dict[str, Any]) -> None:
        """Name each unfinished dependency and its status, a paused one included."""
        waiting = {
            dep: status
            for dep in operation["depends_on"]
            if (status := operations.read_status(self.directory, dep)["status"]) != "COMPLETED"
        }
        if waiting:
            named = ", ".join(
                f"{dep} ({status.lower().replace('_', ' ')})"
                for dep, status in sorted(waiting.items())
            )
            raise Prerequisite(f"Waiting for dependency {named} to complete and verify.")

    def clear_recovered(self, key: str, progress: dict[str, Any]) -> None:
        """A step that ran without an error clears the last problem and attempt count."""
        changed = False
        if progress["status"] not in {"RETRY_SCHEDULED", "FAILED", "BLOCKED"} | WAITING_AGAIN:
            changed = progress.pop("failure", None) is not None
            changed = progress.pop("error", None) is not None or changed
            # A successful step ends the run of automatic restarts after failures.
            changed = progress.pop("auto_recoveries", None) is not None or changed
        changed = progress.pop("connection_waits", None) is not None or changed
        if "lock_waits" in progress and progress["status"] not in WAITING_AGAIN:
            progress.pop("lock_waits")
            changed = True
        if "retry_attempts" in progress and progress["status"] not in {
            "RETRY_SCHEDULED",
            "FAILED",
        }:
            # Attempts count consecutive transient failures. A step that
            # succeeds clears them; otherwise lock timeouts hours apart, each
            # followed by progress, added up to a FAILED operation that needed
            # the owner (V3 R08_ID, 1 December 2026).
            progress.pop("retry_attempts")
            progress.pop("max_attempts", None)
            changed = True
        if changed:
            self.save(key, progress)

    def check_release(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> None:
        """Block a handler whose code or schema the serving release changed, unless it
        is standing reconciliation, which follows the release and records the switch."""
        if operations.HANDLERS[operation["handler"]].follows_release:
            if progress.get("following_sha") != running["sha"]:
                progress.setdefault("followed_releases", []).append(
                    {"sha": running["sha"], "at": iso(self.now())}
                )
                progress["following_sha"] = running["sha"]
            return
        if self.compatible(operation, activation, running):
            progress.pop("resume_review", None)
            return
        progress["declaration_sha256"] = declaration_digest(operation, activation)
        self.refresh_resume(operation, activation, progress, running)

    def refresh_resume(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> None:
        key = operation["id"]
        conflicts = self.resume_conflicts(operation, activation, running["sha"])
        review = resumes.compare(
            self.agent, key, activation["serving_sha"], running["sha"], conflicts, progress
        )
        progress["resume_review"] = review
        if review["missing_migrations"] or review["unexpected_migrations"]:
            raise Block("Stale resume record. The live Goose ledger requires review.")
        self.require_reviewed_target(running, operation)
        with self.connect() as db:
            identity = operating_identity(db)
        if backup := progress.get("backup_evidence"):
            if not isinstance(self.agent.backups, ResticBackups):
                raise Block("A verified operation backup is required.")
            with resource_lock(self.directory, "release-backups") as acquired:
                if not acquired:
                    raise Prerequisite("Waiting to verify the retained operation backup.")
                self.retained_backup(self.agent.backups, backup, identity)
        if self.agent.load().get("running") != running or (
            self.agent.release_dir(running["sha"])
            != (self.agent.config.releases_root / "current").resolve()
        ):
            raise Prerequisite("The serving release changed during resume review.")
        if set(self.agent.database.applied()) != set(review["applied_migrations"]):
            raise Prerequisite("The Goose ledger changed during resume review.")
        if not resumes.authorize(self.directory, key, review, progress, identity, self.now()):
            raise Block("Stale resume record. Review the changes and approve the saved checkpoint.")
        if review.get("state") == "READY_TO_RESUME":
            self.save(key, progress)
        progress.pop("resume_review", None)

    def resume_reviewed_operation(
        self, operation: dict[str, Any], progress: dict[str, Any]
    ) -> None:
        handler = operations.execution_handler(operation)
        if handler == operation["handler"] or progress.get("reviewed_handler") == handler:
            return
        if progress["status"] in operations.SETTLED:
            return
        # The ledger-only executor could not start these writes. The replacement
        # starts once with its own retry budget under the original operation ID.
        progress.update(
            reviewed_handler=handler,
            status="PENDING",
            reason=None,
            next_attempt_at=None,
            retry_attempts=0,
        )
        progress.pop("retry_token", None)
        self.save(operation["id"], progress)

    def reconcile_disposition(
        self, operation: dict[str, Any], activation: dict[str, Any], progress: dict[str, Any]
    ) -> bool:
        if progress["status"] in {"COMPLETED", "CANCELLED", "SUPERSEDED"}:
            return False
        directory = self.agent.config.runtime_env.parent / "operation-dispositions"
        path = directory / f"{operation['id']}.json"
        try:
            record = json.loads(
                owner_only(path).read_text(), object_pairs_hook=operations.unique_object
            )
        except FileNotFoundError:
            return False
        if record.get("declaration_sha256") != declaration_digest(operation, activation):
            raise Block("The operation disposition does not match this declaration.")
        reference = record.get("reference")
        status = record.get("status")
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 250:
            raise Block("The operation disposition needs a decision reference.")
        if status not in ("CANCELLED", "SUPERSEDED"):
            raise Block("Unsupported owner disposition.")
        if status == "SUPERSEDED":
            newer = record.get("superseded_by")
            if (
                not isinstance(newer, str)
                or newer == operation["id"]
                or newer not in self.agent.state["operations"]
            ):
                raise Block("The operation disposition needs a registered successor.")
            progress["superseded_by"] = newer
        progress.update(status=status, reason=reference, disposed_at=iso(self.now()))
        for field in ("retry_token", "paused_status", "paused_reason", "paused_at", "job_stopping"):
            progress.pop(field, None)
        self.save(operation["id"], progress)
        return True

    def resume_live_job(self, operation: dict[str, Any], progress: dict[str, Any]) -> None:
        """A FAILED command operation whose job is still alive is followed again.

        Failures recorded while only observing the job (a ledger read timing
        out) never stopped it, so the worker resumes following it instead of
        waiting for a retry request; verification still decides completion.
        """
        if (
            progress["status"] == "FAILED"
            and operations.HANDLERS[operation["handler"]].command
            and (job := self.current_job(operation["id"])) is not None
            and self.job_alive(job)
        ):
            progress.update(status="RUNNING", reason=None, next_attempt_at=None)
            progress.pop("retry_token", None)
            progress.pop("retry_attempts", None)
            self.save(operation["id"], progress)

    def auto_recover(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> None:
        """A failed standing operation is restarted once by a later serving release.

        A release is how a defect behind a failure gets corrected, so each new serving
        release restarts it from the saved checkpoint with the full bounded retry budget:
        a transient error after the restart (a timeout under host load) is retried with
        backoff, not made final (7 December 2026: one timeout eight seconds after the
        restart left R08 FAILED). After ``AUTO_RECOVERY_LIMIT`` releases without a
        successful step it waits for the owner's Retry. Paused, blocked and one-time
        operations are never restarted here.
        """
        handler = operations.HANDLERS.get(operation["handler"])
        failed_sha = (progress.get("failure") or {}).get("sha") or progress.get("following_sha")
        recoveries = list(progress.get("auto_recoveries") or [])
        healed = progress["status"] == "BLOCKED" and str(
            (progress.get("failure") or {}).get("error") or progress.get("reason") or ""
        ).startswith(RELEASE_HEALED_BLOCKS)
        if (
            (progress["status"] != "FAILED" and not healed)
            or progress.get("review_required")
            or handler is None
            or not handler.follows_release
            or not failed_sha
            or running["sha"] == failed_sha
            or any(item.get("sha") == running["sha"] for item in recoveries)
            or len(recoveries) >= AUTO_RECOVERY_LIMIT
        ):
            return
        recoveries.append({"sha": running["sha"], "at": iso(self.now()), "after": failed_sha})
        progress.pop("retry_token", None)
        progress.update(
            status="PENDING",
            reason=f"Restarted automatically by release {running['sha'][:12]} after a failure "
            f"({len(recoveries)}/{AUTO_RECOVERY_LIMIT}); resumes from the saved checkpoint.",
            auto_recoveries=recoveries,
            retry_attempts=0,
            next_attempt_at=None,
        )
        self.save(operation["id"], progress)

    def accept_retry(self, key: str, progress: dict[str, Any]) -> None:
        if (
            progress["status"] == "FAILED"
            and progress.get("reason") == "TimeoutExpired"
            and "retry_token" not in progress
            and "retry_attempts" not in progress
        ):
            # Earlier workers recorded a timeout as a final failure without a
            # retry token (#465), which left the operation stuck. Retry it.
            self.schedule_retry(progress, "TimeoutExpired")
            self.save(key, progress)
            return
        if progress["status"] == "FAILED" and "retry_token" not in progress:
            # A failure recorded before every failure carried a token: issue one so the
            # owner can retry it from Admin. Nothing reruns until they do.
            progress["retry_token"] = secrets.token_hex(16)
            self.save(key, progress)
            return
        token = progress.get("retry_token")
        if progress["status"] != "FAILED" or not isinstance(token, str):
            return
        path = self.directory / "requests" / f"operation-retry-{token}.json"
        try:
            form = json.loads(owner_only(path).read_text())
        except FileNotFoundError:
            return
        if form.get("request_id") == token and form.get("operation_id") == key:
            progress.pop("retry_token")
            if reviewed := progress.pop("review_required", None):
                self.ledger("OPERATION_REVIEWED", f"{key}: retried by the owner after {reviewed}")
            progress.update(
                status="PENDING",
                reason=None,
                retry_attempts=0,
                next_attempt_at=None,
                last_retry=token,
            )
            self.save(key, progress)
        path.unlink(missing_ok=True)

    def compatible(
        self, operation: dict[str, Any], activation: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        handler = operations.HANDLERS[operation["handler"]]
        base, live = activation["serving_sha"], running["sha"]
        if base == live or not handler.conflict_paths:
            return True
        conflicts = self.resume_conflicts(operation, activation, live)
        if not conflicts:
            return True
        return self.reviewed_resume(operation, activation, live, conflicts)

    def resume_conflicts(
        self, operation: dict[str, Any], activation: dict[str, Any], live: str
    ) -> set[str]:
        handler = operations.HANDLERS[operation["handler"]]
        paths = self.agent.git.run(
            "diff", "--name-only", "--no-renames", "-z", activation["serving_sha"], live
        ).split("\0")
        return {
            path
            for path in paths
            if path.startswith(
                (
                    "infrastructure/migrations/",
                    operations.RESUME_REVIEW_PATH,
                    *handler.conflict_paths,
                )
            )
        }

    def reviewed_resume(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        live: str,
        conflicts: set[str],
    ) -> bool:
        path = f"infrastructure/release/operation-resumes/{operation['id']}.json"
        raw = self.agent.git.show(live, path)
        if raw is None:
            return False
        try:
            record = json.loads(raw, object_pairs_hook=operations.unique_object)
        except ValueError:
            return False
        if (
            not isinstance(record, dict)
            or set(record) != {"version", "declaration_sha256", "paths", "applied_only_migrations"}
            or type(record["version"]) is not int
            or record["version"] != 1
            or record["declaration_sha256"] != declaration_digest(operation, activation)
        ):
            return False
        paths = record["paths"]
        applied_only = record["applied_only_migrations"]
        if not isinstance(paths, dict) or conflicts.difference(paths):
            return False
        if not isinstance(applied_only, list) or any(
            type(version) is not int for version in applied_only
        ):
            return False
        entries = self.agent.git.run(
            "--literal-pathspecs", "ls-tree", "--full-tree", "-z", live, "--", *sorted(paths)
        )
        reviewed = dict.fromkeys(paths)
        for entry in entries.split("\0"):
            if entry:
                metadata, filename = entry.split("\t", 1)
                mode, _, blob = metadata.split()
                reviewed[filename] = f"{mode} {blob}"
        if reviewed != paths:
            return False
        expected = set(migration_blobs(self.agent.git.mirror, live)) | set(applied_only)
        return set(self.agent.database.applied()) == expected

    def record_failure(
        self, key: str, progress: dict[str, Any], error: Exception, *, standing: bool = False
    ) -> None:
        reason = str(error) if isinstance(error, (Block, Retry)) else type(error).__name__
        if isinstance(error, psycopg.Error) and error.sqlstate:
            reason += f" ({error.sqlstate})"
        waiting_job = (
            self.live_detached_job(key)
            if isinstance(error, psycopg.Error) and connection_failure(error)
            else None
        )
        if waiting_job is not None:
            # A detached job (the verified backup and its restore rehearsal) loads the
            # host for an hour; a step only checks on it, so a connection that times
            # out meanwhile is waited for, not counted. Every step during the job ends
            # as a prerequisite and never clears attempts, so such timeouts added up to
            # FAILED (R08_ID backup stage, 13 December 2026). The job's own time limit
            # bounds the wait; once it ends, connection failures count again.
            waits = progress.get("connection_waits", 0) + 1
            progress.update(
                status="WAITING_FOR_PREREQUISITES",
                reason=f"The database did not accept a connection while job "
                f"{waiting_job['job_id']} runs ({reason}, {waits} in a row); "
                "checking again on the next run.",
                connection_waits=waits,
            )
            self.save(key, progress)
            return
        if isinstance(error, Prerequisite):
            progress.update(status="WAITING_FOR_PREREQUISITES", reason=reason)
        elif isinstance(error, ReviewRequired):
            progress.update(
                status="FAILED",
                reason=f"Review required: {reason}",
                review_required={"at": iso(self.now()), "reason": reason},
                retry_token=secrets.token_hex(16),
                next_attempt_at=None,
            )
            self.ledger("OPERATION_REVIEW_REQUIRED", f"{key}: {reason}")
        elif isinstance(error, Block):
            progress.update(status="BLOCKED", reason=reason)
        elif (
            isinstance(error, psycopg.Error)
            and error.sqlstate == LOCK_NOT_AVAILABLE
            and progress.get("lock_waits", 0) < LOCK_WAIT_LIMIT
        ):
            # Another identity writer holds the fence (governed deletion, a sweep):
            # expected contention, so wait and resume without spending a retry. A
            # bounded count keeps a lock that is never released from hiding as waiting
            # (7 December 2026: R08 spent its retries behind a 16-minute deletion batch).
            waits = progress.get("lock_waits", 0) + 1
            later = self.now() + timedelta(seconds=min(LOCK_WAIT_SECONDS * waits, 1800))
            progress.update(
                status="WAITING_FOR_RESOURCES",
                reason=f"Waiting for a lock held by other identity work ({waits}/"
                f"{LOCK_WAIT_LIMIT}); resumes from the saved checkpoint.",
                lock_waits=waits,
                next_attempt_at=iso(later),
            )
        elif (
            isinstance(error, (Retry, subprocess.TimeoutExpired))
            or (isinstance(error, psycopg.Error) and retryable(error))
            # Standing reconciliation saves every step, so any other error is retried
            # from the checkpoint with bounded backoff before it waits for the owner
            # (7 December 2026: one refused commit stopped R08 until a manual Retry).
            or standing
        ):
            # A timeout under host load is transient: retry with bounded backoff.
            self.schedule_retry(progress, reason)
        else:
            # Every terminal failure can be retried by the owner after review (Admin
            # shows Retry only for a token); without one the operation stayed FAILED
            # for good (V3 R08_ID, 30 November 2026).
            progress.update(status="FAILED", reason=reason, retry_token=secrets.token_hex(16))
        self.settle_team_stages(progress)
        if not isinstance(error, Prerequisite):
            progress["failure"] = self.failure_record(error, reason, progress)
            op = (getattr(self.agent, "state", None) or {}).get("operations", {}).get(key) or {
                "id": key,
                "lifecycle": progress.get("lifecycle", "TEMPORARY"),
            }
            ProgressTracker(op, progress, clock=self.now).record_failure(
                self.now(),
                reason,
                retrying=(progress.get("status") == "RETRY_SCHEDULED"),
            )
        self.save(key, progress)

    def team_stage(self, key: str, progress: dict[str, Any], name: str, reason: str) -> None:
        """Show the R08 stage now running, earlier ones completed and later ones pending."""
        now = iso(self.now())
        position = TEAM_STAGES.index(name)
        previous = progress.get("stages") or {}
        stages: dict[str, dict[str, Any]] = {}
        for index, stage in enumerate(TEAM_STAGES):
            record = dict(previous.get(stage) or {})
            if index > position:
                stages[stage] = {"status": "PENDING"}
            elif index < position:
                if record.get("status") != "COMPLETED":
                    record.update(status="COMPLETED", finished_at=now)
                    self.record_stage(progress, stage, record)
                stages[stage] = record
            elif record.get("status") in {"RUNNING", "WAITING"} and record.get("started_at"):
                # A stage resumed after a lock wait or a worker restart keeps its start.
                stages[stage] = {"status": "RUNNING", "started_at": record["started_at"]}
            else:
                stages[stage] = {"status": "RUNNING", "started_at": now}
        progress.update(stages=stages, status="RUNNING", reason=reason)
        self.save(key, progress)

    def team_note(self, key: str, progress: dict[str, Any], reason: str, **counts: int) -> None:
        """Save a long R08 step's current detail, at most every few seconds."""
        if time.monotonic() - self._noted < TEAM_PROGRESS_SECONDS:
            return
        self._noted = time.monotonic()
        progress.update(reason=reason, **counts)
        if "progress" in progress:
            op = (getattr(self.agent, "state", None) or {}).get("operations", {}).get(key) or {
                "id": key,
                "handler": operations.TEAM_IDENTITY_HANDLER,
                "lifecycle": "PERMANENT",
            }
            proc = counts.get("processed", progress.get("processed", 0))
            rem = counts.get("remaining", progress.get("remaining"))
            total = (proc + rem) if isinstance(proc, int) and isinstance(rem, int) else None
            ProgressTracker(op, progress, clock=self.now).update_batch(
                "batch",
                reason,
                completed_units=int(proc) if isinstance(proc, int) else 0,
                total_units=total,
                remaining_units=int(rem) if isinstance(rem, int) else None,
            )
        self.save(key, progress)

    def finish_team_stages(self, progress: dict[str, Any]) -> None:
        now = iso(self.now())
        for name, stage in (progress.get("stages") or {}).items():
            if stage.get("status") == "RUNNING":
                stage.update(status="COMPLETED", finished_at=now)
                self.record_stage(progress, name, stage)

    @staticmethod
    def record_stage(progress: dict[str, Any], name: str, stage: dict[str, Any]) -> None:
        """Keep a finished stage's times; ``stages`` shows only the current cycle."""
        if not stage.get("started_at"):
            return
        spent = parse_time(stage["finished_at"]) - parse_time(stage["started_at"])
        progress["stage_history"] = [
            *(progress.get("stage_history") or []),
            {
                "stage": name,
                "started_at": stage["started_at"],
                "finished_at": stage["finished_at"],
                "seconds": round(spent.total_seconds()),
            },
        ][-STAGE_HISTORY_LIMIT:]

    def settle_team_stages(self, progress: dict[str, Any]) -> None:
        """A stopped R08 step shows as waiting (lock wait) or failed, not as running.

        A backup job still running keeps its stage running (it reports as a prerequisite).
        """
        stages = progress.get("stages") or {}
        if set(stages) != set(TEAM_STAGES) or progress.get("status") == "WAITING_FOR_PREREQUISITES":
            return
        waiting = progress.get("status") == "WAITING_FOR_RESOURCES"
        for stage in stages.values():
            if stage.get("status") == "RUNNING":
                stage["status"] = "WAITING" if waiting else "FAILED"
                stage["finished_at"] = iso(self.now())

    def failure_record(
        self, error: Exception, reason: str, progress: dict[str, Any]
    ) -> dict[str, Any]:
        """What Admin shows first: when, a plain summary, the raw reason and the stage."""
        record: dict[str, Any] = {
            "at": iso(self.now()),
            "summary": failure_summary(error, reason),
            "error": reason,
        }
        failed = [
            name
            for name, stage in (progress.get("stages") or {}).items()
            if isinstance(stage, dict) and stage.get("status") == "FAILED"
        ]
        if failed:
            record["stage"] = failed[-1]
        if progress.get("following_sha"):
            record["sha"] = progress["following_sha"]
        return record

    def schedule_retry(self, progress: dict[str, Any], reason: str) -> None:
        attempts = progress.get("retry_attempts", 0) + 1
        progress.update(
            retry_attempts=attempts, max_attempts=self.agent.config.max_attempts, reason=reason
        )
        if attempts >= self.agent.config.max_attempts:
            progress.update(
                status="FAILED", next_attempt_at=None, retry_token=secrets.token_hex(16)
            )
        else:
            delay = self.agent.config.retry_seconds * 2 ** (attempts - 1)
            progress.update(
                status="RETRY_SCHEDULED", next_attempt_at=iso(self.now() + timedelta(seconds=delay))
            )

    def connect(
        self,
        *,
        read_only: bool = True,
        statement_timeout: str = "15s",
        lock_timeout: str = "1s",
    ) -> psycopg.Connection[Any]:
        """Open a worker connection whose limits hold for the whole session.

        Limits are connection options, never a ``SET`` inside the first transaction:
        a rollback (a lock wait retried, a refused day) reverted such a ``SET`` to the
        15 s / 1 s defaults, and R08's 45-minute batch then failed on a 15 s
        statement timeout (QueryCanceled, 13 December 2026).
        """
        if not TIMEOUT_SETTING.fullmatch(statement_timeout) or not TIMEOUT_SETTING.fullmatch(
            lock_timeout
        ):
            raise ValueError("Timeouts are a number with an ms, s or min unit.")
        return psycopg.connect(
            self.environment["DATABASE_URL"],
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            options=(
                f"-c statement_timeout={statement_timeout} -c lock_timeout={lock_timeout} "
                f"-c default_transaction_read_only={'on' if read_only else 'off'}"
            ),
            application_name="matchforge-release-operations",
        )

    def approval(
        self, operation: dict[str, Any], activation: dict[str, Any], identity: dict[str, Any]
    ) -> str | None:
        path = (
            self.agent.config.runtime_env.parent / "operation-approvals" / f"{operation['id']}.json"
        )
        try:
            receipt = json.loads(
                owner_only(path).read_text(), object_pairs_hook=operations.unique_object
            )
        except FileNotFoundError:
            return None
        expected = {
            "operation": (
                "VERIFY_MANUAL_POST_DEPLOYMENT_OPERATION"
                if operation["classification"] == "MANUAL"
                else "EXECUTE_POST_DEPLOYMENT_OPERATION"
            ),
            "declaration_sha256": declaration_digest(operation, activation),
            "database": identity,
        }
        if any(receipt.get(key) != value for key, value in expected.items()):
            raise Block("Owner authorization does not cover the operation and database identity.")
        expiry = receipt.get("expires_at")
        if not isinstance(expiry, str):
            raise Block("Owner authorization needs an explicit expiry.")
        expires = parse_time(expiry)
        if expires.utcoffset() is None or expires <= self.now():
            raise Block("Owner authorization is expired or has no timezone.")
        reference = receipt.get("reference")
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 250:
            raise Block("Owner authorization needs a decision reference.")
        return reference

    def require_approval(
        self, operation: dict[str, Any], activation: dict[str, Any], identity: dict[str, Any]
    ) -> None:
        if not self.approval(operation, activation, identity):
            raise Block("Owner authorization was revoked before a prediction transaction.")

    def check_migrations(self, running: dict[str, Any], operation: dict[str, Any]) -> None:
        applied = set(self.agent.database.applied())
        if not {int(version) for version in operation["migrations"]} <= applied:
            raise Prerequisite("A required Goose migration is missing from the operating database.")
        expected = set(migration_blobs(self.agent.git.mirror, running["sha"]))
        self.agent.check_ledger(running["sha"])
        if expected - applied:
            raise Block("The serving commit and applied schema disagree.")

    def verify_migration_ledger(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        identity: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        if operation["classification"] == "MANUAL":
            return self.await_manual_verification(
                operation, activation, identity, progress, running
            )
        return self.complete(
            operation["id"], progress, running, "Operating identity and migrations verified."
        )

    def await_manual_verification(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        identity: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        if reference := self.approval(operation, activation, identity):
            progress["approval_reference"] = reference
            return self.complete(
                key,
                progress,
                running,
                "Manual verification confirmed against the operating ledger.",
            )
        # The ledger check is all this handler can prove. The declared manual
        # work (the operation's purpose) is not done by it, so it stays open.
        progress.update(
            status="BLOCKED",
            migrations_verified_at=iso(self.now()),
            reason="Migrations verified. The declared manual work is not done by this"
            " handler and stays open until it is carried out and confirmed.",
        )
        self.save(key, progress)
        return False

    def execute(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        if operation["handler"] == performance.HANDLER:
            return self.validate_performance(operation, progress, running)
        self.check_migrations(running, operation)
        if self.agent.probe_running(running) is None:
            raise Prerequisite("Waiting for verified API and frontend readiness.")
        if operations.HANDLERS[operation["handler"]].command:
            return self.run_command(operation, progress, running)
        reference = declaration_digest(operation, activation)
        progress["declaration_sha256"] = reference
        progress["cutoff"] = activation["cutoff"]
        progress.update(status="RUNNING", reason=None, executing_sha=running["sha"])
        progress.pop("error", None)
        progress.pop("failure", None)
        cycle = ProgressTracker.ensure_initialized(operation, progress, self.now())
        # Set again when this cycle completes, so a schedule always means an idle cycle.
        cycle["next_scheduled_at"] = None
        self.save(operation["id"], progress)
        handler = operations.execution_handler(operation)
        reviewed = {
            operations.FIXTURE_KICKOFF_HANDLER: self.recover_reviewed_kickoffs,
            operations.RESULT_REVIEW_HANDLER: self.register_reviewed_results,
            operations.TEAM_IDENTITY_HANDLER: self.reconcile_team_identities,
            operations.PROVIDER_HOLD_HANDLER: self.apply_provider_holds,
            operations.DECLARED_PROVIDER_HOLD_HANDLER: self.apply_provider_holds,
            operations.PROVIDER_KICKOFF_HANDLER: self.correct_provider_kickoffs,
            operations.PROVIDER_ASSESSMENT_HANDLER: self.assess_provider_integrity,
            operations.PROVIDER_POLICY_HANDLER: self.evaluate_provider_integrity_policy,
            operations.PROVIDER_IMPACT_HANDLER: self.assess_provider_integrity_impact,
            operations.PROVIDER_REMEDIATION_HANDLER: self.track_provider_integrity_remediation,
            operations.PROVIDER_ADMISSION_HANDLER: self.admit_assessed_provider,
            operations.GLOBAL_RECONCILIATION_HANDLER: self.reconcile_global_fixtures,
            operations.DUPLICATE_SWEEP_HANDLER: self.sweep_duplicate_history,
            operations.API_FOOTBALL_VERIFY_HANDLER: self.verify_api_football_deployment,
            operations.RETRY_RECOVERABLE_MAPPINGS_HANDLER: self.retry_recoverable_mappings,
            operations.SETTLE_EXTERNAL_PREDICTIONS_HANDLER: self.settle_external_predictions,
            operations.REQUALIFY_PROVISIONAL_FIXTURES_HANDLER: self.requalify_provisional_fixtures,
            operations.GOVERNED_DUPLICATE_DELETION_HANDLER: self.governed_duplicate_deletion,
            operations.REMEDIATE_RESOLUTION_BACKLOG_HANDLER: self.remediate_resolution_backlog,
            operations.REMEDIATE_EXTERNAL_PREDICTIONS_BACKLOG_HANDLER: (
                self.remediate_external_predictions_backlog
            ),
            operations.IDENTITY_STANDINGS_REMEDIATION_HANDLER: self.remediate_identity_standings,
            operations.IDENTITY_STANDINGS_REMEDIATION_V2_HANDLER: (
                self.remediate_identity_standings_v2
            ),
            operations.STANDINGS_RECOVERY_HANDLER: self.recover_standings_batch,
            operations.CANONICAL_CONSOLIDATION_HANDLER: (self.canonical_identity_consolidation),
            operations.REPAIR_SOCCERVITAL_EVENTS_HANDLER: self.repair_soccervital_events,
        }.get(handler)
        if reviewed is not None:
            return reviewed(operation, progress, running)
        if handler == operations.LEDGER_HANDLER:
            with self.connect() as db:
                return self.verify_migration_ledger(
                    operation, activation, operating_identity(db), progress, running
                )
        if handler == operations.EXTERNAL_FIXTURE_HANDLER:
            return self.reconcile_external_fixtures(operation, activation, progress, running)
        return self.execute_v4(operation, activation, progress, running)

    def repair_soccervital_events(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        """Automatic bounded-step repair and verification for historical SoccerVital events."""
        from football.product.soccervital_event_repair import (
            apply_association_repair_batch,
            apply_penalty_repair_batch,
            capture_initial_inventory,
            verify_post_repair_state,
        )

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        limit = operations.HANDLERS[operations.REPAIR_SOCCERVITAL_EVENTS_HANDLER].batch_limit
        total_units_all = 0
        with self.connect(read_only=False, statement_timeout="60s", lock_timeout="5s") as db:
            if "initial_inventory" not in progress:
                tracker.start_stage(
                    "dry_run_inventory",
                    "Computing dry-run inventory for SoccerVital event associations and penalties.",
                )
                inventory = capture_initial_inventory(db)
                progress["initial_inventory"] = inventory
                progress["lifecycle"] = "TEMPORARY"
                progress["total_associations"] = int(
                    inventory["associations"]["eligible_unique_auto_accepted_matches"]
                )
                progress["completed_associations"] = 0
                progress["associations_remaining"] = progress["total_associations"]
                progress["total_penalties"] = int(inventory["penalties"]["affected_rows"])
                progress["completed_penalties"] = 0
                progress["penalties_remaining"] = progress["total_penalties"]
                tracker.complete_stage(
                    "dry_run_inventory",
                    detail=(
                        f"Inventoried {progress['total_associations']} association matches and "
                        f"{progress['total_penalties']} penalty rows."
                    ),
                )
                self.save(key, progress)

            total_assoc = int(progress.get("total_associations", 0))
            total_pen = int(progress.get("total_penalties", 0))
            total_units_all = total_assoc + total_pen
            assoc_remaining = int(progress.get("associations_remaining", total_assoc))
            pen_remaining = int(progress.get("penalties_remaining", total_pen))

            if assoc_remaining > 0 or not progress.get("associations_verified_done"):
                tracker.start_stage(
                    "repair_associations",
                    f"Relinking eligible AUTO_ACCEPTED SoccerVital event matches (batch limit {limit}).",
                    total_units=total_assoc,
                )
                assoc_result = apply_association_repair_batch(db, batch_size=limit)
                progress["completed_associations"] = int(
                    progress.get("completed_associations", 0)
                ) + int(assoc_result["processed_matches"])
                progress["last_association_batch"] = assoc_result
                assoc_remaining = int(assoc_result["remaining_matches"])
                progress["associations_remaining"] = assoc_remaining
                done_units = int(progress["completed_associations"]) + int(
                    progress.get("completed_penalties", 0)
                )
                tracker.update_batch(
                    "repair_associations",
                    f"Relinked {progress['completed_associations']} of {total_assoc} eligible matches ({assoc_remaining} remaining).",
                    completed_units=done_units,
                    total_units=total_units_all,
                    remaining_units=assoc_remaining + pen_remaining,
                    force_flush=True,
                )
                if assoc_remaining > 0:
                    self.save(key, progress)
                    return False
                progress["associations_verified_done"] = True
                tracker.complete_stage(
                    "repair_associations",
                    detail=f"Completed association repair ({progress['completed_associations']} matches processed).",
                )
                self.save(key, progress)

            if pen_remaining > 0 or not progress.get("penalties_verified_done"):
                tracker.start_stage(
                    "repair_penalties",
                    f"Fixing historical SoccerVital scored-penalty flags (batch limit {limit}).",
                    total_units=total_pen,
                )
                pen_result = apply_penalty_repair_batch(db, batch_size=limit)
                progress["completed_penalties"] = int(progress.get("completed_penalties", 0)) + int(
                    pen_result["processed_rows"]
                )
                progress["last_penalty_batch"] = pen_result
                pen_remaining = int(pen_result["remaining_rows"])
                progress["penalties_remaining"] = pen_remaining
                done_units = int(progress.get("completed_associations", 0)) + int(
                    progress["completed_penalties"]
                )
                tracker.update_batch(
                    "repair_penalties",
                    f"Fixed {progress['completed_penalties']} of {total_pen} penalty rows ({pen_remaining} remaining).",
                    completed_units=done_units,
                    total_units=total_units_all,
                    remaining_units=pen_remaining,
                    force_flush=True,
                )
                if pen_remaining > 0:
                    self.save(key, progress)
                    return False
                progress["penalties_verified_done"] = True
                tracker.complete_stage(
                    "repair_penalties",
                    detail=f"Completed penalty repair ({progress['completed_penalties']} rows processed).",
                )
                self.save(key, progress)

            tracker.start_stage(
                "verify_post_repair",
                "Verifying post-repair SoccerVital data integrity, telemetry, and Admin reconciliation.",
            )
            raw_cutoff = progress.get("cutoff") or running.get("deployed_at")
            telemetry_cutoff = (
                parse_time(str(raw_cutoff)) if isinstance(raw_cutoff, str) and raw_cutoff else None
            )
            verification = verify_post_repair_state(
                db,
                initial_inventory=progress.get("initial_inventory"),
                telemetry_cutoff=telemetry_cutoff,
                now=self.now(),
            )

        report = {
            "operation_id": key,
            "lifecycle": "TEMPORARY",
            "serving_sha": running.get("sha"),
            "initial_inventory": progress.get("initial_inventory"),
            "completed_associations": int(progress.get("completed_associations", 0)),
            "completed_penalties": int(progress.get("completed_penalties", 0)),
            "verification": verification,
            "recorded_at": iso(self.now()),
        }
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["verification_report"] = report
        progress["serving_sha"] = running.get("sha")

        if verification["status"] == "PENDING_TELEMETRY":
            self.save(key, progress)
            raise Prerequisite(
                "Waiting for first post-deployment SoccerVital sync run to populate event_telemetry."
            )
        if verification["status"] != "PASS":
            failed = [
                name
                for name, check in verification["checks"].items()
                if check.get("status") != "PASS"
            ]
            tracker.complete_stage(
                "verify_post_repair",
                verified=False,
                detail=f"Verification failed: {', '.join(failed)}",
            )
            self.save(key, progress)
            raise Block(f"SoccerVital post-repair verification failed: {', '.join(failed)}")

        tracker.complete_stage(
            "verify_post_repair",
            verified=True,
            detail="All 8 post-repair acceptance checks passed.",
        )
        return self.complete(
            key,
            progress,
            running,
            (
                f"SoccerVital historical repair verified complete: "
                f"{report['completed_associations']} matches relinked, "
                f"{report['completed_penalties']} penalty rows fixed."
            ),
        )

    def verify_api_football_deployment(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from scripts import verify_api_football_deployment as verifier

        key = operation["id"]
        now = self.now()
        raw_deployed = running.get("deployed_at") or progress.setdefault(
            "first_checked_at", iso(now)
        )
        deployed_at = parse_time(str(raw_deployed))
        timeout_expired = now - deployed_at >= timedelta(hours=26)
        with self.planning() as db:
            report = verifier.run_with_connection(
                db,
                deployed_at=deployed_at,
                now=now,
                timeout_expired=timeout_expired,
            )
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "verification-report.json", report)
        (audit / "verification-report.md").write_text(
            verifier.format_report_markdown(report) + "\n", encoding="utf-8"
        )
        progress["verification_report"] = report
        progress["serving_sha"] = running.get("sha")
        if report["status"] == "PENDING":
            self.save(key, progress)
            raise Prerequisite("Waiting for first post-deployment MVP_SYNC execution to complete.")
        if report["status"] == "FAIL":
            failed = [c["name"] for c in report["checks"] if c["status"] == "FAIL"]
            self.save(key, progress)
            raise Block(f"API-Football post-deployment verification failed: {', '.join(failed)}")
        return True

    def retry_recoverable_mappings(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product import external_match_recovery
        from football.product.competition_identity_aliases import refresh_identity_aliases
        from football.product.mapping_convergence import converge_all_providers
        from football.product.provider_coverage_recovery import repair_provider_coverage_gaps

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        tracker.start_stage(
            "refresh_aliases",
            "Refreshing curated competition and team identity aliases.",
            total_units=4,
        )
        data_root = Path(self.environment.get("FOOTBALL_DATA_ROOT", ".local/football-data"))
        if not data_root.is_absolute():
            workspace = getattr(self.agent.config, "workspace", self.directory.parent.parent)
            data_root = workspace / data_root
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                aliases = refresh_identity_aliases(db)
                db.commit()
                tracker.complete_stage("refresh_aliases", detail="Refreshed curated aliases.")
                tracker.start_stage(
                    "repair_coverage_gaps",
                    "Retrying recoverable provider coverage gaps (batch limit 200).",
                )
                coverage_repair = repair_provider_coverage_gaps(
                    db,
                    data_root,
                    retry_only=True,
                    limit=200,
                    budget_seconds=90,
                )
                db.commit()
                tracker.update_batch(
                    "repair_coverage_gaps",
                    "Repaired recoverable provider coverage gaps.",
                    completed_units=1,
                    total_units=4,
                    force_flush=True,
                )
                tracker.complete_stage("repair_coverage_gaps")
                tracker.start_stage(
                    "converge_providers",
                    "Converging provider mappings across active providers.",
                )
                convergence = converge_all_providers(db, data_root, limit=200)
                db.commit()
                tracker.update_batch(
                    "converge_providers",
                    "Converged provider mappings.",
                    completed_units=2,
                    total_units=4,
                    force_flush=True,
                )
                tracker.complete_stage("converge_providers")
                tracker.start_stage(
                    "recover_external_matches",
                    "Re-evaluating external prediction match associations.",
                )
                external_recovery = external_match_recovery.recover(
                    db,
                    data_root,
                    limit=200,
                    budget=timedelta(minutes=5),
                )
                db.commit()
                tracker.update_batch(
                    "recover_external_matches",
                    "Re-evaluated external match associations.",
                    completed_units=3,
                    total_units=4,
                    force_flush=True,
                )
                tracker.complete_stage("recover_external_matches")
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(f"Recoverable mapping retry failed: {progress['error']}") from error

        report = {
            "serving_sha": running.get("sha"),
            "aliases": aliases,
            "coverage_repair": coverage_repair,
            "convergence": convergence,
            "external_recovery": external_recovery,
        }
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["report"] = report
        progress["serving_sha"] = running.get("sha")
        return self.complete(
            key,
            progress,
            running,
            "Refreshed curated aliases, retried recoverable mappings, and re-evaluated"
            " external prediction associations.",
        )

    def settle_external_predictions(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.external_prediction_recovery import (
            SettlementScope,
            reconcile_external_predictions,
        )

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        tracker.start_stage(
            "reconcile_external_predictions",
            "Reconciling and settling external predictions after mapping recovery.",
            indeterminate_reason="Pending eligible prediction count is determined during reconciliation.",
        )
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                result = reconcile_external_predictions(
                    db,
                    self.now(),
                    scope=SettlementScope(),
                )
                db.commit()
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(f"External prediction settlement failed: {progress['error']}") from error

        counts = result.get("counts") or {}
        settled_count = sum(
            int(v) for k, v in counts.items() if k != "FAILED" and isinstance(v, (int, float))
        )
        failed = int(counts.get("FAILED", 0))
        tracker.update_batch(
            "reconcile_external_predictions",
            f"Reconciled external predictions ({settled_count} settled, {failed} failed).",
            completed_units=settled_count,
            total_units=settled_count + failed if (settled_count + failed) > 0 else 1,
            failed_delta=failed,
            force_flush=True,
        )
        tracker.complete_stage("reconcile_external_predictions", verified=(failed == 0))
        tracker.start_stage(
            "verify_zero_failures",
            "Verifying zero FAILED external prediction settlements.",
        )

        result.pop("changed_prediction_ids", None)
        report = {
            "serving_sha": running.get("sha"),
            "settlement": result,
        }
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["report"] = report
        progress["serving_sha"] = running.get("sha")
        failed = int((result.get("counts") or {}).get("FAILED", 0))
        if failed:
            self.save(key, progress)
            raise Block(f"External prediction settlement recorded {failed} FAILED item(s).")
        return self.complete(
            key,
            progress,
            running,
            f"Settled external predictions after mapping recovery: {result.get('counts', {})}.",
        )

    def requalify_provisional_fixtures(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.fixture_requalification import requalify_provisional_unlocked

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        total_promoted = int(progress.get("promoted", 0))
        batches = int(progress.get("batches", 0))
        tracker.start_stage(
            "requalify_provisional_batches",
            f"Promoting eligible provisional fixtures to VERIFIED (batch {batches + 1}).",
            indeterminate_reason="Eligible provisional fixtures are drained in 500-row batches until exhausted.",
        )
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                while True:
                    remaining = self.timeout - (time.monotonic() - self.started)
                    if batches > 0 and remaining < 60:
                        progress["promoted"] = total_promoted
                        progress["batches"] = batches
                        tracker.update_batch(
                            "requalify_provisional_batches",
                            f"Promoted {total_promoted} provisional fixtures across {batches} batches; yielding for next cycle.",
                            completed_units=total_promoted,
                            force_flush=True,
                        )
                        return False
                    promoted_ids = requalify_provisional_unlocked(db, limit=500, batch_size=50)
                    db.commit()
                    batches += 1
                    total_promoted += len(promoted_ids)
                    tracker.update_batch(
                        "requalify_provisional_batches",
                        f"Promoted {total_promoted} provisional fixtures (batch {batches}).",
                        completed_units=total_promoted,
                    )
                    if not promoted_ids:
                        break
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(
                f"Provisional fixture requalification failed: {progress['error']}"
            ) from error

        report = {
            "serving_sha": running.get("sha"),
            "promoted": total_promoted,
            "batches": batches,
        }
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["report"] = report
        progress["promoted"] = total_promoted
        progress["batches"] = batches
        progress["serving_sha"] = running.get("sha")
        return self.complete(
            key,
            progress,
            running,
            f"Requalified {total_promoted} provisional fixtures in {batches} batches.",
        )

    def remediate_resolution_backlog(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.resolution_backlog_remediation import (
            dry_run_report,
            run_remediation,
        )

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        workspace = getattr(self.agent.config, "workspace", self.directory.parent.parent)
        data_root = workspace / ".local" / "football-data"
        remaining = min(
            300.0, max(60.0, float(self.timeout - (time.monotonic() - self.started) - 60))
        )
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                if "baseline_dry_run" not in progress:
                    tracker.start_stage(
                        "baseline_dry_run",
                        "Measuring Resolution Center backlog baseline.",
                    )
                    progress["baseline_dry_run"] = dry_run_report(db)
                    tracker.complete_stage("baseline_dry_run")
                tracker.start_stage(
                    "promote_provisional",
                    "Draining non-exempt Resolution Center backlog stages in bounded batches.",
                )
                state = run_remediation(
                    db,
                    data_root,
                    dry_run=False,
                    time_budget_seconds=remaining,
                    progress=progress.get("remediation_state"),
                    stop=lambda: self.step_should_stop(key),
                )
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(f"Resolution backlog remediation failed: {progress['error']}") from error

        progress["remediation_state"] = state
        progress["serving_sha"] = running.get("sha")
        done_units = (
            int(state.get("provisional_promoted", 0))
            + int(state.get("settled_natives_reconciled", 0))
            + int(state.get("unbound_natives_disposed", 0))
        )
        tracker.update_batch(
            "reconcile_settled_natives",
            "Updated Resolution Center backlog remediation progress.",
            completed_units=done_units,
            force_flush=True,
        )
        if not state.get("completed"):
            self.save(key, progress)
            return False
        tracker.complete_stage("verify_backlog_drained")

        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", progress)
        return self.complete(
            key,
            progress,
            running,
            "Remediated Resolution Center backlog: "
            f"promoted={state.get('provisional_promoted', 0)}, "
            f"settled={state.get('settled_natives_reconciled', 0)}, "
            f"disposed={state.get('unbound_natives_disposed', 0)}.",
        )

    def remediate_external_predictions_backlog(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.external_prediction_backlog_remediation import (
            dry_run_report,
            run_remediation,
        )

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        remaining = min(
            300.0, max(60.0, float(self.timeout - (time.monotonic() - self.started) - 60))
        )
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                if "baseline_dry_run" not in progress:
                    tracker.start_stage(
                        "baseline_dry_run",
                        "Measuring External Predictions backlog baseline.",
                    )
                    progress["baseline_dry_run"] = dry_run_report(db)
                    tracker.complete_stage("baseline_dry_run")
                baseline_total = int((progress.get("baseline_dry_run") or {}).get("unmatched_total", 0))
                tracker.start_stage(
                    "seed_aliases_and_merges",
                    "Remediating External Predictions backlog (aliases, merges, duplicates, dates).",
                    total_units=baseline_total or None,
                )
                state = run_remediation(
                    db,
                    dry_run=False,
                    time_budget_seconds=remaining,
                    progress=progress.get("remediation_state"),
                    stop=lambda: self.step_should_stop(key),
                )
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(
                f"External Predictions backlog remediation failed: {progress['error']}"
            ) from error

        progress["remediation_state"] = state
        progress["serving_sha"] = running.get("sha")
        done_units = (
            int(state.get("aliases_seeded", 0))
            + int(state.get("duplicate_groups_resolved", 0))
            + int(state.get("dates_moved", 0))
            + int(state.get("statarea_tz_corrected", 0))
            + int(state.get("deleted", 0))
        )
        rem_unmatched = (state.get("after") or {}).get("unmatched_total")
        tracker.update_batch(
            "rematch_and_cleanup",
            f"Remediated {done_units} external prediction backlog items.",
            completed_units=done_units,
            remaining_units=int(rem_unmatched) if isinstance(rem_unmatched, int) else None,
            force_flush=True,
        )
        if not state.get("completed"):
            self.save(key, progress)
            return False
        tracker.complete_stage("verify_backlog_remediation")

        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", progress)
        return self.complete(
            key,
            progress,
            running,
            "Remediated External Predictions backlog: "
            f"aliases={state.get('aliases_seeded', 0)}, "
            f"duplicates={state.get('duplicate_groups_resolved', 0)}, "
            f"dates_moved={state.get('dates_moved', 0)}, "
            f"statarea_tz={state.get('statarea_tz_corrected', 0)}, "
            f"deleted={state.get('deleted', 0)}, "
            f"remaining_unmatched={state.get('after', {}).get('unmatched_total', 0)}.",
        )

    def governed_duplicate_deletion(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.fixture_deletion import run_cycle

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        tracker.start_stage(
            "delete_duplicate_batches",
            "Deleting eligible DUPLICATE_RESOLVED fixture copies with backups and tombstones.",
            indeterminate_reason="Duplicate deletion drains eligible copies in bounded 500-row rounds.",
        )
        backup_root = self.directory / "deletion-backups" / key
        backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        remaining = max(60, int(self.timeout - (time.monotonic() - self.started) - 120))
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                result = run_cycle(
                    db,
                    backup_root,
                    limit=500,
                    rounds=5,
                    budget=timedelta(seconds=remaining),
                )
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(f"Governed duplicate deletion failed: {progress['error']}") from error

        deleted_now = int(result.get("deleted", 0))
        total_deleted = int(progress.get("deleted", 0)) + deleted_now
        progress["deleted"] = total_deleted
        tracker.update_batch(
            "delete_duplicate_batches",
            f"Deleted {total_deleted} duplicate fixtures ({deleted_now} this cycle).",
            completed_units=total_deleted,
            force_flush=True,
        )
        report = {
            "serving_sha": running.get("sha"),
            "cycle": result,
            "total_deleted": total_deleted,
        }
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["report"] = report
        progress["serving_sha"] = running.get("sha")
        if result.get("status") == "FAILED":
            self.save(key, progress)
            raise Block("Governed duplicate deletion manifest FAILED; inspect deletion report.")
        if result.get("status") == "ALREADY_RUNNING" or (
            result.get("deleted", 0) > 0 and len(result.get("rounds") or []) >= 5
        ):
            self.save(key, progress)
            return False
        return self.complete(
            key,
            progress,
            running,
            f"Governed duplicate deletion completed: {total_deleted} duplicate fixtures deleted.",
        )

    def canonical_identity_consolidation(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from dataclasses import asdict

        from football.product.canonical_consolidation import run_canonical_consolidation
        from football.product.opta_power_rankings_sync import reconcile_opta_identities

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        tracker.start_stage(
            "discover_duplicates",
            "Consolidating confirmed duplicate canonical teams and competitions and reconciling Opta.",
        )
        try:
            with self.connect(read_only=False, statement_timeout="300s", lock_timeout="10s") as db:
                summaries = run_canonical_consolidation(
                    db, batch_size=10, max_entities=2, dry_run=False
                )
                remaining = (
                    summaries["teams"].pending_remaining
                    + summaries["competitions"].pending_remaining
                )
                tracker.complete_stage("discover_duplicates")
                tracker.start_stage(
                    "consolidate_teams",
                    f"Consolidated {summaries['teams'].consolidated} canonical teams "
                    f"({summaries['teams'].pending_remaining} pending).",
                )
                tracker.complete_stage("consolidate_teams", verified=(summaries["teams"].failed == 0))
                tracker.start_stage(
                    "consolidate_competitions",
                    f"Consolidated {summaries['competitions'].consolidated} canonical competitions "
                    f"({summaries['competitions'].pending_remaining} pending).",
                )
                tracker.complete_stage(
                    "consolidate_competitions", verified=(summaries["competitions"].failed == 0)
                )
                if remaining == 0:
                    tracker.start_stage(
                        "reconcile_opta", "Reconciling Opta power rankings identities."
                    )
                    opta_recon = reconcile_opta_identities(db)
                    tracker.complete_stage("reconcile_opta")
                else:
                    opta_recon = None
                db.commit()
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(f"Canonical identity consolidation failed: {progress['error']}") from error

        teams_done = int(progress.get("teams_consolidated", 0)) + summaries["teams"].consolidated
        comps_done = (
            int(progress.get("competitions_consolidated", 0))
            + summaries["competitions"].consolidated
        )
        failed_units = int(summaries["teams"].failed) + int(summaries["competitions"].failed)
        total_consolidated = teams_done + comps_done
        tracker.update_batch(
            "verify_consolidation",
            f"Consolidated {teams_done} teams and {comps_done} competitions "
            f"({remaining} remaining, {failed_units} failed).",
            completed_units=total_consolidated,
            total_units=max(1, total_consolidated + failed_units + remaining),
            remaining_units=remaining,
            failed_delta=failed_units,
            force_flush=True,
        )
        progress["teams_consolidated"] = teams_done
        progress["competitions_consolidated"] = comps_done
        teams_summary = asdict(summaries["teams"])
        teams_summary["batch_id"] = str(teams_summary["batch_id"])
        comps_summary = asdict(summaries["competitions"])
        comps_summary["batch_id"] = str(comps_summary["batch_id"])
        report = {
            "serving_sha": running.get("sha"),
            "teams": teams_summary,
            "competitions": comps_summary,
            "opta_reconciliation": opta_recon,
        }
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["report"] = report
        progress["serving_sha"] = running.get("sha")
        if summaries["teams"].failed > 0 or summaries["competitions"].failed > 0:
            self.save(key, progress)
            raise Block("Canonical identity consolidation encountered failures; inspect report.")
        if remaining > 0:
            self.save(key, progress)
            return False
        return self.complete(
            key,
            progress,
            running,
            f"Canonical identity consolidation completed: {teams_done} teams, "
            f"{comps_done} competitions deleted.",
        )

    def remediate_identity_standings(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.identity_standings_remediation import (
            run_identity_standings_remediation,
        )

        key = operation["id"]
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                report = run_identity_standings_remediation(db)
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(f"Identity & standings remediation failed: {progress['error']}") from error

        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["report"] = report
        progress["serving_sha"] = running.get("sha")
        return self.complete(
            key,
            progress,
            running,
            "Identity, competition redirect, and standings remediation completed.",
        )

    def remediate_identity_standings_v2(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.identity_standings_remediation import (
            run_identity_standings_remediation_v2,
        )

        key = operation["id"]
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                report = run_identity_standings_remediation_v2(db)
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(
                f"Identity & standings remediation v2 failed: {progress['error']}"
            ) from error

        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", report)
        progress["report"] = report
        progress["serving_sha"] = running.get("sha")
        return self.complete(
            key,
            progress,
            running,
            "Remaining Soccerway identity, classification, and standings remediation completed.",
        )

    def recover_standings_batch(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product.api_football import ApiFootballClient, PostgresApiFootballBudget
        from football.product.football_data_org import FootballDataOrgClient
        from football.product.provider_admission import (
            ProviderSuspendedError,
            require_provider_permission,
        )
        from football.product.soccerway_standings import recover_standings
        from football.providers.soccerway import SoccerwayClient
        from football.providers.sources.soccerway import SoccerwaySource

        key = operation["id"]
        tracker = self.tracker(operation, progress)
        limit = operations.HANDLERS[operations.STANDINGS_RECOVERY_HANDLER].batch_limit
        tracker.start_stage(
            "recover_cross_provider_standings",
            f"Recovering standings across Soccerway, API-Football, and football-data.org (batch limit {limit}).",
            indeterminate_reason="Eligible competitions are discovered and recovered in bounded batches.",
        )
        try:
            with self.connect(read_only=False, statement_timeout="120s", lock_timeout="5s") as db:
                db.autocommit = True
                sw_client: SoccerwayClient | None = None
                try:
                    require_provider_permission(db, "soccerway")
                    sw_client = SoccerwayClient(SoccerwaySource())
                except ProviderSuspendedError:
                    sw_client = None
                api_key = os.environ.get("API_FOOTBALL_API_KEY", "").strip()
                af_client = (
                    ApiFootballClient(
                        api_key,
                        request_budget=PostgresApiFootballBudget(self.environment["DATABASE_URL"]),
                    )
                    if api_key
                    else None
                )
                fd_token = os.environ.get("FOOTBALL_DATA_DOT_ORG_API_TOKEN", "").strip()
                fd_client = FootballDataOrgClient(fd_token) if fd_token else None
                summary = recover_standings(
                    db,
                    soccerway_client=sw_client,
                    api_football_client=af_client,
                    football_data_client=fd_client,
                    limit=limit,
                )
        except Exception as error:
            progress["error"] = f"{type(error).__name__}: {error}"[:500]
            self.save(key, progress)
            raise Block(f"Cross-provider standings recovery failed: {progress['error']}") from error

        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(audit / "report.json", summary)
        totals = progress.setdefault(
            "totals",
            {"batches": 0, "attempted": 0, "recovered": 0, "rejected": 0, "failed": 0},
        )
        totals["batches"] = int(totals.get("batches", 0)) + 1
        totals["attempted"] = int(totals.get("attempted", 0)) + int(summary.get("attempted", 0))
        totals["recovered"] = int(totals.get("recovered", 0)) + int(summary.get("recovered", 0))
        totals["rejected"] = int(totals.get("rejected", 0)) + int(summary.get("rejected", 0))
        totals["failed"] = int(totals.get("failed", 0)) + int(summary.get("failed", 0))
        progress["last_batch"] = summary
        progress["serving_sha"] = running.get("sha")
        tracker.update_batch(
            "recover_cross_provider_standings",
            f"Standings recovery batch {totals['batches']}: recovered={totals['recovered']}, "
            f"attempted={totals['attempted']}, failed={totals['failed']}.",
            completed_units=totals["recovered"],
            failed_delta=int(summary.get("failed", 0)),
            skipped_delta=int(summary.get("rejected", 0)),
            skipped_reason="rejected_snapshot" if int(summary.get("rejected", 0)) > 0 else None,
            force_flush=True,
        )
        if int(summary.get("attempted", 0)) == 0:
            return bool(
                self.complete(
                    key,
                    progress,
                    running,
                    "Cross-provider standings recovery completed.",
                )
            )
        self.save(key, progress)
        return False

    def reconcile_global_fixtures(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        from football.product import global_reconciliation

        tracker = self.tracker(operation, progress)
        tracker.start_stage(
            "reconcile_matchdays",
            "Reconciling candidate matchdays with date corrections and duplicate consolidations.",
        )
        audit = self.directory / "operation-evidence" / operation["id"]
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        checkpoint_path = audit / "checkpoint.json"
        limit = operations.HANDLERS[operations.GLOBAL_RECONCILIATION_HANDLER].batch_limit
        with self.connect() as db:
            result = global_reconciliation.run_global_reconciliation(
                db,
                checkpoint_path=checkpoint_path,
                batch_days=limit,
                apply=True,
            )
        completed_days = int(result["completed_days"])
        remaining_days = int(result["remaining_days"])
        progress["reconciliation"] = {
            "status": result["status"],
            "completed_days": completed_days,
            "remaining_days": remaining_days,
            "totals": result["totals"],
            "serving_sha": running["sha"],
        }
        tracker.update_batch(
            "reconcile_matchdays",
            f"Reconciled {completed_days} matchdays ({remaining_days} remaining).",
            completed_units=completed_days,
            total_units=completed_days + remaining_days if (completed_days + remaining_days) > 0 else 1,
            remaining_units=remaining_days,
            force_flush=True,
        )
        return result["status"] == "COMPLETED"

    def reconcile_external_fixtures(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        before_path = audit / "before.json"
        discovered_path = audit / "discovered.json"
        cutoff = parse_time(activation["cutoff"])
        with self.planning() as db:
            identity = operating_identity(db)
            check_v4_protections(db)
            if before_path.exists():
                before = json.loads(before_path.read_text())
            else:
                before = external_fixtures.inventory(db, external_fixtures.open_cases(db, cutoff))
                before.update(
                    database=identity, cutoff=cutoff.isoformat(), serving_sha=running["sha"]
                )
                write_private(before_path, before)
            if before["database"] != identity:
                raise Block("Operating database differs from the external fixture baseline.")
            original = before["cases"]
            discovered = json.loads(discovered_path.read_text()) if discovered_path.exists() else []
            before["cases"] = [*original, *discovered]
            before["original_total"] = len(original)
            predictions = [UUID(row["prediction_id"]) for row in before["cases"]]
            offset = progress.get("next_prediction", 0)
            progress.update(
                processed=min(offset, len(predictions)), remaining=max(0, len(predictions) - offset)
            )
            limit = operations.HANDLERS[operation["handler"]].batch_limit
            selected = predictions[offset : offset + limit]
            if not selected:
                return self.verify_external_fixtures(
                    db, key, before, predictions, progress, running, cutoff, limit
                )
            terminal = external_fixtures.replay_terminal_dispositions(db, selected)
            preview = external_fixtures.plan(
                db, [pick for pick in selected if str(pick) not in terminal]
            )
            if terminal:
                preview.pop("evidence_sha256")
                preview["terminal_dispositions"] = terminal
                preview["evidence_sha256"] = sha256_json(preview)
        pass_number = progress.get("pass", 1)
        path = audit / f"pass-{pass_number}-{offset}.json"
        receipt: dict[str, Any] = (
            json.loads(path.read_text()) if path.exists() else {"preview": preview}
        )
        if "applied" not in receipt:
            candidate_previews: list[dict[str, Any]] = receipt.setdefault("attempted_previews", [])
            if not candidate_previews or candidate_previews[-1] != preview:
                candidate_previews.append(preview)
            write_private(path, receipt)
            self.backup(key, identity, progress)
            self.require_reviewed_target(running, operation)
            with self.connect(read_only=False) as db:
                # Session locks survive the settlement writer's per-prediction commits.
                db.autocommit = True
                with db.transaction():
                    if operating_identity(db) != identity:
                        raise Block("Operating database changed after external fixture preview.")
                    check_v4_protections(db)
                if external_fixtures.lock_replay_cases(db, selected) != terminal:
                    raise Retry("A case disposition changed after the external fixture preview.")
                result = external_fixtures.apply_batch(db, self.now(), preview)
                result["confirmed_duplicate_members"] = (
                    external_fixtures.confirmed_duplicate_members(db, candidate_previews, cutoff)
                )
            receipt.update(applied=result, rechecked_evidence=preview["evidence_sha256"])
            write_private(path, receipt)
        members = set(progress.get("confirmed_duplicate_members", []))
        members.update(receipt["applied"]["confirmed_duplicate_members"])
        progress["confirmed_duplicate_members"] = sorted(members)
        progress["duplicate_resolutions"] = len(members)
        next_prediction = offset + len(selected)
        progress["next_prediction"] = next_prediction
        progress.update(
            status="PENDING",
            processed=next_prediction,
            remaining=len(predictions) - next_prediction,
            reason=f"Reviewed predictions {offset + 1}–{next_prediction} of {len(predictions)}.",
        )
        self.save(key, progress)
        return True

    @contextlib.contextmanager
    def planning(self) -> Iterator[psycopg.Connection[Any]]:
        """The external recheck's read-only snapshot, with a limit for its slow reads.

        Only this transaction gets the longer limit: the write connection keeps the
        default 15 s statement and 1 s lock limits.
        """
        with self.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute(PLANNING_STATEMENT_TIMEOUT)
            yield db

    def verify_external_fixtures(
        self,
        db: psycopg.Connection[Any],
        key: str,
        before: dict[str, Any],
        predictions: list[UUID],
        progress: dict[str, Any],
        running: dict[str, Any],
        cutoff: datetime,
        limit: int,
    ) -> bool:
        audit = self.directory / "operation-evidence" / key
        external_fixtures.verify_preservation(db, before)
        timestamp = db.execute("SELECT transaction_timestamp()").fetchone()
        assert timestamp is not None
        verified_through = timestamp[0]
        remaining = external_fixtures.open_cases(db, verified_through)
        discovered = sorted(set(remaining).difference(predictions))
        after = external_fixtures.inventory(db, [*predictions, *discovered])
        after["terminal_dispositions"] = external_fixtures.replay_terminal_dispositions(
            db, predictions
        )
        days, queued = external_fixtures.pending_work(
            db, verified_through, [*predictions, *discovered]
        )
        if days or queued:
            raise Prerequisite(
                f"Waiting for {len(days)} external context days and {len(queued)}"
                " prediction refresh generations."
            )

        if discovered:
            supplemental = before["cases"][before["original_total"] :]
            ids = {str(pick) for pick in discovered}
            supplemental.extend(row for row in after["cases"] if row["prediction_id"] in ids)
            write_private(audit / "discovered.json", supplemental)
            # The saved batch cursor already points to the first appended case.
            progress.update(
                status="PENDING",
                reason=f"Found {len(discovered)} newly opened external prediction cases.",
            )
            self.save(key, progress)
            return True

        evidence = self.external_fixture_verification_page(
            db, audit, after, remaining, progress, limit
        )
        if evidence is None:
            self.save(key, progress)
            return True
        cases, duplicates, actionable = external_fixtures.reconciliation_findings(evidence)
        sizes = {
            "before": before["original_total"],
            "remaining": len(remaining),
            "safely_resolvable": len(actionable),
            "newly_opened": len(predictions) - before["original_total"],
            "duplicate_resolutions": progress.get("duplicate_resolutions", 0),
        }
        original = {"cases": before["cases"][: before["original_total"]]}
        supplemental = {"cases": before["cases"][before["original_total"] :]}
        name = "after.json"
        write_private(
            audit / name,
            after
            | {
                "database": before["database"],
                "cutoff": cutoff.isoformat(),
                "verified_through": verified_through.isoformat(),
                "serving_sha": running["sha"],
                "open_cases": cases,
                "duplicate_clusters": duplicates,
                "actionable": actionable,
                "pending_days": days,
                "queued": queued,
                "preserved": True,
                "measurements": sizes,
                "dispositions": external_fixtures.dispositions(original, after, remaining),
                "newly_opened_dispositions": external_fixtures.dispositions(
                    supplemental, after, remaining
                ),
            },
        )
        progress.update(checkpoint=f"{key}/{name}", measurements=sizes)
        if actionable:
            actionable_digest = sha256_json(actionable)
            return self.repeat_external_fixtures(key, progress, actionable_digest)
        return self.complete(
            key,
            progress,
            running,
            f"Reviewed {len(predictions)} predictions. No safely resolvable cases or queued"
            f" refreshes remain. Evidence retained for all {len(remaining)} open cases."
            " Verified original picks and accepted settlement revisions by digest.",
        )

    @staticmethod
    def external_fixture_verification_page(
        db: psycopg.Connection[Any],
        audit: Path,
        after: dict[str, Any],
        remaining: list[UUID],
        progress: dict[str, Any],
        limit: int,
    ) -> list[dict[str, Any]] | None:
        snapshot = sha256_json([after, [str(pick) for pick in remaining]])
        cursor = progress.get("verify_at", 0) if progress.get("verify_snapshot") == snapshot else 0
        if cursor < len(remaining):
            preview = external_fixtures.plan(db, remaining[cursor : cursor + limit])
            write_private(
                audit / f"verify-{cursor}.json", {"snapshot": snapshot, "preview": preview}
            )
            progress.update(
                status="PENDING",
                reason=f"Verified {min(cursor + limit, len(remaining))} remaining predictions.",
                verify_snapshot=snapshot,
                verify_at=cursor + limit,
            )
            return None
        pages = [
            json.loads((audit / f"verify-{offset}.json").read_text())
            for offset in range(0, len(remaining), limit)
        ]
        if any(page["snapshot"] != snapshot for page in pages):
            raise Block("External fixture verification checkpoint differs from the current census.")
        return [page["preview"] for page in pages]

    def repeat_external_fixtures(
        self, key: str, progress: dict[str, Any], actionable_digest: str | None
    ) -> bool:
        if actionable_digest is not None and progress.get("recheck_sha256") == actionable_digest:
            raise Block("External fixture opportunities remain after reprocessing. See after.json.")
        progress.update(
            status="PENDING",
            reason="Rechecking external prediction dependencies from the start of the cohort.",
            next_prediction=0,
            recheck_sha256=actionable_digest,
            verify_at=0,
            **{"pass": progress.get("pass", 1) + 1},
        )
        self.save(key, progress)
        return True

    def execute_v4(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        with self.connect() as db:
            identity = operating_identity(db)
            if POLICY_VERSION != V4_POLICY:
                raise Block("This build does not run the registered V4 policy.")
            check_v4_protections(db)
            cutoff = parse_time(activation["cutoff"])
            limit = operations.HANDLERS[operation["handler"]].batch_limit
            selected, remaining = contextual_backfill_plan(db, cutoff, limit=limit)
        progress["remaining"] = remaining
        if not remaining:
            if batch := progress.get("batch"):
                self.record_batch(key, progress, batch, {}, 0, 0)
            self.record_existing_verification(key, cutoff, progress)
            result = "No eligible predictions remain. Operating database verified read-only."
            return self.complete(key, progress, running, result)
        if operation["classification"] == "MANUAL":
            progress.update(
                status="BLOCKED", reason="Waiting for operator execution and verification."
            )
        elif approval := self.approval(operation, activation, identity):
            progress["approval_reference"] = approval
            return self.run_v4(operation, activation, progress, running, identity, selected)
        else:
            progress.update(
                status="WAITING_FOR_APPROVAL", reason="Exact owner authorization required."
            )
        self.save(key, progress)
        return False

    def reviewed_input(
        self, operation: dict[str, Any], running: dict[str, Any], relative: str
    ) -> Path:
        path = self.agent.release_dir(running["sha"]) / relative
        merged = self.agent.git.show(operation["merge_sha"], relative)
        if not merged or path.read_text().strip() != merged.strip():
            raise Block(f"The serving release changed the reviewed input {relative}.")
        return path

    def recover_reviewed_kickoffs(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        key = operation["id"]
        review = self.reviewed_input(
            operation, running, "docs/evidence/fixture-kickoff-review-2026-11-25.json"
        )
        cases = json.loads(review.read_text())["cases"]
        if len(cases) != operations.HANDLERS[operations.FIXTURE_KICKOFF_HANDLER].batch_limit:
            raise Block("The kickoff review does not contain the registered batch.")
        with self.connect() as db:
            db.autocommit = True
            identity = operating_identity(db)
            preview = preview_kickoffs(db, cases)
        ready = {row["fixture_id"] for row in preview if row["status"] == "READY"}
        if ready:
            self.backup(key, identity, progress)
            self.require_reviewed_target(running, operation)
            with self.connect(read_only=False) as db:
                if operating_identity(db) != identity:
                    raise Block("The operating database changed after the kickoff preview.")
                try:
                    correct_kickoffs(
                        db, [case for case in cases if case["fixture_id"] in ready], apply=True
                    )
                except ValueError as error:
                    raise Prerequisite(
                        f"Kickoff preview changed under the write lock: {error}"
                    ) from error
        return self.verify_reviewed_kickoffs(key, cases, preview, progress, running)

    def require_reviewed_target(self, running: dict[str, Any], operation: dict[str, Any]) -> None:
        active = self.agent.load().get("running")
        if active != running or self.agent.probe_running(running) is None:
            raise Prerequisite(
                "Waiting for the verified serving release after the operation backup."
            )
        self.check_migrations(running, operation)

    def verify_reviewed_kickoffs(
        self,
        key: str,
        cases: list[dict[str, Any]],
        preview: list[dict[str, str]],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        verified_events = set(progress.get("verified_date_events", []))
        with self.connect() as db:
            operating_identity(db)
            checks = {
                case["fixture_id"]: verify_kickoff(
                    db, case, events_verified=case["fixture_id"] in verified_events
                )
                for case in cases
            }
        verified_events.update(
            fixture for fixture, check in checks.items() if check.get("date_events")
        )
        blockers = [
            row
            for row in preview
            if row["status"] == "BLOCKED"
            and not checks[row["fixture_id"]].get("duplicate_resolution")
        ]
        directory = self.directory / "operation-evidence" / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(directory / "kickoff-review.json", {"blockers": blockers, "checks": checks})
        progress["verified_date_events"] = sorted(verified_events)
        if blockers:
            progress.update(
                status="BLOCKED",
                reason=f"{len(blockers)} reviewed fixture(s) need identity or source review. "
                f"First case: {blockers[0]['reason']}. See kickoff-review.json.",
            )
        elif not all(all(result.values()) for result in checks.values()):
            progress.update(
                status="WAITING_FOR_PREREQUISITES",
                reason="Waiting for verified fixture dates, invalidations and refresh work. "
                "See kickoff-review.json for the incomplete checks.",
            )
        else:
            return self.complete(
                key, progress, running, f"Verified {len(cases)} kickoff corrections and refreshes."
            )
        self.save(key, progress)
        return False

    def reconcile_team_identities(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """V3 R08_ID: plan, back up, merge one policy batch, verify; then re-evaluate.

        The operation stays open as standing reconciliation: with nothing eligible it
        waits and re-plans, so later identity conflicts are settled the same way. A
        cycle runs in three saved phases (plan, backup, batch), each well inside the
        worker's time limit, so a stopped worker resumes at the next phase instead of
        losing the whole cycle.
        """
        key = operation["id"]
        directory = self.directory / "operation-evidence" / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        cycle = progress.get("team_cycle") or {}
        batches = progress.get("batches", [])
        backup_id = (progress.get("backup_evidence") or {}).get("snapshot_id")
        if cycle and backup_id and batches and batches[-1].get("backup") == backup_id:
            # A step stopped after a batch's receipt and counts were saved but before its
            # bookkeeping (8 December 2026: the post-batch day lookup hit the 15-second
            # timeout and every retry blocked here). The receipt records what the batch
            # did, so the bookkeeping is finished from it.
            try:
                receipt = json.loads(
                    (directory / f"team-identity-batch-{len(batches)}.json").read_text()
                )
            except (OSError, ValueError):
                raise Block(
                    "The pending team identity batch already has counts for its backup. "
                    "Reconcile its committed decisions before retrying."
                ) from None
            self.close_team_batch(progress, cycle, receipt, eligible=None)
            self.save(key, progress)
            cycle = progress.get("team_cycle") or {}
        self.queue_merged_days(key, progress)
        # A plan survives later releases and batches (each merge still rebuilds and
        # compares its evidence under the identity fence); it is redone only once it is
        # old or exhausted, so the 25-minute plan no longer precedes every batch.
        stale = (
            not cycle.get("planned_at")
            or self.now() - parse_time(cycle["planned_at"]) > TEAM_PLAN_MAX_AGE
        )
        # A replan that cutovers kept cancelling yields to the saved plan once.
        starved = int(progress.get("plan_yields", 0)) >= PLAN_YIELD_LIMIT
        # Before a replan (never between a plan and its batches) the days the merges can
        # settle are reassessed first; while a plan still has units its batches go first
        # (7 December 2026: an 850-day resweep held 2,216 eligible merges for 1h40m).
        # An in-flight backup job or verified backup already belongs to this cycle's
        # batch; finish it before replanning even if the plan aged past TEAM_PLAN_MAX_AGE
        # while the backup ran (9 December 2026: a 6h-old plan preempted a running
        # backup job and abandoned its verified snapshot).
        has_backup = bool(progress.get("backup_job") or progress.get("backup_evidence"))
        replanning = (stale and not starved and not has_backup) or not cycle.get("eligible")
        if progress.get("duplicate_days"):
            # Days queued before the history sweep was its own operation go to it.
            self.request_duplicate_days(progress.pop("duplicate_days"))
            progress.pop("duplicate_sweep", None)
            self.save(key, progress)
        if replanning:
            return self.plan_team_identities(key, directory, progress, running)
        progress.pop("plan_yields", None)
        if not progress.get("backup_evidence"):
            self.team_stage(key, progress, "backup", "Capturing the backup the batch needs.")
            self.backup(key, cycle["identity"], progress)
            return False
        self.require_reviewed_target(running, operation)
        records = json.loads((directory / "team-identity-plan.json").read_text())["evaluations"]
        eligible = team_identity.unattempted(
            [
                team_identity.PairEvaluation.from_record(record)
                for record in records
                if record["status"] == "ELIGIBLE"
            ],
            set(cycle.get("attempted") or []),
        )
        # The first batch proves the path on 3 merges; later batches take every
        # eligible unit within the time left to this worker (RESOLVE_REMAINING_TEAM_
        # IDENTITY_HOLDS_V1: no artificial batch cap). A failed check still reverses.
        limit = 3 if not progress.get("merged") else len(eligible)
        left = self.timeout - (time.monotonic() - self.started) - 600
        budget = min(TEAM_BATCH_BUDGET, timedelta(seconds=max(left, 60)))
        merged_before = progress.get("merged", 0)
        evidence = progress.get("backup_evidence") or {}
        merging = time.monotonic()
        batch_started = self.now()
        self.team_stage(
            key,
            progress,
            "batch",
            f"Merging up to {min(limit, len(eligible))} of {len(eligible)} eligible team pairs.",
        )

        def merged(count: int) -> None:
            self.team_note(
                key,
                progress,
                f"Merged {count} of up to {min(limit, len(eligible))} team pairs in this batch.",
                processed=merged_before + count,
                remaining=len(eligible) - count,
            )

        with self.connect(read_only=False, statement_timeout="45min", lock_timeout="30s") as db:
            if operating_identity(db) != cycle["identity"]:
                raise Block("The operating database changed after the team identity plan.")
            result = team_identity.run_batch(
                db,
                eligible,
                limit,
                budget,
                merged,
                stop=self.cutover_waiting,
                released=self.released_team_merges(),
            )
            db.commit()
        applied = [row for row in result["applied"] if row["apply"].get("applied")]
        replayed = sum(row["apply"].get("status") == "ALREADY_APPLIED" for row in result["applied"])
        # A receipt write failure leaves the saved cycle eligible for exact replay.
        write_private(directory / f"team-identity-batch-{len(batches) + 1}.json", result)
        progress["merged"] = (
            progress.get("merged", 0)
            + len(applied)
            + replayed
            - sum(1 for row in applied if row.get("reversed"))
        )
        progress["batches"] = batches
        batches.append(
            {
                "at": iso(self.now()),
                "backup": backup_id,
                "applied": len(applied),
                "replayed": replayed,
                "refused": len(result["applied"]) - len(applied) - replayed,
                "closed_contradictions": sum(
                    row.get("closed_contradictions", 0) for row in applied
                ),
                "lock_waits": result.get("lock_waits", 0),
                "longest_unit_seconds": result.get("longest_unit_seconds"),
                "seconds": round(time.monotonic() - merging, 1),
                "verify_seconds": round(
                    sum(row.get("verify_seconds") or 0 for row in result["applied"]), 1
                ),
                "backup_captured_at": evidence.get("captured_at"),
                "backup_age_seconds": round(
                    (batch_started - parse_time(evidence["captured_at"])).total_seconds()
                )
                if evidence.get("captured_at")
                else None,
                "backup_timings": evidence.get("timings"),
            }
        )
        left_over = self.close_team_batch(progress, cycle, result, eligible=eligible)
        self.record_quarantine(key, progress, result.get("reversals") or [], len(batches))
        # The bookkeeping is saved before the day lookup: a failure there is retried
        # from the saved days, never from a batch whose counts are already recorded.
        self.save(key, progress)
        self.queue_merged_days(key, progress)
        if result.get("review_required"):
            # Several independent failures in one batch point to a wider fault: stop for
            # the owner rather than quarantine group after group.
            raise ReviewRequired(f"{result['stopped']}. Every failed merge was reversed.")
        self.finish_team_stages(progress)
        progress.update(
            status="RUNNING",
            reason=f"Merged {progress['merged']} team pairs so far.",
            processed=progress["merged"],
            remaining=left_over,
        )
        self.save(key, progress)
        return False

    @staticmethod
    def close_team_batch(
        progress: dict[str, Any],
        cycle: dict[str, Any],
        result: dict[str, Any],
        *,
        eligible: list[Any] | None,
    ) -> int | None:
        """Finish a recorded batch: queue its teams' days, retire its backup, keep the plan.

        The next batch needs a backup captured after these decisions. The plan is kept
        until it is exhausted or stale (each merge rebuilds and compares its evidence
        under the identity fence); units this batch applied or refused are not retried.
        Replanning after every batch cost a 25-minute plan per 30-minute batch.
        """
        teams = set(progress.get("duplicate_teams") or []) | {
            row[side]
            for row in result["applied"]
            if row["apply"].get("applied") and not row.get("reversed")
            for side in ("survivor_team_id", "absorbed_team_id")
            if row.get(side)
        }
        if teams:
            progress["duplicate_teams"] = sorted(str(team) for team in teams)
        progress.pop("backup_evidence", None)
        attempted = set(cycle.get("attempted") or []) | {
            row["absorbed_team_id"] for row in result["applied"] if row.get("absorbed_team_id")
        }
        left_over = (
            None if eligible is None else len(team_identity.unattempted(eligible, attempted))
        )
        if result.get("stopped") or left_over == 0:
            progress.pop("team_cycle", None)
        else:
            cycle["attempted"] = sorted(attempted)
            progress["team_cycle"] = cycle
        return left_over

    def queue_merged_days(self, key: str, progress: dict[str, Any]) -> None:
        """Queue for Resolve Duplicates the candidate days of teams a batch merged, so
        copies a team identity held apart are consolidated as soon as it is settled."""
        teams = progress.get("duplicate_teams")
        if not teams:
            return
        # The lookup scans every fixture of the merged teams; under host load it
        # outlived the 15-second default (8 December 2026).
        with self.connect(statement_timeout="10min") as db:
            found = matchday_duplicates.days_for_teams(db, [UUID(team) for team in teams])
        # The history sweep operation reassesses them at its next step.
        self.request_duplicate_days(day.isoformat() for day in found)
        progress.pop("duplicate_teams", None)
        self.save(key, progress)

    def refold_names(self) -> dict[str, Any]:
        """UNIVERSAL_NAME_FOLD_V1: rewrite stored names folded before transliteration, so
        the sweep and R08 compare "Sønderjyske" and "Sonderjyske" as one name. A lock
        wait leaves the rewrite to the next resweep; the sweep goes on."""
        try:
            with self.connect(read_only=False) as db:
                result = team_identity.refold_aliases(db)
                result["rivalry_clubs"] = refold_club_aliases(db)
                db.commit()
                return result
        except psycopg.Error as error:
            return {"error": str(error)[:300]}

    def reconcile_seasons(self) -> dict[str, Any]:
        """CanonicalSeasonIdentityV1: redirect parallel season rows of one real season
        (provider label spellings) to one canonical row before the history resweep, so
        their copies are compared as one season. A failure leaves the redirects as they
        were for the next resweep; the sweep goes on."""
        try:
            with self.connect(read_only=False) as db:
                result = season_identity.reconcile_season_rows(db)
                db.commit()
                return {key: value for key, value in result.items() if key != "mismatched_sample"}
        except psycopg.Error as error:
            return {"error": str(error)[:300]}

    def duplicate_directory(self) -> Path:
        """The history sweep's evidence: its register, requested days and last report."""
        directory = self.directory / "operation-evidence" / DUPLICATE_SWEEP_ID
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return directory

    def request_duplicate_days(self, days: Iterable[str]) -> None:
        """Hand days to the history sweep: R08 queues the days of the teams it merged."""
        handed = set(days)
        if not handed:
            return
        path = self.duplicate_directory() / "duplicate-days-requested.json"
        requested = set(json.loads(path.read_text())) if path.exists() else set()
        write_private(path, sorted(requested | handed))

    def sweep_duplicate_history(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """AUTONOMOUS_DUPLICATE_PREREQUISITES_V1 history sweep, its own standing operation.

        Resolve Duplicates (``fixture_matchday_duplicates``), without its own team merges,
        runs on every candidate day of the whole history every ``DUPLICATE_RESWEEP_AFTER``,
        and on the days R08 requests after each team merge batch, whatever R08's own
        state (13 December 2026: R08's failing backup step held the sweep for a day).
        Days are checkpointed one by one, so a stopped step resumes at the next day.

        A failed pair is never dropped unseen. ``duplicate-unresolved.json`` keeps each
        one as ``FAILED`` with its classified failure, first and last failure and
        attempts, and its day is reassessed on every sweep until it settles. An entry
        leaves the register only when a complete reassessment of its day lists it no
        more; a ``FAILED`` pair whose copies are still both served stays even then, as
        ``unconfirmed_since``. A day whose resolution or one stage failed keeps its
        previous entries and is listed in ``failed_days`` (never truncated) until a
        later run completes it.
        """
        key = operation["id"]
        directory = self.duplicate_directory()
        register = directory / "duplicate-unresolved.json"
        self.adopt_r08_register(register)
        sweep = progress.setdefault("duplicate_sweep", {})
        queue: list[str] = list(progress.get("duplicate_days") or [])
        unresolved: dict[str, Any] = json.loads(register.read_text()) if register.exists() else {}
        failed_days: dict[str, Any] = dict(sweep.get("failed_days") or {})
        requested_path = directory / "duplicate-days-requested.json"
        requested = (
            set(json.loads(requested_path.read_text())) if requested_path.exists() else set()
        )
        started = sweep.get("history_started_at")
        try:
            requested |= self.requeue_restored_permissions(register, unresolved, sweep)
            if not started or self.now() - parse_time(started) > DUPLICATE_RESWEEP_AFTER:
                progress.update(status="RUNNING", reason="Discovering duplicate fixture days.")
                self.save(key, progress)
                sweep["name_refold"] = self.refold_names()
                sweep["season_identity"] = self.reconcile_seasons()
                # Full-history candidate discovery scans every fixture; under host
                # load it outlived the 15-second default (9 December 2026).
                with self.connect(statement_timeout="10min") as db:
                    found = matchday_duplicates.history_candidate_days(db)
                    recreated = self.recreated_duplicates(db)
                # Days with an unresolved or failed pair are swept again even when the
                # discovery no longer names them (their other pairs settled), so no
                # held pair waits on discovery to be seen again.
                days = (
                    {day.isoformat() for day in found} | set(queue) | requested
                    | set(unresolved) | set(failed_days)
                )  # fmt: skip
                sweep.update(
                    history_started_at=iso(self.now()), discovered=len(found), days=len(days),
                    days_done=0, totals={}, attempts={}, completed_at=None,
                    recreated_pairs=recreated,
                )  # fmt: skip
                queue = self.ordered_days(days)
            elif requested:
                queue = self.ordered_days(set(queue) | requested)
            progress["duplicate_days"] = queue
            if requested:
                requested_path.unlink(missing_ok=True)
            self.save(key, progress)
            if queue:
                self.sweep_duplicate_days(key, progress, sweep, queue, unresolved, failed_days)
                write_private(register, unresolved)
        except psycopg.OperationalError as error:
            if error.sqlstate and not error.sqlstate.startswith("08"):
                raise
            # Every day is saved as it settles, so an unreachable database only delays
            # the sweep; it never spends the operation's retries (no owner Retry needed).
            raise Prerequisite("Waiting for the database to accept the duplicate sweep.") from None
        sweep["failed_days"] = failed_days
        # Kept for readers of the earlier list; every failed day, not the last 50.
        sweep["failed"] = [{"date": day, **item} for day, item in sorted(failed_days.items())]
        sweep.update(self.register_counts(unresolved))
        finished = not queue and not sweep.get("completed_at")
        if finished:
            sweep["completed_at"] = iso(self.now())
        sweep["summary"] = self.sweep_report(sweep, unresolved, queue)
        tracker = self.tracker(operation, progress)
        days_summary = sweep["summary"].get("days") or {}
        days_done = int(days_summary.get("done", 0))
        days_sched = int(days_summary.get("scheduled", 0))
        days_left = int(days_summary.get("left", 0))
        days_failed = int(days_summary.get("failed", 0))
        tracker.update_batch(
            "sweep_duplicate_days",
            f"Swept {days_done} of {days_sched} candidate days ({days_left} left, {days_failed} failed).",
            completed_units=days_done,
            total_units=days_sched if days_sched > 0 else None,
            remaining_units=days_left,
            failed_delta=0,
            force_flush=True,
        )
        if not queue:
            due = parse_time(sweep["history_started_at"]) + DUPLICATE_RESWEEP_AFTER
            if finished:
                write_private(directory / "duplicate-reassessment.json", sweep)
                tracker.record_cycle_complete(
                    self.now(),
                    next_scheduled_at=iso(due),
                    detail=f"{self.sweep_summary(sweep)} Next full sweep {iso(due)}.",
                )
            # An idle check between sweeps is not another completed cycle.
            tracker.prog["next_scheduled_at"] = iso(due)
            progress.update(
                status="WAITING_FOR_PREREQUISITES",
                reason=f"{self.sweep_summary(sweep)} Next full sweep {iso(due)}.",
                next_attempt_at=iso(min(due, self.now() + DUPLICATE_IDLE_CHECK)),
            )
        else:
            progress.update(
                status="RUNNING",
                reason=f"{self.sweep_summary(sweep)} {len(queue)} days left in this sweep.",
            )
        self.save(key, progress)
        return False

    def ordered_days(self, days: Iterable[str]) -> list[str]:
        return [
            day.isoformat()
            for day in matchday_duplicates.sweep_order(
                {date.fromisoformat(day) for day in days}, self.now().date()
            )
        ]

    def sweep_duplicate_days(
        self,
        key: str,
        progress: dict[str, Any],
        sweep: dict[str, Any],
        queue: list[str],
        unresolved: dict[str, Any],
        failed_days: dict[str, Any],
    ) -> None:
        """Reassess queued days until the step's budget; each day is saved on its own."""
        left = self.timeout - (time.monotonic() - self.started) - 600
        deadline = time.monotonic() + min(DUPLICATE_SWEEP_BUDGET.total_seconds(), max(left, 60))
        register = self.duplicate_directory() / "duplicate-unresolved.json"
        totals: dict[str, int] = dict(sweep.get("totals") or {})
        attempts: dict[str, int] = dict(sweep.get("attempts") or {})
        with self.connect(read_only=False, statement_timeout="15min", lock_timeout="30s") as db:
            # A waiting release cutover ends the sweep after a committed, saved day.
            while (
                queue
                and time.monotonic() < deadline
                and not (sweep.get("days_done") and self.cutover_waiting())
            ):
                day = queue.pop(0)
                now = iso(self.now())
                try:
                    result = matchday_duplicates.resolve_matchday(
                        db, date.fromisoformat(day), "UTC", prerequisites=False
                    )
                except (psycopg.Error, ValueError, ResolutionError) as error:
                    if pair_failures.fatal(db, error):
                        raise
                    db.rollback()
                    attempts[day] = attempts.get(day, 0) + 1
                    # A lock wait, deadlock or cancel is retried after the other days.
                    if (
                        getattr(error, "sqlstate", None) in TRANSIENT_SQLSTATES
                        and attempts[day] < DUPLICATE_DAY_ATTEMPTS
                    ):
                        queue.append(day)
                    else:
                        # Its register entries stay as they were; the next sweep retries it.
                        self.fail_day(failed_days, day, str(error), now)
                else:
                    for name, count in result["dispositions"].items():
                        totals[name] = totals.get(name, 0) + int(count)
                    failures = result.get("failures") or []
                    stages = [item for item in failures if not item["fixture_ids"]]
                    self.record_duplicate_day(
                        db, unresolved, day, result, now, partial=bool(stages)
                    )
                    if stages:
                        reason = "; ".join(
                            f"{item['stage']}: {item['class']}: {item['reason']}" for item in stages
                        )
                        self.fail_day(failed_days, day, reason, now)
                    else:
                        failed_days.pop(day, None)
                    # A pair held by a lock, deadlock or timeout is retried after the
                    # other days, like a day that failed for that reason.
                    attempts[day] = attempts.get(day, 0) + 1
                    if attempts[day] < DUPLICATE_DAY_ATTEMPTS and any(
                        item["class"] == pair_failures.DATABASE_REJECTED and item["retryable"]
                        for item in failures
                    ):
                        queue.append(day)
                sweep.update(
                    days_done=int(sweep.get("days_done", 0)) + 1, totals=totals,
                    attempts=attempts, failed_days=failed_days,
                )  # fmt: skip
                progress["duplicate_days"] = queue
                # The register is written with each checkpoint, so an interrupted step
                # loses neither.
                write_private(register, unresolved)
                self.save(key, progress)

    @staticmethod
    def fail_day(failed_days: dict[str, Any], day: str, error: str, now: str) -> None:
        prior = failed_days.get(day) or {}
        failed_days[day] = {
            "error": error[:300],
            "attempts": int(prior.get("attempts", 0)) + 1,
            "first_failed_at": prior.get("first_failed_at") or now,
            "last_failed_at": now,
        }

    def record_duplicate_day(
        self,
        db: psycopg.Connection[Any],
        unresolved: dict[str, Any],
        day: str,
        result: dict[str, Any],
        now: str,
        *,
        partial: bool,
    ) -> None:
        """Replace the day's register entries with this reassessment, never losing one
        that was not settled: see ``sweep_duplicate_history``."""
        previous = {frozenset(item["fixture_ids"]): item for item in unresolved.get(day, [])}
        entries: dict[frozenset[str], dict[str, Any]] = {}
        for cluster in result.get("remaining", []):
            entry = {name: cluster.get(name) for name in (
                "fixture_ids", "disposition", "refusal", "blockers")}  # fmt: skip
            ids = frozenset(entry["fixture_ids"])
            entry["first_seen_at"] = (previous.get(ids) or {}).get("first_seen_at") or now
            entries[ids] = entry
        for failure in result.get("failures") or []:
            if not failure["fixture_ids"]:
                continue
            ids = frozenset(failure["fixture_ids"])
            prior = previous.get(ids) or {}
            failed_before = prior.get("disposition") == "FAILED"
            entries[ids] = {
                "fixture_ids": failure["fixture_ids"],
                "disposition": "FAILED",
                "refusal": failure["class"],
                "blockers": [],
                "failure": failure,
                "attempts": int(prior.get("attempts", 0)) + 1 if failed_before else 1,
                "first_failed_at": prior.get("first_failed_at") if failed_before else now,
                "last_failed_at": now,
                "first_seen_at": prior.get("first_seen_at") or now,
            }
            if failed_before and "retried_at_seq" in prior:
                # Retried after a permission decision that failed again: the next retry
                # waits for another decision, not the next check.
                entries[ids]["retried_at_seq"] = prior["retried_at_seq"]
        covered = {fixture for ids in entries for fixture in ids}
        for ids, prior in previous.items():
            if ids in entries:
                continue
            if partial:
                # A stage did not run: what it would have reassessed is kept as it was.
                entries[ids] = prior
            elif (
                prior.get("disposition") == "FAILED"
                and not ids <= covered
                and self.served_count(db, ids) >= 2
            ):
                # Not listed again, yet still two served copies: it stays visible.
                entries[ids] = {**prior, "unconfirmed_since": prior.get("unconfirmed_since") or now}
        if entries:
            unresolved[day] = sorted(entries.values(), key=lambda item: sorted(item["fixture_ids"]))
        else:
            unresolved.pop(day, None)

    @staticmethod
    def served_count(db: psycopg.Connection[Any], ids: Iterable[str]) -> int:
        row = db.execute(
            "SELECT count(*) FROM football.product_serving_fixtures"
            " WHERE fixture_id=ANY(%s::uuid[])",
            (sorted(ids),),
        ).fetchone()
        db.commit()
        return int(row[0]) if row else 0

    @staticmethod
    def register_counts(unresolved: dict[str, Any]) -> dict[str, int]:
        entries = [entry for day in unresolved.values() for entry in day]
        failed = [entry for entry in entries if entry.get("disposition") == "FAILED"]
        return {
            "unresolved_days": len(unresolved),
            "unresolved_pairs": len(entries),
            "failed_pairs": len(failed),
            "permission_refused_pairs": sum(
                entry.get("refusal") == pair_failures.PERMISSION_REFUSED for entry in failed
            ),
            "unconfirmed_failed_pairs": sum("unconfirmed_since" in entry for entry in failed),
        }

    def requeue_restored_permissions(
        self, register: Path, unresolved: dict[str, Any], sweep: dict[str, Any]
    ) -> set[str]:
        restored = self.restored_permission_days(unresolved, sweep)
        if restored:
            write_private(register, unresolved)
        return restored

    def restored_permission_days(
        self, unresolved: dict[str, Any], sweep: dict[str, Any]
    ) -> set[str]:
        """Days of permission-refused pairs whose provider may write again (PR D, #1201).

        A refusal records the provider, operation (CANONICAL when the suspension
        check raised it) and the level the guard refused; access has returned when the
        provider's effective permission for that operation is now above that level.

        Checked at every step, so a pair refused during a suspension is retried within
        ``DUPLICATE_IDLE_CHECK`` of the decision that restores access, not at the next
        daily sweep. A pair is retried once per provider decision (``control_seq``): one
        refused again waits for the next decision. Nothing is forced; the retry is an
        ordinary Resolve Duplicates run under the database guards.
        """
        refused = [
            (day, entry)
            for day, entries in unresolved.items()
            for entry in entries
            if entry.get("disposition") == "FAILED"
            and entry.get("refusal") == pair_failures.PERMISSION_REFUSED
            and (entry.get("failure") or {}).get("provider")
        ]
        if not refused:
            return set()
        permissions: dict[tuple[str, str], Any] = {}
        with self.connect() as db:
            for _, entry in refused:
                failure = entry["failure"]
                key = (str(failure["provider"]), str(failure.get("operation") or "CANONICAL"))
                if key not in permissions and key[1] in provider_admission.OPERATIONS:
                    permissions[key] = provider_admission.provider_permission(db, *key)
        now = iso(self.now())
        days: set[str] = set()
        providers: Counter[str] = Counter()
        for day, entry in refused:
            failure = entry["failure"]
            key = (str(failure["provider"]), str(failure.get("operation") or "CANONICAL"))
            permission = permissions.get(key)
            refused = str(failure.get("level") or "NONE")
            if (
                permission is None
                or refused not in provider_admission.LEVEL_RANK
                or permission.level == refused
                or not permission.allows(refused)
            ):
                # Still at (or below) the refused level: the guard would refuse again.
                continue
            seq = permission.control_seq or 0
            if entry.get("retried_at_seq") == seq:
                continue
            entry.update(retried_at_seq=seq, permission_restored_at=now)
            days.add(day)
            providers[key[0]] += 1
        if days:
            sweep["permission_retry"] = {
                "at": now, "days": len(days), "pairs": dict(sorted(providers.items())),
            }  # fmt: skip
        return days

    @staticmethod
    def recreated_duplicates(db: psycopg.Connection[Any]) -> int | None:
        """Pairs a duplicate decision once hid, now both served again after that decision
        was reversed or superseded: a duplicate that came back. None when not measured."""
        try:
            row = db.execute(RECREATED_DUPLICATES).fetchone()
        except psycopg.Error:
            db.rollback()
            return None
        return int(row[0]) if row else 0

    def sweep_report(
        self, sweep: dict[str, Any], unresolved: dict[str, Any], queue: list[str]
    ) -> dict[str, Any]:
        """The latest sweep's own numbers for Admin, never added up across sweeps.

        Resolved and dismissed are what this sweep did; held, failed and recurring
        are the register now. Recurring pairs were already held before this sweep
        began; recreated pairs are duplicates a decision once hid that are served again.
        """
        totals = sweep.get("totals") or {}
        started = sweep.get("history_started_at") or ""
        entries = [entry for day in unresolved.values() for entry in day]
        failed = [entry for entry in entries if entry.get("disposition") == "FAILED"]
        reasons: Counter[str] = Counter()
        for entry in entries:
            if entry.get("disposition") == "FAILED":
                reasons[str(entry.get("refusal"))] += 1
                continue
            codes = {str(item).split(":")[0] for item in entry.get("blockers") or []}
            refusal = str(entry.get("refusal") or "").removeprefix("NEEDS_OWNER:").split(":")[0]
            for code in codes or {refusal or "UNSPECIFIED"}:
                reasons[code] += 1
        providers = Counter(
            str((entry.get("failure") or {}).get("provider") or "unknown")
            for entry in failed
            if entry.get("refusal") == pair_failures.PERMISSION_REFUSED
        )
        due = parse_time(started) + DUPLICATE_RESWEEP_AFTER if started else None
        return {
            "started_at": started or None,
            "completed_at": sweep.get("completed_at"),
            "next_sweep_at": iso(due) if due else None,
            "days": {
                "discovered": int(sweep.get("discovered", 0)),
                "scheduled": int(sweep.get("days", 0)),
                "done": int(sweep.get("days_done", 0)),
                "left": len(queue),
                "failed": len(sweep.get("failed_days") or {}),
            },
            "pairs": {
                "resolved": int(totals.get("RESOLVED", 0)),
                "dismissed": int(totals.get("DISMISSED", 0)),
                "awaiting_evidence": sum(
                    e.get("disposition") == "AWAITING_EVIDENCE" for e in entries
                ),
                "owner_decision": sum(e.get("disposition") == "OWNER_DECISION" for e in entries),
                "failed": len(failed),
                "permission_refused": sum(providers.values()),
                "unconfirmed": sum("unconfirmed_since" in entry for entry in failed),
                "recurring": sum(
                    bool(started) and str(entry.get("first_seen_at") or "") < started
                    for entry in entries
                ),
                "recreated": sweep.get("recreated_pairs"),
            },
            "reasons": dict(reasons.most_common(12)),
            "permission_refusals": dict(sorted(providers.items())),
            "failure_classes": dict(sorted(Counter(str(e.get("refusal")) for e in failed).items())),
        }

    @staticmethod
    def sweep_summary(sweep: dict[str, Any]) -> str:
        return (
            f"Swept {sweep.get('days_done', 0)} of {sweep.get('days', 0)} duplicate days; "
            f"{sweep.get('unresolved_pairs', 0)} pairs unresolved, "
            f"{sweep.get('failed_pairs', 0)} failed "
            f"({sweep.get('permission_refused_pairs', 0)} refused by provider permission), "
            f"{len(sweep.get('failed_days') or {})} days failed."
            + (
                f" Last permission retry {retry['at']}: {retry['days']} days for "
                + ", ".join(f"{code} ({n})" for code, n in retry["pairs"].items())
                + "."
                if (retry := sweep.get("permission_retry"))
                else ""
            )
        )

    def adopt_r08_register(self, register: Path) -> None:
        """Carry R08's register and queued days over once, when this operation starts."""
        if register.exists():
            return
        legacy = self.directory / "operation-evidence" / R08_OPERATION_ID
        source = legacy / "duplicate-unresolved.json"
        if source.exists():
            # R08 kept no first sighting: its register's last write is the latest it can be.
            seen = iso(datetime.fromtimestamp(source.stat().st_mtime, UTC))
            adopted = {
                day: [{"first_seen_at": seen, **entry} for entry in entries]
                for day, entries in json.loads(source.read_text()).items()
            }
            write_private(register, adopted)
        r08 = operations.read_status(self.directory, R08_OPERATION_ID)
        self.request_duplicate_days(r08.get("duplicate_days") or [])

    def plan_team_identities(
        self, key: str, directory: Path, progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """Phase 1a: competition redirects, fixture moves and provisional admission.
        Phase 1b, in the next worker run: the read-only plan.

        Each part fits the worker's time limit on its own; together they did not
        (30 November 2026: every cycle was stopped mid-plan and saved nothing).
        """
        progress.pop("backup_evidence", None)
        prepared = progress.get("team_prepared_at")
        if not prepared or self.now() - parse_time(prepared) > TEAM_PLAN_MAX_AGE:
            self.prepare_team_identities(key, progress)
            return False
        return self.plan_prepared_team_identities(key, directory, progress, running)

    def prepare_team_identities(self, key: str, progress: dict[str, Any]) -> None:
        """Phase 1a: redirects, fixture moves and admission, each committed and saved."""
        self.team_stage(key, progress, "prepare", "Preparing: recording competition redirects.")
        # Identity writers share the admission fence; wait for it rather than
        # failing on the worker's default one-second lock timeout.
        with self.connect(read_only=False, statement_timeout="45min", lock_timeout="60s") as db:
            # Duplicate competition IDs first (COMP-01): the team gates compare
            # competitions by root.
            progress["competition_standardization"] = (
                competition_standardization.standardize_metadata(db, dry_run=False)
                | {"at": iso(self.now())}
            )
            redirects = competition_redirects.plan(db)
            progress["competition_redirects"] = {
                "recorded": competition_redirects.record(db, redirects),
                "at": iso(self.now()),
            }
            # Then move redirected copies' fixtures to their root and retire the
            # copies (COMP-01), in committed batches inside a bounded share of the
            # worker's time, so the plan below already sees one competition.
            # A failed move is recorded and retried next cycle; it never stalls the
            # team plan (each committed batch stays moved).
            progress["reason"] = "Preparing: moving redirected competitions' fixtures."
            self.save(key, progress)
            left = self.timeout - (time.monotonic() - self.started) - 2400
            try:
                progress["competition_rehoming"] = competition_rehoming.run(
                    db,
                    min(REHOMING_BUDGET, timedelta(seconds=max(left, 60))),
                    stop=self.cutover_waiting,
                ) | {"at": iso(self.now())}
            except (psycopg.Error, ValueError) as error:
                db.rollback()
                progress["competition_rehoming"] = {
                    "error": f"{type(error).__name__}: {error}"[:500],
                    "at": iso(self.now()),
                }
            progress["retired_open_mappings_repointed"] = (
                competition_standardization.repoint_retired_open_mappings(db, dry_run=False)
            )
            # Then provisional admission: confirm new clubs and propose crosswalks,
            # which the plan evaluates as ordinary candidate pairs.
            # Provider-minted placeholders recorded CONFIRMED before the ledger are
            # returned to admission first (REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1).
            progress["reason"] = "Preparing: admitting new clubs and proposing crosswalks."
            self.save(key, progress)
            progress["legacy_placeholders"] = team_admission.reopen_legacy_placeholders(db)
            db.commit()
            left = self.timeout - (time.monotonic() - self.started) - 2400
            assessed = team_admission.assess_due(
                db,
                self.now(),
                min(ADMISSION_BUDGET, timedelta(seconds=max(left, 60))),
                stop=self.cutover_waiting,
            )
            progress["admission"] = team_admission.record(db, assessed) | {
                "assessed": len(assessed),
                "at": iso(self.now()),
            }
            db.commit()
        progress["team_prepared_at"] = iso(self.now())
        progress.update(status="RUNNING", reason="Prepared; the team plan follows.")
        self.save(key, progress)

    def plan_prepared_team_identities(
        self, key: str, directory: Path, progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """Phase 1b: the read-only plan over the prepared identities. A release that
        waits for the operation lock cancels it; preparation and every evaluated
        component stay saved (team-identity-plan-partial.jsonl), so the next run
        resumes instead of starting again.

        The batch's backup starts alongside (``start_early_backup``) once the plan has
        found something to merge."""
        # Past PLAN_YIELD_LIMIT cancellations that saved no evaluation (the shared
        # census and discovery, about 1.5 minutes), this plan runs to completion: one
        # bounded wait for releases, never recomputed without end.
        cancellable = int(progress.get("plan_yields", 0)) < PLAN_YIELD_LIMIT
        self.team_stage(key, progress, "plan", "Planning team identities.")
        partial = directory / "team-identity-plan-partial.jsonl"
        for former in directory.glob("*team-identity-plan-partial.json*"):
            if former != partial:
                former.unlink(missing_ok=True)  # the single-document format before #1152
        done, started = self.partial_plan(partial)
        checkpoint = team_identity.PlanCheckpoint(done=done)
        resumed = len(done)
        begun = time.monotonic()

        def step(detail: str) -> None:
            self._noted = 0.0
            self.team_note(key, progress, f"Planning team identities: {detail}.")

        with self.plan_connections(key, checkpoint, cancellable) as (db, cancelled, lanes):
            identity = operating_identity(db)
            checkpoint.save = save = self.plan_saver(
                partial, started, done, lambda: self.start_early_backup(key, identity, progress)
            )
            try:
                planned = team_identity.plan(
                    db, step, checkpoint, released=self.released_team_merges()
                )
            except (psycopg.errors.QueryCanceled, team_identity.PlanCancelled) as error:
                if isinstance(error, psycopg.Error):
                    if not cancelled.is_set():
                        raise
                    db.rollback()
                save(checkpoint.done)
                self.pause_plan(key, progress, checkpoint, resumed, cancelled.is_set())
                return False
        partial.unlink(missing_ok=True)
        progress.pop("plan_yields", None)
        progress.pop("team_prepared_at", None)
        evaluations = planned.pop("evaluations")
        write_private(
            directory / "team-identity-plan.json",
            planned | {"evaluations": [item.record() for item in evaluations]},
        )
        progress["plan"] = {k: planned[k] for k in ("planned_at", "pairs", "eligible", "counts")}
        self.sync_quarantine(key, progress, planned.get("quarantine") or [])
        progress["plan"]["run"] = {
            "started_at": started,
            "last_run_seconds": round(time.monotonic() - begun, 1),
            "components": len(checkpoint.done),
            "components_resumed": resumed,
            "lanes": len(lanes.connections),
            "throttled_seconds": round(lanes.throttled_seconds, 1),
        }
        self.finish_team_stages(progress)
        progress.update(processed=progress.get("merged", 0), remaining=planned["eligible"])
        if not planned["eligible"]:
            progress.pop("team_cycle", None)
            due = iso(self.now() + timedelta(hours=6))
            reason = (
                f"No eligible team pair; {planned['pairs']} held with their reasons "
                "(team-identity-plan.json). Re-evaluates as evidence arrives."
            )
            progress.update(
                status="WAITING_FOR_PREREQUISITES", reason=reason, next_attempt_at=due
            )
            standing = {"id": key, "handler": operations.TEAM_IDENTITY_HANDLER}
            self.tracker(standing, progress).record_cycle_complete(
                self.now(), next_scheduled_at=due, detail=reason
            )
            self.save(key, progress)
            return False
        progress["team_cycle"] = {
            "serving_sha": running["sha"],
            "identity": identity,
            "planned_at": planned["planned_at"],
            "eligible": planned["eligible"],
        }
        progress.update(
            status="RUNNING",
            reason=f"Planned {planned['eligible']} eligible units; backup and batch follow.",
        )
        self.save(key, progress)
        return False

    def ledger(self, kind: str, detail: str) -> None:
        """An event in the release ledger, which Admin and the owner audit."""
        self.agent.event(None, kind, detail)

    def released_team_merges(self) -> frozenset[UUID]:
        """Quarantined reversals the owner has reviewed and released (``--release-team-merge``).

        Releasing only lets the next plan judge the pair afresh: every gate and the
        after-merge check apply again, and a new failure quarantines it again under a
        new reversal decision."""
        released: set[UUID] = set()
        for path in sorted((self.directory / TEAM_MERGE_REVIEWS).glob("*.json")):
            try:
                review = json.loads(owner_only(path).read_text())
                decision = UUID(path.stem)
            except (OSError, ValueError):
                continue
            if (
                isinstance(review, dict)
                and review.get("reversal_decision_id") == str(decision)
                and review.get("outcome") == "RELEASE"
                and str(review.get("reference") or "").strip()
            ):
                released.add(decision)
        return frozenset(released)

    def record_quarantine(
        self, key: str, progress: dict[str, Any], reversals: list[dict[str, Any]], batch: int
    ) -> None:
        """Ledger each merge a batch reversed, with its reason and rollback evidence."""
        for reversal in reversals:
            for decision in reversal["reversal_decision_ids"]:
                self.ledger(
                    "TEAM_MERGE_QUARANTINED",
                    f"{key}: {reversal['reason']}; reversed by decision {decision}; "
                    f"receipt team-identity-batch-{batch}.json. Held from every plan "
                    "until reviewed.",
                )
        logged = set(progress.get("quarantine_logged") or [])
        logged |= {d for reversal in reversals for d in reversal["reversal_decision_ids"]}
        progress["quarantine_logged"] = sorted(logged)

    def sync_quarantine(
        self, key: str, progress: dict[str, Any], quarantine: list[dict[str, Any]]
    ) -> None:
        """Show the quarantine in force; ledger reversals and releases not yet recorded
        (reversals from before #1163 included)."""
        logged = set(progress.get("quarantine_logged") or [])
        for held in quarantine:
            if held["reversal_decision_id"] not in logged:
                self.ledger(
                    "TEAM_MERGE_QUARANTINED",
                    f"{key}: {held['reason']}; reversed by decision "
                    f"{held['reversal_decision_id']} at {held['reversed_at']}. Held from "
                    "every plan until reviewed.",
                )
                logged.add(held["reversal_decision_id"])
        released = {str(decision) for decision in self.released_team_merges()}
        announced = set(progress.get("quarantine_released") or [])
        for decision in sorted(released - announced):
            self.ledger(
                "TEAM_MERGE_RELEASED",
                f"{key}: reversal {decision} reviewed and released; the pair is judged "
                "afresh by the next plan and checked again after any merge.",
            )
        progress.update(
            quarantine_logged=sorted(logged),
            quarantine_released=sorted(released),
            quarantine={
                "held": len(quarantine),
                "released": len(released),
                "merges": quarantine[:100],
            },
        )

    def pause_plan(
        self,
        key: str,
        progress: dict[str, Any],
        checkpoint: team_identity.PlanCheckpoint,
        resumed: int,
        for_cutover: bool,
    ) -> None:
        """Record why the plan stopped early; the next run resumes its saved components."""
        evaluated = len(checkpoint.done)
        if for_cutover:
            # Only a run that saved no evaluation counts towards the limit.
            gained = evaluated - resumed
            progress["plan_yields"] = 0 if gained else int(progress.get("plan_yields", 0)) + 1
            reason = (
                f"Gave the read-only team plan's lock to a release cutover"
                f" after {evaluated} evaluated components; it resumes after."
            )
        else:
            reason = (
                f"Planning paused before the worker's time limit after {evaluated} evaluated"
                " components; the next run continues."
            )
        progress.update(status="RUNNING", reason=reason)
        self.save(key, progress)

    def register_reviewed_results(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        key = operation["id"]
        seed = self.reviewed_input(operation, running, "config/result-review-seeds.json")
        with self.connect() as db:
            identity = operating_identity(db)
            preview = result_review.preview_seed_cases(db, seed)
        if len(preview) != operations.HANDLERS[operations.RESULT_REVIEW_HANDLER].batch_limit:
            raise Block("The result review input does not contain the registered batch.")
        if not all(preview.values()):
            self.backup(key, identity, progress)
            self.require_reviewed_target(running, operation)
            with self.connect(read_only=False) as db:
                if operating_identity(db) != identity:
                    raise Block("The operating database changed after the result review preview.")
                result_review.register_file(db, seed, "agent:release-operation")
            with self.connect() as db:
                operating_identity(db)
                preview = result_review.preview_seed_cases(db, seed)
        if not all(preview.values()):
            raise Block("One or more reviewed evidence documents are missing after registration.")
        directory = self.directory / "operation-evidence" / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(directory / "result-review-seeds.json", preview)
        return self.complete(
            key, progress, running, f"Verified {len(preview)} registered result review documents."
        )

    def apply_provider_holds(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        key = operation["id"]
        relative = (
            provider_integrity_holds.MANIFEST
            if operation["handler"] == operations.PROVIDER_HOLD_HANDLER
            else operations.provider_hold_manifest(operation)
        )
        manifest = provider_integrity_holds.load_manifest(
            self.reviewed_input(operation, running, relative)
        )
        with self.connect() as db:
            identity = operating_identity(db)
            before = provider_integrity_holds.preview(db, manifest)
        if before["held"] < before["with_history"]:
            self.backup(key, identity, progress)
            self.require_reviewed_target(running, operation)
            left = self.timeout - (time.monotonic() - self.started) - 600
            budget = min(HOLD_BATCH_BUDGET, timedelta(seconds=max(left, 60)))
            with self.connect(read_only=False) as db:
                if operating_identity(db) != identity:
                    raise Block("The operating database changed after the hold preview.")
                # Each hold batch commits on its own (provider_integrity_holds.apply).
                db.commit()
                run = provider_integrity_holds.apply(
                    db,
                    manifest,
                    "agent:release-operation",
                    deadline=time.monotonic() + budget.total_seconds(),
                    stop=self.cutover_waiting,
                )
            progress.setdefault("hold_runs", []).append({"at": iso(self.now()), **run.record()})
            if not run.complete:
                # Committed batches stay; the next worker run opens only the rest.
                progress.update(
                    status="RUNNING",
                    reason=f"Opened {run.opened} holds in this run; the next run continues.",
                )
                self.save(key, progress)
                return False
        with self.connect() as db:
            operating_identity(db)
            after = provider_integrity_holds.preview(db, manifest)
        if after["held"] < after["with_history"] or after["eligible"]:
            raise Block(f"Provider holds incomplete after apply: {after}.")
        directory = self.directory / "operation-evidence" / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(directory / "provider-holds.json", {"before": before, "after": after})
        return self.complete(
            key,
            progress,
            running,
            f"Held {after['held']} fixtures out of model input; none remain eligible.",
        )

    def correct_provider_kickoffs(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        key = operation["id"]
        manifest = provider_kickoff_corrections.load_manifest(
            self.reviewed_input(operation, running, operations.provider_hold_manifest(operation))
        )
        with self.connect() as db:
            identity = operating_identity(db)
            before = provider_kickoff_corrections.preview(db, manifest)
        # The first preview is the evidence; a continued run starts from fewer rows.
        progress.setdefault("kickoffs_before", before)
        if before["pending"]:
            self.backup(key, identity, progress)
            self.require_reviewed_target(running, operation)
            left = self.timeout - (time.monotonic() - self.started) - 600
            budget = min(HOLD_BATCH_BUDGET, timedelta(seconds=max(left, 60)))
            with self.connect(read_only=False) as db:
                if operating_identity(db) != identity:
                    raise Block("The operating database changed after the kickoff preview.")
                # Each batch commits on its own (provider_kickoff_corrections.apply).
                db.commit()
                run = provider_kickoff_corrections.apply(
                    db,
                    manifest,
                    "agent:release-operation",
                    deadline=time.monotonic() + budget.total_seconds(),
                    stop=self.cutover_waiting,
                )
            if not run.complete:
                progress.update(
                    status="RUNNING",
                    reason=f"Corrected {run.opened} kickoffs in this run; the next run continues.",
                )
                self.save(key, progress)
                return False
        with self.connect() as db:
            operating_identity(db)
            after = provider_kickoff_corrections.preview(db, manifest)
        if after["pending"]:
            raise Block(f"Provider kickoff corrections incomplete after apply: {after}.")
        directory = self.directory / "operation-evidence" / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(
            directory / "provider-kickoffs.json",
            {"before": progress["kickoffs_before"], "after": after},
        )
        return self.complete(
            key,
            progress,
            running,
            f"Corrected {after['corrected']} kickoffs and withdrew the time of"
            f" {after['withdrawn']}; none still shows the wrong time.",
        )

    def assess_provider_integrity(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """Register policy v1, then run OpenFootball FULL and VERIFICATION assessments.

        Assessments read product data and write only assessment rows, so no backup is
        taken. Each completed run is checkpointed and reused by a retry.
        """
        key = operation["id"]
        policy = integrity_policies.load_policy(
            self.reviewed_input(operation, running, integrity_policies.POLICY_V1)
        )
        data_root = Path(self.environment.get("FOOTBALL_DATA_ROOT", ".local/football-data"))
        if not data_root.is_absolute():
            workspace = getattr(self.agent.config, "workspace", self.directory.parent.parent)
            data_root = workspace / data_root
        with psycopg.connect(
            self.environment["DATABASE_URL"],
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            options="-c statement_timeout=1800000 -c lock_timeout=1000",
            application_name="matchforge-release-operations",
        ) as db:
            identity = operating_identity(db)
            db.commit()
            self.require_reviewed_target(running, operation)
            with db.transaction():
                integrity_policies.register(db, policy)
            runs = progress.setdefault("assessments", {})
            for kind in ("FULL", "VERIFICATION"):
                if self.completed_assessment(db, runs.get(kind)):
                    continue
                if runs.get("FULL") and self.cutover_waiting():
                    return False  # FULL is saved; VERIFICATION follows the release
                if operating_identity(db) != identity:
                    raise Block("The operating database changed during the integrity assessment.")
                db.commit()
                # A run cannot be split; after PLAN_YIELD_LIMIT cancellations it completes.
                yields = int(progress.get("assessment_yields", 0))
                try:
                    result = integrity_assessment.assess(
                        db,
                        kind=kind,
                        policy=policy,
                        data_root=data_root,
                        actor="agent:release-operation",
                        basis=UUID(runs["FULL"]) if kind == "VERIFICATION" else None,
                        stop=self.cutover_waiting if yields < PLAN_YIELD_LIMIT else None,
                    )
                except integrity_assessment.AssessmentCancelled:
                    progress["assessment_yields"] = yields + 1
                    self.save(key, progress)
                    return False
                progress.pop("assessment_yields", None)
                runs[kind] = result["assessment_id"]
                self.save(key, progress)
        directory = self.directory / "operation-evidence" / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(directory / "provider-integrity-assessments.json", runs)
        return self.complete(
            key,
            progress,
            running,
            f"Policy v{policy.version} registered; OpenFootball FULL {runs['FULL']} and"
            f" VERIFICATION {runs['VERIFICATION']} completed.",
        )

    def evaluate_provider_integrity_policy(
        self, key: str, operation: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        progress = self.load_progress(key, operation)
        with psycopg.connect(self.database_url) as db:
            rows = db.execute(
                """SELECT assessment_id
                     FROM football.provider_integrity_assessments
                    WHERE status = 'COMPLETED'
                      AND kind IN ('FULL', 'VERIFICATION')
                    ORDER BY finished_at DESC NULLS LAST, started_at DESC
                    LIMIT 25"""
            ).fetchall()
            evaluated = 0
            for (assessment_id,) in rows:
                integrity_policy.evaluate_assessment(db, assessment_id)
                evaluated += 1
            escalated = integrity_policy.escalate_overdue_incidents(db)
            db.commit()
        return self.complete(
            key,
            progress,
            running,
            f"Evaluated {evaluated} assessment(s) under policy; escalated {len(escalated)} incident(s).",
        )

    def assess_provider_integrity_impact(
        self, key: str, operation: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        progress = self.load_progress(key, operation)
        with psycopg.connect(self.database_url) as db:
            rows = db.execute(
                """SELECT i.incident_id, i.provider_code,
                          array_agg(DISTINCT f.fixture_id) FILTER (WHERE f.fixture_id IS NOT NULL)
                     FROM football.provider_integrity_incidents i
                     JOIN football.provider_integrity_findings f
                       ON f.status = 'CONFIRMED'
                    WHERE i.current_state <> 'RESOLVED'
                    GROUP BY i.incident_id, i.provider_code
                    LIMIT 10"""
            ).fetchall()
            runs = 0
            for inc_id, prov, fids in rows:
                if fids:
                    integrity_impact.assess_impact(
                        db, provider_code=prov, fixture_ids=list(fids), incident_id=inc_id
                    )
                    runs += 1
            db.commit()
        return self.complete(
            key, progress, running, f"Completed {runs} downstream IMPACT assessment(s)."
        )

    def track_provider_integrity_remediation(
        self, key: str, operation: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        progress = self.load_progress(key, operation)
        with psycopg.connect(self.database_url) as db:
            metrics = integrity_remediation.remediation_metrics(db)
        return self.complete(
            key,
            progress,
            running,
            f"Verified {metrics.receipt_count} remediation receipt(s).",
        )

    def admit_assessed_provider(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """Assess a new provider and record the owner's decision when it is clean.

        Writes assessment rows and one append-only decision, so no backup is taken. An open
        finding admits nothing; the provider is assessed again after REASSESS_AFTER.
        """
        key = operation["id"]
        manifest = provider_assessed_admission.load_manifest(
            self.reviewed_input(operation, running, operations.provider_hold_manifest(operation))
        )
        policy = integrity_policies.load_policy(
            self.reviewed_input(operation, running, integrity_policies.POLICY_V1)
        )
        provider = manifest["provider"]
        with self.connect(read_only=False, statement_timeout="10min") as db:
            operating_identity(db)
            state = provider_assessed_admission.state(db, provider, key)
            db.commit()
            if state == "DECIDED":
                raise Block(f"{provider} already has a later provider decision; it stands.")
            if state == "NEW":
                held = progress.get("held_at")
                if held and self.now() - datetime.fromisoformat(held) < REASSESS_AFTER:
                    raise Prerequisite(progress["held_reason"])
                self.require_reviewed_target(running, operation)
                with db.transaction():
                    integrity_policies.register(db, policy)
                try:
                    result = provider_assessed_admission.admit(db, manifest, policy, key)
                except ProviderDecisionError as error:
                    # Too few verified records, or a decision made during the assessment.
                    raise (Prerequisite if error.stale else Block)(
                        f"{provider} not admitted: {error}"
                    ) from error
                progress["admission"] = result
                if result["findings"]:
                    progress["held_at"] = self.now().isoformat()
                    progress["held_reason"] = (
                        f"{provider} not admitted: {result['findings']} open findings in"
                        f" assessment {result['assessment_id']} (records"
                        f" {', '.join(result['records'])}). It is assessed again after"
                        f" {REASSESS_AFTER.total_seconds() / 3600:.0f} hours."
                    )
                    self.save(key, progress)
                    raise Prerequisite(progress["held_reason"])
                self.save(key, progress)
        return self.complete(
            key,
            progress,
            running,
            f"{provider} admitted CONDITIONAL, canonical {manifest['canonical_level']}, model"
            f" input {manifest['model_input_level']}, on its clean FULL assessment.",
        )

    @staticmethod
    def completed_assessment(db: psycopg.Connection[Any], assessment_id: str | None) -> bool:
        if assessment_id is None:
            return False
        with db.transaction():
            row = db.execute(
                "SELECT status FROM football.provider_integrity_assessments"
                " WHERE assessment_id = %s",
                (assessment_id,),
            ).fetchone()
        return row == ("COMPLETED",)

    # -- detached command jobs ------------------------------------------------

    def job_directory(self, key: str) -> Path:
        return self.directory / "operation-jobs" / key

    def live_detached_job(self, key: str) -> dict[str, Any] | None:
        """This operation's detached job, or its backup job, if one is running."""
        for name in (key, f"{key}.backup"):
            with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
                job = self.current_job(name)
                if job is not None and self.job_alive(job):
                    return job
        return None

    def current_job(self, key: str) -> dict[str, Any] | None:
        try:
            return dict(json.loads(owner_only(self.job_directory(key) / "job.json").read_text()))
        except FileNotFoundError:
            return None

    @staticmethod
    def job_alive(job: dict[str, Any]) -> bool:
        """The recorded process is alive and is this job (its command names the exit file)."""
        try:
            os.kill(job["pid"], 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        found = subprocess.run(
            ["ps", "-o", "command=", "-p", str(job["pid"])],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return job["exit_file"] in found.stdout

    def job_outcome(self, job: dict[str, Any]) -> dict[str, Any]:
        try:
            return dict(json.loads(Path(job["exit_file"]).read_text()))
        except (FileNotFoundError, ValueError):
            # Gone without an exit record: killed, crashed or the host restarted.
            return {"exit_code": None, "finished_at": iso(self.now())}

    def stop_job(self, job: dict[str, Any]) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(job["pid"], signal.SIGTERM)

    def force_stop_job(self, job: dict[str, Any]) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(job["pid"], signal.SIGKILL)

    def launch_job(
        self, key: str, operation: dict[str, Any], running: dict[str, Any]
    ) -> dict[str, Any]:
        release = self.agent.release_dir(running["sha"])
        directory = self.job_directory(key)
        job_id = f"{self.now():%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
        argv = operations.command(operation)
        environment = {
            name: value
            for name, value in {**os.environ, **self.environment}.items()
            if not (name.startswith("MATCHFORGE_") and name.endswith("_DATABASE_URL"))
        }
        # V3 role split: product jobs run on the worker role when one is configured.
        environment["DATABASE_URL"] = (
            self.environment.get("MATCHFORGE_WORKER_DATABASE_URL") or environment["DATABASE_URL"]
        )
        environment["PYTHONPATH"] = str(release / "python/football/src")
        job = self.spawn(
            directory, job_id, release, ["-m", "football.product.cli", *argv], environment
        )
        job |= {"release_sha": running["sha"], "command": argv}
        write_private(directory / "job.json", job)
        return job

    def read_ledger(self, kind: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The ledger run for ``kind`` and who holds the ledger lock (read-only)."""
        with self.connect() as db:
            operating_identity(db)
            row = db.execute(LEDGER_SQL, (kind,)).fetchone()
            holder = db.execute(LOCK_HOLDER_SQL, (operations.LEDGER_LOCK,)).fetchone()
        run = None
        if row is not None:
            fields = (
                "run_id",
                "status",
                "stages",
                "inventory_before",
                "inventory_after",
                "error",
                "started_at",
                "finished_at",
                "updated_at",
            )
            run = dict(zip(fields, row, strict=True))
        lock = None
        if holder is not None:
            lock = {"backend_pid": holder[0], "application": holder[1], "since": holder[2]}
        return run, lock

    @staticmethod
    def stage_summary(run: dict[str, Any]) -> dict[str, Any]:
        return {
            name: {
                key: value
                for key, value in (item or {}).items()
                if key in {"status", "started_at", "finished_at", "summary", "error"}
            }
            for name, item in (run.get("stages") or {}).items()
        }

    def follow_job(
        self,
        key: str,
        handler: operations.Handler,
        kind: str,
        job: dict[str, Any],
        progress: dict[str, Any],
    ) -> None:
        """Observe a live job; only its time limit can turn observation into a retry."""
        elapsed = (self.now() - parse_time(job["started_at"])).total_seconds()
        if handler.job_timeout_seconds and elapsed > handler.job_timeout_seconds:
            self.stop_job(job)
            raise Retry(f"The job ran longer than {handler.job_timeout_seconds} s and was stopped.")
        progress.update(status="RUNNING", reason=None, job=job, executing_sha=job["release_sha"])
        try:
            run, _ = self.read_ledger(kind)
        except psycopg.Error as error:
            # Following a live job is observation only: a busy or briefly
            # unreachable database must not spend its retries or report it
            # FAILED while the job itself keeps working.
            progress["observation_error"] = f"{type(error).__name__} at {iso(self.now())}"
        else:
            progress.pop("observation_error", None)
            if run is not None:
                stages = self.stage_summary(run)
                progress["stages"] = stages
                if "progress" in progress and stages:
                    done_stages = sum(1 for s in stages.values() if s.get("status") == "COMPLETED")
                    running_stage = next(
                        (name for name, s in stages.items() if s.get("status") == "RUNNING"),
                        None,
                    )
                    op = (getattr(self.agent, "state", None) or {}).get("operations", {}).get(key) or {
                        "id": key,
                        "lifecycle": progress.get("lifecycle", "TEMPORARY"),
                    }
                    ProgressTracker(op, progress, clock=self.now).update_batch(
                        "monitor_ledger_stages",
                        f"Detached job {job['job_id']} running ({done_stages}/{len(stages)} stages done"
                        + (f", active: {running_stage}" if running_stage else "")
                        + ").",
                        completed_units=done_stages,
                        total_units=len(stages),
                        remaining_units=max(0, len(stages) - done_stages),
                    )
        if token := (progress.get("scheduling") or {}).get("execution_token"):
            op = (getattr(self.agent, "state", None) or {}).get("operations", {}).get(key) or {
                "id": key,
                "lifecycle": progress.get("lifecycle", "TEMPORARY"),
            }
            if self.scheduler.verify_lease(op, token):
                progress["scheduling"]["lease_expires_at"] = iso(
                    self.now() + timedelta(seconds=DEFAULT_LEASE_SECONDS)
                )
        progress.pop("retry_attempts", None)
        progress.pop("retry_token", None)
        self.save(key, progress)

    def run_command(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """Start, follow, resume and verify a detached ledger-backed command.

        The ledger's advisory lock admits one executor, so a job started by an
        earlier worker, another release or a person is adopted, never doubled.
        Completion comes only from the ledger, never from an exit code.
        """
        key = operation["id"]
        handler = operations.HANDLERS[operation["handler"]]
        kind = operations.ledger_kind(operation)
        progress["ledger_kind"] = kind
        job = self.current_job(key)
        if job is not None and self.job_alive(job):
            self.follow_job(key, handler, kind, job, progress)
            return False
        ended = None
        paused_stop = False
        if job is not None:
            ended = job | self.job_outcome(job)
            # A job stopped for an Admin pause ended on request, not by failing.
            paused_stop = ended["job_id"] == progress.pop("stopped_job_id", None)
            if paused_stop:
                ended["stopped_for_pause"] = True
            progress["last_job"] = ended
            progress.pop("job", None)
            (self.job_directory(key) / "job.json").unlink(missing_ok=True)
        run, lock = self.read_ledger(kind)
        if run is not None:
            progress["stages"] = self.stage_summary(run)
        if run is not None and run["status"] == "COMPLETED":
            return self.verify_ledger(operation, progress, running, run)
        if lock is not None:
            # Another executor (an orphaned job, an earlier release or a person)
            # holds the ledger: follow its progress and take over when it ends.
            later = self.now() + timedelta(seconds=EXECUTOR_RECHECK_SECONDS)
            progress.update(
                status="WAITING_FOR_EXECUTOR",
                executor=lock,
                reason="Another executor holds the run ledger; following its progress.",
                next_attempt_at=iso(later),
            )
            self.save(key, progress)
            return False
        progress.pop("executor", None)
        if ended is not None and ended["exit_code"] != 0 and not paused_stop:
            error = (run or {}).get("error") or "no ledger error recorded"
            code = "no exit record" if ended["exit_code"] is None else f"exit {ended['exit_code']}"
            raise Retry(f"The job ended ({code}): {error}"[:500])
        progress.setdefault("started_at", iso(self.now()))
        job = self.launch_job(key, operation, running)
        progress.update(
            status="RUNNING",
            reason=None,
            job=job,
            executing_sha=running["sha"],
            launches=progress.get("launches", 0) + 1,
        )
        self.save(key, progress)
        return True

    def verify_ledger(
        self,
        operation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
        run: dict[str, Any],
    ) -> bool:
        """Complete only on a ledger run whose every stage verifiably finished."""
        from football.product import historical_recovery

        key = operation["id"]
        handler = operations.HANDLERS[operation["handler"]]
        programme = (
            historical_recovery.COMPREHENSIVE
            if handler.ledger_kind
            else historical_recovery.result_recovery_drain(operations.ledger_kind(operation))
        )
        stages = run.get("stages") or {}
        unfinished = [
            stage
            for stage in programme.stages
            if (stages.get(stage) or {}).get("status") != "COMPLETED"
        ]
        if unfinished or not run.get("finished_at") or run.get("inventory_after") is None:
            raise Block(
                "The ledger says COMPLETED but stages "
                f"{', '.join(unfinished) or 'after-inventory'} did not verifiably finish."
            )
        recovery = (stages.get("RESULT_RECOVERY") or {}).get("summary") or {}
        if programme.require_drained and recovery.get("drained") is not True:
            raise Block("The drain completed without a recovery pass that selected no date.")
        report = historical_recovery.report(run)
        evidence = self.directory / "operation-evidence" / key
        evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(
            evidence / "ledger-report.json",
            report | {"kind": programme.kind, "verified_at": iso(self.now())},
        )
        progress["checkpoint"] = f"{key}/ledger-report.json"
        progress["measurements"] = report["gaps"]
        before = sum(value["before"] or 0 for value in report["gaps"].values())
        after = sum(value["after"] or 0 for value in report["gaps"].values())
        return self.complete(
            key,
            progress,
            running,
            f"Ledger run {run['run_id']} ({programme.kind}) completed every stage; gap fixtures"
            f" {before} before, {after} after.",
        )

    def validate_performance(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """Benchmark the release path only on an idle host; never delay a release."""
        key = operation["id"]
        now = self.now()
        waiting_since = progress.setdefault("waiting_since", iso(now))
        if reason := performance.busy_reason(self.agent.load(), performance.host_snapshot()):
            if (now - parse_time(waiting_since)).total_seconds() > performance.MAX_WAIT_SECONDS:
                progress.pop("waiting_since")
                progress.update(
                    status="FAILED",
                    reason=f"No idle host window within 7 days. {reason}",
                    next_attempt_at=None,
                    retry_token=secrets.token_hex(16),
                )
            else:
                self.wait_for_resources(progress, reason)
            self.save(key, progress)
            return False
        progress.update(
            status="RUNNING", started_at=iso(now), executing_sha=running["sha"], reason=None
        )
        self.save(key, progress)
        scratch = self.directory / "performance-validation" / "scratch"
        try:
            result = performance.validate(
                release_dir=self.agent.release_dir(running["sha"]),
                mirror=self.agent.git.mirror,
                commits=performance.benchmark_commits(self.agent.git.run, running["sha"]),
                scratch=scratch,
                should_stop=lambda: performance.release_activity(self.agent.load()),
            )
        except performance.Interrupted as stop:
            progress["interruptions"] = progress.get("interruptions", 0) + 1
            self.wait_for_resources(progress, f"Stopped for a release: {stop}")
            self.save(key, progress)
            return True
        except (TimeoutError, RuntimeError, ValueError, KeyError) as error:
            raise Retry(f"Performance validation: {error}") from error
        finally:
            if scratch.exists():
                remove_tree(scratch)
        evidence = self.directory / "performance-validation" / f"{running['release_id']}.json"
        write_private(
            evidence, result | {"serving_sha": running["sha"], "measured_at": iso(self.now())}
        )
        progress["checkpoint"] = f"performance-validation/{evidence.name}"
        progress.pop("waiting_since", None)
        return self.complete(key, progress, running, performance.summary(result))

    def wait_for_resources(self, progress: dict[str, Any], reason: str) -> None:
        later = self.now() + timedelta(seconds=performance.RECHECK_SECONDS)
        progress.update(status="WAITING_FOR_RESOURCES", reason=reason, next_attempt_at=iso(later))

    def record_existing_verification(
        self, key: str, cutoff: datetime, progress: dict[str, Any]
    ) -> None:
        with self.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            check_v4_protections(db)
            _, remaining = contextual_backfill_plan(db, cutoff, limit=1)
            if remaining:
                raise Prerequisite("The frozen V4 cohort changed during completion verification.")
            rows = db.execute(
                """
                SELECT context.classification, count(*)
                FROM football.external_prediction_context_current context
                JOIN football.external_predictions ep USING (prediction_id)
                WHERE context.basis='POLICY' AND context.policy_version=%s AND ep.collected_at<=%s
                GROUP BY context.classification ORDER BY context.classification
            """,
                (V4_POLICY, cutoff),
            ).fetchall()
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = "read-only-verification.json"
        write_private(
            audit / name,
            {
                "policy": V4_POLICY,
                "observed_at": iso(self.now()),
                "cutoff": iso(cutoff),
                "eligible": 0,
                "current_decisions": dict(rows),
                "verified_immutability_guards": ["bindings", "context_reviews", "results"],
            },
        )
        if not progress.get("checkpoint"):
            progress["checkpoint"] = f"{key}/{name}"
        progress["verified_decisions"] = sum(count for _, count in rows)

    def complete(
        self, key: str, progress: dict[str, Any], running: dict[str, Any], result: str
    ) -> bool:
        progress.pop("error", None)
        progress.pop("failure", None)
        progress.update(
            status="COMPLETED",
            completed_at=iso(self.now()),
            verified_sha=running["sha"],
            verification=result,
            reason=None,
            next_attempt_at=None,
        )
        op = (getattr(self.agent, "state", None) or {}).get("operations", {}).get(key) or {
            "id": key,
            "lifecycle": progress.get("lifecycle", "TEMPORARY"),
        }
        ProgressTracker(op, progress, clock=self.now).mark_verified_complete(self.now(), result)
        self.save(key, progress)
        return True

    def backup(
        self, key: str, identity: dict[str, Any], progress: dict[str, Any]
    ) -> dict[str, Any]:
        """The operation's verified, restore-rehearsed point, taken by a detached job.

        A verified restore of the operating database takes longer than one bounded
        worker run (52 GB: 30-90 minutes), so taking it inline stopped the worker
        mid-backup and every retry started again (R08_ID, 6 December 2026). The job
        outlives worker runs and cutovers, holds the backup repository lock while it
        works, and leaves a receipt this method adopts; a job that ends without one is
        retried with bounded backoff and then FAILED for owner review.
        """
        backups = self.agent.backups
        assert isinstance(backups, ResticBackups)
        if self.environment.get("POSTGRES_DB", "football") != identity["name"]:
            raise Block("The backup target differs from the protected database.")
        # Reuse a still-retained, prior verified operation point only for the same database.
        if previous := progress.get("backup_evidence"):
            with resource_lock(self.directory, "release-backups") as acquired:
                if not acquired:
                    raise Prerequisite("Waiting for the release backup repository.")
                return self.retained_backup(backups, previous, identity)
        job_file = self.job_directory(f"{key}.backup") / "job.json"
        try:
            job = dict(json.loads(owner_only(job_file).read_text()))
        except FileNotFoundError:
            archive = self.agent.archive_gate()
            if archive.enabled:
                progress["pitr"] = archive.describe()
            if archive.hold:
                raise Prerequisite(archive.hold) from None
            job = self.launch_backup_job(key, identity, self.last_batch_at(progress))
            progress["backup_job"] = job
            self.save(key, progress)
            raise Prerequisite(
                f"Taking the verified operation backup in detached job {job['job_id']}."
            ) from None
        if self.job_alive(job):
            elapsed = self.now() - parse_time(job["started_at"])
            if elapsed > BACKUP_JOB_LIMIT:
                self.stop_job(job)
                job_file.unlink(missing_ok=True)
                progress.pop("backup_job", None)
                raise Retry(f"The operation backup ran past {BACKUP_JOB_LIMIT} and was stopped.")
            progress["backup_job"] = job
            raise Prerequisite(
                f"The verified operation backup (job {job['job_id']}) has run for "
                f"{int(elapsed.total_seconds() // 60)} minutes."
            )
        return self.adopt_backup(key, identity, progress, job, job_file)

    def start_early_backup(
        self, key: str, identity: dict[str, Any], progress: dict[str, Any]
    ) -> None:
        """Start the next batch's backup while the read-only plan is computed.

        Nothing merges between this capture and the batch: the plan writes nothing, and
        the previous batch is already recorded. ``adopt_backup`` still requires the
        verified, restore-rehearsed point, and refuses one that is too old. One job at
        a time: an existing one, running or ended, is adopted first.
        """
        if self.config_path is None or self.current_job(f"{key}.backup") is not None:
            return
        if self.agent.archive_gate().hold:
            return
        self.launch_backup_job(key, identity, self.last_batch_at(progress), early=True)

    @staticmethod
    def last_batch_at(progress: dict[str, Any]) -> str | None:
        batches = progress.get("batches") or []
        return batches[-1]["at"] if batches else None

    def early_backup_expired(self, point: dict[str, Any]) -> bool:
        """An early point must be recent and hold the schema the batch will change."""
        return bool(
            self.now() - parse_time(point["captured_at"]) > EARLY_BACKUP_MAX_AGE
            or set(point.get("applied_migrations") or []) != set(self.agent.database.applied())
        )

    def adopt_backup(
        self,
        key: str,
        identity: dict[str, Any],
        progress: dict[str, Any],
        job: dict[str, Any],
        job_file: Path,
    ) -> dict[str, Any]:
        """Take the ended backup job's receipt as evidence, or retry it."""
        backups = self.agent.backups
        assert isinstance(backups, ResticBackups)
        ended = job | self.job_outcome(job)
        job_file.unlink(missing_ok=True)
        progress.pop("backup_job", None)
        progress["last_backup_job"] = ended
        if ended["exit_code"] == BACKUP_LOCK_BUSY:
            self.save(key, progress)
            raise Prerequisite("Waiting for the release backup repository.")
        if progress.pop("stopped_backup_job_id", None) == job["job_id"] and ended["exit_code"] != 0:
            # The owner's pause stopped it: take a new point, without spending an attempt.
            self.save(key, progress)
            raise Prerequisite(
                f"Operation backup job {job['job_id']} was stopped by a pause; "
                "taking a new verified point."
            )
        if job["database"] != identity:
            self.save(key, progress)
            raise Block("The protected database changed while the operation backup ran.")
        try:
            point = dict(json.loads(owner_only(Path(job["receipt"])).read_text()))
        except (FileNotFoundError, ValueError):
            point = {}
        if (
            ended["exit_code"] != 0
            or not point.get("verified_at")
            or (point.get("restore_rehearsal") or {}).get("status") != "PASS"
        ):
            self.save(key, progress)
            raise Retry(
                f"Operation backup job {job['job_id']} ended (exit {ended['exit_code']}) without "
                f"a verified, rehearsed point; see {job['log']}."
            )
        if job.get("early") and self.early_backup_expired(point):
            self.save(key, progress)
            raise Prerequisite(
                f"The backup taken during planning ({point['captured_at']}) is too old or "
                "predates a migration; taking a new one before any merge."
            )
        evidence = {
            "captured_at": point.get("captured_at"),
            "timings": point.get("timings"),
            "snapshot_id": point["snapshot_id"],
            "repository_id": point["repository_id"],
            "verified_at": point["verified_at"],
            "sha256": point["sha256"],
            "restore": "PASS",
            "database": identity,
        }
        progress["backup_evidence"] = evidence
        self.save(key, progress)
        with resource_lock(self.directory, "release-backups") as acquired:
            if not acquired:
                raise Prerequisite("Waiting to verify the operation backup in the catalog.")
            return self.retained_backup(backups, evidence, identity)

    def launch_backup_job(
        self,
        key: str,
        identity: dict[str, Any],
        captured_after: str | None = None,
        *,
        early: bool = False,
    ) -> dict[str, Any]:
        if self.config_path is None:
            raise Block("The operation backup job needs the worker configuration path.")
        release = Path(__file__).resolve().parents[1]
        directory = self.job_directory(f"{key}.backup")
        job_id = f"{self.now():%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
        receipt = directory / f"{job_id}.receipt.json"
        job = self.spawn(
            directory,
            job_id,
            release,
            [
                "-m",
                "scripts.release_operation_worker",
                str(self.config_path),
                "--operation-backup",
                key,
                "--receipt",
                str(receipt),
                *(["--captured-after", captured_after] if captured_after else []),
            ],  # fmt: skip
            {
                **os.environ,
                **self.environment,
                "PYTHONPATH": str(release / "python/football/src"),
            },
        )
        job |= {"release_sha": release.name, "receipt": str(receipt), "database": identity}
        job["early"] = early
        write_private(directory / "job.json", job)
        return job

    def spawn(
        self,
        directory: Path,
        job_id: str,
        release: Path,
        argv: list[str],
        environment: dict[str, str],
    ) -> dict[str, Any]:
        """Start ``python argv`` detached under release_operation_job, which records its exit."""
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        exit_file = directory / f"{job_id}.exit.json"
        log = directory / f"{job_id}.log"
        python = str(release / ".venv/bin/python")
        with log.open("ab") as output:
            os.chmod(log, 0o600)
            process = subprocess.Popen(
                [
                    python,
                    "-m",
                    "scripts.release_operation_job",
                    "--exit-file",
                    str(exit_file),
                    "--",
                    python,
                    *argv,
                ],  # fmt: skip
                cwd=release,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        return {
            "job_id": job_id,
            "pid": process.pid,
            "started_at": iso(self.now()),
            "exit_file": str(exit_file),
            "log": str(log.relative_to(self.directory)),
        }

    @staticmethod
    def retained_backup(
        backups: ResticBackups, previous: dict[str, Any], identity: dict[str, Any]
    ) -> dict[str, Any]:
        point = next(
            (
                point
                for point in backups.catalog()["points"]
                if (point["snapshot_id"], point["repository_id"])
                == (previous["snapshot_id"], previous["repository_id"])
            ),
            None,
        )
        if (
            not point
            or point.get("forgotten_at")
            or previous["database"] != identity
            or point.get("sha256") != previous["sha256"]
            or (point.get("restore_rehearsal") or {}).get("status") != "PASS"
        ):
            raise Block("The approved operation recovery point is no longer verified and retained.")
        spec = next(
            (
                entry
                for entry in backups.config.backup_destinations
                if entry["name"] == point["destination"]
            ),
            None,
        )
        if spec is None:
            raise Block("The operation recovery repository is absent from configuration.")
        target = backups.resolve(spec)
        snapshots = json.loads(
            backups.run(target, "snapshots", "--json", previous["snapshot_id"], timeout=15)
        )
        if target.repository_id != previous["repository_id"] or not any(
            entry.get("id") == previous["snapshot_id"] for entry in snapshots
        ):
            raise Block("The verified operation snapshot is absent from its repository.")
        return previous

    def run_v4(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
        identity: dict[str, Any],
        selected: list[UUID],
    ) -> bool:
        key = operation["id"]
        progress.setdefault("started_at", iso(self.now()))
        progress.update(status="RUNNING", reason=None, executing_sha=running["sha"])
        self.save(key, progress)
        self.backup(key, identity, progress)
        serving = self.agent.load().get("running") or {}
        if not serving or self.agent.probe_running(serving) is None:
            raise Prerequisite("Waiting for verified services after backup.")
        self.require_approval(operation, activation, identity)
        batch = progress.setdefault(
            "batch",
            {
                "number": progress.get("batches", 0) + 1,
                "prediction_ids": [str(prediction) for prediction in selected],
                "started_at": iso(self.now()),
            },
        )
        self.save(key, progress)
        return self.finish_batch(operation, activation, progress, running, identity, batch)

    def finish_batch(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
        identity: dict[str, Any],
        batch: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        ids = [UUID(value) for value in batch["prediction_ids"]]
        started = time.monotonic()
        with self.connect(read_only=False) as db:
            with db.transaction():
                if operating_identity(db) != identity:
                    raise Block("The operating database changed before the batch.")
                check_v4_protections(db)
            counts, _ = process_contextual_backfill_batch(
                db,
                self.now(),
                ids,
                before_each=lambda: self.require_approval(operation, activation, identity),
            )
        with self.connect() as db:
            _, remaining = contextual_backfill_plan(db, parse_time(activation["cutoff"]), limit=1)
        self.record_batch(key, progress, batch, counts, remaining, time.monotonic() - started)
        if "progress" in progress:
            proc = int(progress.get("processed", 0))
            rem = int(remaining) if isinstance(remaining, int) else 0
            self.tracker(operation, progress).update_batch(
                "backfill_contextual_cohort",
                f"Processed {proc} predictions ({rem} remaining in cohort).",
                completed_units=proc,
                total_units=proc + rem if (proc + rem) > 0 else 1,
                remaining_units=rem,
            )
        if counts["DEFERRED"]:
            self.schedule_retry(progress, "One or more prediction locks were busy.")
        elif remaining:
            progress.update(status="PENDING", retry_attempts=0)
        else:
            return self.complete(
                key,
                progress,
                running,
                "V4 cohort exhausted. Verified binding, review and result immutability guards.",
            )
        self.save(key, progress)
        return True

    def record_batch(
        self,
        key: str,
        progress: dict[str, Any],
        batch: dict[str, Any],
        counts: dict[str, int],
        remaining: int,
        seconds: float,
    ) -> None:
        with self.connect() as db:
            rows = db.execute(
                """SELECT prediction_id::text, context_match_id::text, classification
                   FROM football.external_prediction_context_matches
                   WHERE prediction_id=ANY(%s::uuid[]) AND basis='POLICY'
                     AND policy_version=%s AND decided_at >= %s
                   ORDER BY prediction_id, context_match_id""",
                (batch["prediction_ids"], V4_POLICY, parse_time(batch["started_at"])),
            ).fetchall()
        self.checkpoint(key, progress, batch, counts, rows, remaining, seconds)

    def checkpoint(
        self,
        key: str,
        progress: dict[str, Any],
        batch: dict[str, Any],
        counts: dict[str, int],
        rows: list[tuple[str, str, str]],
        remaining: int,
        seconds: float,
    ) -> None:
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = f"batch-{batch['number']:06d}.json"
        path = audit / name
        if not path.exists():
            write_private(
                path,
                batch
                | {
                    "decisions": rows,
                    "outcomes": dict(counts),
                    "remaining": remaining,
                    "seconds": round(seconds, 3),
                    "code_sha": progress["executing_sha"],
                },
            )
        else:
            evidence = json.loads(owner_only(path).read_text())
            rows = evidence["decisions"]
            counts = evidence["outcomes"]
        progress.pop("batch")
        progress.update(
            batches=batch["number"],
            remaining=remaining,
            changed=progress.get("changed", 0) + len({row[0] for row in rows}),
            processed=progress.get("processed", 0)
            + len(batch["prediction_ids"])
            - counts.get("DEFERRED", 0),
            checkpoint=f"{key}/{name}",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--review-resume", metavar="OPERATION")
    parser.add_argument("--approve-resume", metavar="REVIEW_ID")
    parser.add_argument("--reason")
    parser.add_argument("--operation-backup", metavar="OPERATION")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--captured-after", metavar="TIME", type=parse_time)
    parser.add_argument("--release-team-merge", metavar="REVERSAL_DECISION_ID", type=UUID)
    args = parser.parse_args()
    config = Config.load(args.config)
    if args.release_team_merge:
        if not (args.reason or "").strip():
            parser.error("--release-team-merge requires --reason naming the owner's review")
        release_team_merge(config.state_dir, args.release_team_merge, args.reason)
        return
    if args.operation_backup:
        if args.receipt is None:
            parser.error("--operation-backup requires --receipt")
        raise SystemExit(
            operation_backup(config, args.operation_backup, args.receipt, args.captured_after)
        )
    if args.review_resume:
        resumes.cli(config.state_dir, args.review_resume, args.approve_resume, args.reason)
        return
    if args.approve_resume or args.reason:
        parser.error("--approve-resume and --reason require --review-resume")
    signal.signal(signal.SIGTERM, terminate)
    environment = load_environment(config.runtime_env)
    os.environ.update(environment)
    Worker(build_agent(config), environment, args.config).cycle()


def _release_is_active(state_dir: Path) -> bool:
    state_path = state_dir / "state.json"
    if not state_path.exists():
        return False
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError, TypeError):
        return False
    if (state.get("agent") or {}).get("activity") == "WORKING":
        return True
    idle_states = {"SUCCEEDED", "FAILED", "ROLLED_BACK", "SUPERSEDED", "CI_FAILED"}
    return any(
        r.get("kind") == "MERGE" and r.get("state") not in idle_states
        for r in state.get("releases", [])
    )


def release_team_merge(state_dir: Path, decision: UUID, reference: str) -> Path:
    """Record the owner's review of one quarantined R08 reversal. The worker validates
    it against the database before the pair is planned again."""
    directory = state_dir / TEAM_MERGE_REVIEWS
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{decision}.json"
    write_private(
        path,
        {
            "reversal_decision_id": str(decision),
            "outcome": "RELEASE",
            "reference": reference.strip(),
            "reviewed_at": iso(datetime.now(UTC)),
        },
    )
    return path


def operation_backup(
    config: Config, key: str, receipt: Path, captured_after: datetime | None = None
) -> int:
    """The detached job body: take one verified, restore-rehearsed operation point.

    A recent point is reused only when captured after ``captured_after``, the
    operation's last batch: an older one does not hold what that batch changed.
    """
    signal.signal(signal.SIGTERM, terminate)
    if _release_is_active(config.state_dir):
        return BACKUP_LOCK_BUSY
    environment = load_environment(config.runtime_env)
    os.environ.update(environment)
    agent = build_agent(config)
    assert isinstance(agent.backups, ResticBackups)
    recent = agent.backups.recent_verified_point(
        max_age_seconds=3600,
        require_restore=True,
        applied_migrations=agent.database.applied(),
    )
    if recent is not None and (
        captured_after is None or parse_time(recent["captured_at"]) > captured_after
    ):
        write_private(receipt, recent)
        return 0
    with resource_lock(config.state_dir, "release-backups") as acquired:
        if not acquired:
            return BACKUP_LOCK_BUSY
        point = agent.backups.create(
            {"release_id": f"op-{key}-{agent.clock():%Y%m%dT%H%M%S}"},
            "VERIFIED_RESTORE",
            "OPERATION",
        )
    write_private(receipt, point)
    return 0


if __name__ == "__main__":
    main()
