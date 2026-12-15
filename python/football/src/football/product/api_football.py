"""API-Football transport and response normalization for MVP ingestion."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from http.client import HTTPMessage
from typing import Any, Protocol, cast

import urllib3
from psycopg import Connection, connect
from psycopg import Error as PsycopgError

from football.product.history_requests import retry_after_time
from football.product.kickoff_time import valid_timezone
from football.providers.base import HttpResponseV1, ProviderFetchError

API_BASE_URL = "https://v3.football.api-sports.io"
DEFAULT_DAILY_LIMIT = 100
DEFAULT_MINUTE_LIMIT = 10
DEFAULT_DAILY_RESERVE = 20
DEFAULT_VPN_CHECK_TTL_SECONDS = 30.0
MAX_VPN_CHECK_TTL_SECONDS = 120.0
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# Cloudflare reports here whether this host's traffic leaves through WARP. It is never
# the provider's own host, so the check itself cannot reach API-Football over the VPN.
VPN_TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"
VPN_RETRY_DELAY = timedelta(minutes=5)
Transport = Callable[[str, Mapping[str, str]], bytes | HttpResponseV1]


def _vpn_check_ttl_seconds() -> float:
    raw = os.environ.get("MATCHFORGE_API_FOOTBALL_VPN_CHECK_TTL_SECONDS")
    if raw is None or not raw.strip():
        return DEFAULT_VPN_CHECK_TTL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_VPN_CHECK_TTL_SECONDS
    if value <= 0.0:
        return 0.0
    return min(value, MAX_VPN_CHECK_TTL_SECONDS)


def _int_env(name: str, default: int, *, minimum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def api_football_daily_limit() -> int:
    return _int_env("MATCHFORGE_API_FOOTBALL_DAILY_LIMIT", DEFAULT_DAILY_LIMIT, minimum=1)


def api_football_minute_limit() -> int:
    return _int_env("MATCHFORGE_API_FOOTBALL_MINUTE_LIMIT", DEFAULT_MINUTE_LIMIT, minimum=1)


def api_football_daily_reserve() -> int:
    return _int_env("MATCHFORGE_API_FOOTBALL_DAILY_RESERVE", DEFAULT_DAILY_RESERVE, minimum=0)


@dataclass(frozen=True, slots=True)
class RequestReservation:
    window_date: date
    sequence: int
    requested_at: datetime


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    window_date: date
    requests_used: int
    remaining_day: int | None
    remaining_minute: int | None
    exhausted: bool
    deferred_until: datetime | None


class RequestBudget(Protocol):
    def before_request(self) -> RequestReservation: ...

    def record_response(
        self, reservation: RequestReservation, remaining: int | None, minute_remaining: int | None
    ) -> None: ...

    def record_rejection(
        self, reservation: RequestReservation, detail: str, retry_after: str | None = None
    ) -> None: ...


class PostgresApiFootballBudget:
    """Persistent daily request circuit; reset is date-based, not a guessed timestamp."""

    def __init__(
        self,
        database_url: str,
        floor: int | None = None,
        *,
        daily_limit: int | None = None,
        minute_limit: int | None = None,
    ) -> None:
        """``floor`` leaves that many of the day's reported remaining requests unused.

        Bulk history and normal background work leave the configured daily reserve
        (default 20 of 100) for controlled manual operations and recovery.
        """
        resolved_floor = api_football_daily_reserve() if floor is None else floor
        resolved_daily = api_football_daily_limit() if daily_limit is None else daily_limit
        resolved_minute = api_football_minute_limit() if minute_limit is None else minute_limit
        if resolved_floor < 0:
            raise ValueError("floor must be non-negative")
        if resolved_daily <= 0:
            raise ValueError("daily_limit must be positive")
        if resolved_minute <= 0:
            raise ValueError("minute_limit must be positive")
        self.database_url = database_url
        self.floor = resolved_floor
        self.daily_limit = resolved_daily
        self.minute_limit = resolved_minute
        self._lock = threading.Lock()
        self._connection: Connection[Any] | None = None

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                with suppress(Exception):
                    self._connection.close()
                self._connection = None

    @staticmethod
    def _drop_connection(conn: Connection[Any] | None, *, autocommit: bool) -> None:
        if conn is None:
            return
        with suppress(Exception):
            if not autocommit and not conn.closed:
                conn.rollback()
        with suppress(Exception):
            conn.close()

    @contextmanager
    def _cursor(self, *, autocommit: bool) -> Iterator[Any]:
        with self._lock:
            for attempt in range(2):
                conn = self._connection
                try:
                    if conn is None or conn.closed:
                        conn = connect(self.database_url, autocommit=autocommit)
                        self._connection = conn
                    elif conn.autocommit != autocommit:
                        conn.autocommit = autocommit
                    with conn.cursor() as cursor:
                        yield cursor
                    if not autocommit:
                        conn.commit()
                    return
                except PsycopgError as error:
                    self._drop_connection(conn, autocommit=autocommit)
                    self._connection = None
                    if attempt == 1:
                        raise ApiFootballError(
                            "API-Football quota accounting unavailable; failing closed"
                        ) from error

    def before_request(self) -> RequestReservation:
        usable_daily = max(0, self.daily_limit - self.floor)
        if usable_daily == 0:
            raise ApiFootballError("API-Football quota or cooldown active; request suppressed")
        with self._cursor(autocommit=True) as cursor:
            cursor.execute(
                """WITH request_clock AS (SELECT clock_timestamp() AS requested_at)
                   INSERT INTO football.provider_request_budgets (
                       provider_code, window_date, requests_used, remaining_requests,
                       exhausted, minute_window, minute_remaining, deferred_until
                   ) SELECT 'api_football', (requested_at AT TIME ZONE 'UTC')::date, 1,
                       %(daily_limit)s - 1, (%(daily_limit)s <= 1),
                       requested_at, %(minute_limit)s - 1,
                       (SELECT max(deferred_until) FROM football.provider_request_budgets
                        WHERE provider_code = 'api_football') FROM request_clock
                   WHERE %(usable_daily)s > 0
                     AND NOT EXISTS (SELECT 1 FROM football.provider_request_budgets
                       WHERE provider_code = 'api_football' AND deferred_until > requested_at)
                   ON CONFLICT (provider_code, window_date) DO UPDATE SET
                       requests_used = football.provider_request_budgets.requests_used + 1,
                       remaining_requests = LEAST(
                           COALESCE(
                               football.provider_request_budgets.remaining_requests,
                               %(daily_limit)s
                           ) - 1,
                           GREATEST(
                               0,
                               %(daily_limit)s
                               - (football.provider_request_budgets.requests_used + 1)
                           )
                       ),
                       exhausted = (
                           football.provider_request_budgets.requests_used + 1 >= %(daily_limit)s
                           OR COALESCE(
                               football.provider_request_budgets.remaining_requests = 1, false
                           )
                       ),
                       minute_window = CASE WHEN
                           football.provider_request_budgets.minute_window IS NULL
                           OR football.provider_request_budgets.minute_window <=
                               (SELECT requested_at FROM request_clock) - interval '1 minute'
                           THEN (SELECT requested_at FROM request_clock)
                           ELSE football.provider_request_budgets.minute_window END,
                       minute_remaining = CASE WHEN
                           football.provider_request_budgets.minute_window IS NULL
                           OR football.provider_request_budgets.minute_window <=
                               (SELECT requested_at FROM request_clock) - interval '1 minute'
                           THEN %(minute_limit)s - 1
                           ELSE LEAST(
                               COALESCE(
                                   football.provider_request_budgets.minute_remaining,
                                   %(minute_limit)s
                               ),
                               %(minute_limit)s
                           ) - 1 END,
                       deferred_until = GREATEST(
                           football.provider_request_budgets.deferred_until,
                           CASE WHEN
                               football.provider_request_budgets.minute_window IS NOT NULL
                               AND football.provider_request_budgets.minute_window >
                                   (SELECT requested_at FROM request_clock) - interval '1 minute'
                               AND LEAST(
                                   COALESCE(
                                       football.provider_request_budgets.minute_remaining,
                                       %(minute_limit)s
                                   ),
                                   %(minute_limit)s
                               ) <= 1
                           THEN (
                               football.provider_request_budgets.minute_window
                               + interval '1 minute'
                           )
                           END),
                       updated_at = clock_timestamp()
                   WHERE NOT football.provider_request_budgets.exhausted
                     AND football.provider_request_budgets.requests_used < %(usable_daily)s
                     AND (football.provider_request_budgets.remaining_requests IS NULL
                          OR football.provider_request_budgets.remaining_requests > %(floor)s)
                     AND (football.provider_request_budgets.minute_window IS NULL
                          OR football.provider_request_budgets.minute_window <=
                              (SELECT requested_at FROM request_clock) - interval '1 minute'
                          OR football.provider_request_budgets.minute_remaining IS NULL
                          OR football.provider_request_budgets.minute_remaining > 0)
                     AND (football.provider_request_budgets.deferred_until IS NULL
                          OR football.provider_request_budgets.deferred_until <=
                              (SELECT requested_at FROM request_clock))
                   RETURNING window_date, requests_used,
                             (SELECT requested_at FROM request_clock)""",
                {
                    "floor": self.floor,
                    "daily_limit": self.daily_limit,
                    "minute_limit": self.minute_limit,
                    "usable_daily": usable_daily,
                },
            )
            row = cursor.fetchone()
            if row is None:
                until = cursor.execute(
                    """SELECT GREATEST(max(deferred_until),
                        max(CASE WHEN window_date=(clock_timestamp() AT TIME ZONE 'UTC')::date
                            AND (exhausted OR remaining_requests<=%(floor)s
                                 OR requests_used>=%(usable_daily)s)
                            THEN (window_date+1)::timestamp AT TIME ZONE 'UTC' END),
                        max(CASE WHEN minute_remaining=0
                            THEN minute_window+interval '1 minute' END))
                    FROM football.provider_request_budgets WHERE provider_code='api_football'""",
                    {"floor": self.floor, "usable_daily": usable_daily},
                ).fetchone()
                raise ApiFootballError(
                    "API-Football quota or cooldown active; request suppressed",
                    retry_after=until[0] if until else None,
                )
            return RequestReservation(*row)

    def record_response(
        self, reservation: RequestReservation, remaining: int | None, minute_remaining: int | None
    ) -> None:
        with self._cursor(autocommit=False) as cursor:
            cursor.execute(
                """SELECT remaining_requests, requests_used, exhausted,
                          minute_window, minute_remaining
                   FROM football.provider_request_budgets
                   WHERE provider_code = 'api_football' AND window_date = %s FOR UPDATE""",
                (reservation.window_date,),
            )
            state = cursor.fetchone()
            if state is None:
                raise ApiFootballError("API-Football quota reservation is missing")
            candidate = _monotonic_remaining(state[0], remaining, state[1] - reservation.sequence)
            if state[2]:
                candidate = 0
            minute = reservation.requested_at
            effective_minute = _monotonic_remaining(
                None, minute_remaining, state[1] - reservation.sequence
            )
            minute_window, minute_value = _minute_quota(
                state[3], state[4], minute, effective_minute
            )
            cursor.execute(
                """UPDATE football.provider_request_budgets
                      SET remaining_requests = %s, exhausted = exhausted OR COALESCE(%s = 0, false),
                          minute_window = %s, minute_remaining = %s,
                          deferred_until = GREATEST(deferred_until,
                              CASE WHEN %s::integer = 0
                                   THEN clock_timestamp()+interval '1 minute' END),
                          updated_at = clock_timestamp()
                    WHERE provider_code = 'api_football' AND window_date = %s""",
                (
                    candidate,
                    candidate,
                    minute_window,
                    minute_value,
                    minute_value,
                    reservation.window_date,
                ),
            )

    def record_rejection(
        self, reservation: RequestReservation, detail: str, retry_after: str | None = None
    ) -> None:
        until = _quota_retry_after(detail, datetime.now(UTC), retry_after)
        if until is None:
            return
        lowered = detail.casefold()
        daily = "daily" in lowered or "for the day" in lowered
        with self._cursor(autocommit=True) as cursor:
            cursor.execute(
                """UPDATE football.provider_request_budgets
                      SET remaining_requests = CASE WHEN %s THEN 0 ELSE remaining_requests END,
                          exhausted = exhausted OR %s,
                          deferred_until = GREATEST(deferred_until, %s),
                          last_error = %s, updated_at = clock_timestamp()
                    WHERE provider_code = 'api_football' AND window_date = %s""",
                (daily, daily, until, detail[:1000], reservation.window_date),
            )

    def snapshot(self) -> BudgetSnapshot:
        """Read today's UTC budget state and any active provider cooldown."""
        with self._cursor(autocommit=True) as cursor:
            row = cursor.execute(
                """WITH clock AS (SELECT clock_timestamp() AS now)
                   SELECT (now AT TIME ZONE 'UTC')::date AS window_date,
                          COALESCE((SELECT b.requests_used
                                      FROM football.provider_request_budgets b
                                     WHERE b.provider_code = 'api_football'
                                       AND b.window_date = (now AT TIME ZONE 'UTC')::date), 0),
                          (SELECT b.remaining_requests
                             FROM football.provider_request_budgets b
                            WHERE b.provider_code = 'api_football'
                              AND b.window_date = (now AT TIME ZONE 'UTC')::date),
                          (SELECT CASE
                                      WHEN b.minute_window IS NOT NULL
                                       AND b.minute_window > now - interval '1 minute'
                                      THEN b.minute_remaining
                                      ELSE NULL
                                  END
                             FROM football.provider_request_budgets b
                            WHERE b.provider_code = 'api_football'
                              AND b.window_date = (now AT TIME ZONE 'UTC')::date),
                          COALESCE((SELECT b.exhausted
                                      FROM football.provider_request_budgets b
                                     WHERE b.provider_code = 'api_football'
                                       AND b.window_date = (now AT TIME ZONE 'UTC')::date), false),
                          (SELECT max(b.deferred_until)
                             FROM football.provider_request_budgets b
                            WHERE b.provider_code = 'api_football'
                              AND b.deferred_until > now)
                   FROM clock""",
            ).fetchone()
        assert row is not None
        return BudgetSnapshot(
            window_date=row[0],
            requests_used=int(row[1]),
            remaining_day=row[2],
            remaining_minute=row[3],
            exhausted=bool(row[4]),
            deferred_until=row[5],
        )


