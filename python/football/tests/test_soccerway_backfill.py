from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from football.product import operational_support, soccerway_recovery
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import RequestPacer, SyncCounts
from football.providers.base import ProviderFetchError
from football.providers.soccerway import SoccerwayClient


@pytest.fixture(autouse=True)
def isolate_score_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(soccerway_recovery, "_upcoming_listing_days", lambda _sync: [])
    monkeypatch.setattr(soccerway_recovery, "_read_rich_details", lambda *_args, **_kwargs: None)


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
    # The manual run is queued once the background run has started reading.
    monkeypatch.setattr(
        soccerway_recovery, "_manual_backfill_waiting", lambda _sync: bool(attempted)
    )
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


def test_background_gives_way_to_a_queued_manual_run_before_slow_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps: list[str] = []

    def repair(*_args: object, **_kwargs: object) -> dict[str, object]:
        steps.append("repair")
        return {"checked": 0, "applied": 0, "due_after_batch": 0, "outcomes": {}}

    def targets(_sync: object) -> list[soccerway_recovery._Target]:
        steps.append("targets")
        return [soccerway_recovery._Target("route", "route", None)]

    monkeypatch.setattr(soccerway_recovery, "repair_soccerway_mappings", repair)
    monkeypatch.setattr(soccerway_recovery, "_backfill_targets", targets)
    monkeypatch.setattr(
        soccerway_recovery, "_manual_backfill_waiting", lambda _sync: "repair" in steps
    )
    monkeypatch.setattr(soccerway_recovery, "due_soccerway_details", lambda *_args, **_kwargs: [])
    sync = cast(
        OperationalProviderSync,
        SimpleNamespace(pacer=RequestPacer(0), progress=lambda _phase: None),
    )
    summary = soccerway_recovery.backfill_soccerway_history(
        sync, SoccerwayClient(), clock=lambda: 0.0, yield_to_manual=True
    )
    # The manual run arrived during mapping repair: target selection never starts.
    assert steps == ["repair"]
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


def test_historical_probe_gets_one_request_before_expensive_mapping_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turns: list[str] = []
    elapsed = 0.0

    def due(_sync: OperationalProviderSync, bounds: Any, limit: int) -> Any:
        if bounds is None:
            return iter(())
        start, end = bounds
        assert start is None and end < datetime.now(UTC)
        assert limit == 1
        return iter(["history"])

    def details(run: Any, spent: Any, *, targets: Any, limit: int) -> None:
        assert next(targets) == "history" and limit == 1
        assert not spent()
        turns.append("history")
        run.counts.attempted_requests += 1
        assert spent()

    def repair(_run: Any) -> bool:
        nonlocal elapsed
        turns.append("mapping")
        elapsed = 60
        return False

    monkeypatch.setattr(soccerway_recovery, "due_soccerway_details", due)
    monkeypatch.setattr(soccerway_recovery, "_read_rich_details", details)
    monkeypatch.setattr(soccerway_recovery, "_repair_backfill_pass", repair)
    monkeypatch.setattr(soccerway_recovery, "_backfill_targets", lambda _sync: [])
    sync = cast(OperationalProviderSync, SimpleNamespace(pacer=RequestPacer(0)))

    summary = soccerway_recovery.backfill_soccerway_history(
        sync, SoccerwayClient(), seconds=60, max_requests=10, clock=lambda: elapsed
    )

    assert turns == ["history", "mapping"]
    assert summary["ended"] == "TIME_BUDGET"


@pytest.mark.parametrize("scoped", [False, True])
def test_historical_details_get_a_turn_before_archive_exhausts_the_run(
    monkeypatch: pytest.MonkeyPatch, scoped: bool
) -> None:
    attempted: list[str] = []
    days = (date(2020, 1, 1), date(2020, 2, 1)) if scoped else None
    bounds = soccerway_recovery._backfill_bounds(days)

    def read(run: Any, route: str, *_args: object, **_kwargs: object) -> str:
        attempted.append(route)
        run.counts.attempted_requests += 1
        return route

    def details(run: Any, _spent: Any, *, limit: int, targets: Any) -> None:
        assert limit == 1
        assert next(targets) == bounds
        attempted.append("rich")
        run.counts.attempted_requests += 1

    monkeypatch.setattr(soccerway_recovery, "_paced_read", read)
    monkeypatch.setattr(soccerway_recovery, "_read_rich_details", details)
    monkeypatch.setattr(soccerway_recovery, "_read_recent_rich_details", lambda *_: None)
    monkeypatch.setattr(
        soccerway_recovery, "due_soccerway_details", lambda _sync, dates, _limit: iter([dates])
    )
    monkeypatch.setattr(
        soccerway_recovery, "_archived_seasons", lambda *_args, **_kwargs: ["older", "oldest"]
    )
    sync = cast(
        OperationalProviderSync,
        SimpleNamespace(pacer=RequestPacer(0), progress=lambda _phase: None),
    )
    run = soccerway_recovery._Run(
        sync, SoccerwayClient(), SyncCounts(), {}, set(), {}, {}, bounds=bounds
    )
    soccerway_recovery._read_within_budget(
        run,
        [soccerway_recovery._Target("current", "current", None)],
        3,
        deadline=10,
        clock=lambda: 0.0,
        sleep=lambda _: None,
    )

    assert attempted == ["current", "rich", "older"]


