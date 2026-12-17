"""Durable state of one Admin backup job: stages, measured progress, checkpoints, control.

The API owns ``football.backup_jobs`` transitions an administrator asks for (pause,
resume, cancel, retry). The worker owns progress and checkpoints while its run is the
job's current one. Every progress write returns the requested state, so the worker
learns about a pause or a cancellation within a second, from any API process.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import signal
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FrameType, TracebackType
from typing import IO, Any

import psycopg

from scripts.backup_destination import BackupError
from scripts.backup_recovery import WorkMeter
from scripts.capture_architecture_v2_baseline import ROOT

STAGING = ROOT / ".local/backup-staging"

# Share of a whole backup each stage takes, from the operating runs of November 2026.
# Progress inside a stage is measured; these weights make the overall figure an estimate.
STAGES = {
    "PREPARING": 0.02,
    "CAPTURING": 0.28,
    "UPLOADING": 0.25,
    "VERIFYING": 0.18,
    "RESTORING": 0.25,
    "FINALISING": 0.02,
}
WRITE_INTERVAL = 2.0
HEARTBEAT_INTERVAL = 10.0
RATE_WINDOW = 30.0
# 100% is recorded only with the COMPLETED state, after the run itself is persisted.
BEFORE_COMPLETION = 0.999


def overall_progress(stage: str, fraction: float | None) -> float:
    total = 0.0
    for name, weight in STAGES.items():
        if name == stage:
            return min(total + weight * min(max(fraction or 0.0, 0.0), 1.0), BEFORE_COMPLETION)
        total += weight
    raise ValueError(f"unknown backup stage {stage}")


class RateMeter:
    """Throughput over a short window, or None until there is enough to measure."""

    def __init__(self) -> None:
        self.samples: deque[tuple[float, float]] = deque()

    def add(self, at: float, value: float) -> None:
        if self.samples and value < self.samples[-1][1]:
            self.samples.clear()
        self.samples.append((at, value))
        while len(self.samples) > 2 and at - self.samples[0][0] > RATE_WINDOW:
            self.samples.popleft()

    def per_second(self) -> float | None:
        if len(self.samples) < 2:
            return None
        (first, low), (last, high) = self.samples[0], self.samples[-1]
        return (high - low) / (last - first) if last - first >= 5 else None


class JobInterrupted(KeyboardInterrupt):
    """Stop at once. ``reason`` is PAUSING, CANCELLING, TERMINATED or LOST.

    A KeyboardInterrupt, so psycopg cancels the running query, subprocess stops its
    child, and no ``except Exception`` mistakes a stop for a failed file or query.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LocalJob(WorkMeter):
    """A command-line backup: same pipeline, no durable job and no checkpoint reuse."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.marker = "matchforge-run:" + root.name
        self.checkpoint: dict[str, Any] = {}

    def stage(self, name: str, detail: str) -> None:
        del name, detail

    def save(self, **values: Any) -> None:
        self.checkpoint.update(values)

    def discard(self) -> None:
        self.checkpoint = {}

    def event(self, kind: str, **detail: Any) -> None:
        del kind, detail


_WRITE = """
UPDATE football.backup_jobs SET
  state = CASE state WHEN 'QUEUED' THEN 'RUNNING' ELSE state END,
  started_at = coalesce(started_at, clock_timestamp()),
  waiting_reason = NULL, sequence = sequence + 1,
  stage = %(stage)s, stage_progress = %(stage_progress)s,
  overall_progress = %(overall)s, progress_is_estimated = true, detail = %(detail)s,
  bytes_processed = %(processed)s, bytes_total = %(total)s, bytes_uploaded = %(uploaded)s,
  bytes_per_second = %(rate)s, remaining_seconds = %(remaining)s,
  heartbeat_at = clock_timestamp(),
  updated_at = CASE WHEN %(changed)s THEN clock_timestamp() ELSE updated_at END
WHERE job_id = %(job)s AND current_run_id = %(run)s
  AND state IN ('QUEUED', 'RUNNING', 'PAUSING', 'CANCELLING')
