import gzip
import json
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from unittest.mock import MagicMock

import pytest
import urllib3
from football.product.api_football import (
    ApiFootballClient,
    ApiFootballError,
    ApiFootballVpnBlocked,
    CapabilityStatus,
    RequestReservation,
    VpnOffGuard,
    context_capability,
    continent_for_country,
    fixture_status,
    inferred_division,
    invalidate_vpn_guard,
)
from football.product.history_work import classify_history_failure
from football.product.sync_support import _league_seasons
from football.providers.base import HttpResponseV1
from football.work.contracts import RetryClassification


@pytest.mark.parametrize(
    "header, expected",
    [
        ("4", 4),
        ("0", 0),
        ("-1", None),
        ("bad", None),
        ("1.5", None),
        ("999999999999999999999", None),
        ("2147483648", None),
        (None, None),
    ],
)
def test_quota_comes_from_documented_headers_not_body(
    header: str | None, expected: int | None
) -> None:
    headers = {} if header is None else {"X-RateLimit-Requests-Remaining": header}
    response = HttpResponseV1(
        payload=b'{"errors":[],"remaining":999,"response":[]}',
        status=200,
        content_type="application/json",
        etag=None,
        last_modified=None,
        headers=headers,
    )
    result = ApiFootballClient("secret", transport=lambda _url, _headers: response).competitions()
    assert result.remaining_day == expected


def test_client_preserves_raw_response_and_encodes_date() -> None:
    calls: list[str] = []

    def transport(url: str, headers: object) -> bytes:
        calls.append(url)
        return json.dumps({"errors": [], "response": [{"fixture": {"id": 1}}]}).encode()

    result = ApiFootballClient("secret", transport=transport).fixtures_for_date(date(2026, 9, 29))
    assert calls == ["https://v3.football.api-sports.io/fixtures?date=2026-09-29"]
    assert result.rows[0]["fixture"] == {"id": 1}
    assert json.loads(result.raw)["response"]


class _UntouchedBudget:
    """Fails the test if a withheld request reserves quota."""

    def before_request(self) -> RequestReservation:
        raise AssertionError("a blocked request must not consume quota")

    def record_response(self, *_args: object) -> None:
        raise AssertionError("a blocked request has no response")

    def record_rejection(self, *_args: object) -> None:
        raise AssertionError("a blocked request has no rejection")


def _fake_urllib3_response(
    body: bytes, *, status: int = 200, headers: dict[str, str] | None = None
) -> MagicMock:
    resp = MagicMock()
    resp.status = status
    resp.headers = headers or {"Content-Type": "application/json"}
    resp.stream.return_value = [body] if body else []
    return resp


def _open_trace(
    monkeypatch: pytest.MonkeyPatch,
    *answers: bytes | Exception,
    api_body: bytes = b"",
    ttl: float = 0.0,
) -> list[str]:
    """Serve trace answers in order and record every host the client contacts."""
    invalidate_vpn_guard()
    monkeypatch.setenv("MATCHFORGE_API_FOOTBALL_VPN_CHECK_TTL_SECONDS", str(ttl))
    hosts: list[str] = []
    remaining = list(answers)

    class FakePool:
        def request(
            self, _method: str, url: str, headers: dict[str, str] | None = None, **_kw: object
        ) -> MagicMock:
            from urllib.parse import urlsplit

            host = urlsplit(url).netloc
            hosts.append(host)
            if host == "v3.football.api-sports.io":
                return _fake_urllib3_response(api_body)
            assert not headers or "x-apisports-key" not in {k.casefold() for k in headers}
            answer = remaining.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return _fake_urllib3_response(answer, headers={"Content-Type": "text/plain"})

        def clear(self) -> None:
            pass

    monkeypatch.setattr("football.product.api_football._vpn_guard._get_pool", lambda: FakePool())
    monkeypatch.setattr(
        "football.product.api_football._api_transport._get_pool", lambda: FakePool()
    )
    return hosts


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (b"ip=192.0.2.1\nwarp=on\ngateway=off\n", "WARP is on"),
        (b"warp=plus\ngateway=off\n", "WARP is on"),
        (b"warp=off\ngateway=on\n", "WARP is on"),
        (b"gateway=off\n", "state is unknown"),
        (b"warp=off\n", "state is unknown"),
        (b"<html>captive portal</html>", "state is unknown"),
        (b"", "state is unknown"),
        (TimeoutError("timed out"), "could not be checked"),
        (
            urllib3.exceptions.MaxRetryError(None, "/", reason=OSError("no route")),
            "could not be checked",
        ),
    ],
)
def test_vpn_or_unknown_state_blocks_before_quota_and_provider(
    monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception, reason: str
) -> None:
    hosts = _open_trace(monkeypatch, answer)
    client = ApiFootballClient("secret", request_budget=_UntouchedBudget())
    with pytest.raises(ApiFootballVpnBlocked, match=reason) as caught:
        client.competitions()
    assert hosts == ["www.cloudflare.com"]
    assert caught.value.retry_after is not None
    assert caught.value.retry_after > datetime.now(UTC)
    assert classify_history_failure(caught.value) is RetryClassification.RETRYABLE


