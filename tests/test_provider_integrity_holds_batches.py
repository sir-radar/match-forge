"""Hold batches wait out a busy admission fence, shrink on timeouts and stop at a deadline."""

from __future__ import annotations

from typing import Any

import pytest
from football.product import provider_integrity_holds as holds
from psycopg import errors

MANIFEST: dict[str, Any] = {
    "name": "test-holds-v1",
    "owner_directive": "TEST",
    "holds": [{"fixture_id": f"f{n}"} for n in range(10)],
}


def _record(
    monkeypatch: pytest.MonkeyPatch, failures: list[type[Exception] | None], limit: int
) -> list[int]:
    """Fail planned calls, and every batch larger than ``limit`` with a timeout."""
    sizes: list[int] = []

    def fake_open(_connection: Any, _manifest: Any, _actor: str, chunk: list[Any]) -> int:
        sizes.append(len(chunk))
        failure = failures.pop(0) if failures else None
        if failure is not None:
            raise failure()
        if len(chunk) > limit:
            raise errors.QueryCanceled()
        return len(chunk)

    monkeypatch.setattr(holds, "_open", fake_open)
    return sizes


def test_timed_out_batches_are_halved_and_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = _record(monkeypatch, [], limit=2)
    run = holds.apply(None, MANIFEST, "test", batch=8)  # type: ignore[arg-type]
    assert run == holds.HoldRun(10, 5, True, 0, 2)
    assert sizes == [8, 4, 2, 2, 2, 2, 2]


def test_a_busy_fence_is_waited_for_within_a_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    _record(monkeypatch, [errors.LockNotAvailable, errors.LockNotAvailable], limit=10)
    run = holds.apply(None, MANIFEST, "test", sleep=waits.append)  # type: ignore[arg-type]
    assert run == holds.HoldRun(10, 1, True, 2, holds.BATCH)
    assert waits == [2.0, 4.0]

    _record(monkeypatch, [errors.LockNotAvailable] * holds.LOCK_ATTEMPTS, limit=10)
    with pytest.raises(errors.LockNotAvailable):
        holds.apply(None, MANIFEST, "test", sleep=lambda _: None)  # type: ignore[arg-type]


def test_a_single_hold_that_times_out_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _record(monkeypatch, [], limit=0)
    with pytest.raises(errors.QueryCanceled):
        holds.apply(None, MANIFEST, "test", batch=2)  # type: ignore[arg-type]


def test_no_batch_starts_after_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = _record(monkeypatch, [], limit=10)
    ticks = iter([0.0, 0.5, 1.0])
    run = holds.apply(
        None,  # type: ignore[arg-type]
        MANIFEST,
        "test",
        batch=4,
        deadline=1.0,
        clock=lambda: next(ticks),
    )
    assert run == holds.HoldRun(8, 2, False, 0, 4)
    assert sizes == [4, 4]


def test_a_waiting_cutover_stops_after_a_committed_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = _record(monkeypatch, [], limit=10)
    run = holds.apply(None, MANIFEST, "test", batch=4, stop=lambda: True)  # type: ignore[arg-type]
    assert run == holds.HoldRun(4, 1, False, 0, 4)
    assert sizes == [4]