@pytest.mark.parametrize(("work_seconds", "next_interval"), [(0.5, 24.0), (9.0, 60.0)])
def test_paced_read_measures_work_without_counting_its_own_wait(
    monkeypatch: pytest.MonkeyPatch, work_seconds: float, next_interval: float
) -> None:
    now = 0.0

    def wait(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(operational_support, "monotonic", lambda: now)
    monkeypatch.setattr(operational_support, "sleep", wait)
    pacer = RequestPacer(4.0)
    pacer.wait()
    sync = cast(OperationalProviderSync, SimpleNamespace(pacer=pacer, progress=lambda _phase: None))
    run = soccerway_recovery._Run(
        sync,
        SoccerwayClient(),
        SyncCounts(),
        {},
        set(),
        {},
        {},
        pace=soccerway_recovery._Pace(4.0, 30.0),
    )

    def read(mock_run: soccerway_recovery._Run, route: str, **_kwargs: object) -> str:
        pacer.wait()
        wait(work_seconds)
        mock_run.counts.attempted_requests += 1
        return route

    monkeypatch.setattr(soccerway_recovery, "_read_competition", read)
    assert (
        soccerway_recovery._paced_read(run, "example/league", lambda: now, wait) == "example/league"
    )
    assert run.pace is not None
    assert now == 30.0 + work_seconds
    assert run.pace.spacing == next_interval


def test_throttled_daily_listing_counts_as_one_attempt_and_uses_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 11, 26)
    paused: list[float] = []

    def throttled(_day: date) -> None:
        raise ProviderFetchError("Source feed returned HTTP 429")

    sync = cast(
        OperationalProviderSync,
        SimpleNamespace(
            pacer=RequestPacer(4),
            progress=lambda _phase: None,
            connection=SimpleNamespace(rollback=lambda: None),
        ),
    )
    run = soccerway_recovery._Run(
        sync,
        cast(SoccerwayClient, SimpleNamespace(matches_by_date=throttled)),
        SyncCounts(),
        {},
        set(),
        {},
        {},
        pace=soccerway_recovery._Pace(4.0, 4.0),
    )
    monkeypatch.setattr(soccerway_recovery, "_upcoming_listing_days", lambda _sync: [day])
    monkeypatch.setattr(soccerway_recovery, "_claim", lambda *_args, **_kwargs: datetime.now(UTC))
    monkeypatch.setattr(soccerway_recovery, "_release", lambda *_args: None)

    soccerway_recovery._read_upcoming_listings(
        run, lambda: False, lambda: 0.0, paused.append, lambda: None
    )

    assert run.counts.attempted_requests == 1
    assert run.counts.successful_requests == 0
    assert run.pace is not None and run.pace.rate_limited == 1
    assert paused == [60.0]


def test_paced_read_uses_http_fetch_time_instead_of_db_contention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    pacer = RequestPacer(4.0)
    sync = cast(OperationalProviderSync, SimpleNamespace(pacer=pacer, progress=lambda _phase: None))
    run = soccerway_recovery._Run(
        sync,
        SoccerwayClient(),
        SyncCounts(),
        {},
        set(),
        {},
        {},
        pace=soccerway_recovery._Pace(4.0, 4.0),
    )

    def read(mock_run: soccerway_recovery._Run, route: str, **_kwargs: object) -> str:
        nonlocal now
        mock_run.last_fetch_seconds = 0.4
        now += 25.0  # Simulate heavy DB lock contention during _retain / _corroborate.
        mock_run.counts.attempted_requests += 1
        return route

    monkeypatch.setattr(soccerway_recovery, "_read_competition", read)
    got = soccerway_recovery._paced_read(run, "example/league", lambda: now, lambda _: None)
    assert got == "example/league"
    assert run.pace is not None
    assert run.pace.slow_reads == 0
    assert run.pace.spacing == 4.0