def _monotonic_remaining(current: int | None, reported: int | None, later: int = 0) -> int | None:
    if reported is None:
        return current
    candidate = max(0, reported - max(0, later))
    return candidate if current is None else min(current, candidate)


def _minute_quota(
    current_window: datetime | None, current: int | None, window: datetime, reported: int | None
) -> tuple[datetime, int | None]:
    if current_window is not None and abs(window - current_window) < timedelta(minutes=1):
        return current_window, _monotonic_remaining(current, reported)
    if current_window is not None and current_window > window:
        return current_window, current
    return window, reported


def _quota_retry_after(
    detail: str, now: datetime, retry_after: str | None = None
) -> datetime | None:
    lowered = detail.casefold()
    if not any(
        marker in lowered for marker in ("request limit", "quota", "rate limit", "ratelimit")
    ):
        return None
    if "daily" in lowered or "for the day" in lowered:
        return datetime.combine(
            now.astimezone(UTC).date() + timedelta(days=1), datetime.min.time(), UTC
        )
    return retry_after_time(retry_after, now)


class ApiFootballError(RuntimeError):
    """The provider request or response could not be used safely."""

    def __init__(
        self,
        message: str,
        *,
        capability_status: CapabilityStatus | None = None,
        retry_after: datetime | None = None,
    ) -> None:
        super().__init__(message)
        self.capability_status = capability_status
        self.retry_after = retry_after


