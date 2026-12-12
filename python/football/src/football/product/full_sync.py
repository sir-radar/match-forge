"""Stage order, progress and resume state of one Full Sync (``sync-all``).

The caller names the stages and their provider steps; this module runs them in that
order, records what happened to each step, and publishes the record on the admin run
after every change. A later stage starts only once every step of the earlier ones has
ended, whatever the outcome, so one failing provider neither blocks nor hides the rest.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from threading import Lock
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.provider_admission import PROVIDER_NOT_PERMITTED

PIPELINE_VERSION = 1
# A retry keeps a finished step only while its data is still recent.
RESUME_WINDOW = timedelta(hours=6)
LANE_POLL_SECONDS = 5.0

StepOperation = Callable[[], object]
Publisher = Callable[[dict[str, Any]], None]


@dataclass(frozen=True, slots=True)
class FullSyncStep:
    """One provider or refresh. ``derived`` steps read what earlier steps acquired, so
    a retry repeats them whenever any earlier step acquired something new."""

    name: str
    label: str
    operation: StepOperation
    derived: bool = False


class FullSyncPipeline:
    def __init__(
        self,
        stages: Sequence[tuple[str, str]],
        *,
        window: tuple[date, date],
        errors: dict[str, str],
        publish: Publisher,
        previous: dict[str, Any] | None = None,
    ) -> None:
        self.errors = errors
        self._publish = publish
        self._lock = Lock()
        self._new_data = False
        self._window = {"from_date": window[0].isoformat(), "date": window[1].isoformat()}
        self._finished_before = _reusable_steps(previous, self._window)
        self._stages: list[dict[str, Any]] = [
            {
                "name": name,
                "label": label,
                "status": "PENDING",
                "started_at": None,
                "finished_at": None,
                "steps": [],
            }
            for name, label in stages
        ]
        self._current: dict[str, Any] | None = None

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        stage = next(item for item in self._stages if item["name"] == name)
        with self._lock:
            stage.update(status="RUNNING", started_at=_now())
            self._current = stage
            self._publish(self._snapshot())
        yield
        with self._lock:
            stage.update(status=_combined(stage["steps"]), finished_at=_now())
            self._current = None
            self._publish(self._snapshot())

    def run(self, *chains: Sequence[FullSyncStep]) -> dict[str, object]:
        """Run the chains at once and each chain's steps in order; return every result."""
        if len(chains) == 1:
            return self._chain(chains[0])
        results: dict[str, object] = {}
        with ThreadPoolExecutor(max_workers=len(chains), thread_name_prefix="full-sync") as pool:
            for future in [pool.submit(self._chain, chain) for chain in chains]:
                results.update(future.result())
        return results

    def finish(self) -> dict[str, Any]:
        """The final record, with the outcome of the whole pipeline."""
        with self._lock:
            return self._snapshot() | {"outcome": _outcome(self._stages)}

    def _chain(self, chain: Sequence[FullSyncStep]) -> dict[str, object]:
        return {step.name: self._step(step) for step in chain}

    def _step(self, step: FullSyncStep) -> object:
        with self._lock:
            assert self._current is not None, "a step runs inside a stage"
            earlier = self._finished_before.get(step.name)
            if earlier is not None and not (step.derived and self._new_data):
                self._current["steps"].append({**earlier, "label": step.label, "reused": True})
                self._publish(self._snapshot())
                return None
            record: dict[str, Any] = {
                "name": step.name,
                "label": step.label,
                "status": "RUNNING",
                "started_at": _now(),
                "finished_at": None,
                "duration_seconds": None,
            }
            self._current["steps"].append(record)
            self._publish(self._snapshot())
        started = time.monotonic()
        result: object = None
        try:
            result = step.operation()
        except Exception as error:  # one step never stops the independent ones
            self.errors[step.name] = f"{type(error).__name__}: {error}"
        with self._lock:
            record.update(_step_outcome(result, self.errors.get(step.name)))
            record.update(finished_at=_now(), duration_seconds=round(time.monotonic() - started, 3))
            if record["status"] in {"SUCCEEDED", "PARTIAL"}:
                self._new_data = True
            self._publish(self._snapshot())
        return result

    def _snapshot(self) -> dict[str, Any]:
        return {
            "version": PIPELINE_VERSION,
            "window": self._window,
            "outcome": "RUNNING",
            "stages": [
                {**stage, "steps": [dict(step) for step in stage["steps"]]}
                for stage in self._stages
            ],
        }


def previous_pipeline(connection: Connection[Any], run_id: UUID | None) -> dict[str, Any] | None:
    """The pipeline record of the run this one retries, if any."""
    if run_id is None:
        return None
    row = connection.execute(
        """SELECT earlier.summary->'pipeline'
           FROM football.product_sync_runs run
           JOIN football.product_sync_runs earlier
             ON earlier.run_id::text=run.parameters->>'retry_of_run_id'
            AND earlier.sync_type=run.sync_type
           WHERE run.run_id=%s""",
        (run_id,),
    ).fetchone()
    connection.commit()
    return row[0] if row and isinstance(row[0], dict) else None