def test_acquisition_days_clips_to_window_and_requested_days_include_out_of_window() -> None:
    today = date(2026, 12, 9)
    assert (
        soccerway_recovery.acquisition_days(today, (date(2026, 11, 20), date(2026, 11, 22))) == []
    )
    assert soccerway_recovery._requested_days(today, (date(2026, 11, 20), date(2026, 11, 22))) == [
        date(2026, 11, 20),
        date(2026, 11, 21),
        date(2026, 11, 22),
    ]


def test_day_completeness_entry_distinguishes_complete_vs_gaps() -> None:
    from football.product.operational_details import _day_completeness_entry, _sync_run_status

    counts = SyncCounts(matched=5, unmatched=0, failed=0)
    complete = _day_completeness_entry(5, (0, 0, 0), counts)
    assert complete["status"] == "COMPLETE"
    assert complete["enumeration_complete"] is True
    assert _sync_run_status(counts, [], []) == "COMPLETED"

    gapped_counts = SyncCounts(matched=3, unmatched=2, failed=0)
    gapped = _day_completeness_entry(5, (0, 0, 0), gapped_counts)
    assert gapped["status"] == "COMPLETED_WITH_GAPS"
    assert gapped["missing"] == 2
    assert _sync_run_status(gapped_counts, [], ["2026-12-09"]) == "COMPLETED_WITH_GAPS"


def test_mapping_convergence_lookahead_and_held_replay(tmp_path: Any) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import mapping_convergence

    assert mapping_convergence.CONVERGENCE_LOOKAHEAD.days >= 365

    connection = MagicMock()
    connection.execute.return_value.fetchall.side_effect = [
        [("sw_live_1", 1, 1)],  # _HELD_REPLAY_CANDIDATES
        [("sw_live_1", "comp_1", "h_1", "a_1", "Home", "Away")],  # _SOURCES
    ]
    connection.execute.return_value.fetchone.return_value = (0,)  # exhausted natives
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", season_calendar_inference=False
    )
    sync.reconcile_retained_observation = MagicMock(return_value=uuid4())  # type: ignore[method-assign]

    result = mapping_convergence.replay_held_observations(sync, limit=10)
    assert result == {
        "due": 1,
        "attempted": 1,
        "bound": 1,
        "held": 0,
        "exhausted_count": 0,
    }
    assert sync.season_calendar_inference is False


def test_fixture_discovery_targets_orders_by_priority_tier(tmp_path: Any) -> None:
    from unittest.mock import MagicMock

    connection = MagicMock()
    connection.execute.return_value.fetchall.return_value = [
        ("england/premier-league", "comp1", datetime(2026, 12, 9, 15, 0, tzinfo=UTC), True)
    ]
    sync = OperationalProviderSync(connection, tmp_path, provider_code="soccerway")
    targets = soccerway_recovery._fixture_discovery_targets(sync)
    assert len(targets) == 1
    assert targets[0].route == "england/premier-league"
    sql = connection.execute.call_args.args[0]
    assert "priority_tier" in sql
    assert "external_prediction_effective" in sql


def test_ingest_observations_skips_unchanged_held_observations(tmp_path: Any) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.providers.pitchapi import PitchApiFixture

    connection = MagicMock()
    sync = OperationalProviderSync(connection, tmp_path, provider_code="soccerway")
    sync._load_geographic_scopes = MagicMock()  # type: ignore[method-assign]
    sync._refresh_unchanged_mapped_observations = MagicMock(return_value={})  # type: ignore[method-assign]
    sync._refresh_unchanged_held_observations = MagicMock(return_value={0, 1})  # type: ignore[method-assign]
    sync._resolve_fixture = MagicMock()  # type: ignore[method-assign]

    rows = [
        PitchApiFixture(
            provider_match_id=f"sw_{idx}",
            provider_competition_id="comp_1",
            provider_home_team_id=f"h_{idx}",
            provider_away_team_id=f"a_{idx}",
            home_team_name=f"Home {idx}",
            away_team_name=f"Away {idx}",
            kickoff_at=datetime(2026, 12, 9, 18, 0, tzinfo=UTC),
            status="SCHEDULED",
            provider_status="1",
            home_score=None,
            away_score=None,
            minute=None,
            added_time=None,
            period=None,
            source_updated_at=None,
            observed_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
            provider_competition_name="TEST: League",
        )
        for idx in (1, 2)
    ]
    counts = SyncCounts()
    resolved = sync._ingest_observations(rows, uuid4(), counts)

    assert resolved == [(rows[0], None), (rows[1], None)]
    assert counts.skipped == 2
    assert counts.unmatched == 2
    sync._resolve_fixture.assert_not_called()


