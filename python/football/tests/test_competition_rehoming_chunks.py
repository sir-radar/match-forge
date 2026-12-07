"""A rehoming batch larger than scoped reconciliation's limit is reconciled in chunks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from football.product import competition_rehoming
from football.product.fixture_reconciliation import FixtureNeighborhoodLimitError
from psycopg.errors import LockNotAvailable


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
    assert totals["deferred"] == len(moved)
    assert totals["resolved"] == 0
    assert totals["remaining_copies"] == 1


def test_an_oversized_slot_defers_only_its_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    moved = [str(uuid4()) for _ in range(40)]
    oversized = {moved[3], moved[35]}
    calls: list[int] = []

    def reconcile(_connection: Any, *, fixture_ids: tuple[Any, ...]) -> int:
        calls.append(len(fixture_ids))
        if oversized & {str(key) for key in fixture_ids}:
            raise FixtureNeighborhoodLimitError("oversized test neighborhood")
        return len(fixture_ids)

    monkeypatch.setattr(competition_rehoming, "reconcile_product_fixtures", reconcile)
    totals = competition_rehoming.run(_Connection(moved), timedelta(minutes=1))  # type: ignore[arg-type]
    assert calls == [32, 16, 8, 4, 2, 2, 1, 1, 4, 8, 16, 8, 4, 2, 2, 1, 1, 4]
    assert totals["deferred"] == 2
    assert totals["resolved"] == 38
    assert totals["fixtures"] == 40
    assert totals["retired"] == 1


class _BusyConnection(_Connection):
    """The first move times out on the admission lock."""

    def __init__(self, moved: list[str]) -> None:
        super().__init__(moved)
        self.busy = 1
        self.rollbacks = 0

    def execute(self, query: str, params: Any = None) -> _Result:
        if "rehome_competition_batch" in query and self.busy:
            self.busy -= 1
            raise LockNotAvailable("canceling statement due to lock timeout")
        return super().execute(query, params)

    def rollback(self) -> None:
        self.rollbacks += 1


def test_a_lock_timeout_retries_the_step_instead_of_ending_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moved = [str(uuid4()) for _ in range(10)]
    busy = [True]

    def reconcile(_connection: Any, *, fixture_ids: tuple[Any, ...]) -> int:
        if busy.pop() if busy else False:
            raise LockNotAvailable("canceling statement due to lock timeout")
        return len(fixture_ids)

    monkeypatch.setattr(competition_rehoming, "reconcile_product_fixtures", reconcile)
    connection = _BusyConnection(moved)
    totals = competition_rehoming.run(connection, timedelta(minutes=1))  # type: ignore[arg-type]
    assert totals["lock_waits"] == 2
    assert connection.rollbacks == 2
    assert totals["resolved"] == 10
    assert totals["fixtures"] == 10
    assert totals["retired"] == 1
    assert totals["remaining_copies"] == 0


def test_a_lock_held_past_the_budget_leaves_the_copy_for_the_next_cycle() -> None:
    class _Held(_Connection):
        def execute(self, query: str, params: Any = None) -> _Result:
            if "rehome_competition_batch" in query:
                raise LockNotAvailable("canceling statement due to lock timeout")
            return super().execute(query, params)

    ticks = iter(range(100))
    start = datetime(2026, 12, 1, tzinfo=UTC)

    def clock() -> Any:
        return start + timedelta(seconds=30 * next(ticks))

    held: Any = _Held([])
    totals = competition_rehoming.run(held, timedelta(minutes=2), clock=clock)
    assert totals["lock_waits"] == 3
    assert totals["remaining_copies"] == 1
    assert totals["retired"] == 0


def test_a_waiting_cutover_stops_after_a_committed_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(competition_rehoming, "reconcile_product_fixtures", lambda *_a, **_k: 0)
    connection = _Connection([str(uuid4())])
    totals = competition_rehoming.run(
        connection,  # type: ignore[arg-type]
        timedelta(minutes=1),
        stop=lambda: True,
    )
    # The first batch commits; the copy stays for the run after the release.
    assert totals["fixtures"] == 1
    assert totals["retired"] == 0
    assert totals["remaining_copies"] == 1
    assert len(connection.batches) == 1
