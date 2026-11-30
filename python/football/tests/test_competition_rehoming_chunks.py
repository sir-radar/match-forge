"""A rehoming batch larger than scoped reconciliation's limit is reconciled in chunks."""

from __future__ import annotations

from datetime import timedelta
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

    def rollback(self) -> None:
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


def test_an_oversized_slot_defers_only_its_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    moved = [str(uuid4()) for _ in range(40)]
    oversized = {moved[3], moved[35]}
    calls: list[int] = []

    def reconcile(_connection: Any, *, fixture_ids: tuple[Any, ...]) -> int:
        calls.append(len(fixture_ids))
        if oversized & {str(key) for key in fixture_ids}:
            raise ValueError("fixture neighborhood requires separate bounded review (maximum 100)")
        return len(fixture_ids)

    monkeypatch.setattr(competition_rehoming, "reconcile_product_fixtures", reconcile)
    totals = competition_rehoming.run(_Connection(moved), timedelta(minutes=1))  # type: ignore[arg-type]
    assert calls == [32] + [1] * 32 + [8] + [1] * 8
    assert totals["deferred"] == 2
    assert totals["resolved"] == 38
    assert totals["fixtures"] == 40
    assert totals["retired"] == 1
