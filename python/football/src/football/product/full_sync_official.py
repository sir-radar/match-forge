"""The official-source step of a Full Sync.

Each discovery, inspection or acquisition runs as its own OFFICIAL_SOURCES run with its
own lane and lease, exactly as one an operator starts. So the same scope is never read
twice at once, the Official Sources pages show what happened, one publisher's failure
stays its own, and a run left behind by a killed Full Sync expires like any other.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg

from football.product.full_sync import StepResult
from football.product.official_source_repair import engine_digest
from football.product.official_sources import run_operation
from football.product.provider_admission import PROVIDER_NOT_PERMITTED

INITIATOR = "FULL_SYNC"
CONCURRENCY = 3
MAX_INSPECTIONS = 20
# No further job starts after this long; what is left waits for the next Full Sync.
TIME_BUDGET = timedelta(minutes=45)
HEARTBEAT_SECONDS = 15.0

# A daily run starts a little before a full day has passed since the last one.
_DUE_SCOPES = """
SELECT s.publisher_code,s.scope_code FROM football.official_source_scopes s
WHERE s.status='ENABLED' AND NOT EXISTS (
    SELECT 1 FROM football.product_sync_runs r
    WHERE r.sync_type='OFFICIAL_SOURCES' AND r.status='SUCCEEDED'
      AND r.parameters->>'source_operation'='sync'
      AND r.parameters->>'source'=s.publisher_code
      AND r.parameters->>'official_scope'=s.scope_code
      AND r.requested_at > statement_timestamp() + interval '6 hours'
                           - make_interval(hours => s.schedule_interval_hours))
ORDER BY s.publisher_code,s.scope_code"""

# Scopes inspection could move forward: never inspected, inspected by an older repair
# engine, or past the retry time the inspection recorded (a week without one). Scopes an
# Admin rejected or retired are never inspected here.
_DUE_INSPECTIONS = """
SELECT s.publisher_code,s.scope_code FROM football.official_source_scopes s
WHERE s.status IN ('DISCOVERED','INSPECTION_REQUIRED','ACCESS_RESTRICTED','ADAPTER_REQUIRED',
                   'MAPPING_REQUIRED','EXTRACTABLE')
  AND (s.inspected_at IS NULL OR s.inspection->>'engine' IS DISTINCT FROM %s
       OR coalesce((s.inspection->>'next_attempt_at')::timestamptz,
                   s.inspected_at + interval '7 days') <= statement_timestamp())
  AND NOT EXISTS (
    SELECT 1 FROM football.product_sync_runs r
    WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation'='inspect'
      AND r.parameters->>'source'=s.publisher_code
      AND r.parameters->>'official_scope'=s.scope_code
      AND r.requested_at > statement_timestamp() - interval '1 hour')
