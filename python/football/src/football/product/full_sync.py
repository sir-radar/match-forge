"""Dependency-aware scheduling, progress and resume state of one Full Sync (``sync-all``).

The caller declares steps and what each one needs. The scheduler starts a step once its
needs have ended, whatever their outcome, so one failing provider neither blocks nor
hides the rest. A step that cannot run yet goes back to the queue and leaves its slot to
another one. Every change is published on the admin run, so progress is always the
persisted execution state.
"""

from __future__ import annotations

import os
import random
import re
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from urllib.error import HTTPError, URLError
from uuid import UUID

import psycopg
from psycopg import Connection

from football.product.history_requests import HistoryDeferred
from football.product.provider_admission import (
    PROVIDER_NOT_PERMITTED,
    ProviderSuspendedError,
    suspended_skip,
)
from football.providers.base import ProviderFetchError

PIPELINE_VERSION = 1
# A retry keeps a finished step only while its data is still recent.
RESUME_WINDOW = timedelta(hours=6)
POLL_SECONDS = 5.0
MAX_ATTEMPTS = 3
BACKOFF_INITIAL_SECONDS = 30.0
BACKOFF_MAX_SECONDS = 300.0
# Steps at once, and while PostgreSQL or the host is under pressure.
MAX_CONCURRENCY = 4
PRESSURED_CONCURRENCY = 2
LOCK_WAITERS_LIMIT = 6
CONNECTIONS_LIMIT = 0.75
LOAD_PER_CPU_LIMIT = 4.0

USABLE = frozenset({"SUCCEEDED", "PARTIAL"})
_TERMINAL = USABLE | {"FAILED", "TIMED_OUT", "SKIPPED", "DEFERRED"}


@dataclass(frozen=True, slots=True)
class Hold:
    """Why a step may not start now, and when it may if that is known."""

    reason: str
    until: datetime | None = None


# None starts the step, a Hold queues it, and a result finishes it without running.
Gate = Callable[[], Hold | dict[str, object] | None]


@dataclass(frozen=True, slots=True)
class StepResult:
    """What a step returned, and the failures it reports beside it."""

    value: object
    problems: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class FullSyncStep:
    """One provider or refresh.

    ``after`` must end first. ``inputs`` are awaited for at most ``input_wait`` longer;
    the step then starts without them and records which were missing. ``any_of`` defers
    the step when every provider it names failed. A ``derived`` step reads what its needs
    acquired, so a retry repeats it when one of them acquired something new. ``follows``
    runs the step only if an input that step started without arrived in the end.
    ``patience`` bounds how long holds and retries may keep the step queued.
    """

    name: str
    label: str
    stage: str
    operation: Callable[[], StepResult]
    after: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()
    input_wait: timedelta = timedelta()
    any_of: tuple[str, ...] = ()
    derived: bool = False
    follows: str | None = None
    gate: Gate | None = None
    patience: timedelta = timedelta(minutes=20)
    disabled: str | None = None
    last_succeeded_at: str | None = None
    # What runs this step on its own, so an Admin can retry it alone.
    sync_type: str | None = None


@dataclass(slots=True)
class _State:
    """Scheduling state of one step; ``record`` is the published part."""

    record: dict[str, Any]
    needs_ended: float | None = None
    deadline: float | None = None
    not_before: float = 0.0
    started: float | None = None
    result: object = None
    brought_data: bool = False
    missing: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return str(self.record["status"])

    @property
    def ended(self) -> bool:
        return self.status in _TERMINAL


