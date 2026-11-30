"""A rehoming batch larger than scoped reconciliation's limit is reconciled in chunks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from football.product import competition_rehoming


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None


class _Connection:
    def __init__(self, moved: list[str]) -> None:
        self.batches = [
            {"fixtures": moved, "history": 0, "retired": False},
            {"fixtures": [], "history": 0, "retired": True},
        ]

    def execute(self, query: str, params: Any = None) -> _Result:
        if "rehome_competition_batch" in query:
            return _Result([(self.batches.pop(0),)])
        return _Result([(uuid4(), uuid4())])

    def commit(self) -> None:
        pass


def test_a_large_batch_is_reconciled_in_bounded_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    moved = [str(uuid4()) for _ in range(70)]
    chunks: list[int] = []

    def reconcile(_connection: Any, *, fixture_ids: tuple[Any, ...]) -> int:
        assert 1 <= len(fixture_ids) <= 32
        chunks.append(len(fixture_ids))
        return 0

    monkeypatch.setattr(competition_rehoming, "reconcile_product_fixtures", reconcile)
    totals = competition_rehoming.run(_Connection(moved), timedelta(minutes=1))  # type: ignore[arg-type]
    assert chunks == [32, 32, 6]
    assert totals["fixtures"] == 70
    assert totals["retired"] == 1


def test_deadline_defers_reconciliation_after_committing_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moved = [str(uuid4()), str(uuid4())]
    connection = _Connection(moved)
    started = datetime(2026, 11, 30, tzinfo=UTC)
    budget = timedelta(seconds=5)
    expired = started + budget
    clock_values = iter((started, started, expired))

    def unexpected_reconcile(_connection: Any, **_kwargs: Any) -> int:
        pytest.fail("reconciliation started after the operation deadline")

    monkeypatch.setattr(competition_rehoming, "reconcile_product_fixtures", unexpected_reconcile)
    totals = competition_rehoming.run(
        connection,  # type: ignore[arg-type]
        budget,
        clock=lambda: next(clock_values, expired),
    )
    assert totals["fixtures"] == len(moved)
    assert totals["reconciliation_deferred"] == len(moved)
    assert totals["resolved"] == 0
    assert totals["remaining_copies"] == 1
