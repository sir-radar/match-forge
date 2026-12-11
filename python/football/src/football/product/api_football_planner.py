"""Budget-aware, cache-first acquisition planner for API-Football."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

DEFAULT_COMPETITIONS_TTL = timedelta(hours=24)
DEFAULT_TODAY_TTL = timedelta(minutes=15)
DEFAULT_FUTURE_TTL = timedelta(hours=6)
DEFAULT_PAST_TERMINAL_GRACE = timedelta(hours=3)


class DatePlanAction(StrEnum):
    FETCH = "FETCH"
    REUSE_CACHE = "REUSE_CACHE"
    SKIP_PLAN_WINDOW = "SKIP_PLAN_WINDOW"
    SKIP_BUDGET = "SKIP_BUDGET"


@dataclass(frozen=True, slots=True)
class BudgetState:
    requests_used: int
    remaining_day: int | None
    remaining_minute: int | None
    exhausted: bool
    deferred_until: datetime | None
    daily_reserve: int = 0

    def available_requests(self, now: datetime) -> int | None:
        """Return usable request count after reserve, or None when daily remaining is unknown."""
        if self.exhausted:
            return 0
        if self.deferred_until is not None and self.deferred_until > now:
            return 0
        if self.remaining_day is None:
            return None
        return max(0, self.remaining_day - max(0, self.daily_reserve))


@dataclass(frozen=True, slots=True)
class DateCoverageState:
    day: date
    last_snapshot_at: datetime | None = None
    total_canonical_fixtures: int = 0
    unmapped_canonical_fixtures: int = 0
    pending_or_live_fixtures: int = 0
    all_fixtures_terminal: bool = False
    latest_kickoff_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PlannedDateAction:
    day: date
    action: DatePlanAction
    priority: int
    reason: str


@dataclass(frozen=True, slots=True)
class AcquisitionPlan:
    fetch_competitions: bool
    competitions_reason: str
    date_actions: tuple[PlannedDateAction, ...]
    estimated_requests: int
    budget_available: int | None

    @property
    def fetch_dates(self) -> tuple[date, ...]:
        return tuple(item.day for item in self.date_actions if item.action is DatePlanAction.FETCH)

    @property
    def reuse_cache_dates(self) -> tuple[date, ...]:
        return tuple(
            item.day for item in self.date_actions if item.action is DatePlanAction.REUSE_CACHE
        )

    @property
    def skipped_plan_window_dates(self) -> tuple[date, ...]:
        return tuple(
            item.day for item in self.date_actions if item.action is DatePlanAction.SKIP_PLAN_WINDOW
        )

    @property
    def skipped_budget_dates(self) -> tuple[date, ...]:
        return tuple(
            item.day for item in self.date_actions if item.action is DatePlanAction.SKIP_BUDGET
        )


def _is_cache_fresh(
    day: date,
    today: date,
    now: datetime,
    state: DateCoverageState,
    *,
    today_ttl: timedelta,
    future_ttl: timedelta,
    past_terminal_grace: timedelta,
) -> str | None:
    snapshot_at = state.last_snapshot_at
    if snapshot_at is None:
        return None
    if day < today - timedelta(days=1):
        if (
            state.all_fixtures_terminal
            and state.pending_or_live_fixtures == 0
            and (
                state.latest_kickoff_at is None
                or snapshot_at >= state.latest_kickoff_at + past_terminal_grace
            )
        ):
            return "terminal_snapshot_fresh"
        return None
    if day <= today:
        if now - snapshot_at < today_ttl and state.pending_or_live_fixtures == 0:
            return "recent_snapshot_fresh"
        return None
    if now - snapshot_at < future_ttl:
        return "future_snapshot_fresh"
    return None


def _priority_key(
    day: date,
    today: date,
    state: DateCoverageState,
) -> tuple[int, int, int, int, date]:
    if day == today:
        tier = 0
    elif day == today - timedelta(days=1):
        tier = 1
    elif today < day <= today + timedelta(days=3):
        tier = 2
    elif state.unmapped_canonical_fixtures > 0 or state.pending_or_live_fixtures > 0:
        tier = 3
    else:
        tier = 4
    distance = abs((day - today).days)
    return (
        tier,
        distance,
        -state.unmapped_canonical_fixtures,
        -state.pending_or_live_fixtures,
        day,
    )


def _plan_competitions_step(
    *,
    now_utc: datetime,
    available: int | None,
    competitions_last_fetched_at: datetime | None,
    competitions_ttl: timedelta,
    force_refresh: bool,
) -> tuple[bool, str]:
    if (
        not force_refresh
        and competitions_last_fetched_at is not None
        and now_utc - competitions_last_fetched_at < competitions_ttl
    ):
        return False, "cached_fresh"
    if available == 0:
        return False, "budget_exhausted"
    return True, "refresh_due"


def _classify_non_fetch_action(
    day: date,
    today: date,
    now_utc: datetime,
    state: DateCoverageState,
    *,
    plan_window_days: int | None,
    force_refresh: bool,
    today_ttl: timedelta,
    future_ttl: timedelta,
    past_terminal_grace: timedelta,
) -> PlannedDateAction | None:
    if (
        plan_window_days is not None
        and day < today - timedelta(days=plan_window_days)
        and not force_refresh
    ):
        if state.last_snapshot_at is not None:
            return PlannedDateAction(
                day=day,
                action=DatePlanAction.REUSE_CACHE,
                priority=0,
                reason="plan_window_retained_replay",
            )
        return PlannedDateAction(
            day=day,
            action=DatePlanAction.SKIP_PLAN_WINDOW,
            priority=0,
            reason="outside_plan_window",
        )
    if force_refresh:
        return None
    fresh_reason = _is_cache_fresh(
        day,
        today,
        now_utc,
        state,
        today_ttl=today_ttl,
        future_ttl=future_ttl,
        past_terminal_grace=past_terminal_grace,
    )
    if fresh_reason is None:
        return None
    return PlannedDateAction(
        day=day,
        action=DatePlanAction.REUSE_CACHE,
        priority=0,
        reason=fresh_reason,
    )


def plan_acquisition(
    requested_dates: Sequence[date],
    *,
    now: datetime,
    budget: BudgetState,
    coverage_by_date: Mapping[date, DateCoverageState] | None = None,
    competitions_last_fetched_at: datetime | None = None,
    competitions_ttl: timedelta = DEFAULT_COMPETITIONS_TTL,
    today_ttl: timedelta = DEFAULT_TODAY_TTL,
    future_ttl: timedelta = DEFAULT_FUTURE_TTL,
    past_terminal_grace: timedelta = DEFAULT_PAST_TERMINAL_GRACE,
    plan_window_days: int | None = None,
    force_refresh: bool = False,
) -> AcquisitionPlan:
    """Build a deterministic, budget-aware acquisition plan for API-Football."""
    now_utc = now.astimezone(UTC)
    today = now_utc.date()
    coverage = coverage_by_date or {}
    available = budget.available_requests(now_utc)

    fetch_competitions, competitions_reason = _plan_competitions_step(
        now_utc=now_utc,
        available=available,
        competitions_last_fetched_at=competitions_last_fetched_at,
        competitions_ttl=competitions_ttl,
        force_refresh=force_refresh,
    )
    remaining_slots = None if available is None else max(0, available - int(fetch_competitions))

    unique_days = sorted(dict.fromkeys(requested_dates))
    non_fetch_actions: list[PlannedDateAction] = []
    fetch_candidates: list[tuple[date, DateCoverageState]] = []

    for day in unique_days:
        state = coverage.get(day, DateCoverageState(day=day))
        non_fetch = _classify_non_fetch_action(
            day,
            today,
            now_utc,
            state,
            plan_window_days=plan_window_days,
            force_refresh=force_refresh,
            today_ttl=today_ttl,
            future_ttl=future_ttl,
            past_terminal_grace=past_terminal_grace,
        )
        if non_fetch is not None:
            non_fetch_actions.append(non_fetch)
            continue
        fetch_candidates.append((day, state))

    fetch_candidates.sort(key=lambda item: _priority_key(item[0], today, item[1]))

    fetch_actions: list[PlannedDateAction] = []
    skipped_budget_actions: list[PlannedDateAction] = []
    for index, (day, state) in enumerate(fetch_candidates, start=1):
        if remaining_slots is None or remaining_slots > 0:
            if remaining_slots is not None:
                remaining_slots -= 1
            reason = (
                "gap_fill"
                if state.unmapped_canonical_fixtures > 0
                else ("live_or_pending" if state.pending_or_live_fixtures > 0 else "scheduled_sync")
            )
            fetch_actions.append(
                PlannedDateAction(
                    day=day,
                    action=DatePlanAction.FETCH,
                    priority=index,
                    reason=reason,
                )
            )
        else:
            skipped_budget_actions.append(
                PlannedDateAction(
                    day=day,
                    action=DatePlanAction.SKIP_BUDGET,
                    priority=index,
                    reason="daily_budget_reserve_or_exhausted",
                )
            )

    all_actions = tuple([*fetch_actions, *non_fetch_actions, *skipped_budget_actions])
    estimated_requests = int(fetch_competitions) + len(fetch_actions)
    return AcquisitionPlan(
        fetch_competitions=fetch_competitions,
        competitions_reason=competitions_reason,
        date_actions=all_actions,
        estimated_requests=estimated_requests,
        budget_available=available,
    )