class FullSyncPipeline:
    def __init__(
        self,
        stages: Sequence[tuple[str, str]],
        steps: Sequence[FullSyncStep],
        *,
        window: tuple[date, date],
        publish: Callable[[dict[str, Any]], None],
        pressure: Callable[[], str | None] = lambda: None,
        previous: dict[str, Any] | None = None,
    ) -> None:
        self.errors: dict[str, str] = {}
        self._stages = stages
        self._steps = {step.name: step for step in steps}
        self._publish = publish
        self._pressure = pressure
        self._window = {"from_date": window[0].isoformat(), "date": window[1].isoformat()}
        self._finished_before = _reusable_steps(previous, self._window)
        self._published: dict[str, Any] | None = None
        self._states: dict[str, _State] = {}
        for step in steps:
            # Needing only earlier steps also rules out cycles.
            unknown = {*step.after, *step.inputs, *step.any_of} - self._states.keys()
            if unknown:
                raise ValueError(f"{step.name} needs steps not declared before it: {unknown}")
            self._states[step.name] = _State(_new_record(step))

    def run(self) -> dict[str, object]:
        """Run every step as soon as it may start; return each step's result."""
        running: dict[Future[StepResult], str] = {}
        with ThreadPoolExecutor(MAX_CONCURRENCY, thread_name_prefix="full-sync") as pool:
            while not all(state.ended for state in self._states.values()):
                starting = list(self._startable(len(running)))
                # Published first: a provider's schedule must see the step before it reads.
                self._publish_changes()
                for name in starting:
                    running[pool.submit(self._steps[name].operation)] = name
                if not running:
                    if not all(state.ended for state in self._states.values()):
                        time.sleep(POLL_SECONDS)
                    continue
                done, _ = wait(running, timeout=POLL_SECONDS, return_when=FIRST_COMPLETED)
                for future in done:
                    self._finish(running.pop(future), future)
        self._publish_changes()
        return {name: state.result for name, state in self._states.items()}

    def record(self) -> dict[str, Any]:
        """The published record, with the outcome of the whole pipeline once it ended."""
        stages = []
        for name, label in self._stages:
            steps = [
                dict(self._states[step.name].record)
                for step in self._steps.values()
                if step.stage == name
            ]
            stages.append({"name": name, "label": label, **_stage_summary(steps), "steps": steps})
        ended = all(state.ended for state in self._states.values())
        return {
            "version": PIPELINE_VERSION,
            "window": self._window,
            "outcome": _outcome(stages) if ended else "RUNNING",
            "stages": stages,
        }

    def _publish_changes(self) -> None:
        record = self.record()
        if record != self._published:
            self._published = record
            self._publish(record)

    def _startable(self, running: int) -> Iterator[str]:
        """Settle or yield every step that may start, up to the concurrency limit."""
        pressure: str | None = None
        checked = False
        settled = True
        while settled:  # ending one step here can release others at once
            settled = False
            for name, step in self._steps.items():
                state = self._states[name]
                if state.ended or state.status == "RUNNING" or not self._needs_ended(step, state):
                    continue
                if self._settle(step, state):
                    settled = True
                    continue
                if time.monotonic() < state.not_before:
                    continue
                if running >= PRESSURED_CONCURRENCY and not checked:
                    pressure, checked = self._pressure(), True
                limit = PRESSURED_CONCURRENCY if pressure else MAX_CONCURRENCY
                if running >= limit:
                    state.record["detail"] = f"Waiting for a free slot{_because(pressure)}"
                    continue
                if state.deadline is None:  # time spent queued for a slot is not its own
                    state.deadline = time.monotonic() + step.patience.total_seconds()
                if not self._gate_open(step, state):
                    settled = settled or state.ended
                    continue
                state.started = time.monotonic()
                state.record.update(
                    status="RUNNING",
                    started_at=state.record["started_at"] or _now(),
                    attempts=state.record["attempts"] + 1,
                    detail=self._started_without(state),
                    next_retry_at=None,
                )
                running += 1
                yield name

    def _needs_ended(self, step: FullSyncStep, state: _State) -> bool:
        if not all(self._states[name].ended for name in step.after):
            return False
        now = time.monotonic()
        if state.needs_ended is None:
            state.needs_ended = now
        late = [name for name in step.inputs if not self._states[name].ended]
        if late and now < state.needs_ended + step.input_wait.total_seconds():
            return False
        if "missing_inputs" not in state.record:
            state.missing = [
                name
                for name in (*step.after, *step.inputs)
                if self._states[name].status in _MISSING
            ]
            state.record["missing_inputs"] = list(state.missing)
        return True

    def _settle(self, step: FullSyncStep, state: _State) -> bool:
        """End a step that has nothing to run."""
        if state.record["attempts"]:
            return False
        if step.disabled is not None:
            return self._end(state, "SKIPPED", step.disabled, "DISABLED")
        earlier = self._finished_before.get(step.name)
        needs = [self._states[name] for name in (*step.after, *step.inputs)]
        if earlier is not None and not (step.derived and any(n.brought_data for n in needs)):
            label, last = state.record["label"], state.record["last_succeeded_at"]
            state.record.update(
                earlier,
                label=label,
                last_succeeded_at=last,
                sync_type=step.sync_type,
                reused=True,
            )
            return True
        if step.follows is not None:
            missing = self._states[step.follows].record.get("missing_inputs", ())
            if not any(self._states[name].status in USABLE for name in missing):
                return self._end(state, "SKIPPED", "no input arrived late")
        asked = [self._states[name] for name in step.any_of]
        asked = [need for need in asked if need.status != "SKIPPED"]
        if asked and all(need.status in _MISSING and need.ended for need in asked):
            labels = ", ".join(need.record["label"] for need in asked)
            return self._end(state, "DEFERRED", f"none of its inputs could be refreshed: {labels}")
        return False

    def _gate_open(self, step: FullSyncStep, state: _State) -> bool:
        if step.gate is None:
            return True
        try:
            answer = step.gate()
        except psycopg.Error as error:
            answer = Hold(f"could not check its sync lane ({type(error).__name__})")
        if answer is None:
            return True
        if isinstance(answer, Hold):
            self._hold(state, answer)
            return False
        state.result = answer
        state.brought_data = True
        self._end(state, "SUCCEEDED", "completed by its own sync that was already running")
        return False

    def _hold(self, state: _State, hold: Hold) -> None:
        assert state.deadline is not None
        until = hold.until
        seconds = POLL_SECONDS
        if until is not None:
            seconds = max(0.0, (until - datetime.now(UTC)).total_seconds())
        if until is not None and time.monotonic() + seconds > state.deadline:
            self._end(state, "DEFERRED", hold.reason, "UNAVAILABLE")
            state.record["next_retry_at"] = until.isoformat()
            return
        if time.monotonic() >= state.deadline:
            self._end(state, "TIMED_OUT", f"gave up waiting: {hold.reason}")
            self.errors[state.record["name"]] = state.record["detail"]
            return
        state.not_before = time.monotonic() + seconds
        state.record.update(
            status="WAITING",
            detail=hold.reason,
            next_retry_at=until.isoformat() if until is not None else None,
        )

    def _finish(self, name: str, future: Future[StepResult]) -> None:
        state = self._states[name]
        assert state.started is not None
        spent = state.record["duration_seconds"] or 0.0
        state.record["duration_seconds"] = round(spent + time.monotonic() - state.started, 3)
        try:
            result = future.result()
        except ProviderSuspendedError as error:
            result = StepResult(suspended_skip(error))
        except HistoryDeferred as deferred:
            if str(deferred) == "LIVE_SYNC_HAS_PRIORITY":
                # It started meanwhile: the step's gate follows it from here.
                self._hold(state, Hold("its scheduled sync has priority"))
            else:
                self._hold(state, Hold(str(deferred), deferred.until))
            return
        except Exception as error:  # one step never stops the independent ones
            self._failed(state, error)
            return
        state.result = result.value
        state.record["records"] = step_records(result.value)
        status = result.value.get("status") if isinstance(result.value, dict) else None
        if status == PROVIDER_NOT_PERMITTED:
            reason = str(cast(dict[str, object], result.value).get("reason"))
            self._end(state, "SKIPPED", reason, "SUSPENDED")
        elif result.problems:
            detail = "; ".join(result.problems)
            self.errors[name] = detail
            state.brought_data = status != "FAILED"
            self._end(state, "PARTIAL" if state.brought_data else "FAILED", detail)
        else:
            state.brought_data = True
            self._end(state, "SUCCEEDED", self._started_without(state))

    def _failed(self, state: _State, error: Exception) -> None:
        detail = f"{type(error).__name__}: {error}"
        attempts = state.record["attempts"]
        assert state.deadline is not None
        if transient(error) and attempts < MAX_ATTEMPTS:
            delay = retry_delay(attempts)
            if time.monotonic() + delay <= state.deadline:
                state.not_before = time.monotonic() + delay
                state.record.update(
                    status="RETRYING",
                    detail=detail[:500],
                    next_retry_at=(datetime.now(UTC) + timedelta(seconds=delay)).isoformat(),
                )
                return
        self.errors[state.record["name"]] = detail
        self._end(state, "FAILED", detail)

    def _started_without(self, state: _State) -> str | None:
        labels = [self._steps[name].label for name in state.missing]
        return f"started without: {', '.join(labels)}" if labels else None

    @staticmethod
    def _end(state: _State, status: str, detail: str | None, reason: str | None = None) -> bool:
        state.record.update(
            status=status,
            reason=reason,
            detail=detail[:500] if detail else None,
            finished_at=_now(),
            next_retry_at=None,
        )
        return True