def test_vpn_is_rechecked_when_ttl_zero_or_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    hosts = _open_trace(
        monkeypatch,
        b"warp=off\ngateway=off\n",
        b"warp=on\ngateway=off\n",
        api_body=b'{"errors":[],"response":[]}',
        ttl=0.0,
    )
    client = ApiFootballClient("secret")
    client.competitions()
    with pytest.raises(ApiFootballVpnBlocked):
        client.competitions()
    assert hosts == ["www.cloudflare.com", "v3.football.api-sports.io", "www.cloudflare.com"]


def test_vpn_guard_ttl_cache_expiry_ip_change_and_transport_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 100.0
    cleared = {"api": 0}
    monkeypatch.setattr(
        "football.product.api_football._api_transport.clear",
        lambda: cleared.__setitem__("api", cleared["api"] + 1),
    )

    guard = VpnOffGuard(ttl_provider=lambda: 30.0, clock=lambda: now)
    answers = iter(
        [
            b"ip=198.51.100.1\nwarp=off\ngateway=off\n",
            b"ip=198.51.100.2\nwarp=off\ngateway=off\n",
            b"ip=198.51.100.2\nwarp=on\ngateway=off\n",
        ]
    )
    monkeypatch.setattr(guard, "_fetch_trace", lambda: next(answers))

    guard.verify()
    guard.verify()  # cached hit within 30s
    assert guard.stats() == {"checks": 1, "cache_hits": 1, "blocked": 0, "invalidations": 0}
    assert cleared["api"] == 0

    now = 131.0  # TTL expired -> re-verify, sees IP change -> clears API pool
    guard.verify()
    assert guard.stats()["checks"] == 2
    assert cleared["api"] == 1

    now = 162.0  # TTL expired -> WARP switched on -> blocks & invalidates
    with pytest.raises(ApiFootballVpnBlocked, match="WARP is on"):
        guard.verify()
    assert guard.stats()["blocked"] == 1
    assert guard.stats()["invalidations"] == 1
    assert cleared["api"] == 2


def test_vpn_guard_concurrent_workers_share_check_and_api_error_invalidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hosts = _open_trace(
        monkeypatch,
        b"ip=198.51.100.1\nwarp=off\ngateway=off\n",
        b"ip=198.51.100.1\nwarp=off\ngateway=off\n",
        api_body=b'{"errors":[],"response":[]}',
        ttl=30.0,
    )
    client = ApiFootballClient("secret")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda idx: client.fixtures_for_date(date(2026, 12, 1 + idx)),
                range(4),
            )
        )
    # Only 1 trace check for 4 concurrent requests inside TTL
    assert hosts.count("www.cloudflare.com") == 1
    assert hosts.count("v3.football.api-sports.io") == 4

    # Transport error during API call invalidates VPN cache, forcing recheck on next call
    def failing_pool() -> object:
        class ErrPool:
            def request(self, *_args: object, **_kw: object) -> object:
                raise OSError("tunnel dropped")

            def clear(self) -> None:
                pass

        return ErrPool()

    monkeypatch.setattr("football.product.api_football._api_transport._get_pool", failing_pool)
    with pytest.raises(ApiFootballError, match="request failed"):
        client.competitions()
    ok_body = b'{"errors":[],"response":[]}'
    monkeypatch.setattr(
        "football.product.api_football._api_transport._get_pool",
        lambda: type(
            "OkPool",
            (),
            {
                "request": lambda *_a, **_kw: _fake_urllib3_response(ok_body),
                "clear": lambda _self: None,
            },
        )(),
    )
    client.competitions()
    assert hosts.count("www.cloudflare.com") == 2