class ApiFootballVpnBlocked(ApiFootballError):
    """The request was withheld because Cloudflare WARP is on or could not be ruled out."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"API-Football request blocked: {reason}; turn Cloudflare WARP off to resume",
            retry_after=datetime.now(UTC) + VPN_RETRY_DELAY,
        )


class CapabilityStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    UNSUPPORTED_BY_COMPETITION = "UNSUPPORTED_BY_COMPETITION"
    PLAN_RESTRICTION = "PLAN_RESTRICTION"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class ApiResponse:
    path: str
    fetched_at: datetime
    raw: bytes
    rows: tuple[Mapping[str, Any], ...]
    remaining_day: int | None
    remaining_minute: int | None = None
    paging_current: int = 1
    paging_total: int = 1
    results_count: int | None = None
    partial: bool = False


@dataclass
class ApiFootballTelemetry:
    """Thread-safe per-client request, VPN, HTTP, and parse telemetry."""

    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    requests_by_endpoint: dict[str, int] = field(default_factory=dict)
    errors_by_endpoint: dict[str, int] = field(default_factory=dict)
    vpn_checks: int = 0
    vpn_blocked: int = 0
    vpn_check_ms: float = 0.0
    http_requests: int = 0
    http_ms: float = 0.0
    parse_ms: float = 0.0
    dedup_hits: int = 0
    last_remaining_day: int | None = None
    last_remaining_minute: int | None = None

    def record_dedup_hit(self) -> None:
        with self._lock:
            self.dedup_hits += 1

    def record_vpn(self, elapsed_ms: float, *, blocked: bool) -> None:
        with self._lock:
            self.vpn_checks += 1
            self.vpn_check_ms += elapsed_ms
            if blocked:
                self.vpn_blocked += 1

    def record_request(self, path: str) -> None:
        with self._lock:
            self.requests_by_endpoint[path] = self.requests_by_endpoint.get(path, 0) + 1

    def record_error(self, path: str) -> None:
        with self._lock:
            self.errors_by_endpoint[path] = self.errors_by_endpoint.get(path, 0) + 1

    def record_http(self, elapsed_ms: float) -> None:
        with self._lock:
            self.http_requests += 1
            self.http_ms += elapsed_ms

    def record_parse(self, elapsed_ms: float) -> None:
        with self._lock:
            self.parse_ms += elapsed_ms

    def record_quota(self, remaining_day: int | None, remaining_minute: int | None) -> None:
        with self._lock:
            if remaining_day is not None:
                self.last_remaining_day = remaining_day
            if remaining_minute is not None:
                self.last_remaining_minute = remaining_minute

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "requests_by_endpoint": dict(self.requests_by_endpoint),
                "errors_by_endpoint": dict(self.errors_by_endpoint),
                "vpn_checks": self.vpn_checks,
                "vpn_blocked": self.vpn_blocked,
                "vpn_check_ms": round(self.vpn_check_ms, 2),
                "http_requests": self.http_requests,
                "http_ms": round(self.http_ms, 2),
                "parse_ms": round(self.parse_ms, 2),
                "dedup_hits": self.dedup_hits,
                "last_remaining_day": self.last_remaining_day,
                "last_remaining_minute": self.last_remaining_minute,
            }


class ApiFootballClient:
    def __init__(
        self,
        api_key: str,
        *,
        transport: Transport | None = None,
        request_budget: RequestBudget | None = None,
    ) -> None:
        if not api_key:
            raise ApiFootballError("API_FOOTBALL_API_KEY is required")
        self._api_key = api_key
        self._transport = transport or _http_get
        # An injected transport owns its own network path; the real one is always guarded.
        self._guarded = transport is None
        self._request_budget = request_budget
        self.telemetry = ApiFootballTelemetry()
        self._cache_lock = threading.Lock()
        self._response_cache: dict[tuple[str, tuple[tuple[str, str], ...]], ApiResponse] = {}

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._response_cache.clear()

    def telemetry_snapshot(self) -> dict[str, Any]:
        return self.telemetry.snapshot()

    def status(self) -> ApiResponse:
        """Query GET /status (0 quota cost, still VPN-guarded)."""
        return self._get("/status", {}, consume_quota=False, expect_object=True)

    def competitions(self) -> ApiResponse:
        return self._get("/leagues", {"current": "true"})

    def fixtures_for_date(
        self,
        requested_date: date,
        *,
        timezone: str | None = None,
        paginate: bool = False,
    ) -> ApiResponse:
        query: dict[str, str] = {"date": requested_date.isoformat()}
        if timezone is not None:
            if not valid_timezone(timezone):
                raise ValueError(f"invalid API-Football timezone: {timezone}")
            query["timezone"] = timezone
        return self._get_paginated("/fixtures", query, paginate=paginate)

    def fixtures_for_range(
        self,
        league_id: int,
        season: int,
        from_date: date,
        to_date: date,
        *,
        timezone: str = "UTC",
        paginate: bool = True,
    ) -> ApiResponse:
        if from_date > to_date:
            raise ValueError("from_date must not be after to_date")
        if not valid_timezone(timezone):
            raise ValueError(f"invalid API-Football timezone: {timezone}")
        return self._get_paginated(
            "/fixtures",
            {
                "league": str(league_id),
                "season": str(season),
                "from": from_date.isoformat(),
                "to": to_date.isoformat(),
                "timezone": timezone,
            },
            paginate=paginate,
        )

    def live_fixtures(self) -> ApiResponse:
        return self._get("/fixtures", {"live": "all"})

    def finished_fixtures(self, league_id: int, season: int) -> ApiResponse:
        return self._get(
            "/fixtures",
            {"league": str(league_id), "season": str(season), "status": "FT"},
        )

    def standings(self, league_id: int, season: int) -> ApiResponse:
        return self._get("/standings", {"league": str(league_id), "season": str(season)})

    def predictions(self, fixture_id: int) -> ApiResponse:
        return self._get("/predictions", {"fixture": str(fixture_id)})

    def injuries(self, fixture_id: int) -> ApiResponse:
        return self._get("/injuries", {"fixture": str(fixture_id)})

    def lineups(self, fixture_id: int) -> ApiResponse:
        return self._get("/fixtures/lineups", {"fixture": str(fixture_id)})

    def statistics(self, fixture_id: int) -> ApiResponse:
        return self._get("/fixtures/statistics", {"fixture": str(fixture_id)})

    def events(self, fixture_id: int) -> ApiResponse:
        return self._get("/fixtures/events", {"fixture": str(fixture_id)})

    def fixture_players(self, fixture_id: int) -> ApiResponse:
        return self._get("/fixtures/players", {"fixture": str(fixture_id)})

    def _admit_request(self, *, consume_quota: bool = True) -> RequestReservation | None:
        """Check the VPN first, so a withheld request never consumes quota."""
        if self._guarded:
            vpn_start = time.perf_counter()
            try:
                require_vpn_off()
            except ApiFootballVpnBlocked:
                self.telemetry.record_vpn((time.perf_counter() - vpn_start) * 1000.0, blocked=True)
                raise
            self.telemetry.record_vpn((time.perf_counter() - vpn_start) * 1000.0, blocked=False)
        if not consume_quota or self._request_budget is None:
            return None
        return self._request_budget.before_request()

    def _get(
        self,
        path: str,
        query: Mapping[str, str],
        *,
        consume_quota: bool = True,
        expect_object: bool = False,
    ) -> ApiResponse:
        cacheable = consume_quota and not expect_object and query.get("live") != "all"
        cache_key = (path, tuple(sorted(query.items())))
        if cacheable:
            with self._cache_lock:
                cached = self._response_cache.get(cache_key)
            if cached is not None:
                if self._guarded:
                    require_vpn_off()
                self.telemetry.record_dedup_hit()
                return cached
        reservation = self._admit_request(consume_quota=consume_quota)
        self.telemetry.record_request(path)
        raw, headers = self._execute_transport(path, query, reservation)
        fetched_at = datetime.now(UTC)
        remaining, minute_remaining = self._record_quota(reservation, headers)
        self.telemetry.record_quota(remaining, minute_remaining)
        payload = self._decode_json_payload(path, raw)
        self._raise_for_provider_errors(path, payload, reservation)
        rows = self._extract_rows(path, payload, expect_object=expect_object)
        paging_current, paging_total, results_count = self._extract_paging(payload)
        api_response = ApiResponse(
            path,
            fetched_at,
            raw,
            rows,
            remaining,
            minute_remaining,
            paging_current=paging_current,
            paging_total=paging_total,
            results_count=results_count,
            partial=paging_current < paging_total,
        )
        if cacheable and not api_response.partial:
            with self._cache_lock:
                self._response_cache[cache_key] = api_response
        return api_response

    def _execute_transport(
        self,
        path: str,
        query: Mapping[str, str],
        reservation: RequestReservation | None,
    ) -> tuple[bytes, Mapping[str, str]]:
        encoded = urllib.parse.urlencode(sorted(query.items()))
        url = f"{API_BASE_URL}{path}?{encoded}" if encoded else f"{API_BASE_URL}{path}"
        http_start = time.perf_counter()
        try:
            result = self._transport(url, {"x-apisports-key": self._api_key})
        except urllib.error.HTTPError as error:
            self.telemetry.record_http((time.perf_counter() - http_start) * 1000.0)
            self.telemetry.record_error(path)
            self._record_http_error(reservation, error)
            retry = error.headers.get("Retry-After") if error.headers else None
            raise ApiFootballError(
                f"API-Football request failed for {path}",
                retry_after=retry_after_time(retry, datetime.now(UTC))
                if error.code == 429 and retry
                else None,
            ) from error
        except (OSError, urllib.error.URLError, ProviderFetchError) as error:
            self.telemetry.record_http((time.perf_counter() - http_start) * 1000.0)
            self.telemetry.record_error(path)
            if self._guarded:
                invalidate_vpn_guard()
            raise ApiFootballError(f"API-Football request failed for {path}") from error
        self.telemetry.record_http((time.perf_counter() - http_start) * 1000.0)
        raw = result.payload if isinstance(result, HttpResponseV1) else result
        headers = result.headers if isinstance(result, HttpResponseV1) else {}
        return raw, headers

    def _decode_json_payload(self, path: str, raw: bytes) -> dict[str, Any]:
        parse_start = time.perf_counter()
        try:
            payload = cast(dict[str, Any], json.loads(raw))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            self.telemetry.record_parse((time.perf_counter() - parse_start) * 1000.0)
            self.telemetry.record_error(path)
            raise ApiFootballError("API-Football returned invalid JSON") from error
        self.telemetry.record_parse((time.perf_counter() - parse_start) * 1000.0)
        return payload

    def _raise_for_provider_errors(
        self,
        path: str,
        payload: Mapping[str, Any],
        reservation: RequestReservation | None,
    ) -> None:
        provider_errors = payload.get("errors")
        if provider_errors in ({}, []):
            return
        self.telemetry.record_error(path)
        detail = str(provider_errors)
        if self._request_budget is not None and reservation is not None:
            self._request_budget.record_rejection(reservation, detail)
        lowered = detail.casefold()
        capability_status = (
            CapabilityStatus.PLAN_RESTRICTION
            if any(marker in lowered for marker in ("plan", "subscription", "access"))
            else None
        )
        raise ApiFootballError(
            f"API-Football rejected {path}: {provider_errors}",
            capability_status=capability_status,
            retry_after=_quota_retry_after(detail, datetime.now(UTC)),
        )

    @staticmethod
    def _extract_paging(payload: Mapping[str, Any]) -> tuple[int, int, int | None]:
        paging = payload.get("paging")
        paging_current = 1
        paging_total = 1
        if isinstance(paging, Mapping):
            raw_current = paging.get("current")
            raw_total = paging.get("total")
            if (
                isinstance(raw_current, int)
                and not isinstance(raw_current, bool)
                and raw_current >= 1
            ):
                paging_current = raw_current
            if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 1:
                paging_total = raw_total
        raw_results = payload.get("results")
        results_count = (
            raw_results
            if isinstance(raw_results, int) and not isinstance(raw_results, bool)
            else None
        )
        return paging_current, paging_total, results_count

    def _extract_rows(
        self, path: str, payload: Mapping[str, Any], *, expect_object: bool
    ) -> tuple[Mapping[str, Any], ...]:
        response = payload.get("response")
        if expect_object:
            if not isinstance(response, Mapping):
                self.telemetry.record_error(path)
                raise ApiFootballError("API-Football response must contain an object")
            return (response,)
        if not isinstance(response, list):
            self.telemetry.record_error(path)
            raise ApiFootballError("API-Football response must contain a list")
        return tuple(cast(list[Mapping[str, Any]], response))

    def _get_paginated(
        self, path: str, query: Mapping[str, str], *, paginate: bool = False
    ) -> ApiResponse:
        first = self._get(path, query)
        if not paginate or first.paging_total <= first.paging_current:
            return first
        rows = list(first.rows)
        last = first
        for page in range(first.paging_current + 1, first.paging_total + 1):
            try:
                page_response = self._get(path, {**query, "page": str(page)})
            except ApiFootballError:
                return ApiResponse(
                    last.path,
                    last.fetched_at,
                    first.raw,
                    tuple(rows),
                    last.remaining_day,
                    last.remaining_minute,
                    paging_current=last.paging_current,
                    paging_total=first.paging_total,
                    results_count=first.results_count,
                    partial=True,
                )
            rows.extend(page_response.rows)
            last = page_response
        return ApiResponse(
            last.path,
            last.fetched_at,
            first.raw,
            tuple(rows),
            last.remaining_day,
            last.remaining_minute,
            paging_current=last.paging_current,
            paging_total=last.paging_total,
            results_count=first.results_count,
            partial=last.paging_current < last.paging_total,
        )

    def _record_quota(
        self, reservation: RequestReservation | None, headers: Mapping[str, str]
    ) -> tuple[int | None, int | None]:
        normalized = {key.casefold(): value for key, value in headers.items()}
        remaining = _quota_header(normalized.get("x-ratelimit-requests-remaining"))
        minute = _quota_header(normalized.get("x-ratelimit-remaining"))
        if self._request_budget is not None and reservation is not None:
            self._request_budget.record_response(reservation, remaining, minute)
        return remaining, minute

    def _record_http_error(
        self, reservation: RequestReservation | None, error: urllib.error.HTTPError
    ) -> None:
        try:
            headers = dict(error.headers.items()) if error.headers else {}
            self._record_quota(reservation, headers)
            if error.code == 429 and self._request_budget is not None and reservation is not None:
                retry = next(
                    (value for key, value in headers.items() if key.casefold() == "retry-after"),
                    None,
                )
                self._request_budget.record_rejection(reservation, "HTTP 429 rate limit", retry)
        finally:
            error.close()


def fixture_status(short_status: str) -> str:
    if short_status in {"1H", "HT", "2H", "ET", "BT", "P", "SUSP", "INT", "LIVE"}:
        return "LIVE"
    if short_status in {"FT", "AET", "PEN"}:
        return "FINISHED"
    if short_status in {"PST"}:
        return "POSTPONED"
    if short_status in {"CANC"}:
        return "CANCELLED"
    if short_status in {"ABD"}:
        return "ABANDONED"
    if short_status in {"AWD", "WO"}:
        return "AWARDED"
    return "SCHEDULED"


def continent_for_country(country: str) -> str:
    if country in _AFRICA:
        return "Africa"
    if country in _ASIA:
        return "Asia"
    if country in _NORTH_AMERICA:
        return "North/Central America"
    if country in _SOUTH_AMERICA:
        return "South America"
    if country in _OCEANIA:
        return "Oceania"
    if country in _EUROPE:
        return "Europe"
    if country in {"World"}:
        return "World"
    return "Other"


def inferred_division(name: str, competition_type: str) -> int | None:
    if competition_type != "League":
        return None
    value = name.casefold()
    second_markers = (
        "championship",
        "2. bundesliga",
        "segunda",
        "serie b",
        "ligue 2",
        "league two",
        "eerste divisie",
        "division 2",
        "2nd division",
        "second league",
    )
    if any(marker in value for marker in second_markers):
        return 2
    lower_markers = ("3rd", "third", "regional", "reserve", "women", "u19", "u21", "youth")
    if any(marker in value for marker in lower_markers):
        return None
    return 1


def context_capability(competition: Mapping[str, Any], resource: str) -> CapabilityStatus:
    """Return only capability states explicitly supported by provider coverage metadata."""
    coverage = competition.get("coverage")
    if not isinstance(coverage, Mapping):
        return CapabilityStatus.UNKNOWN
    if resource in {"INJURIES", "SUSPENSIONS"}:
        value = coverage.get("injuries")
    elif resource == "LINEUPS":
        fixtures = coverage.get("fixtures")
        value = fixtures.get("lineups") if isinstance(fixtures, Mapping) else None
    else:
        raise ValueError(f"unsupported context resource: {resource}")
    if value is True:
        return CapabilityStatus.SUPPORTED
    if value is False:
        return CapabilityStatus.UNSUPPORTED_BY_COMPETITION
    return CapabilityStatus.UNKNOWN


class VpnOffGuard:
    """Thread-safe, bounded-TTL Cloudflare WARP-off guard with fail-closed invalidation."""

    def __init__(
        self,
        *,
        ttl_provider: Callable[[], float] = _vpn_check_ttl_seconds,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_provider = ttl_provider
        self._clock = clock
        self._lock = threading.Lock()
        self._pool: urllib3.PoolManager | None = None
        self._verified_at: float | None = None
        self._verified_ip: str | None = None
        self._checks = 0
        self._cache_hits = 0
        self._blocked = 0
        self._invalidations = 0

    def _get_pool(self) -> urllib3.PoolManager:
        if self._pool is None:
            self._pool = urllib3.PoolManager(num_pools=2, maxsize=4, retries=False)
        return self._pool

    def _clear_pool_locked(self) -> None:
        if self._pool is not None:
            with suppress(Exception):
                self._pool.clear()
            self._pool = None

    def _invalidate_locked(self, *, clear_api_pool: bool) -> None:
        self._verified_at = None
        self._verified_ip = None
        self._invalidations += 1
        self._clear_pool_locked()
        if clear_api_pool:
            _api_transport.clear()

    def invalidate(self, *, clear_api_pool: bool = True) -> None:
        with self._lock:
            self._invalidate_locked(clear_api_pool=clear_api_pool)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "checks": self._checks,
                "cache_hits": self._cache_hits,
                "blocked": self._blocked,
                "invalidations": self._invalidations,
            }

    def _fetch_trace(self) -> bytes:
        pool = self._get_pool()
        response = pool.request(
            "GET",
            VPN_TRACE_URL,
            headers={"Cache-Control": "no-cache"},
            timeout=5.0,
            preload_content=False,
        )
        try:
            if response.status >= 400:
                raise ProviderFetchError(f"VPN trace returned HTTP {response.status}")
            return _read_urllib3_bounded(response, max_bytes=4096)
        finally:
            with suppress(Exception):
                response.release_conn()

    def verify(self) -> None:
        with self._lock:
            ttl = self._ttl_provider()
            now = self._clock()
            if ttl > 0.0 and self._verified_at is not None and (now - self._verified_at) < ttl:
                self._cache_hits += 1
                return
            self._checks += 1
            try:
                body = self._fetch_trace()
            except (OSError, urllib3.exceptions.HTTPError, ProviderFetchError) as error:
                self._blocked += 1
                self._invalidate_locked(clear_api_pool=True)
                raise ApiFootballVpnBlocked("Cloudflare WARP state could not be checked") from error
            fields = dict(
                line.split("=", 1)
                for line in body.decode("utf-8", "replace").splitlines()
                if "=" in line
            )
            warp, gateway, ip = fields.get("warp"), fields.get("gateway"), fields.get("ip")
            if warp in {"on", "plus"} or gateway == "on":
                self._blocked += 1
                self._invalidate_locked(clear_api_pool=True)
                raise ApiFootballVpnBlocked("Cloudflare WARP is on")
            if warp != "off" or gateway != "off":
                self._blocked += 1
                self._invalidate_locked(clear_api_pool=True)
                raise ApiFootballVpnBlocked("Cloudflare WARP state is unknown")
            if self._verified_ip is not None and ip != self._verified_ip:
                _api_transport.clear()
            self._verified_at = self._clock()
            self._verified_ip = ip


class _ApiFootballHttpTransport:
    """Thread-safe pooled keep-alive + gzip HTTP transport for API-Football."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pool: urllib3.PoolManager | None = None

    def _get_pool(self) -> urllib3.PoolManager:
        with self._lock:
            if self._pool is None:
                self._pool = urllib3.PoolManager(num_pools=4, maxsize=8, retries=False)
            return self._pool

    def clear(self) -> None:
        with self._lock:
            if self._pool is not None:
                with suppress(Exception):
                    self._pool.clear()
                self._pool = None

    def get(self, url: str, headers: Mapping[str, str]) -> HttpResponseV1:
        pool = self._get_pool()
        request_headers = {**headers, "Accept-Encoding": "gzip"}
        try:
            response = pool.request(
                "GET",
                url,
                headers=request_headers,
                timeout=30.0,
                preload_content=False,
            )
        except (OSError, urllib3.exceptions.HTTPError) as error:
            self.clear()
            raise ProviderFetchError(f"API-Football transport failed: {error}") from error
        try:
            raw_headers = dict(response.headers.items())
            if response.status >= 400:
                msg = HTTPMessage()
                for key, value in raw_headers.items():
                    msg[key] = value
                raise urllib.error.HTTPError(url, response.status, "", msg, None)
            payload = _read_urllib3_bounded(response, max_bytes=_MAX_RESPONSE_BYTES)
            if response.headers.get("Content-Encoding", "").casefold() == "gzip":
                payload = _gunzip_bounded(payload, max_bytes=_MAX_RESPONSE_BYTES)
            content_type = (
                response.headers.get("Content-Type", "application/json").split(";", 1)[0].strip()
                or "application/json"
            )
            return HttpResponseV1(
                payload=payload,
                status=response.status,
                content_type=content_type,
                etag=response.headers.get("ETag"),
                last_modified=response.headers.get("Last-Modified"),
                headers={
                    key.casefold(): value
                    for key, value in raw_headers.items()
                    if key.casefold()
                    in {
                        "x-ratelimit-requests-remaining",
                        "x-ratelimit-remaining",
                        "retry-after",
                        "date",
                    }
                },
            )
        except (OSError, urllib3.exceptions.HTTPError) as error:
            self.clear()
            raise ProviderFetchError(f"API-Football read failed: {error}") from error
        finally:
            with suppress(Exception):
                response.release_conn()


