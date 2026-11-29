"""Bounded, isolated sessions for scientific workloads (V3 M15).

A scientific job runs only under the evaluation role, which reads science tables and
reaches qualified facts solely through the boundary-checked science routine (M15
label isolation). Before connecting it takes a slot of the host-wide heavy-job gate
(the same flock files as ``scripts/host_resources.py``), so science shares the host
budget with builds, tests and releases; a crashed job's slot is released by the
kernel. The session carries statement, idle-transaction and memory budgets and a
recognizable application name.
"""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import psycopg

EVALUATION_ROLE = "matchforge_evaluation"


class ScienceIsolationError(RuntimeError):
    """A scientific job would run outside its isolation or budget."""


@dataclass(frozen=True, slots=True)
class ScienceBudget:
    statement_timeout: str = "15min"
    idle_in_transaction_timeout: str = "2min"
    work_mem: str = "128MB"
    slot_wait_seconds: float = 1800.0


def _state_root() -> Path:
    override = os.environ.get("MATCHFORGE_STATE_ROOT")
    return Path(override) if override else Path.home() / ".local" / "state" / "matchforge"


def _slot_count() -> int:
    try:
        configured = int(os.environ.get("MATCHFORGE_HEAVY_SLOTS", ""))
    except ValueError:
        configured = 0
    return configured if configured > 0 else 2


def _try_slot(directory: Path, count: int) -> IO[str] | None:
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        handle = (directory / f"slot-{index}.lock").open("a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            continue
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%S')} science\n")
        handle.flush()
        return handle
    return None


@contextmanager
def heavy_slot(
    budget: ScienceBudget,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[None]:
    """Hold one host-wide heavy-job slot; refuse, rather than overrun, after the wait."""
    if os.environ.get("MATCHFORGE_HEAVY_SLOT"):
        yield  # already running inside the gate (make $(HEAVY) ...)
        return
    started = clock()
    directory = _state_root() / "heavy-jobs"
    while (handle := _try_slot(directory, _slot_count())) is None:
        if clock() - started >= budget.slot_wait_seconds:
            raise ScienceIsolationError("no heavy-job slot became free within the budget")
        sleep(5.0)
    try:
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


@contextmanager
def science_session(
    database_url: str, *, label: str, budget: ScienceBudget | None = None
) -> Iterator[psycopg.Connection[Any]]:
    """A budgeted connection that is provably the evaluation role and nothing more."""
    budget = budget or ScienceBudget()
    with heavy_slot(budget):
        connection = psycopg.connect(database_url, application_name=f"matchforge-science:{label}")
        try:
            row = connection.execute(
                """SELECT session_user, current_user, r.rolsuper OR r.rolbypassrls
                   FROM pg_roles r WHERE r.rolname = current_user"""
            ).fetchone()
            if (
                row is None
                or not str(row[1]).endswith(EVALUATION_ROLE)
                or row[0] != row[1]
                or row[2]
            ):
                raise ScienceIsolationError(
                    f"scientific jobs run only as {EVALUATION_ROLE}, not as {row and row[1]}"
                )
            for setting, value in (
                ("statement_timeout", budget.statement_timeout),
                ("idle_in_transaction_session_timeout", budget.idle_in_transaction_timeout),
                ("work_mem", budget.work_mem),
            ):
                connection.execute("SELECT set_config(%s, %s, false)", (setting, value))
            connection.commit()
            yield connection
        finally:
            connection.close()