def test_native_transport_retains_quota_headers_and_decodes_gzip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalidate_vpn_guard()
    payload = gzip.compress(b'{"errors":[],"response":[{"ok":true}]}')
    fake_resp = _fake_urllib3_response(
        payload,
        headers={
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
            "x-ratelimit-requests-remaining": "4",
            "X-RateLimit-Remaining": "9",
        },
    )

    class OkPool:
        def request(self, *_args: object, **kwargs: object) -> MagicMock:
            assert kwargs["headers"]["Accept-Encoding"] == "gzip"
            return fake_resp

        def clear(self) -> None:
            pass

    monkeypatch.setattr("football.product.api_football._api_transport._get_pool", lambda: OkPool())
    monkeypatch.setattr("football.product.api_football.require_vpn_off", lambda: None)
    result = ApiFootballClient("secret").competitions()
    assert (result.remaining_day, result.remaining_minute) == (4, 9)
    assert result.rows == ({"ok": True},)


def test_acquisition_time_is_after_full_response_arrives(monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock:
        current = datetime(2026, 10, 13, 12, tzinfo=UTC)

        @classmethod
        def now(cls, _timezone: object) -> datetime:
            return cls.current

    def transport(_url: str, _headers: object) -> bytes:
        Clock.current += timedelta(seconds=10)
        return b'{"errors":[],"response":[]}'

    monkeypatch.setattr("football.product.api_football.datetime", Clock)
    response = ApiFootballClient("secret", transport=transport).competitions()
    assert response.fetched_at == datetime(2026, 10, 13, 12, 0, 10, tzinfo=UTC)


def test_client_rejects_provider_error() -> None:
    client = ApiFootballClient(
        "secret",
        transport=lambda _url, _headers: b'{"errors":{"rateLimit":"reached"},"response":[]}',
    )
    with pytest.raises(ApiFootballError, match="rejected"):
        client.competitions()


def test_client_records_quota_metadata_and_exhaustion() -> None:
    class Budget:
        def __init__(self) -> None:
            self.before = 0
            self.remaining: list[int | None] = []
            self.rejections: list[str] = []

        def before_request(self) -> RequestReservation:
            self.before += 1
            now = datetime.now(UTC)
            return RequestReservation(now.date(), self.before, now)

        def record_response(
            self,
            reservation: RequestReservation,
            remaining: int | None,
            minute_remaining: int | None,
        ) -> None:
            self.remaining.append(remaining)

        def record_rejection(
            self, reservation: RequestReservation, detail: str, retry_after: str | None = None
        ) -> None:
            self.rejections.append(detail)

    budget = Budget()
    success = ApiFootballClient(
        "secret",
        request_budget=budget,
        transport=lambda _url, _headers: HttpResponseV1(
            payload=b'{"errors":[],"response":[]}',
            status=200,
            content_type="application/json",
            etag=None,
            last_modified=None,
            headers={"x-ratelimit-requests-remaining": "4"},
        ),
    )
    success.competitions()
    limited = ApiFootballClient(
        "secret",
        request_budget=budget,
        transport=lambda _url, _headers: (
            b'{"errors":{"requests":"request limit reached"},"response":[]}'
        ),
    )
    with pytest.raises(ApiFootballError, match="rejected"):
        limited.competitions()

    assert budget.before == 2
    assert budget.remaining == [4, None]
    assert budget.rejections == ["{'requests': 'request limit reached'}"]


def test_client_records_http_429_in_persistent_budget() -> None:
    class Budget:
        quota: tuple[int | None, int | None] | None = None

        def before_request(self) -> RequestReservation:
            now = datetime.now(UTC)
            return RequestReservation(now.date(), 1, now)

        def record_response(
            self,
            reservation: RequestReservation,
            remaining: int | None,
            minute_remaining: int | None,
        ) -> None:
            self.quota = (remaining, minute_remaining)

        def record_rejection(
            self, reservation: RequestReservation, detail: str, retry_after: str | None = None
        ) -> None:
            self.detail = detail
            self.retry_after = retry_after

    budget = Budget()

    def rate_limited(_url: str, _headers: object) -> bytes:
        headers = Message()
        headers["x-ratelimit-requests-remaining"] = "50"
        headers["X-RateLimit-Remaining"] = "0"
        headers["Retry-After"] = "120"
        raise urllib.error.HTTPError("https://provider.test", 429, "limited", headers, None)

    client = ApiFootballClient("secret", transport=rate_limited, request_budget=budget)
    before = datetime.now(UTC)
    with pytest.raises(ApiFootballError, match="request failed") as caught:
        client.competitions()

    assert budget.detail == "HTTP 429 rate limit"
    assert budget.quota == (50, 0)
    assert budget.retry_after == "120"
    assert caught.value.retry_after is not None
    assert caught.value.retry_after >= before + timedelta(seconds=120)


def test_client_classifies_plan_restriction_without_claiming_unsupported() -> None:
    client = ApiFootballClient(
        "secret",
        transport=lambda _url, _headers: (
            b'{"errors":{"access":"endpoint unavailable on your plan"},"response":[]}'
        ),
    )

    with pytest.raises(ApiFootballError) as caught:
        client.injuries(123)

    assert caught.value.capability_status is CapabilityStatus.PLAN_RESTRICTION


def test_client_reuses_transport_for_fixture_context_resources() -> None:
    calls: list[str] = []

    def transport(url: str, headers: object) -> bytes:
        calls.append(url)
        return b'{"errors":[],"response":[]}'

    client = ApiFootballClient("secret", transport=transport)
    client.injuries(123)
    client.lineups(123)

    assert calls == [
        "https://v3.football.api-sports.io/injuries?fixture=123",
        "https://v3.football.api-sports.io/fixtures/lineups?fixture=123",
    ]


def test_context_capability_distinguishes_explicit_unsupported_from_unknown() -> None:
    supported = {"coverage": {"injuries": True, "fixtures": {"lineups": True}}}
    unsupported = {"coverage": {"injuries": False, "fixtures": {"lineups": False}}}

    assert context_capability(supported, "INJURIES") is CapabilityStatus.SUPPORTED
    assert context_capability(unsupported, "LINEUPS") is CapabilityStatus.UNSUPPORTED_BY_COMPETITION


def test_fixtures_for_date_supports_explicit_timezone_and_rejects_invalid() -> None:
    calls: list[str] = []

    def transport(url: str, headers: object) -> bytes:
        calls.append(url)
        return b'{"errors":[],"response":[]}'

    client = ApiFootballClient("secret", transport=transport)
    client.fixtures_for_date(date(2026, 12, 11), timezone="Europe/London")
    assert calls == [
        "https://v3.football.api-sports.io/fixtures?date=2026-12-11&timezone=Europe%2FLondon"
    ]
    with pytest.raises(ValueError, match="invalid API-Football timezone"):
        client.fixtures_for_date(date(2026, 12, 11), timezone="Mars/Olympus")


def test_fixtures_for_range_and_live_fixtures() -> None:
    calls: list[str] = []

    def transport(url: str, headers: object) -> bytes:
        calls.append(url)
        return (
            b'{"errors":[],"results":1,"paging":{"current":1,"total":1},'
            b'"response":[{"fixture":{"id":7}}]}'
        )

    client = ApiFootballClient("secret", transport=transport)
    ranged = client.fixtures_for_range(39, 2026, date(2026, 12, 30), date(2027, 1, 2))
    live = client.live_fixtures()

    assert len(ranged.rows) == 1
    assert len(live.rows) == 1
    assert calls == [
        "https://v3.football.api-sports.io/fixtures?from=2026-12-30&league=39&season=2026&timezone=UTC&to=2027-01-02",
        "https://v3.football.api-sports.io/fixtures?live=all",
    ]
    with pytest.raises(ValueError, match="from_date must not be after to_date"):
        client.fixtures_for_range(39, 2026, date(2026, 12, 5), date(2026, 12, 4))


def test_pagination_merges_pages_and_preserves_partial_on_mid_page_error() -> None:
    def full_transport(url: str, headers: object) -> bytes:
        if "page=2" in url:
            return json.dumps(
                {
                    "errors": [],
                    "results": 2,
                    "paging": {"current": 2, "total": 2},
                    "response": [{"fixture": {"id": 2}}],
                }
            ).encode()
        return json.dumps(
            {
                "errors": [],
                "results": 2,
                "paging": {"current": 1, "total": 2},
                "response": [{"fixture": {"id": 1}}],
            }
        ).encode()

    full = ApiFootballClient("secret", transport=full_transport).fixtures_for_date(
        date(2026, 12, 11), paginate=True
    )
    assert [row["fixture"]["id"] for row in full.rows] == [1, 2]
    assert (full.paging_current, full.paging_total, full.partial) == (2, 2, False)

    def partial_transport(url: str, headers: object) -> bytes:
        if "page=2" in url:
            return b'{"errors":{"requests":"daily limit reached"},"response":[]}'
        return json.dumps(
            {
                "errors": [],
                "results": 2,
                "paging": {"current": 1, "total": 2},
                "response": [{"fixture": {"id": 1}}],
            }
        ).encode()

    partial = ApiFootballClient("secret", transport=partial_transport).fixtures_for_date(
        date(2026, 12, 11), paginate=True
    )
    assert [row["fixture"]["id"] for row in partial.rows] == [1]
    assert (partial.paging_current, partial.paging_total, partial.partial) == (1, 2, True)
    assert context_capability({}, "INJURIES") is CapabilityStatus.UNKNOWN


@pytest.mark.parametrize(
    ("provider_status", "expected"),
    [
        ("NS", "SCHEDULED"),
        ("1H", "LIVE"),
        ("FT", "FINISHED"),
        ("PST", "POSTPONED"),
        ("AWD", "AWARDED"),
        ("WO", "AWARDED"),
    ],
)
def test_fixture_status_mapping(provider_status: str, expected: str) -> None:
    assert fixture_status(provider_status) == expected


def test_coverage_classification() -> None:
    assert continent_for_country("Nigeria") == "Africa"
    assert continent_for_country("Japan") == "Asia"
    assert continent_for_country("Bangladesh") == "Asia"
    assert continent_for_country("Benin") == "Africa"
    assert continent_for_country("Aruba") == "North/Central America"
    assert continent_for_country("England") == "Europe"
    assert continent_for_country("New provider territory") == "Other"
    assert inferred_division("Championship", "League") == 2
    assert inferred_division("Premier League", "League") == 1
    assert inferred_division("FA Cup", "Cup") is None


def test_fixture_leagues_do_not_require_absent_standings_metadata() -> None:
    rows = [
        {"league": {"id": 39, "season": 2026}},
        {"league": {"id": 999, "season": 2026}},
    ]
    assert _league_seasons(rows) == [(39, 2026), (999, 2026)]


def test_status_bypasses_quota_and_records_telemetry() -> None:
    client = ApiFootballClient(
        "secret",
        request_budget=_UntouchedBudget(),
        transport=lambda _url, _headers: HttpResponseV1(
            payload=b'{"errors":[],"response":{"subscription":{"plan":"Free"},"requests":{"current":7,"limit_day":100}}}',
            status=200,
            content_type="application/json",
            etag=None,
            last_modified=None,
            headers={"x-ratelimit-requests-remaining": "93", "x-ratelimit-remaining": "9"},
        ),
    )
    resp = client.status()
    assert resp.rows == (
        {"subscription": {"plan": "Free"}, "requests": {"current": 7, "limit_day": 100}},
    )
    snap = client.telemetry_snapshot()
    assert snap["requests_by_endpoint"] == {"/status": 1}
    assert snap["last_remaining_day"] == 93
    assert snap["last_remaining_minute"] == 9


def test_postgres_budget_fails_closed_when_db_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    from football.product.api_football import PostgresApiFootballBudget
    from psycopg import OperationalError

    def broken_connect(*_args: object, **_kwargs: object) -> object:
        raise OperationalError("db down")

    monkeypatch.setattr("football.product.api_football.connect", broken_connect)
    budget = PostgresApiFootballBudget("postgresql://invalid/db", floor=20, daily_limit=100)
    with pytest.raises(ApiFootballError, match="failing closed"):
        budget.before_request()


def test_postgres_budget_enforces_reserve_daily_and_minute_caps() -> None:
    import os
    from concurrent.futures import ThreadPoolExecutor

    from football.product.api_football import PostgresApiFootballBudget
    from psycopg import connect

    db_url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL / DATABASE_URL not set")

    with connect(db_url, autocommit=True) as conn:
        conn.execute(
            "DELETE FROM football.provider_request_budgets WHERE provider_code = 'api_football'"
        )

    normal = PostgresApiFootballBudget(db_url, floor=10, daily_limit=100, minute_limit=200)
    reserve = PostgresApiFootballBudget(db_url, floor=0, daily_limit=100, minute_limit=200)
    try:
        # 1. Admit 90 normal requests (including concurrent burst) and NULL headers
        for _ in range(82):
            res = normal.before_request()
            normal.record_response(res, None, None)

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(normal.before_request) for _ in range(12)]
            ok = []
            blocked = 0
            for fut in futures:
                try:
                    ok.append(fut.result())
                except ApiFootballError:
                    blocked += 1
        assert len(ok) == 8
        assert blocked == 4

        # 2. 91st normal request is deferred
        with pytest.raises(ApiFootballError, match="quota or cooldown active") as caught:
            normal.before_request()
        assert caught.value.retry_after is not None

        # 3. Priority caller (floor=0) can consume the 10-request reserve (91..100)
        with ThreadPoolExecutor(max_workers=4) as pool:
            res_futures = [pool.submit(reserve.before_request) for _ in range(12)]
            res_ok = []
            res_blocked = 0
            for fut in res_futures:
                try:
                    res_ok.append(fut.result())
                except ApiFootballError:
                    res_blocked += 1
        assert len(res_ok) == 10
        assert res_blocked == 2

        # 4. 101st request is blocked even for priority caller
        with pytest.raises(ApiFootballError, match="quota or cooldown active"):
            reserve.before_request()
    finally:
        normal.close()
        reserve.close()
        with connect(db_url, autocommit=True) as conn:
            conn.execute(
                "DELETE FROM football.provider_request_budgets WHERE provider_code = 'api_football'"
            )


