"""A lock timeout before a merge is checked retries that merge instead of ending the batch."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from football.product import team_identity_reconciliation as reconciliation
from psycopg.errors import LockNotAvailable


class _Connection:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def _pair() -> reconciliation.PairEvaluation:
    survivor, absorbed = uuid4(), uuid4()
    return reconciliation.PairEvaluation(
        teams=(survivor, absorbed),
        contract="ProductTeamMergeAutomationPolicyV1.1",
        status="ELIGIBLE",
        survivor=survivor,
        absorbed=absorbed,
    )


def _patch(monkeypatch: pytest.MonkeyPatch, busy: Callable[[], bool]) -> list[Any]:
    applied: list[Any] = []

    def apply_unit(_connection: Any, unit: list[Any]) -> list[dict[str, Any]]:
        if busy():
            raise LockNotAvailable("canceling statement due to lock timeout")
        applied.append(unit[0].absorbed)
        return [{"status": "APPLIED", "applied": True, "decision_id": str(uuid4())}]

    monkeypatch.setattr(reconciliation, "snapshot", lambda _connection, _teams=None: {})
    monkeypatch.setattr(reconciliation, "duplicate_dates", lambda _connection, _team: set())
    monkeypatch.setattr(reconciliation, "hidden", lambda _connection, *_teams: {})
    monkeypatch.setattr(reconciliation, "_apply_unit", apply_unit)
    monkeypatch.setattr(reconciliation, "verify", lambda *_args: [])
    monkeypatch.setattr(
        reconciliation, "close_resolved_contradictions", lambda _connection, _decision: 0
    )
    return applied


def test_a_lock_timeout_retries_the_unit_and_keeps_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = iter([False, True, True, False, False])
    applied = _patch(monkeypatch, lambda: next(attempts))
    pairs = [_pair(), _pair(), _pair()]
    connection: Any = _Connection()
    result = reconciliation.run_batch(connection, pairs, 10, timedelta(minutes=5))
    assert applied == [pair.absorbed for pair in pairs]
    assert result["lock_waits"] == 2
    assert result["stopped"] is None
    assert connection.rollbacks == 2
    assert len(result["applied"]) == 3


def test_a_lock_held_past_the_budget_returns_what_was_merged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = iter([False])
    applied = _patch(monkeypatch, lambda: next(attempts, True))
    pairs = [_pair(), _pair()]
    connection: Any = _Connection()
    result = reconciliation.run_batch(connection, pairs, 10, timedelta(milliseconds=50))
    assert applied == [pairs[0].absorbed]
    assert result["lock_waits"] >= 1
    assert connection.rollbacks == result["lock_waits"]
    assert result["stopped"] is None
    assert len(result["applied"]) == 1


def test_a_waiting_cutover_ends_the_batch_after_a_committed_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    applied = _patch(monkeypatch, lambda: False)
    pairs = [_pair(), _pair(), _pair()]
    connection: Any = _Connection()
    waiting = iter([False, True])
    result = reconciliation.run_batch(
        connection, pairs, 10, timedelta(minutes=5), stop=lambda: next(waiting)
    )
    # Deployment precedes the batch: it stops between committed units, never inside one.
    assert applied == [pairs[0].absorbed, pairs[1].absorbed]
    assert result["stopped"] is None
    assert len(result["applied"]) == 2
    assert result["longest_unit_seconds"] >= 0  # recorded for the release wait it bounds


def test_a_cancelled_plan_resumes_from_its_evaluated_components(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = {(uuid4(), uuid4()): 0 for _ in range(4)}
    evaluated: list[Any] = []

    def evaluate_pair(_connection: Any, pair: Any, _names: Any) -> Any:
        evaluated.append(pair)
        item = reconciliation.PairEvaluation(teams=pair, contract="C", status="ELIGIBLE")
        item.evidence = {"gate": {"passed": True}}
        return item

    monkeypatch.setattr(reconciliation, "_evaluate_pair", evaluate_pair)
    monkeypatch.setattr(reconciliation, "_finish", lambda *_args: None)
    saves: list[int] = []
    checkpoint = reconciliation.PlanCheckpoint(save=lambda done: saves.append(len(done)))
    checkpoint.stop = lambda: len(evaluated) == 2
    with pytest.raises(reconciliation.PlanCancelled):
        reconciliation._evaluate_components(None, pairs, {}, checkpoint)  # type: ignore[arg-type]
    assert saves[-1] == 2  # saved at the cancel, between components

    resumed = reconciliation.PlanCheckpoint(done=dict(checkpoint.done))
    results = reconciliation._evaluate_components(None, pairs, {}, resumed)  # type: ignore[arg-type]
    assert len(evaluated) == 4  # only the two components not yet evaluated
    assert len(results) == 4
    # Restored evaluations keep the evidence gate dependent holds are judged on.
    assert all(item.evidence["gate"]["passed"] for item in results)