ORDER BY s.inspected_at NULLS FIRST,s.publisher_code,s.scope_code LIMIT %s"""

_DISCOVERY_DUE = """
SELECT 1 FROM football.official_source_settings WHERE discovery_enabled AND NOT EXISTS (
    SELECT 1 FROM football.product_sync_runs WHERE sync_type='OFFICIAL_SOURCES'
      AND parameters->>'source_operation'='discover'
      AND requested_at > statement_timestamp() + interval '6 hours'
                         - make_interval(hours => discovery_interval_hours))"""


@dataclass(frozen=True, slots=True)
class Job:
    operation: str
    publisher: str | None = None
    scope: str | None = None

    @property
    def label(self) -> str:
        return f"{self.publisher}/{self.scope}" if self.publisher else self.operation


@dataclass(frozen=True, slots=True)
class Outcome:
    job: Job
    status: str  # SUCCEEDED, FAILED, SUSPENDED, BUSY or NOT_STARTED
    issue: str | None = None
    records: int = 0


def sync_official_sources(
    database_url: str, data_root: Path, report: Callable[[str], None]
) -> StepResult:
    """Discover, inspect, then acquire every enabled scope that is due."""
    stop_at = time.monotonic() + TIME_BUDGET.total_seconds()

    def run(job: Job) -> Outcome:
        if time.monotonic() >= stop_at:
            return Outcome(job, "NOT_STARTED")
        return _run_job(database_url, data_root, job)

    outcomes: list[Outcome] = []
    with ThreadPoolExecutor(CONCURRENCY, thread_name_prefix="official") as pool:
        # An inspection can admit a scope, which is then acquired in the same Full Sync.
        for phase, due in (
            ("Discovering sources", _discovery),
            ("Inspecting sources", _inspections),
            ("Acquiring sources", _acquisitions),
        ):
            with _owner(database_url) as connection:
                jobs = due(connection)
            if jobs:
                report(f"{phase} ({len(jobs)})")
                outcomes.extend(pool.map(run, jobs))
    return _summary(outcomes)


def _discovery(connection: psycopg.Connection[Any]) -> list[Job]:
    return [Job("discover")] if connection.execute(_DISCOVERY_DUE).fetchone() else []


def _inspections(connection: psycopg.Connection[Any]) -> list[Job]:
    rows = connection.execute(_DUE_INSPECTIONS, (engine_digest(), MAX_INSPECTIONS)).fetchall()
    return [Job("inspect", *row) for row in rows]


def _acquisitions(connection: psycopg.Connection[Any]) -> list[Job]:
    return [Job("sync", *row) for row in connection.execute(_DUE_SCOPES).fetchall()]


def _summary(outcomes: list[Outcome]) -> StepResult:
    named = {
        status.lower(): [item.job.label for item in outcomes if item.status == status]
        for status in ("SUCCEEDED", "FAILED", "SUSPENDED", "BUSY", "NOT_STARTED")
    }
    acquired = [item for item in outcomes if item.job.operation == "sync"]
    # An inspection that finds a source unusable is a finding, not a failed acquisition.
    failed = [item for item in acquired if item.status == "FAILED"]
    value: dict[str, object] = {
        "status": "COMPLETED",
        "records": sum(item.records for item in acquired),
        **{status: len(labels) for status, labels in named.items()},
        "failed_sources": named["failed"],
        "suspended_sources": named["suspended"],
    }
    if failed and len(failed) == len(acquired):
        value["status"] = "FAILED"
    problems = [f"{item.job.label}: {item.issue}" for item in failed[:5]]
    if len(failed) > len(problems):
        problems.append(f"and {len(failed) - len(problems)} more")
    return StepResult(value, problems)


def _run_job(database_url: str, data_root: Path, job: Job) -> Outcome:
    run_id = uuid4()
    with _owner(database_url) as owner:
        if not _open_run(owner, run_id, job):
            return Outcome(job, "BUSY", "its own run is already active")
    try:
        with _heartbeat(database_url, run_id), _worker(database_url, run_id) as connection:
            summary = run_operation(
                connection,
                job.operation,
                data_root=data_root,
                publisher=job.publisher,
                scope=job.scope,
                run_id=str(run_id),
                scheduled=job.operation == "sync",
            )
        failed = summary.get("status") == "FAILED"
        issue = str(summary.get("issue") or "the operation failed") if failed else None
    except Exception as error:  # one publisher never stops the others
        summary, issue = {"status": "FAILED"}, f"{type(error).__name__}: {error}"
    with _owner(database_url) as owner:
        owner.execute(
            """UPDATE football.product_sync_runs
               SET status=%s,finished_at=clock_timestamp(),summary=%s::jsonb,error_message=%s
               WHERE run_id=%s AND worker_id=%s AND status='RUNNING'""",
            (
                "FAILED" if issue else "SUCCEEDED",
                json.dumps(summary, default=str),
                issue[:4000] if issue else None,
                run_id,
                str(run_id),
            ),
        )
    if issue and issue.startswith(PROVIDER_NOT_PERMITTED):
        return Outcome(job, "SUSPENDED", issue)
    counts = (summary.get("fixtures"), summary.get("results"))
    records = sum(count for count in counts if isinstance(count, int))
    return Outcome(job, "FAILED" if issue else "SUCCEEDED", issue, records)


def _open_run(owner: psycopg.Connection[Any], run_id: UUID, job: Job) -> bool:
    """Claim the job's lane; False when another run of it is active."""
    parameters = {"source_operation": job.operation, "initiator": INITIATOR}
    if job.publisher is not None and job.scope is not None:
        parameters |= {"source": job.publisher, "official_scope": job.scope}
    try:
        owner.execute(
            """INSERT INTO football.product_sync_runs
               (run_id,sync_type,status,parameters,worker_id,heartbeat_at)
               VALUES (%s,'OFFICIAL_SOURCES','QUEUED',%s::jsonb,%s,clock_timestamp())""",
            (run_id, json.dumps(parameters), str(run_id)),
        )
    except psycopg.errors.UniqueViolation:
        return False
    owner.execute(
        """UPDATE football.product_sync_runs
           SET status='RUNNING',started_at=clock_timestamp(),heartbeat_at=clock_timestamp()
           WHERE run_id=%s AND status='QUEUED'""",
        (run_id,),
    )
    return True


def _owner(database_url: str) -> psycopg.Connection[Any]:
    # Runs are opened and closed outside any worker identity: the control guard refuses
    # run updates from a worker's own session (see sync_progress.merge_run_summary).
    return psycopg.connect(database_url, autocommit=True, connect_timeout=10, options="")


def _worker(database_url: str, run_id: UUID) -> psycopg.Connection[Any]:
    """A session fenced by this job's run instead of the Full Sync's: stopping the job
    revokes its writes and nobody else's. Later options override earlier ones."""
    identity = f"-c matchforge.sync_run_id={run_id} -c matchforge.sync_worker_id={run_id}"
    return psycopg.connect(
        database_url,
        autocommit=True,
        options=f"{os.environ.get('PGOPTIONS', '')} {identity}",
        application_name="matchforge-full-sync-official",
    )


@contextmanager
def _heartbeat(database_url: str, run_id: UUID) -> Iterator[None]:
    """Renew the job's lease until it ends; a missed renewal is tried again."""
    done = threading.Event()

    def renew() -> None:
        while not done.wait(HEARTBEAT_SECONDS):
            try:
                with _owner(database_url) as owner:
                    owner.execute(
                        """UPDATE football.product_sync_runs SET heartbeat_at=clock_timestamp()
                           WHERE run_id=%s AND status='RUNNING'""",
                        (run_id,),
                    )
            except psycopg.Error:
                continue

    thread = threading.Thread(target=renew, name=f"official-lease-{run_id}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