def test_postgres_budget_enforces_minute_limit_and_utc_day_reset() -> None:
    import os

    from football.product.api_football import PostgresApiFootballBudget
    from psycopg import connect

    db_url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL / DATABASE_URL not set")

    today_utc = datetime.now(UTC).date()
    yesterday_utc = today_utc - timedelta(days=1)
    today_midnight = datetime.combine(today_utc, datetime.min.time(), UTC)
    with connect(db_url, autocommit=True) as conn:
        conn.execute(
            "DELETE FROM football.provider_request_budgets WHERE provider_code = 'api_football'"
        )
        # Seed an exhausted yesterday row whose cooldown expired at UTC midnight today
        conn.execute(
            """INSERT INTO football.provider_request_budgets (
                   provider_code, window_date, requests_used, remaining_requests,
                   exhausted, deferred_until
               ) VALUES ('api_football', %s, 100, 0, true, %s)""",
            (yesterday_utc, today_midnight),
        )

    budget = PostgresApiFootballBudget(db_url, floor=10, daily_limit=100, minute_limit=10)
    try:
        # Today's UTC day resets cleanly at sequence 1..10, and 11th in the same minute defers
        for idx in range(1, 11):
            res = budget.before_request()
            assert res.window_date == today_utc
            assert res.sequence == idx
            budget.record_response(res, None, None)
        with pytest.raises(ApiFootballError, match="quota or cooldown active") as caught:
            budget.before_request()
        assert caught.value.retry_after is not None
        assert caught.value.retry_after > datetime.now(UTC)
    finally:
        budget.close()
        with connect(db_url, autocommit=True) as conn:
            conn.execute(
                "DELETE FROM football.provider_request_budgets WHERE provider_code = 'api_football'"
            )


