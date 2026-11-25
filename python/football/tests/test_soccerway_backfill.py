from types import SimpleNamespace
from typing import Any, cast

import pytest
from football.product import soccerway_recovery
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import RequestPacer
from football.providers.soccerway import SoccerwayClient


@pytest.fixture(autouse=True)
def no_upcoming_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(soccerway_recovery, "_upcoming_listing_days", lambda _sync: [])


def test_backfill_rate_includes_mapping_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    elapsed = 0.0
    repaired = False

    def read_one_page(run: Any, *_args: object, **_kwargs: object) -> dict[str, str]:
        nonlocal elapsed
        if run.counts.attempted_requests == 0:
            elapsed += 30
            run.counts.attempted_requests = 1
        return {}

    def repair(*_args: object, **_kwargs: object) -> dict[str, object]:
        nonlocal elapsed, repaired
        if repaired:
            return {"checked": 0, "applied": 0, "due_after_batch": 0, "outcomes": {}}
        repaired = True
        elapsed += 90
        return {"checked": 1, "applied": 0, "due_after_batch": 0, "outcomes": {"ALIGNED": 1}}

    monkeypatch.setattr(soccerway_recovery, "_backfill_targets", lambda _sync: [])
    monkeypatch.setattr(soccerway_recovery, "_read_within_budget", read_one_page)
    monkeypatch.setattr(soccerway_recovery, "repair_soccerway_mappings", repair)
    sync = cast(OperationalProviderSync, SimpleNamespace(pacer=RequestPacer(0)))
    summary = soccerway_recovery.backfill_soccerway_history(
        sync, SoccerwayClient(), clock=lambda: elapsed, max_requests=10
    )

    assert summary["requests_per_hour"] == 30.0
    assert summary["elapsed_seconds"] == 120.0
    assert summary["mapping_repair"] == {
        "checked": 1,
        "applied": 0,
        "due_after_batch": 0,
        "outcomes": {"ALIGNED": 1},
    }
    assert summary["ended"] == "NO_DUE_RESULT_ROUTES"


def test_background_yields_after_checkpoint_then_leaves_remaining_routes_due(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempted: list[str] = []

    def read(run: Any, route: str, *_args: object, **_kwargs: object) -> str:
        attempted.append(route)
        run.counts.attempted_requests += 1
        return route

    monkeypatch.setattr(
        soccerway_recovery,
        "_backfill_targets",
        lambda _sync: [
            soccerway_recovery._Target(kind, kind, None) for kind in ("first", "second")
        ],
    )
    monkeypatch.setattr(soccerway_recovery, "_paced_read", read)
    monkeypatch.setattr(soccerway_recovery, "_manual_backfill_waiting", lambda _sync: True)
    monkeypatch.setattr(
        soccerway_recovery,
        "repair_soccerway_mappings",
        lambda *_args, **_kwargs: {
            "checked": 0,
            "applied": 0,
            "due_after_batch": 0,
            "outcomes": {},
        },
    )
    sync = cast(
        OperationalProviderSync,
        SimpleNamespace(pacer=RequestPacer(0), progress=lambda _phase: None),
    )
    summary = soccerway_recovery.backfill_soccerway_history(
        sync,
        SoccerwayClient(),
        clock=lambda: 0.0,
        yield_to_manual=True,
    )
    assert attempted == ["first"]
    assert summary["competitions_read"] == {"first": "first"}
    assert summary["ended"] == "MANUAL_QUEUED"


def test_retained_repair_rechecks_routes_and_drains_later_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks = iter(({"old-route": 40}, {"new-route": 1}, {}))
    remaining: dict[str, int] = {}

    def repair(*_args: object, **_kwargs: object) -> dict[str, object]:
        nonlocal remaining
        remaining = next(checks)
        applied = sum(remaining.values())
        return {
            "checked": applied,
            "applied": applied,
            "due_after_batch": int("old-route" in remaining),
            "outcomes": {"ALIGNED": applied} if applied else {},
        }

    def targets(_sync: OperationalProviderSync) -> list[soccerway_recovery._Target]:
        routes = list(remaining)
        if "old-route" in remaining:
            # A large network pass must not spend the budget before the next
            # retained batch gets a turn.
            routes.extend(f"network-route-{index}" for index in range(10))
        return [soccerway_recovery._Target(route, route, None) for route in routes]

    def read(
        run: Any, targets: list[soccerway_recovery._Target], *_args: object, **_kwargs: object
    ) -> dict[str, str]:
        run.counts.attempted_requests += len(targets)
        return {target.route: target.route for target in targets}

    monkeypatch.setattr(soccerway_recovery, "repair_soccerway_mappings", repair)
    monkeypatch.setattr(soccerway_recovery, "_backfill_targets", targets)
    monkeypatch.setattr(soccerway_recovery, "_read_within_budget", read)
    sync = cast(OperationalProviderSync, SimpleNamespace(pacer=RequestPacer(0)))
    summary = soccerway_recovery.backfill_soccerway_history(
        sync, SoccerwayClient(), clock=lambda: 0.0, max_requests=10
    )

    assert summary["competitions_read"] == {"old-route": "old-route", "new-route": "new-route"}
    assert summary["mapping_repair"] == {
        "checked": 41,
        "applied": 41,
        "due_after_batch": 0,
        "outcomes": {"ALIGNED": 41},
    }
    assert summary["ended"] == "NO_DUE_RESULT_ROUTES"


@pytest.mark.parametrize("schedule_due", [True, False])
def test_due_schedule_gets_acquisition_budget_before_historical_routes(
    monkeypatch: pytest.MonkeyPatch, schedule_due: bool
) -> None:
    attempted: list[tuple[str, bool]] = []

    def read(run: Any, route: str, *_args: object, fixtures: bool = False) -> str | None:
        if fixtures and not schedule_due:
            return None
        attempted.append((route, fixtures))
        run.counts.attempted_requests += 1
        return route

    monkeypatch.setattr(
        soccerway_recovery,
        "_backfill_targets",
        lambda _sync: [
            soccerway_recovery._Target("historical", "historical", None),
            soccerway_recovery._Target("upcoming", "upcoming", None, upcoming=True),
        ],
    )
    monkeypatch.setattr(
        soccerway_recovery,
        "repair_soccerway_mappings",
        lambda *_args: {"checked": 0, "applied": 0, "due_after_batch": 0, "outcomes": {}},
    )
    monkeypatch.setattr(soccerway_recovery, "_paced_read", read)
    sync = cast(OperationalProviderSync, SimpleNamespace(pacer=RequestPacer(0)))
    summary = soccerway_recovery.backfill_soccerway_history(
        sync, SoccerwayClient(), clock=lambda: 0.0, max_requests=1
    )

    assert attempted == ([("upcoming", True)] if schedule_due else [("historical", False)])
    assert summary["ended"] == "REQUEST_BUDGET"