def acquire_or_join(
    connection: Connection[Any],
    sync_type: str,
    window: tuple[date, date],
    acquire: Callable[[], dict[str, object]],
    *,
    wait: timedelta,
    report: Callable[[str], None],
) -> dict[str, object]:
    """Acquire, unless the provider's own lane is already doing the same work.

    The scheduled syncs hold their lanes most of the time and win the shared request
    budget. A running one that covers ``window`` is awaited and its result used, so the
    same listings are never read twice at once. ``acquire`` may still return DEFERRED
    when the schedule starts mid-way; the run that displaced it is then awaited.
    """
    deadline = time.monotonic() + wait.total_seconds()
    joined = _await_lane(connection, sync_type, window, deadline, wait, report)
    if joined is not None and joined["status"] != "NOT_COVERED":
        return joined
    result = acquire()
    if result.get("status") != "DEFERRED":
        return result
    joined = _await_lane(connection, sync_type, window, deadline, wait, report)
    return joined if joined is not None and joined["status"] != "NOT_COVERED" else result


def _await_lane(
    connection: Connection[Any],
    sync_type: str,
    window: tuple[date, date],
    deadline: float,
    wait: timedelta,
    report: Callable[[str], None],
) -> dict[str, object] | None:
    row = connection.execute(
        """SELECT run_id,requested_date,parameters FROM football.product_sync_runs
           WHERE sync_type=%s AND status IN ('QUEUED','RUNNING') AND worker_id IS NOT NULL
           ORDER BY (status='RUNNING') DESC,requested_at LIMIT 1""",
        (sync_type,),
    ).fetchone()
    connection.commit()
    if row is None:
        return None
    run_id, requested, parameters = row
    report("Waiting for its sync that is already running")
    while True:
        state = connection.execute(
            "SELECT status FROM football.product_sync_runs WHERE run_id=%s", (run_id,)
        ).fetchone()
        connection.commit()
        status = None if state is None else str(state[0])
        if status not in {"QUEUED", "RUNNING"}:
            break
        if time.monotonic() >= deadline:
            minutes = round(wait.total_seconds() / 60)
            return {
                "status": "TIMED_OUT",
                "run_id": str(run_id),
                "error": f"its own sync was still running after {minutes} minutes",
            }
        time.sleep(LANE_POLL_SECONDS)
    covered = status == "SUCCEEDED" and _covers(requested, parameters, window)
    return {"status": "JOINED" if covered else "NOT_COVERED", "run_id": str(run_id)}


def _covers(requested: date | None, parameters: dict[str, Any], window: tuple[date, date]) -> bool:
    """Whether a lane run read every day of ``window``; without dates a run reads
    yesterday through tomorrow."""
    if parameters.get("competition") or parameters.get("mode") not in (None, "all"):
        return False
    today = datetime.now(UTC).date()
    text = parameters.get("from_date")
    first = date.fromisoformat(text) if text else requested or today - timedelta(days=1)
    return first <= window[0] and window[1] <= (requested or today + timedelta(days=1))


def _reusable_steps(
    previous: dict[str, Any] | None, window: dict[str, str]
) -> dict[str, dict[str, Any]]:
    if (
        not previous
        or previous.get("version") != PIPELINE_VERSION
        or previous.get("window") != window
    ):
        return {}
    oldest = datetime.now(UTC) - RESUME_WINDOW
    return {
        step["name"]: step
        for stage in previous["stages"]
        for step in stage["steps"]
        if step["status"] == "SUCCEEDED" and datetime.fromisoformat(step["finished_at"]) >= oldest
    }


def _step_outcome(result: object, error: str | None) -> dict[str, Any]:
    status = result.get("status") if isinstance(result, dict) else None
    if status == PROVIDER_NOT_PERMITTED:
        assert isinstance(result, dict)
        return {"status": "SKIPPED", "detail": result.get("reason")}
    if status == "TIMED_OUT":
        return {"status": "TIMED_OUT", "detail": error}
    if error is not None:
        # Something usable came back beside the failure only when a result exists.
        partial = result is not None and status != "FAILED"
        return {"status": "PARTIAL" if partial else "FAILED", "detail": error[:500]}
    if status == "DEFERRED":
        return {"status": "DEFERRED", "detail": "its scheduled sync has priority"}
    if status == "JOINED":
        return {"status": "SUCCEEDED", "detail": "completed by its sync that was already running"}
    return {"status": "SUCCEEDED"}


def _combined(steps: Sequence[dict[str, Any]]) -> str:
    states = {step["status"] for step in steps} - {"SKIPPED"}
    if states <= {"SUCCEEDED"}:
        return "SUCCEEDED" if states else "SKIPPED"
    return "PARTIAL" if states & {"SUCCEEDED", "PARTIAL", "DEFERRED"} else "FAILED"


def _outcome(stages: Sequence[dict[str, Any]]) -> str:
    steps = [step for stage in stages for step in stage["steps"]]
    internal = next((s["status"] for s in steps if s["name"] == "forecasts"), None)
    return "FAILED" if internal == "FAILED" else _combined(steps)


def _now() -> str:
    return datetime.now(UTC).isoformat()
