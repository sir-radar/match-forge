"""Pure governed-deletion rules (#883) without a database."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from football.product import fixture_deletion as deletion


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def __iter__(self) -> Any:
        return iter(self.rows)


class _Executor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, Any]] = []

    def execute(self, query: str, params: Any = None) -> _Result:
        self.calls.append((query, params))
        return _Result(self.rows)

    def rollback(self) -> None:
        self.calls.append(("ROLLBACK", None))


def test_retention_classes_name_why_a_copy_is_kept() -> None:
    assert deletion._retention_class("product_forecasts", False) == "PUBLISHED_FORECAST"
    assert deletion._retention_class("fixture_statistic_observations", True) == (
        "APPEND_ONLY_EVIDENCE"
    )
    assert deletion._retention_class("product_result_quarantines", False) == "REFERENCED"


def test_every_reference_is_either_moved_or_removed_once() -> None:
    assert not set(deletion.REPOINT) & {pair for pair in deletion.DELETE}
    order = [table for table, _ in deletion.DELETE]
    assert order[-2:] == ["product_fixtures", "matches"]
    assert order.index("product_fixture_successors") < order.index("fixture_identity_resolutions")
    assert order.index("fixture_identity_resolutions") < order.index("product_team_match_history")


def test_batches_cover_the_manifest_in_bounded_slices() -> None:
    entries = [{"fixture_id": str(UUID(int=n))} for n in range(deletion.BATCH * 2 + 1)]
    sizes = [len(batch) for batch in deletion._batches(entries)]
    assert sizes == [deletion.BATCH, deletion.BATCH, 1]


def test_writers_follow_a_deleted_fixture_to_its_survivor() -> None:
    copy, survivor = UUID(int=1), UUID(int=2)
    assert deletion.deleted_fixture(_Executor([(survivor,)]), copy) == survivor
    assert deletion.deleted_fixture(_Executor([]), copy) is None
    assert deletion.live_fixture_id(_Executor([(survivor,)]), copy) == survivor
    assert deletion.live_fixture_id(_Executor([(None,)]), copy) == copy


def test_admin_lists_manifests_with_their_confirmation() -> None:
    prepared = datetime(2026, 12, 6, 18, tzinfo=UTC)
    row = ("a" * 64, "AWAITING_OWNER", {"fixtures": 2}, "b", {"rolled_back": True}, prepared,
           None, False)  # fmt: skip
    [item] = deletion.pending_manifests(_Executor([row]))
    assert item["manifest_sha256"] == "a" * 64 and item["prepared_at"] == prepared.isoformat()
    assert item["confirmed"] is False and item["summary"] == {"fixtures": 2}


def test_manifest_state_machine_keeps_terminal_states_closed() -> None:
    transitions = deletion.ALLOWED_MANIFEST_TRANSITIONS
    assert transitions["EXECUTED"] == frozenset()
    assert transitions["FAILED"] == frozenset()
    assert transitions["SUPERSEDED"] == frozenset({"READY", "AWAITING_OWNER"})


def test_prepare_returns_budget_spent_when_already_expired(tmp_path: Any) -> None:
    from datetime import timedelta

    executor = _Executor([])
    result = deletion.prepare(executor, tmp_path, budget=timedelta(0))  # type: ignore[arg-type]
    assert result == {"status": "BUDGET_SPENT"}
    assert executor.calls == [("ROLLBACK", None)] or executor.calls == []
