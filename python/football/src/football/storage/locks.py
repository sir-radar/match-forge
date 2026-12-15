"""Ordered PostgreSQL transaction locks; callers retain their transaction ownership."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import IntEnum
from typing import Any
from uuid import UUID

from psycopg import Connection, Cursor, Error
from psycopg.errors import InvalidParameterValue
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

LOCK_ORDER_SQLSTATE = "MFL01"
DEFAULT_LOCK_TIMEOUT_MS = 15_000
DEFAULT_CRITICAL_STATEMENT_TIMEOUT_MS = 15_000
LOCK_WAIT_WARN_MS = 1_000
LOCK_HOLD_WARN_MS = 2_000

_logger = logging.getLogger(__name__)
_STATS_LOCK = threading.Lock()
_LOCK_WAIT_MS = 0.0
_LOCK_ACQUISITIONS = 0


def lock_wait_stats() -> dict[str, float | int]:
    """Return accumulated transaction lock wait telemetry."""
    with _STATS_LOCK:
        return {
            "lock_acquisitions": _LOCK_ACQUISITIONS,
            "lock_wait_ms": round(_LOCK_WAIT_MS, 2),
        }


class LockOrderError(RuntimeError):
    """A transaction attempts incompatible or reversed lock acquisition."""


class LockClass(IntEnum):
    CONTROL = 5
    SOURCE = 10
    IDENTITY = 20
    IDENTITY_SCOPE = 25
    COMPETITION = 30
    FIXTURE = 40
    WORK = 50
    WORK_DETAIL = 51
    DATASET = 55
    VALIDATION = 56
    LIFECYCLE = 57
    KICKOFF = 58
    LABEL = 59
    FEATURE = 60
    MODEL = 65
    PUBLICATION = 70
    EVALUATION = 75
    PROMOTION = 80


@dataclass(frozen=True, slots=True)
class LockRequest:
    lock_class: LockClass
    key: str
    legacy_hash: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.lock_class, LockClass):
            raise LockOrderError("an explicit lock class is required")
        if not isinstance(self.key, str) or not self.key.strip():
            raise LockOrderError("a nonblank lock key is required")
        if type(self.legacy_hash) is not bool:
            raise LockOrderError("lock hash convention must be explicit")


IDENTITY_ADMISSION_LOCK = LockRequest(LockClass.IDENTITY, "product-identity-admission")
FIXTURE_CROSSWALK_LOCK = LockRequest(
    LockClass.IDENTITY, "product_fixture_crosswalk", legacy_hash=True
)


def ordered_locks(requests: Iterable[LockRequest]) -> tuple[LockRequest, ...]:
    unique: dict[str, LockRequest] = {}
    for item in requests:
        if item.key in unique and unique[item.key] != item:
            raise LockOrderError("one lock key cannot have different classes or hash conventions")
        unique[item.key] = item
    return tuple(sorted(unique.values(), key=lambda item: (item.lock_class, item.key)))


def acquire_locks(executor: Connection[Any] | Cursor[Any], requests: Iterable[LockRequest]) -> None:
    global _LOCK_WAIT_MS, _LOCK_ACQUISITIONS
    _require_transaction(executor)
    for item in ordered_locks(requests):
        started = time.perf_counter()
        try:
            executor.execute(
                "SELECT football.acquire_transaction_lock(%s,%s,%s)",
                (int(item.lock_class), item.key, item.legacy_hash),
            )
        except InvalidParameterValue as error:
            raise LockOrderError(str(error)) from error
        except Error as error:
            if error.sqlstate == LOCK_ORDER_SQLSTATE:
                raise LockOrderError(str(error)) from error
            raise
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        with _STATS_LOCK:
            _LOCK_ACQUISITIONS += 1
            _LOCK_WAIT_MS += elapsed_ms
        if elapsed_ms >= LOCK_WAIT_WARN_MS:
            _logger.warning(
                "Slow transaction lock acquisition: class=%s key=%s wait_ms=%.1f",
                item.lock_class.name,
                item.key,
                elapsed_ms,
            )


def lock_fixtures(
    executor: Connection[Any] | Cursor[Any], fixture_ids: Iterable[UUID], *, wait: bool = True
) -> bool:
    """Lock existing competition/fixture scopes before publication; false means busy."""
    connection = _require_transaction(executor)
    identifiers = tuple(fixture_ids)
    if (
        any(not isinstance(identifier, UUID) for identifier in identifiers)
        or type(wait) is not bool
    ):
        raise LockOrderError("fixture locks require UUIDs and an explicit wait mode")
    try:
        with connection.cursor(row_factory=tuple_row) as cursor:
            row = cursor.execute(
                "SELECT football.lock_product_fixtures(%s::uuid[],%s)",
                (list(identifiers), wait),
            ).fetchone()
    except Error as error:
        if error.sqlstate == LOCK_ORDER_SQLSTATE:
            raise LockOrderError(str(error)) from error
        raise
    assert row is not None
    return bool(row[0])


def _env_timeout_ms(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def ensure_bounded_timeouts(
    connection: Connection[Any],
    *,
    lock_timeout_ms: int | None = None,
    statement_timeout_ms: int | None = None,
) -> None:
    """Apply default transaction-local timeouts when the caller left them unbounded."""
    lock_ms = (
        lock_timeout_ms
        if lock_timeout_ms is not None
        else _env_timeout_ms("MATCHFORGE_LOCK_TIMEOUT_MS", DEFAULT_LOCK_TIMEOUT_MS)
    )
    stmt_ms = (
        statement_timeout_ms
        if statement_timeout_ms is not None
        else _env_timeout_ms(
            "MATCHFORGE_CRITICAL_STATEMENT_TIMEOUT_MS", DEFAULT_CRITICAL_STATEMENT_TIMEOUT_MS
        )
    )
    with connection.cursor(row_factory=tuple_row) as cursor:
        row = cursor.execute(
            "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
        ).fetchone()
        assert row is not None
        if row[0] == "0":
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", (f"{lock_ms}ms",))
        if row[1] == "0":
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", (f"{stmt_ms}ms",))


@contextmanager
def bounded_critical_section(
    connection: Connection[Any],
    requests: Iterable[LockRequest],
    *,
    lock_timeout_ms: int | None = None,
    statement_timeout_ms: int | None = None,
    operation: str = "critical_section",
) -> Iterator[None]:
    """Open a bounded transaction with lock/statement timeouts and contention telemetry.

    Ensures no critical section can indefinitely wait on a stalled lock holder or
    indefinitely hold a shared advisory lock while running a runaway query.
    """
    lock_ms = (
        lock_timeout_ms
        if lock_timeout_ms is not None
        else _env_timeout_ms("MATCHFORGE_LOCK_TIMEOUT_MS", DEFAULT_LOCK_TIMEOUT_MS)
    )
    stmt_ms = (
        statement_timeout_ms
        if statement_timeout_ms is not None
        else _env_timeout_ms(
            "MATCHFORGE_CRITICAL_STATEMENT_TIMEOUT_MS", DEFAULT_CRITICAL_STATEMENT_TIMEOUT_MS
        )
    )
    with connection.transaction():
        connection.execute("SELECT set_config('lock_timeout', %s, true)", (f"{lock_ms}ms",))
        connection.execute("SELECT set_config('statement_timeout', %s, true)", (f"{stmt_ms}ms",))
        wait_started = time.monotonic()
        acquire_locks(connection, requests)
        acquired_at = time.monotonic()
        wait_ms = round((acquired_at - wait_started) * 1000)
        if wait_ms >= LOCK_WAIT_WARN_MS:
            _logger.warning(
                "lock contention wait detected: operation=%s wait_ms=%d lock_timeout_ms=%d",
                operation,
                wait_ms,
                lock_ms,
            )
        try:
            yield
        finally:
            hold_ms = round((time.monotonic() - acquired_at) * 1000)
            if hold_ms >= LOCK_HOLD_WARN_MS:
                _logger.warning(
                    "long critical section detected: operation=%s hold_ms=%d wait_ms=%d",
                    operation,
                    hold_ms,
                    wait_ms,
                )


def _require_transaction(executor: Connection[Any] | Cursor[Any]) -> Connection[Any]:
    connection = executor.connection if isinstance(executor, Cursor) else executor
    if connection.autocommit and connection.info.transaction_status == TransactionStatus.IDLE:
        raise LockOrderError("transaction locks require a transaction that remains open")
    return connection