RETURNING state, pg_notify('matchforge_backup', job_id::text)
"""


class JobControl(LocalJob):
    """The worker's hold on its job. Use as a context manager on the main thread."""

    def __init__(self, database_url: str, run_id: str, staging: Path = STAGING) -> None:
        self.database_url, self.run_id = database_url, run_id
        with self.connect() as connection:
            row = connection.execute(
                "SELECT job_id::text, checkpoint, overall_progress, bytes_uploaded "
                "FROM football.backup_jobs WHERE current_run_id = %s",
                (run_id,),
            ).fetchone()
        if row is None:
            raise BackupError("INTERRUPTED", "This run no longer owns a backup job.")
        self.job_id, checkpoint, overall, uploaded = row
        super().__init__(staging / self.job_id)
        self.marker = "matchforge-run:" + self.job_id.replace("-", "")
        self.checkpoint = dict(checkpoint)
        # Work that continues from a checkpoint first passes over data it already handled.
        self._floor = float(overall) if self.checkpoint else 0.0
        self._mutex = threading.RLock()
        self._stop = threading.Event()
        self._values: dict[str, Any] = self._blank(
            "PREPARING", "Checking the destination", uploaded
        )
        self._upload_base = 0
        self._rate, self._pace = RateMeter(), RateMeter()
        self._changed = True
        self._written = 0.0
        self._stage_started_at = time.monotonic()
        self._interrupted: str | None = None
        self._sampler: Callable[[], None] | None = None
        self._lock: IO[str] | None = None
        self._thread = threading.Thread(target=self._supervise, daemon=True)
        self._connection: psycopg.Connection[Any] | None = None
        self._handlers: dict[int, Any] = {}

    @property
    def current_stage(self) -> str:
        return str(self._values["stage"])

    def connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(
            self.database_url,
            autocommit=True,
            application_name="matchforge-backup-control",
            connect_timeout=10,
            options="-c statement_timeout=15000 -c lock_timeout=5000",
        )

    @staticmethod
    def _blank(stage: str, detail: str, uploaded: int | None) -> dict[str, Any]:
        return {
            "stage": stage,
            "detail": detail,
            "stage_progress": None,
            "processed": None,
            "total": None,
            "uploaded": uploaded,
            "rate": None,
            "remaining": None,
        }

    # Ownership and signals -------------------------------------------------------

    def __enter__(self) -> JobControl:
        self._handlers = {
            number: signal.signal(number, self._on_signal)
            for number in (signal.SIGUSR1, signal.SIGTERM)
        }
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._acquire_staging()
            self._write()
            self._thread.start()
            self._raise_if_interrupted()
        except BaseException:
            self._release()
            raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._release()

    def _release(self) -> None:
        for number in self._handlers:
            signal.signal(number, signal.SIG_IGN)
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=30)
        if self._connection is not None:
            self._connection.close()
        if self._lock is not None:
            self._lock.close()
        for number, handler in self._handlers.items():
            signal.signal(number, handler)

    def _acquire_staging(self, patience: float = 90.0) -> None:
        """Wait for an attempt that lost its lease to leave the staged files."""
        self._lock = (self.root.parent / f"{self.job_id}.lock").open("a")
        deadline = time.monotonic() + patience
        while True:
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise BackupError(
                        "INTERRUPTED", "The previous attempt has not released its files yet."
                    ) from None
                time.sleep(0.5)

    def _on_signal(self, number: int, _frame: FrameType | None) -> None:
        # Cleanup after the first stop must not be interrupted by a second one.
        signal.signal(signal.SIGUSR1, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise JobInterrupted(
            "TERMINATED" if number == signal.SIGTERM else self._interrupted or "LOST"
        )

    def _raise_if_interrupted(self) -> None:
        if self._interrupted is not None:
            signal.signal(signal.SIGUSR1, signal.SIG_IGN)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            raise JobInterrupted(self._interrupted)

    # Progress --------------------------------------------------------------------

    def stage(self, name: str, detail: str) -> None:
        now = time.monotonic()
        with self._mutex:
            previous = self._values["stage"]
            elapsed = round(now - self._stage_started_at, 3)
            self._stage_started_at = now
            self._values = self._blank(name, detail, self._values["uploaded"])
            if name == "UPLOADING":
                self._upload_base = self._values["uploaded"] = self._values["uploaded"] or 0
            if name == "CAPTURING":  # Only a new database copy gives up earlier progress.
                self._floor = 0.0
            self._rate, self._pace = RateMeter(), RateMeter()
            self._changed = True
        if previous != name:
            self.event("STAGE_FINISHED", stage=previous, duration_seconds=elapsed)
        self.event("STAGE_STARTED", stage=name)
        self._write()

    def detail(self, text: str) -> None:
        """Name work inside the stage whose size is not known, so it shows no percentage."""
        with self._mutex:
            self._values["detail"] = text
            self._values["rate"] = self._values["remaining"] = None
            self._rate, self._pace = RateMeter(), RateMeter()
            self._changed = True

    def measure(
        self,
        done: int,
        total: int | None,
        *,
        estimated: bool = False,
        uploaded: int | None = None,
    ) -> None:
        now = time.monotonic()
        with self._mutex:
            values = self._values
            effective_total = total
            if total and estimated and done > total:
                # Actual size exceeded the estimate; expand total and clear 99% cap.
                effective_total = done
                values["stage_progress"] = None
            elif total:
                limit = 0.99 if estimated else 1.0
                fraction = min(done / total, limit)
                values["stage_progress"] = max(values["stage_progress"] or 0.0, fraction)
            values["processed"], values["total"] = done, effective_total
            if uploaded is not None:
                values["uploaded"] = self._upload_base + uploaded
            self._rate.add(now, done if uploaded is None else uploaded)
            self._pace.add(now, done)
            values["rate"] = self._rate.per_second()
            pace = self._pace.per_second()
            left = (effective_total or 0) - done
            values["remaining"] = int(left / pace) if pace and left > 0 else None
            self._changed = True

    @contextlib.contextmanager
    def sample(self, sampler: Callable[[], None]) -> Iterator[None]:
        """Let the supervisor measure work done by a child process."""
        self._sampler = sampler
        try:
            yield
        finally:
            self._sampler = None

    def _write(self) -> None:
        with self._mutex:
            values = {
                **self._values,
                "overall": max(
                    self._floor,
                    overall_progress(self._values["stage"], self._values["stage_progress"]),
                ),
                "changed": self._changed,
                "job": self.job_id,
                "run": self.run_id,
            }
            self._changed = False
            if self._connection is None or self._connection.closed:
                self._connection = self.connect()
            row = self._connection.execute(_WRITE, values).fetchone()
            self._written = time.monotonic()
        state = row[0] if row else "LOST"
        if state != "RUNNING":
            self._interrupted = self._interrupted or state

    def _supervise(self) -> None:
        announced = False
        while not self._stop.wait(1.0):
            try:
                if (sampler := self._sampler) is not None:
                    sampler()
                due = WRITE_INTERVAL if self._changed else HEARTBEAT_INTERVAL
                if time.monotonic() - self._written >= due:
                    self._write()
                elif not announced:
                    self._poll()
            except (psycopg.Error, OSError):
                # The API's run lease decides when a worker without a database is dead.
                with self._mutex:
                    if self._connection is not None:
                        self._connection.close()
                continue
            if self._interrupted is not None and not announced:
                announced = True
                os.kill(os.getpid(), signal.SIGUSR1)

    def _poll(self) -> None:
        with self._mutex:
            if self._connection is None or self._connection.closed:
                self._connection = self.connect()
            row = self._connection.execute(
                "SELECT state FROM football.backup_jobs WHERE job_id = %s AND current_run_id = %s",
                (self.job_id, self.run_id),
            ).fetchone()
        if row is None or row[0] in ("PAUSING", "CANCELLING"):
            self._interrupted = self._interrupted or (row[0] if row else "LOST")

    # Durable records -------------------------------------------------------------

    def _execute(self, query: str, parameters: tuple[Any, ...]) -> None:
        with self.connect() as connection:
            if connection.execute(query, parameters).rowcount != 1:
                raise BackupError("INTERRUPTED", "This run no longer owns the backup job.")

    def save(self, **values: Any) -> None:
        """Persist a checkpoint. Call only after the work it names is durable."""
        self.checkpoint.update(values)
        self._execute(
            "UPDATE football.backup_jobs SET checkpoint = %s "
            "WHERE job_id = %s AND current_run_id = %s",
            (json.dumps(self.checkpoint), self.job_id, self.run_id),
        )

    def discard(self) -> None:
        """Drop the checkpoint and staged files, so the next attempt starts over."""
        self.checkpoint = {}
        with self._mutex:
            self._floor, self._values["uploaded"] = 0.0, None
        self.save()
        remove_staged(self.root)
        self.root.mkdir(mode=0o700)

    def event(self, kind: str, **detail: Any) -> None:
        stage = detail.pop("stage", self._values["stage"])
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO football.backup_events(job_id, kind, stage, actor, detail) "
                "VALUES (%s, %s, %s, 'worker', %s)",
                (self.job_id, kind, stage, json.dumps(detail)),
            )


def remove_staged(root: Path) -> None:
    """Remove one job's staged files, never through a link."""
    if root.is_symlink():
        raise BackupError("INCOMPLETE", "The staging directory is a link; remove it by hand.")
    if root.exists():
        shutil.rmtree(root)
