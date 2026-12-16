"""Unit tests for deferred LockNotAvailable retry pass in reconcile_external_predictions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from football.product import external_prediction_recovery as recovery
from psycopg.errors import LockNotAvailable


class _FakeTransaction:
    def __enter__(self) -> _FakeTransaction:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class _FakeResult:
    def __init__(self, rows: list[tuple[UUID, str]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[UUID, str]]:
        return self._rows


class _FakeConnection:
    def __init__(self, rows: list[tuple[UUID, str]]) -> None:
        self._rows = rows
        self.closed = False

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction()

    def execute(self, *_args: object, **_kwargs: object) -> _FakeResult:
        return _FakeResult(self._rows)


def test_reconcile_retries_deferred_lock_after_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    p1, p2 = UUID(int=1), UUID(int=2)
    attempts: dict[UUID, int] = {}

    def fake_retry(
        _conn: Any,
        prediction_id: UUID,
        _requested_at: datetime,
        **_kwargs: Any,
    ) -> tuple[str, int, str]:
        attempts[prediction_id] = attempts.get(prediction_id, 0) + 1
        if prediction_id == p1 and attempts[prediction_id] == 1:
            raise LockNotAvailable("lock busy")
        return ("NEWLY_SETTLED", 1, "CONTEXTUAL_MATCH")

    monkeypatch.setattr(recovery, "_process_with_lock_retry", fake_retry)

    result = recovery.reconcile_external_predictions(
        _FakeConnection([(p1, "predictz"), (p2, "predictz")]),  # type: ignore[arg-type]
        datetime(2026, 12, 16, tzinfo=UTC),
    )

    assert attempts == {p1: 2, p2: 1}
    assert result["counts"] == {"NEWLY_SETTLED": 2}
    assert result["associations"] == {"CONTEXTUAL_MATCH": 2}
    assert result["changed_prediction_ids"] == [str(p2), str(p1)]


def test_reconcile_does_not_retry_when_all_rows_lock_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p1 = UUID(int=1)
    attempts: dict[UUID, int] = {}

    def fake_retry(
        _conn: Any,
        prediction_id: UUID,
        _requested_at: datetime,
        **_kwargs: Any,
    ) -> tuple[str, int, str]:
        attempts[prediction_id] = attempts.get(prediction_id, 0) + 1
        raise LockNotAvailable("never released")

    monkeypatch.setattr(recovery, "_process_with_lock_retry", fake_retry)

    result = recovery.reconcile_external_predictions(
        _FakeConnection([(p1, "predictz")]),  # type: ignore[arg-type]
        datetime(2026, 12, 16, tzinfo=UTC),
    )

    assert attempts == {p1: 1}
    assert result["counts"] == {"FAILED": 1}
    assert result["associations"] == {"FAILED": 1}


def test_reconcile_records_failed_if_deferred_retry_still_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p1, p2 = UUID(int=1), UUID(int=2)
    attempts: dict[UUID, int] = {}

    def fake_retry(
        _conn: Any,
        prediction_id: UUID,
        _requested_at: datetime,
        **_kwargs: Any,
    ) -> tuple[str, int, str]:
        attempts[prediction_id] = attempts.get(prediction_id, 0) + 1
        if prediction_id == p1:
            raise LockNotAvailable("still locked")
        return ("ALREADY_SETTLED", 0, "CONTEXTUAL_MATCH")

    monkeypatch.setattr(recovery, "_process_with_lock_retry", fake_retry)

    result = recovery.reconcile_external_predictions(
        _FakeConnection([(p1, "predictz"), (p2, "predictz")]),  # type: ignore[arg-type]
        datetime(2026, 12, 16, tzinfo=UTC),
    )

    assert attempts == {p1: 2, p2: 1}
    assert result["counts"] == {"ALREADY_SETTLED": 1, "FAILED": 1}
    assert result["associations"] == {"CONTEXTUAL_MATCH": 1, "FAILED": 1}
