"""One duplicate pair's failure, classified, so the other pairs and the day go on.

Every stage of Resolve Duplicates (``fixture_matchday_duplicates``) writes each pair in
its own transaction or savepoint, so a pair that fails has written nothing. ``contain``
runs one pair's work, and on failure rolls back only what that pair began, records a
classified failure and lets the caller continue. Nothing is forced or retried here: a
refused write stays refused, and the pair is resolved by a later run once its cause is
gone (a restored provider permission, a released lock, new evidence). Failures that mean
the connection or the run itself is gone are never contained.

Classes:

- ``PERMISSION_REFUSED``: provider governance refused the write (the
  ``guard_provider_write`` trigger or ``ProviderSuspendedError``). The record names the
  provider, target, operation, level and reason, so a recovery run can retry the pair
  once access returns.
- ``DATABASE_REJECTED``: any other database refusal (dependents backstop, write scope,
  integrity) or a transient lock, deadlock or statement timeout (``retryable``).
- ``EVIDENCE_CONFLICT``: the evidence changed between assessment and write.
- ``INELIGIBLE``: the pair no longer qualifies (a domain ``ValueError``).
- ``UNEXPECTED``: any other error, by type; its message is kept, never its stack.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.pq import TransactionStatus

from football.product.provider_admission import ProviderSuspendedError
from football.product.resolution_errors import STALE_MARKERS, ResolutionError

PERMISSION_REFUSED = "PERMISSION_REFUSED"
DATABASE_REJECTED = "DATABASE_REJECTED"
EVIDENCE_CONFLICT = "EVIDENCE_CONFLICT"
INELIGIBLE = "INELIGIBLE"
UNEXPECTED = "UNEXPECTED"
CLASSES = (PERMISSION_REFUSED, DATABASE_REJECTED, EVIDENCE_CONFLICT, INELIGIBLE, UNEXPECTED)

# Raised by football.guard_provider_write and the observation guards (check_violation).
_PERMISSION = re.compile(
    r"provider (?P<provider>\S+) may not write (?P<target>\S+): "
    r"(?P<operation>\S+) permission is (?P<level>\S+) \((?P<reason>.*)\)",
    re.DOTALL,
)
# Serialization failure, deadlock, lock timeout, statement timeout: the pair may pass later.
TRANSIENT = frozenset({"40001", "40P01", "55P03", "57014"})
# Shutdown and connection loss: the run cannot go on, so they are never contained.
_FATAL = frozenset({"57P01", "57P02", "57P03"})
_EVIDENCE_MARKERS = (*STALE_MARKERS, "KICKOFF_CHANGED", "kickoff changed", "no longer")


def fatal(connection: Connection[Any], error: BaseException) -> bool:
    """Whether ``error`` ends the run: a lost connection or a shutting-down server."""
    if connection.closed or connection.broken or isinstance(error, psycopg.InterfaceError):
        return True
    if not isinstance(error, psycopg.Error):
        return False
    code = error.sqlstate or ""
    return (
        code.startswith("08")
        or code in _FATAL
        or (not code and isinstance(error, psycopg.OperationalError))
    )


def classify(error: BaseException, stage: str, fixture_ids: Iterable[UUID | str]) -> dict[str, Any]:
    """The failure record for one pair (or a whole stage when ``fixture_ids`` is empty)."""
    record: dict[str, Any] = {
        "stage": stage,
        "fixture_ids": sorted(str(item) for item in fixture_ids),
        "retryable": False,
        "reason": str(error)[:300],
    }
    if isinstance(error, ProviderSuspendedError):
        return record | {
            "class": PERMISSION_REFUSED,
            "provider": error.provider_code,
            "reason": error.reason[:300],
            "retryable": True,
        }
    if isinstance(error, psycopg.Error):
        message = (error.diag.message_primary if error.diag else None) or str(error)
        record["sqlstate"] = error.sqlstate
        if match := _PERMISSION.search(message):
            return record | {
                "class": PERMISSION_REFUSED,
                "provider": match["provider"],
                "target": match["target"],
                "operation": match["operation"],
                "level": match["level"],
                "reason": match["reason"][:300],
                "retryable": True,
            }
        return record | {
            "class": DATABASE_REJECTED,
            "reason": message[:300],
            "retryable": (error.sqlstate or "") in TRANSIENT,
        }
    if isinstance(error, ResolutionError):
        stale = error.code == "stale_decision" or _evidence(str(error))
        return record | {
            "class": EVIDENCE_CONFLICT if stale else INELIGIBLE,
            "code": error.code,
            "retryable": stale or error.retryable,
        }
    if isinstance(error, ValueError):
        stale = _evidence(str(error))
        return record | {"class": EVIDENCE_CONFLICT if stale else INELIGIBLE, "retryable": stale}
    return record | {"class": UNEXPECTED, "error_type": type(error).__name__, "retryable": True}


def _evidence(message: str) -> bool:
    return any(marker in message for marker in _EVIDENCE_MARKERS)


def contain[T](
    connection: Connection[Any],
    failures: list[dict[str, Any]],
    stage: str,
    fixture_ids: Iterable[UUID | str],
    work: Callable[[], T],
) -> tuple[bool, T | None]:
    """Run one pair's ``work``; on a containable failure record it and return (False, None).

    The work must write inside its own transaction or savepoint, which the failure has
    already rolled back. A transaction left failed is rolled back only when this call
    began outside one; inside a caller's transaction it cannot be, so it is raised.
    """
    ids = list(fixture_ids)
    owned = connection.info.transaction_status == TransactionStatus.IDLE
    try:
        return True, work()
    except Exception as error:
        if fatal(connection, error):
            raise
        status = connection.info.transaction_status
        if status != TransactionStatus.IDLE and (owned or status == TransactionStatus.INERROR):
            if not owned:
                raise
            connection.rollback()
        failures.append(classify(error, stage, ids))
        return False, None


def counts(failures: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Failures by class, every class present."""
    tally: dict[str, int] = {name: 0 for name in CLASSES}
    for item in failures:
        tally[item["class"]] += 1
    return tally


def permission_refusals(failures: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pairs a provider's restored permission can resolve: retried by a later run."""
    return [
        item for item in failures if item["class"] == PERMISSION_REFUSED and item["fixture_ids"]
    ]
