"""Classification and containment of one duplicate pair's failure (``pair_failures``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest
from football.product import pair_failures
from football.product.provider_admission import ProviderSuspendedError
from football.product.resolution_errors import ResolutionError
from psycopg.pq import TransactionStatus

PERMISSION = (
    "provider fotmob may not write product_fixtures: CANONICAL permission is NONE "
    "(suspended (OPERATIONAL) at PROVIDER *)"
)


@pytest.mark.parametrize(
    ("error", "expected", "retryable"),
    [
        (psycopg.errors.CheckViolation(PERMISSION), pair_failures.PERMISSION_REFUSED, True),
        (ProviderSuspendedError("soccervital", "restricted"), pair_failures.PERMISSION_REFUSED,
         True),
        (psycopg.errors.CheckViolation("hidden with its dependents"),
         pair_failures.DATABASE_REJECTED, False),
        (psycopg.errors.LockNotAvailable("lock timeout"), pair_failures.DATABASE_REJECTED, True),
        (psycopg.errors.QueryCanceled("statement timeout"), pair_failures.DATABASE_REJECTED, True),
        (ValueError("The case changed since the preview"), pair_failures.EVIDENCE_CONFLICT, True),
        (ResolutionError("stale_decision", "stale", 409), pair_failures.EVIDENCE_CONFLICT, True),
        (ValueError("cluster no longer qualifies"), pair_failures.EVIDENCE_CONFLICT, True),
        (ValueError("survivor is not served"), pair_failures.INELIGIBLE, False),
        (ResolutionError("invalid_request", "bad", 400), pair_failures.INELIGIBLE, False),
        (KeyError("home"), pair_failures.UNEXPECTED, True),
    ],
)  # fmt: skip
def test_each_failure_has_one_class(error: Exception, expected: str, retryable: bool) -> None:
    record = pair_failures.classify(error, "candidates", ["b", "a"])
    assert (record["class"], record["retryable"]) == (expected, retryable), record
    assert record["stage"] == "candidates" and record["fixture_ids"] == ["a", "b"]


def test_a_permission_refusal_names_the_provider_and_its_level() -> None:
    record = pair_failures.classify(psycopg.errors.CheckViolation(PERMISSION), "same_day", ["x"])
    assert {k: record[k] for k in ("provider", "target", "operation", "level", "reason")} == {
        "provider": "fotmob", "target": "product_fixtures", "operation": "CANONICAL",
        "level": "NONE", "reason": "suspended (OPERATIONAL) at PROVIDER *",
    }  # fmt: skip
    suspended = pair_failures.classify(ProviderSuspendedError("soccervital", "staging"), "x", [])
    assert suspended["provider"] == "soccervital" and suspended["reason"] == "staging"
    assert pair_failures.permission_refusals([record, suspended]) == [record]


@dataclass
class _Info:
    transaction_status: TransactionStatus = TransactionStatus.IDLE


@dataclass
class _Connection:
    info: _Info = field(default_factory=_Info)
    closed: bool = False
    broken: bool = False
    rollbacks: int = 0

    def rollback(self) -> None:
        self.rollbacks += 1
        self.info.transaction_status = TransactionStatus.IDLE


def _fails(connection: _Connection, error: Exception, status: TransactionStatus) -> Any:
    def work() -> None:
        connection.info.transaction_status = status
        raise error

    return work


def test_a_failed_pair_is_rolled_back_recorded_and_the_caller_goes_on() -> None:
    connection, failures = _Connection(), list[dict[str, Any]]()
    done, value = pair_failures.contain(
        connection, failures, "orphans", ["m"],
        _fails(connection, psycopg.errors.CheckViolation(PERMISSION), TransactionStatus.INERROR),
    )  # fmt: skip
    assert (done, value, connection.rollbacks) == (False, None, 1)
    assert [item["class"] for item in failures] == [pair_failures.PERMISSION_REFUSED]
    done, value = pair_failures.contain(connection, failures, "orphans", ["n"], lambda: 3)
    assert (done, value) == (True, 3) and pair_failures.counts(failures)["PERMISSION_REFUSED"] == 1


def test_inside_a_caller_transaction_a_savepoint_failure_is_contained() -> None:
    connection, failures = _Connection(_Info(TransactionStatus.INTRANS)), list[dict[str, Any]]()
    work = _fails(connection, ValueError("ineligible"), TransactionStatus.INTRANS)
    assert pair_failures.contain(connection, failures, "s", [], work) == (False, None)
    assert connection.rollbacks == 0 and failures[0]["class"] == pair_failures.INELIGIBLE
    # A failed caller transaction cannot be rolled back here: it is raised.
    failed = _fails(connection, ValueError("x"), TransactionStatus.INERROR)
    with pytest.raises(ValueError):
        pair_failures.contain(connection, failures, "s", [], failed)


@pytest.mark.parametrize(
    "error",
    [psycopg.OperationalError("server closed the connection"),
     psycopg.errors.AdminShutdown("terminating connection"),
     psycopg.InterfaceError("connection is closed")],
)  # fmt: skip
def test_a_lost_connection_ends_the_run(error: Exception) -> None:
    connection = _Connection()
    with pytest.raises(type(error)):
        pair_failures.contain(
            connection,
            [],
            "s",
            [],
            _fails(connection, error, TransactionStatus.INERROR),
        )
    connection = _Connection(broken=True)
    with pytest.raises(KeyError):
        pair_failures.contain(
            connection,
            [],
            "s",
            [],
            _fails(connection, KeyError("x"), TransactionStatus.IDLE),
        )
