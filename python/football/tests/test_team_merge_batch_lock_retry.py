"""A lock timeout before a merge is checked retries that merge instead of ending the batch."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from football.product import team_identity_reconciliation as reconciliation
from football.product import team_merge
from psycopg.errors import LockNotAvailable

NOW = datetime(2026, 12, 12, tzinfo=UTC)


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
    monkeypatch.setattr(reconciliation, "_read_quarantine", lambda *_args: [])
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


def _plan_on_lanes(
    monkeypatch: pytest.MonkeyPatch, count: int, work: Callable[[Any, Any], None]
) -> dict[tuple[Any, Any], int]:
    """Candidate pairs whose evaluation runs ``work`` on the lane it was given."""

    def evaluate_pair(lane: Any, pair: Any, _names: Any) -> Any:
        work(lane, pair)
        return reconciliation.PairEvaluation(teams=pair, contract="C", status="ELIGIBLE")

    monkeypatch.setattr(reconciliation, "_evaluate_pair", evaluate_pair)
    monkeypatch.setattr(reconciliation, "_finish", lambda *_args: None)
    return {(uuid4(), uuid4()): number for number in range(count)}


def test_a_plan_on_several_lanes_equals_the_sequential_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    busy: set[Any] = set()
    seen: list[Any] = []

    def work(lane: Any, pair: Any) -> None:
        assert lane not in busy, "a connection serves one component at a time"
        busy.add(lane)
        time.sleep(0.01 * (int(pair[0]) % 3))
        busy.discard(lane)
        seen.append(pair)

    pairs = _plan_on_lanes(monkeypatch, 24, work)
    lanes: Any = reconciliation.PlanLanes(["a", "b", "c"], lambda: 3)  # type: ignore[list-item]
    checkpoint = reconciliation.PlanCheckpoint(lanes=lanes)
    parallel = reconciliation._evaluate_components(None, pairs, {}, checkpoint)  # type: ignore[arg-type]
    assert len(seen) == len(set(seen)) == 24  # each evaluated once
    sequential = reconciliation._evaluate_components("main", pairs, {})  # type: ignore[arg-type]
    assert [item.record() for item in parallel] == [item.record() for item in sequential]


def test_a_failed_lane_keeps_what_the_others_evaluated(monkeypatch: pytest.MonkeyPatch) -> None:
    failing = {"on": True}
    evaluated: list[Any] = []

    def work(lane: Any, pair: Any) -> None:
        evaluated.append(pair)
        if len(evaluated) == 5 and failing["on"]:
            raise LockNotAvailable("the lane's query failed")

    pairs = _plan_on_lanes(monkeypatch, 9, work)
    lanes: Any = reconciliation.PlanLanes(["a", "b"], lambda: 2)  # type: ignore[list-item]
    saved: dict[str, Any] = {}
    checkpoint = reconciliation.PlanCheckpoint(lanes=lanes, save=saved.update)
    with pytest.raises(LockNotAvailable):
        reconciliation._evaluate_components(None, pairs, {}, checkpoint)  # type: ignore[arg-type]
    assert 4 <= len(saved) < 9

    failing["on"] = False
    before = len(evaluated)
    again = reconciliation.PlanCheckpoint(done=dict(saved), lanes=lanes)
    results = reconciliation._evaluate_components(None, pairs, {}, again)  # type: ignore[arg-type]
    assert len(results) == 9 and len(evaluated) - before == 9 - len(saved)


def test_a_busy_database_slows_the_plan_to_one_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    running: list[Any] = []
    most = {"value": 0}

    def work(_lane: Any, pair: Any) -> None:
        running.append(pair)
        most["value"] = max(most["value"], len(running))
        time.sleep(0.02)
        running.remove(pair)

    pairs = _plan_on_lanes(monkeypatch, 6, work)
    lanes: Any = reconciliation.PlanLanes(["a", "b", "c"], lambda: 1, check_seconds=0)  # type: ignore[list-item]
    checkpoint = reconciliation.PlanCheckpoint(lanes=lanes)
    reconciliation._evaluate_components(None, pairs, {}, checkpoint)  # type: ignore[arg-type]
    assert most["value"] == 1
    assert lanes.throttled_seconds > 0


def _connection() -> Any:
    return _Connection()


def _failing(monkeypatch: pytest.MonkeyPatch, failing: set[Any]) -> list[Any]:
    """Merges of ``failing`` absorbed teams fail their after-merge check (#1163)."""
    _patch(monkeypatch, lambda: False)
    reversed_: list[Any] = []
    monkeypatch.setattr(
        reconciliation,
        "_unit_failures",
        lambda _c, unit, *_: ["RESULTS_HIDDEN:1"] if unit[0].absorbed in failing else [],
    )

    def reverse(_c: Any, absorbed: Any, reason: str, **_: Any) -> dict[str, Any]:
        reversed_.append(absorbed)
        return {"status": "REVERSED", "decision_id": f"rev-{absorbed}"}

    monkeypatch.setattr(team_merge, "reverse_merge", reverse)
    monkeypatch.setattr(reconciliation, "reopen", lambda *_args: None)
    monkeypatch.setattr(reconciliation, "_commit_unit", lambda *_args: [])
    return reversed_


def test_a_failed_unit_is_reversed_and_the_batch_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1163: one failed group reversed the merge and stopped the whole batch."""
    pairs = [_pair(), _pair(), _pair()]
    _failing(monkeypatch, {pairs[0].absorbed})
    reread: list[int] = []

    def read(*_args: Any) -> list[Any]:
        reread.append(1)
        return []

    monkeypatch.setattr(reconciliation, "_read_quarantine", read)
    result = reconciliation.run_batch(_connection(), pairs, 10, timedelta(minutes=5))
    assert result["stopped"] is None and not result["review_required"]
    first, *rest = result["applied"]
    assert first["reversed"] and first["reversal_decision_id"] == f"rev-{pairs[0].absorbed}"
    assert first["failures"] == ["RESULTS_HIDDEN:1"]
    assert all(row["apply"]["applied"] and not row.get("reversed") for row in rest)
    assert result["reversals"] == [
        {
            "reason": "ProductTeamMergeAutomationPolicyV1.1 after-merge check failed: "
            "RESULTS_HIDDEN:1",
            "reversal_decision_ids": [f"rev-{pairs[0].absorbed}"],
        }
    ]
    # The quarantine is reread after the reversal, so later units are held against it.
    assert len(reread) == 2


def test_repeated_failures_in_one_batch_stop_it_for_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = [_pair() for _ in range(5)]
    _failing(monkeypatch, {pair.absorbed for pair in pairs[:4]})
    result = reconciliation.run_batch(_connection(), pairs, 10, timedelta(minutes=5))
    assert result["review_required"] and "3 merge units failed" in result["stopped"]
    assert len(result["reversals"]) == reconciliation.QUARANTINE_REVIEW_LIMIT
    # Nothing after the third failure is attempted.
    assert len(result["applied"]) == 3


def test_a_unit_joining_a_quarantined_pair_is_held_not_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale plan, or another worker's, cannot apply a quarantined merge."""
    pairs = [_pair(), _pair()]
    applied = _patch(monkeypatch, lambda: False)
    assert pairs[0].survivor and pairs[0].absorbed
    held = reconciliation.QuarantinedMerge(
        uuid4(), pairs[0].survivor, pairs[0].absorbed, "x after-merge check failed: Y", NOW
    )
    monkeypatch.setattr(reconciliation, "_read_quarantine", lambda *_a: [held])
    monkeypatch.setattr(
        reconciliation,
        "_unit_quarantine",
        lambda _c, unit, quarantine: quarantine[0] if unit[0] is pairs[0] else None,
    )
    monkeypatch.setattr(reconciliation, "_commit_unit", lambda *_args: [])
    result = reconciliation.run_batch(_connection(), pairs, 10, timedelta(minutes=5))
    first, second = result["applied"]
    assert first["apply"] == {
        "applied": False,
        "status": "HELD_QUARANTINED",
        "reversal_decision_id": str(held.reversal),
    }
    assert second["apply"]["applied"] and applied == [pairs[1].absorbed]
