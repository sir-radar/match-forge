from datetime import UTC, datetime, timedelta

from football.product.api_football_planner import (
    BudgetState,
    DateCoverageState,
    DatePlanAction,
    plan_acquisition,
)


def test_plan_prioritizes_today_yesterday_near_future_and_gaps() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    today = now.date()
    dates = [
        today - timedelta(days=10),
        today - timedelta(days=5),  # has unmapped canonical gap
        today + timedelta(days=2),
        today + timedelta(days=6),
        today - timedelta(days=1),
        today,
        today,  # duplicate should be deduplicated
    ]
    coverage = {
        today - timedelta(days=5): DateCoverageState(
            day=today - timedelta(days=5),
            unmapped_canonical_fixtures=3,
        ),
    }
    plan = plan_acquisition(
        dates,
        now=now,
        budget=BudgetState(0, 100, 10, False, None),
        coverage_by_date=coverage,
    )

    assert plan.fetch_competitions is True
    assert plan.fetch_dates == (
        today,
        today - timedelta(days=1),
        today + timedelta(days=2),
        today - timedelta(days=5),
        today + timedelta(days=6),
        today - timedelta(days=10),
    )
    assert plan.estimated_requests == 7


def test_plan_reuses_fresh_competitions_and_cached_dates() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    today = now.date()
    past_terminal = today - timedelta(days=4)
    future_day = today + timedelta(days=2)

    coverage = {
        past_terminal: DateCoverageState(
            day=past_terminal,
            last_snapshot_at=datetime(2026, 12, 8, 1, 0, tzinfo=UTC),
            total_canonical_fixtures=10,
            all_fixtures_terminal=True,
            latest_kickoff_at=datetime(2026, 12, 7, 20, 0, tzinfo=UTC),
        ),
        today: DateCoverageState(
            day=today,
            last_snapshot_at=now - timedelta(minutes=5),
            pending_or_live_fixtures=0,
        ),
        future_day: DateCoverageState(
            day=future_day,
            last_snapshot_at=now - timedelta(hours=1),
        ),
    }
    plan = plan_acquisition(
        [past_terminal, today, future_day],
        now=now,
        budget=BudgetState(10, 90, 10, False, None),
        coverage_by_date=coverage,
        competitions_last_fetched_at=now - timedelta(hours=2),
    )

    assert plan.fetch_competitions is False
    assert plan.competitions_reason == "cached_fresh"
    assert plan.fetch_dates == ()
    assert set(plan.reuse_cache_dates) == {past_terminal, today, future_day}
    assert plan.estimated_requests == 0


def test_plan_respects_plan_window_and_replays_retained_snapshots() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    today = now.date()
    old_uncached = today - timedelta(days=10)
    old_cached = today - timedelta(days=8)

    plan = plan_acquisition(
        [old_uncached, old_cached, today],
        now=now,
        budget=BudgetState(0, 100, 10, False, None),
        coverage_by_date={
            old_cached: DateCoverageState(
                day=old_cached,
                last_snapshot_at=now - timedelta(days=7),
            )
        },
        plan_window_days=1,
    )

    assert plan.fetch_dates == (today,)
    assert plan.reuse_cache_dates == (old_cached,)
    assert plan.skipped_plan_window_dates == (old_uncached,)
    assert plan.estimated_requests == 2  # competitions + today


def test_plan_enforces_daily_reserve_and_exhaustion() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    today = now.date()
    dates = [today, today - timedelta(days=1), today + timedelta(days=1)]

    # 23 remaining with reserve 20 => only 3 usable requests (1 competitions + 2 dates)
    plan = plan_acquisition(
        dates,
        now=now,
        budget=BudgetState(77, 23, 10, False, None, daily_reserve=20),
    )
    assert plan.budget_available == 3
    assert plan.fetch_competitions is True
    assert plan.fetch_dates == (today, today - timedelta(days=1))
    assert plan.skipped_budget_dates == (today + timedelta(days=1),)
    assert plan.estimated_requests == 3

    exhausted_plan = plan_acquisition(
        dates,
        now=now,
        budget=BudgetState(100, 0, 0, True, None),
    )
    assert exhausted_plan.fetch_competitions is False
    assert exhausted_plan.fetch_dates == ()
    assert len(exhausted_plan.skipped_budget_dates) == 3

    deferred_plan = plan_acquisition(
        dates,
        now=now,
        budget=BudgetState(50, 50, 0, False, now + timedelta(minutes=1)),
    )
    assert deferred_plan.budget_available == 0
    assert deferred_plan.fetch_dates == ()


def test_before_after_quota_reduction_on_repeated_multi_day_sync() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    today = now.date()
    days = [today - timedelta(days=offset) for offset in range(7)]

    # First run (cold cache): 1 competitions + 7 days = 8 requests
    cold = plan_acquisition(days, now=now, budget=BudgetState(0, 100, 10, False, None))
    assert cold.estimated_requests == 8

    # Second run 5 minutes later: all 7 days + competitions are cached/terminal -> 0 requests
    warm_coverage = {
        day: DateCoverageState(
            day=day,
            last_snapshot_at=now - timedelta(minutes=5),
            all_fixtures_terminal=(day < today - timedelta(days=1)),
            latest_kickoff_at=datetime.combine(day, datetime.min.time(), UTC),
        )
        for day in days
    }
    warm = plan_acquisition(
        days,
        now=now,
        budget=BudgetState(8, 92, 10, False, None),
        coverage_by_date=warm_coverage,
        competitions_last_fetched_at=now - timedelta(minutes=5),
    )
    assert warm.estimated_requests == 0
    assert all(a.action is DatePlanAction.REUSE_CACHE for a in warm.date_actions)