def test_team_aliases_for_candidates_uses_indexed_query_and_cache(tmp_path: Any) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    t1, t2 = uuid4(), uuid4()
    connection = MagicMock()
    connection.execute.return_value.fetchall.return_value = [
        (t1, "home fc"),
        (t2, "away utd"),
    ]
    sync = OperationalProviderSync(connection, tmp_path, provider_code="soccerway")
    sync._team_alias_cache = {}
    nearby = [(uuid4(), datetime(2026, 12, 9, 18, 0, tzinfo=UTC), t1, t2)]

    first = sync._team_aliases_for_candidates(nearby)
    second = sync._team_aliases_for_candidates(nearby)

    assert first == {t1: frozenset({"home fc"}), t2: frozenset({"away utd"})}
    assert second == first
    assert connection.execute.call_count == 1
    sql = str(connection.execute.call_args.args[0])
    assert "product_effective_team_aliases" not in sql
    assert "product_team_aliases" in sql


def test_count_held_history_does_not_inflate_deferred_fixture_holds() -> None:
    from football.product.soccerway_recovery import _admission_counts

    counts = SyncCounts(fetched=10, matched=9, unmatched=1)
    OperationalProviderSync._count_held_history(counts, defer=True)

    summary = _admission_counts(counts)
    assert counts.history_held == 1
    assert summary["mapped"] == 9
    assert summary["held"] == 1
    assert summary["mapped"] + summary["held"] + summary["failed"] == summary["fetched"]


def test_admit_skips_fallback_for_unchanged_held_rows(tmp_path: Any, monkeypatch: Any) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import soccerway_recovery
    from football.providers.pitchapi import PitchApiFixture

    row_unchanged = PitchApiFixture(
        provider_match_id="sw_unchanged",
        provider_competition_id="comp_1",
        provider_home_team_id="h_1",
        provider_away_team_id="a_1",
        home_team_name="Home 1",
        away_team_name="Away 1",
        kickoff_at=datetime(2026, 12, 9, 18, 0, tzinfo=UTC),
        status="SCHEDULED",
        provider_status="1",
        home_score=None,
        away_score=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        provider_competition_name="TEST: League",
    )
    row_changed = PitchApiFixture(
        provider_match_id="sw_changed",
        provider_competition_id="comp_1",
        provider_home_team_id="h_2",
        provider_away_team_id="a_2",
        home_team_name="Home 2",
        away_team_name="Away 2",
        kickoff_at=datetime(2026, 12, 9, 18, 0, tzinfo=UTC),
        status="SCHEDULED",
        provider_status="1",
        home_score=None,
        away_score=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        provider_competition_name="TEST: League",
    )

    sync = OperationalProviderSync(MagicMock(), tmp_path, provider_code="soccerway")
    sync._last_unchanged_held = {"sw_unchanged"}
    sync._ingest_observations = MagicMock(  # type: ignore[method-assign]
        return_value=[(row_unchanged, None), (row_changed, None)]
    )
    fallback_calls: list[str] = []
    monkeypatch.setattr(
        soccerway_recovery,
        "_admit_mapped_season_fallback",
        lambda _run, row, _snap: fallback_calls.append(row.provider_match_id),
    )
    run = soccerway_recovery._Run(sync, MagicMock(), SyncCounts(), {}, set(), {}, {}, admit=True)
    soccerway_recovery._admit(run, [row_unchanged, row_changed], uuid4())

    assert fallback_calls == ["sw_changed"]


def test_converge_all_providers_prioritizes_soccerway_and_prevents_starvation(
    tmp_path: Any, monkeypatch: Any
) -> None:
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from football.product import mapping_convergence

    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = (True,)
    connection.execute.return_value.fetchall.return_value = [
        ("soccerway", None),
        ("fotmob", None),
        ("pitchapi", None),
    ]
    monkeypatch.setattr(
        mapping_convergence,
        "provider_permission",
        lambda _conn, code, _scope: SimpleNamespace(
            allows=lambda _lvl: code != "pitchapi",
            level="SUSPENDED" if code == "pitchapi" else "FULL",
        ),
    )
    called_order: list[tuple[str, float]] = []

    def fake_converge(
        sync: OperationalProviderSync,
        *,
        limit: int = 200,
        budget: timedelta = timedelta(seconds=60),
    ) -> dict[str, Any]:
        called_order.append((sync.provider_code, budget.total_seconds()))
        return {"version": "ProviderMappingConvergenceV1", "proposed": 0, "bound": 0}

    monkeypatch.setattr(mapping_convergence, "converge_provider_mappings", fake_converge)
    monkeypatch.setattr(mapping_convergence, "_record_attempt", lambda *_a, **_kw: None)

    result = mapping_convergence.converge_all_providers(
        connection, tmp_path, budget=timedelta(seconds=60)
    )

    assert [c[0] for c in called_order] == ["soccerway", "fotmob"]
    assert called_order[0][1] >= 24.0
    assert called_order[1][1] >= 24.0
    assert result["providers"]["pitchapi"] == {"skipped": "CANONICAL_SUSPENDED"}