def _read_urllib3_bounded(response: Any, *, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.stream(65536, decode_content=False):
        total += len(chunk)
        if total > max_bytes:
            raise ProviderFetchError("HTTP response exceeded maximum size")
        chunks.append(chunk)
    return b"".join(chunks)


def _gunzip_bounded(payload: bytes, *, max_bytes: int) -> bytes:
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = decompressor.decompress(payload, max_bytes + 1)
        if len(out) > max_bytes or decompressor.unconsumed_tail:
            raise ProviderFetchError("gzipped HTTP response exceeded maximum size")
        tail = decompressor.flush()
        if len(out) + len(tail) > max_bytes:
            raise ProviderFetchError("gzipped HTTP response exceeded maximum size")
        return out + tail
    except zlib.error as error:
        raise ProviderFetchError("invalid gzip response from API-Football") from error


_api_transport = _ApiFootballHttpTransport()
_vpn_guard = VpnOffGuard()


def require_vpn_off() -> None:
    """Refuse to continue unless Cloudflare confirms that WARP is off."""
    _vpn_guard.verify()


def invalidate_vpn_guard() -> None:
    """Invalidate cached WARP-off state and clear pooled API-Football connections."""
    _vpn_guard.invalidate(clear_api_pool=True)


def vpn_guard_stats() -> dict[str, int]:
    """Return in-process WARP-off guard check, cache hit, block, and invalidation counts."""
    return _vpn_guard.stats()


def _http_get(url: str, headers: Mapping[str, str]) -> HttpResponseV1:
    return _api_transport.get(url, headers)


def _quota_header(value: str | None) -> int | None:
    if value is None or not value.isascii() or not value.isdecimal() or len(value) > 10:
        return None
    parsed = int(value)
    return parsed if parsed <= 2**31 - 1 else None


_AFRICA = frozenset(
    {
        "Algeria",
        "Angola",
        "Benin",
        "Botswana",
        "Burkina-Faso",
        "Burundi",
        "Cameroon",
        "Congo",
        "Congo-DR",
        "Egypt",
        "Eswatini",
        "Ethiopia",
        "Gabon",
        "Gambia",
        "Ghana",
        "Guinea",
        "Ivory-Coast",
        "Kenya",
        "Lesotho",
        "Liberia",
        "Libya",
        "Malawi",
        "Mali",
        "Mauritania",
        "Mauritius",
        "Morocco",
        "Namibia",
        "Nigeria",
        "Rwanda",
        "Senegal",
        "Somalia",
        "South-Africa",
        "Sudan",
        "Tanzania",
        "Togo",
        "Tunisia",
        "Uganda",
        "Zambia",
        "Zimbabwe",
    }
)
_ASIA = frozenset(
    {
        "Bahrain",
        "Bangladesh",
        "Bhutan",
        "Cambodia",
        "China",
        "Chinese-Taipei",
        "Hong-Kong",
        "India",
        "Indonesia",
        "Iran",
        "Iraq",
        "Japan",
        "Jordan",
        "Kuwait",
        "Kyrgyzstan",
        "Laos",
        "Lebanon",
        "Macao",
        "Malaysia",
        "Maldives",
        "Mongolia",
        "Myanmar",
        "Nepal",
        "Oman",
        "Pakistan",
        "Palestine",
        "Philippines",
        "Qatar",
        "Saudi-Arabia",
        "Singapore",
        "South-Korea",
        "Syria",
        "Tajikistan",
        "Thailand",
        "Turkmenistan",
        "United-Arab-Emirates",
        "Uzbekistan",
        "Vietnam",
        "Yemen",
    }
)
_NORTH_AMERICA = frozenset(
    {
        "Antigua-And-Barbuda",
        "Aruba",
        "Barbados",
        "Belize",
        "Bermuda",
        "Canada",
        "Costa-Rica",
        "Cuba",
        "Curacao",
        "Dominican-Republic",
        "El-Salvador",
        "Grenada",
        "Guadeloupe",
        "Guatemala",
        "Haiti",
        "Honduras",
        "Jamaica",
        "Mexico",
        "Nicaragua",
        "Panama",
        "Trinidad-And-Tobago",
        "USA",
    }
)
_SOUTH_AMERICA = frozenset(
    {
        "Argentina",
        "Bolivia",
        "Brazil",
        "Chile",
        "Colombia",
        "Ecuador",
        "Paraguay",
        "Peru",
        "Suriname",
        "Uruguay",
        "Venezuela",
    }
)
_OCEANIA = frozenset({"Australia", "Fiji", "New-Zealand", "Papua-New-Guinea", "Tahiti"})
_EUROPE = frozenset(
    {
        "Albania",
        "Andorra",
        "Armenia",
        "Austria",
        "Azerbaijan",
        "Belarus",
        "Belgium",
        "Bosnia",
        "Bulgaria",
        "Croatia",
        "Cyprus",
        "Czech-Republic",
        "Denmark",
        "England",
        "Estonia",
        "Faroe-Islands",
        "Finland",
        "France",
        "Georgia",
        "Germany",
        "Gibraltar",
        "Greece",
        "Hungary",
        "Iceland",
        "Ireland",
        "Israel",
        "Italy",
        "Kazakhstan",
        "Kosovo",
        "Latvia",
        "Liechtenstein",
        "Lithuania",
        "Luxembourg",
        "Macedonia",
        "Malta",
        "Moldova",
        "Montenegro",
        "Netherlands",
        "Northern-Ireland",
        "Norway",
        "Poland",
        "Portugal",
        "Romania",
        "Russia",
        "San-Marino",
        "Scotland",
        "Serbia",
        "Slovakia",
        "Slovenia",
        "Spain",
        "Sweden",
        "Switzerland",
        "Turkey",
        "Ukraine",
        "Wales",
    }
)