def test_in_run_get_deduplication_saves_quota_and_checks_vpn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"http": 0, "vpn": 0}
    monkeypatch.setattr(
        "football.product.api_football.require_vpn_off",
        lambda: calls.__setitem__("vpn", calls["vpn"] + 1),
    )

    class FakePool:
        def request(self, *_a: object, **_kw: object) -> MagicMock:
            calls["http"] += 1
            return _fake_urllib3_response(b'{"errors":[],"response":[{"league":{"id":39}}]}')

        def clear(self) -> None:
            pass

    monkeypatch.setattr(
        "football.product.api_football._api_transport._get_pool", lambda: FakePool()
    )
    client = ApiFootballClient("secret")
    first = client.competitions()
    second = client.competitions()
    assert first.rows == second.rows
    assert calls["http"] == 1
    assert calls["vpn"] == 2  # VPN still checked even on dedup hit
    assert client.telemetry_snapshot()["dedup_hits"] == 1
    client.clear_cache()
    client.competitions()
    assert calls["http"] == 2


def test_parse_availability_reads_nested_player_type_and_reason() -> None:
    from football.context.live import AvailabilityState, AvailabilityType
    from football.product.context_ingestion import parse_availability

    items = parse_availability(
        [
            {
                "team": {"id": 42},
                "player": {"id": 99, "type": "Missing Fixture", "reason": "Knee Injury"},
            },
            {
                "team": {"id": 42},
                "player": {"id": 100, "type": "Questionable", "reason": "Suspended"},
            },
        ]
    )
    assert len(items) == 2
    assert items[0].availability_type is AvailabilityType.INJURY
    assert items[0].availability_state is AvailabilityState.UNAVAILABLE_INJURY
    assert items[0].reason == "Knee Injury"
    assert items[1].availability_type is AvailabilityType.SUSPENSION
    assert items[1].availability_state is AvailabilityState.UNAVAILABLE_SUSPENSION
    assert items[1].reason == "Suspended"