def test_discovery_dispositions_and_bounded_backoff() -> None:
    from datetime import timedelta
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product.soccerway_discovery import discovery_disposition, record_discovery

    assert discovery_disposition("MAPPED") == "AUTO_RESOLVED"
    assert discovery_disposition("NO_VERIFIED_CANDIDATE") == "AWAITING_EVIDENCE"
    assert discovery_disposition("LISTING_UNAVAILABLE") == "SOURCE_UNAVAILABLE"
    assert discovery_disposition("CANONICAL_HISTORY_COLLISION") == "RETRY_SCHEDULED"

    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    now = datetime(2026, 12, 9, 18, 0, tzinfo=UTC)
    record_discovery(
        connection,
        now,
        [(uuid4(), now, "NO_VERIFIED_CANDIDATE", [])],
        None,
        timedelta(days=3),
    )
    sql = str(cursor.executemany.call_args.args[0])
    assert "LEAST(" in sql
    assert "prior.reason = EXCLUDED.reason" in sql


def test_select_unique_provider_candidate_prefers_soccerway() -> None:
    from football.product.external_prediction_recovery import _select_unique_provider_candidate

    sw = ("soccerway", "sw1")
    fm = ("fotmob", "fm1")
    assert _select_unique_provider_candidate([fm, sw], ["soccerway", "fotmob"]) == sw
    assert (
        _select_unique_provider_candidate([sw, ("soccerway", "sw2"), fm], ["soccerway", "fotmob"])
        == fm
    )
    assert (
        _select_unique_provider_candidate([sw, ("soccerway", "sw2")], ["soccerway", "fotmob"])
        is None
    )

    sw_t = (
        "soccerway",
        "sw1",
        None,
        None,
        None,
        "A",
        "B",
        datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
    )
    fm_t = ("fotmob", "fm1", None, None, None, "A", "B", datetime(2026, 12, 9, 18, 0, tzinfo=UTC))
    assert _select_unique_provider_candidate([sw_t, fm_t], ["soccerway", "fotmob"]) is None


def test_discovery_retry_cap_is_urgency_sensitive() -> None:
    from datetime import timedelta

    from football.product.soccerway_discovery import _retry_cap

    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    assert _retry_cap("NO_VERIFIED_CANDIDATE", now, now, status="LIVE") == timedelta(minutes=30)
    assert _retry_cap(
        "NO_VERIFIED_CANDIDATE", now - timedelta(days=1), now, missing_result=True
    ) == timedelta(minutes=30)
    assert _retry_cap("NO_VERIFIED_CANDIDATE", now + timedelta(days=1), now) == timedelta(hours=2)
    assert _retry_cap("NO_VERIFIED_CANDIDATE", now + timedelta(days=5), now) == timedelta(days=1)
    assert _retry_cap("NO_VERIFIED_CANDIDATE", now - timedelta(days=5), now) == timedelta(days=30)
    assert _retry_cap("CANONICAL_HISTORY_COLLISION", now - timedelta(days=5), now) == timedelta(
        days=14
    )


def test_cli_soccerway_fixtures_passes_incremental(tmp_path: Any, monkeypatch: Any) -> None:
    import argparse
    from unittest.mock import MagicMock

    from football.product import cli

    captured: list[bool] = []

    def _fake_acquire(*_a: Any, **kw: Any) -> dict[str, Any]:
        captured.append(bool(kw.get("incremental")))
        return {}

    monkeypatch.setattr(cli, "_soccerway_sync", lambda *_a, **_kw: (MagicMock(), MagicMock()))
    monkeypatch.setattr(cli, "_with_progress", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "acquire_soccerway_fixtures", _fake_acquire)
    args = argparse.Namespace(
        database_url="postgresql://test",
        data_root=tmp_path,
        date=None,
        from_date=None,
        incremental=True,
    )
    cli._soccerway_fixtures(MagicMock(), args)
    assert captured == [True]
