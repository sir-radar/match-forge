"""Scoped, bounded FotMob client and league prioritization for Score Refresh.

Full Sync, ``FOTMOB_SYNC``, ``_live_fotmob_client``, and ``_fotmob_web_options``
remain untouched. Score Refresh uses this module only when
``MATCHFORGE_FOTMOB_ENABLED=true`` and
``MATCHFORGE_SCORE_REFRESH_FOTMOB_ENABLED=true``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.error import HTTPError
from uuid import UUID

from psycopg import Connection

from football.product.history_requests import HistoryRequestBudget
from football.providers.base import HttpTransport, UrllibHttpTransport
from football.providers.fotmob import FotmobClient

SCORE_REFRESH_FOTMOB_ENABLED_ENV = "MATCHFORGE_SCORE_REFRESH_FOTMOB_ENABLED"
SCORE_REFRESH_FOTMOB_MAX_LEAGUES_ENV = "MATCHFORGE_SCORE_REFRESH_FOTMOB_MAX_LEAGUES"
SCORE_REFRESH_FOTMOB_CONCURRENCY_ENV = "MATCHFORGE_SCORE_REFRESH_FOTMOB_CONCURRENCY"

DEFAULT_MAX_LEAGUES = 15
MAX_LEAGUES_CEILING = 15
DEFAULT_CONCURRENCY = 3
MAX_CONCURRENCY_CEILING = 3
SCORE_REFRESH_FOTMOB_TIMEOUT_SECONDS = 8.0
SCORE_REFRESH_FOTMOB_MAX_ATTEMPTS = 2
SCORE_REFRESH_FOTMOB_DEADLINE_SECONDS = 25.0
SCORE_REFRESH_FOTMOB_MIN_INTERVAL_SECONDS = 0.15


@dataclass(frozen=True, slots=True)
class FotmobLeagueTarget:
    league_id: str
    exclusive_fixtures: int
    unresolved_fixtures: int
    fixture_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FotmobLeaguePlan:
    selected: tuple[FotmobLeagueTarget, ...]
    deferred: tuple[FotmobLeagueTarget, ...]

    @property
    def selected_league_ids(self) -> list[str]:
        return [target.league_id for target in self.selected]

    def deferred_entries(self, *, reason: str = "max_leagues_cap") -> list[dict[str, object]]:
        return [
            {
                "league_id": target.league_id,
                "reason": reason,
                "exclusive_fixtures": target.exclusive_fixtures,
                "unresolved_fixtures": target.unresolved_fixtures,
                "fixture_ids": list(target.fixture_ids),
            }
            for target in self.deferred
        ]


def score_refresh_fotmob_enabled() -> bool:
    """True only when FotMob is enabled globally and opted in for Score Refresh."""
    return (
        os.environ.get("MATCHFORGE_FOTMOB_ENABLED") == "true"
        and os.environ.get(SCORE_REFRESH_FOTMOB_ENABLED_ENV) == "true"
    )


def score_refresh_fotmob_max_leagues() -> int:
    raw = os.environ.get(SCORE_REFRESH_FOTMOB_MAX_LEAGUES_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_MAX_LEAGUES
    return max(1, min(MAX_LEAGUES_CEILING, int(raw)))


def score_refresh_fotmob_concurrency() -> int:
    raw = os.environ.get(SCORE_REFRESH_FOTMOB_CONCURRENCY_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_CONCURRENCY
    return max(1, min(MAX_CONCURRENCY_CEILING, int(raw)))


class _ThreadSafeBudget:
    """Serialize HistoryRequestBudget DB checks across FotMob web worker threads."""

    def __init__(self, budget: HistoryRequestBudget) -> None:
        self._budget = budget
        self._lock = threading.Lock()

    def before_request(self) -> None:
        with self._lock:
            self._budget.before_request()

    def record_http_error(self, error: HTTPError) -> None:
        with self._lock:
            self._budget.record_http_error(error)


def _window_bounds(
    *, day: date | None, window: tuple[datetime, datetime] | None
) -> tuple[datetime | None, datetime | None]:
    if window is not None:
        return window[0], window[1]
    if day is not None:
        start = datetime.combine(day, time.min, UTC)
        return start, start + timedelta(days=1)
    return None, None


def prioritize_fotmob_targets(
    rows: list[tuple[str, str, bool]], *, max_leagues: int
) -> FotmobLeaguePlan:
    """Group ``(fixture_id, provider_competition_id, is_fotmob_exclusive)`` rows."""
    grouped: dict[str, dict[str, Any]] = {}
    for fixture_id, raw_league_id, exclusive in rows:
        league_id = str(raw_league_id).strip()
        if not league_id.isdigit():
            continue
        bucket = grouped.setdefault(
            league_id,
            {"exclusive": 0, "fixtures": []},
        )
        if fixture_id not in bucket["fixtures"]:
            bucket["fixtures"].append(fixture_id)
            if exclusive:
                bucket["exclusive"] += 1
    targets = [
        FotmobLeagueTarget(
            league_id=league_id,
            exclusive_fixtures=int(data["exclusive"]),
            unresolved_fixtures=len(data["fixtures"]),
            fixture_ids=tuple(data["fixtures"]),
        )
        for league_id, data in grouped.items()
    ]
    targets.sort(
        key=lambda target: (
            -target.exclusive_fixtures,
            -target.unresolved_fixtures,
            int(target.league_id),
        )
    )
    cap = max(1, min(MAX_LEAGUES_CEILING, max_leagues))
    return FotmobLeaguePlan(
        selected=tuple(targets[:cap]),
        deferred=tuple(targets[cap:]),
    )


def select_score_refresh_fotmob_leagues(
    connection: Connection[Any],
    *,
    day: date | None = None,
    window: tuple[datetime, datetime] | None = None,
    fixture_id: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    competition_root: UUID | None = None,
    max_leagues: int | None = None,
) -> FotmobLeaguePlan:
    """Select mapped FotMob leagues needed by eligible verified unresolved fixtures."""
    scoped_ids = list(dict.fromkeys(fixture_ids)) if fixture_ids is not None else None
    if scoped_ids is not None and not scoped_ids:
        return FotmobLeaguePlan(selected=(), deferred=())
    start, end = _window_bounds(day=day, window=window)
    rows = connection.execute(
        """SELECT f.fixture_id::text,
                  cm.provider_competition_id,
                  NOT EXISTS (
                      SELECT 1
                      FROM football.match_provider_mappings om
                      JOIN football.providers op ON op.id = om.provider_id
                      WHERE om.match_id = f.fixture_id
                        AND om.valid_to IS NULL
                        AND op.code <> 'fotmob'
                  ) AS is_fotmob_exclusive
           FROM football.product_fixtures f
           JOIN football.competition_provider_mappings cm
             ON cm.competition_id = f.competition_id
            AND cm.valid_to IS NULL
            AND football.product_mapping_trusted('competition', cm.id, cm.competition_id)
           JOIN football.providers p
             ON p.id = cm.provider_id
            AND p.code = 'fotmob'
           WHERE f.identity_status = 'VERIFIED'
             AND f.kickoff_at <= statement_timestamp()
             AND f.status NOT IN ('CANCELLED', 'POSTPONED', 'ABANDONED', 'WALKOVER')
             AND NOT (
                 f.status IN ('LIVE', 'HALF_TIME')
                 AND f.kickoff_at >= statement_timestamp() - interval '4 hours'
             )
             AND NOT (
                 f.status IN ('FINISHED', 'AWARDED')
                 AND f.home_score IS NOT NULL
                 AND f.away_score IS NOT NULL
             )
             AND NOT EXISTS (
                 SELECT 1
                 FROM football.product_result_recovery_candidates c
                 WHERE c.fixture_id = f.fixture_id
                   AND c.recovery_reason = 'HISTORY_UNQUALIFIED'
             )
             AND NOT EXISTS (
                 SELECT 1
                 FROM football.fixture_identity_resolutions r
                 WHERE r.member_fixture_id = f.fixture_id
                   AND r.active
                   AND r.representative_fixture_id <> f.fixture_id
             )
             AND (%(start)s::timestamptz IS NULL OR f.kickoff_at >= %(start)s::timestamptz)
             AND (%(end)s::timestamptz IS NULL OR f.kickoff_at < %(end)s::timestamptz)
             AND (%(fixture_id)s::uuid IS NULL OR f.fixture_id = %(fixture_id)s::uuid)
             AND (%(fixture_ids)s::uuid[] IS NULL OR f.fixture_id = ANY(%(fixture_ids)s::uuid[]))
             AND (
                 %(competition_root)s::uuid IS NULL
                 OR football.product_competition_root(f.competition_id) = %(competition_root)s::uuid
             )""",
        {
            "start": start,
            "end": end,
            "fixture_id": fixture_id,
            "fixture_ids": scoped_ids,
            "competition_root": competition_root,
        },
    ).fetchall()
    connection.commit()
    effective_cap = max_leagues if max_leagues is not None else score_refresh_fotmob_max_leagues()
    return prioritize_fotmob_targets(
        [(str(row[0]), str(row[1]), bool(row[2])) for row in rows],
        max_leagues=effective_cap,
    )


def create_score_refresh_fotmob_client(
    connection: Connection[Any],
    *,
    day: date | None = None,
    window: tuple[datetime, datetime] | None = None,
    fixture_id: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    competition_root: UUID | None = None,
    max_leagues: int | None = None,
    concurrency: int | None = None,
    timeout_seconds: float = SCORE_REFRESH_FOTMOB_TIMEOUT_SECONDS,
    max_attempts: int = SCORE_REFRESH_FOTMOB_MAX_ATTEMPTS,
    deadline_seconds: float = SCORE_REFRESH_FOTMOB_DEADLINE_SECONDS,
    web_transport: HttpTransport | None = None,
) -> tuple[FotmobClient, FotmobLeaguePlan]:
    """Create the scoped, bounded, browser-free FotMob client for Score Refresh."""
    effective_max_leagues = (
        max(1, min(MAX_LEAGUES_CEILING, max_leagues))
        if max_leagues is not None
        else score_refresh_fotmob_max_leagues()
    )
    effective_concurrency = (
        max(1, min(MAX_CONCURRENCY_CEILING, concurrency))
        if concurrency is not None
        else score_refresh_fotmob_concurrency()
    )
    plan = select_score_refresh_fotmob_leagues(
        connection,
        day=day,
        window=window,
        fixture_id=fixture_id,
        fixture_ids=fixture_ids,
        competition_root=competition_root,
        max_leagues=effective_max_leagues,
    )
    if web_transport is None:
        budget = _ThreadSafeBudget(
            HistoryRequestBudget(connection, "fotmob", historical=False, yield_to_live=False)
        )
        web_transport = UrllibHttpTransport(
            user_agent="MatchForge/0.1 approved-provider-adapter",
            accept="text/html,application/xhtml+xml",
            request_guard=budget.before_request,
            http_error_observer=budget.record_http_error,
            compressed=True,
            keep_alive=True,
            max_attempts=max_attempts,
        )
    selected_ids = plan.selected_league_ids
    client = FotmobClient(
        access_approved=True,
        acquisition="web",
        web_transport=web_transport,
        web_league_ids=lambda _day: list(selected_ids),
        timeout_seconds=timeout_seconds,
        web_max_leagues=max(1, len(selected_ids)),
        web_min_interval_seconds=SCORE_REFRESH_FOTMOB_MIN_INTERVAL_SECONDS,
        web_max_tbd_checks=0,
        browser_league_fetcher=None,
        browser_match_fetcher=None,
        max_browser_fallbacks=0,
        web_concurrency=effective_concurrency,
        web_daily_deadline_seconds=deadline_seconds,
        preserve_league_order=True,
    )
    return client, plan