# Needs a step did without: still under way, or ended without usable data.
_MISSING = frozenset(
    {"PENDING", "RUNNING", "WAITING", "RETRYING", "FAILED", "TIMED_OUT", "DEFERRED"}
)


_SERVER_ERROR = re.compile(r"\bhttp_status=(?:none|408|5\d\d)\b")


def transient(error: BaseException) -> bool:
    """Whether trying again soon can help: locks, timeouts, lost connections and
    server errors. A refusal (401, 403, 429) or a defect is never repeated here."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, HTTPError):
            return cause.code >= 500
        if isinstance(cause, psycopg.OperationalError | ConnectionError | TimeoutError | URLError):
            return True
        cause = cause.__cause__
    # The pooled transport states the status only in its message.
    return isinstance(error, ProviderFetchError) and bool(_SERVER_ERROR.search(str(error)))


def retry_delay(attempts: int) -> float:
    """Exponential backoff after ``attempts`` tries, with jitter so that steps stopped
    by the same lock do not all return together."""
    ceiling = min(BACKOFF_MAX_SECONDS, BACKOFF_INITIAL_SECONDS * 2 ** (attempts - 1))
    return float(ceiling * random.uniform(0.5, 1.0))  # noqa: S311


def resource_pressure(connection: Connection[Any]) -> str | None:
    """Why fewer steps should run at once now, if so."""
    row = connection.execute(
        """SELECT count(*) FILTER (WHERE wait_event_type='Lock'),
                  count(*)::float8/current_setting('max_connections')::float8
           FROM pg_stat_activity WHERE backend_type='client backend'"""
    ).fetchone()
    if row is not None and row[0] >= LOCK_WAITERS_LIMIT:
        return f"{row[0]} database sessions are waiting for locks"
    if row is not None and row[1] >= CONNECTIONS_LIMIT:
        return "most database connections are in use"
    load = os.getloadavg()[0] / (os.cpu_count() or 1)
    return f"host load is {load:.1f} per CPU" if load >= LOAD_PER_CPU_LIMIT else None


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


def last_successes(connection: Connection[Any]) -> dict[str, str]:
    """When each sync type, and each Full Sync step by name, last succeeded."""
    row = connection.execute(
        """SELECT jsonb_object_agg(name,finished) FROM (
             SELECT sync_type AS name,max(finished_at) AS finished
             FROM football.product_sync_runs WHERE status='SUCCEEDED' GROUP BY sync_type
             UNION ALL
             SELECT step->>'name',max((step->>'finished_at')::timestamptz)
             FROM football.product_sync_runs run,
               jsonb_path_query(run.summary,'$.pipeline.stages[*].steps[*]') step
             WHERE run.sync_type='ALL_DATA' AND step->>'status'='SUCCEEDED'
             GROUP BY 1) successes"""
    ).fetchone()
    connection.commit()
    return dict(row[0]) if row and row[0] else {}


class LaneGate:
    """Opens once the provider's own lane is free.

    The scheduled syncs hold their lanes most of the time and win the shared request
    budget. A running one is followed, and its result used when it succeeded and covered
    ``window``, so the same listings are never read twice at once.
    """

    def __init__(
        self,
        connect: Callable[[], Connection[Any]],
        sync_type: str,
        window: tuple[date, date],
        held_until: datetime | None = None,
    ) -> None:
        self._connect = connect
        self._sync_type = sync_type
        self._window = window
        self._held_until = held_until
        self._followed: UUID | None = None

    def __call__(self) -> Hold | dict[str, object] | None:
        if self._held_until is not None and self._held_until > datetime.now(UTC):
            return Hold("the provider keeps refusing access", self._held_until)
        with self._connect() as connection:
            if self._followed is not None:
                row = connection.execute(
                    """SELECT status,requested_date,parameters
                       FROM football.product_sync_runs WHERE run_id=%s""",
                    (self._followed,),
                ).fetchone()
                if row is not None and row[0] in {"QUEUED", "RUNNING"}:
                    return Hold(_LANE_BUSY)
                followed, self._followed = self._followed, None
                if (
                    row is not None
                    and row[0] == "SUCCEEDED"
                    and _covers(row[1], row[2], self._window)
                ):
                    return {"status": "JOINED", "run_id": str(followed)}
            row = connection.execute(
                """SELECT run_id FROM football.product_sync_runs
                   WHERE sync_type=%s AND status IN ('QUEUED','RUNNING') AND worker_id IS NOT NULL
                   ORDER BY (status='RUNNING') DESC,requested_at LIMIT 1""",
                (self._sync_type,),
            ).fetchone()
        if row is None:
            return None
        self._followed = row[0]
        return Hold(_LANE_BUSY)


_LANE_BUSY = "its own sync is already running"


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


def _new_record(step: FullSyncStep) -> dict[str, Any]:
    return {
        "name": step.name,
        "label": step.label,
        "status": "PENDING",
        "started_at": None,
        "finished_at": None,
        "duration_seconds": None,
        "attempts": 0,
        "detail": None,
        "next_retry_at": None,
        "last_succeeded_at": step.last_succeeded_at,
        "sync_type": step.sync_type,
        # Why it did not run, when that is a setting or the provider rather than a fault:
        # DISABLED, SUSPENDED or UNAVAILABLE.
        "reason": None,
        "records": None,
    }


# What each kind of sync calls the records it read and the ones it could use.
_RECORD_COUNTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("fetched", ("mapped", "matched")),
    ("matches_parsed", ("matches_inserted", "matches_existing")),
    ("records", ("records",)),
    ("fixtures", ("fixtures",)),
)


def step_records(value: object) -> dict[str, int | None] | None:
    """How many records a step acquired and processed, where its result says so."""
    if isinstance(value, int) and not isinstance(value, bool):
        return {"acquired": None, "processed": value}
    if not isinstance(value, dict):
        return None
    sources = value.get("sources")
    if isinstance(sources, list):
        return {"acquired": _total(sources, "detected"), "processed": _total(sources, "parsed")}
    summary = value.get("summary")
    counts = summary if isinstance(summary, dict) else value
    for acquired, processed in _RECORD_COUNTS:
        if isinstance(counts.get(acquired), int):
            return {
                "acquired": counts[acquired],
                "processed": sum(_total([counts], key) for key in processed),
            }
    return None


def _total(rows: Sequence[object], key: str) -> int:
    values = (row.get(key) for row in rows if isinstance(row, dict))
    return sum(value for value in values if isinstance(value, int))


def _stage_summary(steps: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Stages overlap, so each one's state is read from its steps."""
    states = {step["status"] for step in steps}
    started = [step["started_at"] for step in steps if step["started_at"]]
    if states <= _TERMINAL:
        return {
            "status": _combined(steps),
            "started_at": min(started, default=None),
            "finished_at": max((step["finished_at"] for step in steps), default=None),
        }
    return {
        "status": "PENDING" if states == {"PENDING"} else "RUNNING",
        "started_at": min(started, default=None),
        "finished_at": None,
    }


def _combined(steps: Sequence[dict[str, Any]]) -> str:
    states = {step["status"] for step in steps} - {"SKIPPED"}
    if states <= {"SUCCEEDED"}:
        return "SUCCEEDED" if states else "SKIPPED"
    return "PARTIAL" if states & {"SUCCEEDED", "PARTIAL", "DEFERRED"} else "FAILED"


def _outcome(stages: Sequence[dict[str, Any]]) -> str:
    steps = [step for stage in stages for step in stage["steps"]]
    internal = next((s["status"] for s in steps if s["name"] == "forecasts"), None)
    return "FAILED" if internal == "FAILED" else _combined(steps)


def _because(reason: str | None) -> str:
    return f": {reason}" if reason else ""


def _now() -> str:
    return datetime.now(UTC).isoformat()
