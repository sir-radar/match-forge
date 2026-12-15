import io
import json
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from email.message import Message

import pytest
from football.product.api_football import (
    ApiFootballClient,
    ApiFootballError,
    ApiFootballVpnBlocked,
    CapabilityStatus,
    RequestReservation,
    context_capability,
    continent_for_country,
    fixture_status,
    inferred_division,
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


def _open_trace(
    monkeypatch: pytest.MonkeyPatch, *answers: bytes | Exception, api_body: bytes = b""
) -> list[str]:
    """Serve trace answers in order and record every host the client contacts."""
    hosts: list[str] = []
    remaining = list(answers)

    class Response(io.BytesIO):
        status = 200
        headers = Message()

    def open_url(request: urllib.request.Request, **_kwargs: object) -> Response:
        hosts.append(request.host)
        if request.host == "v3.football.api-sports.io":
            return Response(api_body)
        assert not request.has_header("X-apisports-key")
        answer = remaining.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)

    monkeypatch.setattr("football.product.api_football.open_bounded", open_url)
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
        (urllib.error.URLError("no route"), "could not be checked"),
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


def test_vpn_is_rechecked_before_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    hosts = _open_trace(
        monkeypatch,
        b"warp=off\ngateway=off\n",
        b"warp=on\ngateway=off\n",
        api_body=b'{"errors":[],"response":[]}',
    )
    client = ApiFootballClient("secret")
    client.competitions()
    with pytest.raises(ApiFootballVpnBlocked):
        client.competitions()
    assert hosts == ["www.cloudflare.com", "v3.football.api-sports.io", "www.cloudflare.com"]


def test_native_transport_retains_quota_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        status = 200
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["x-ratelimit-requests-remaining"] = "4"
        headers["X-RateLimit-Remaining"] = "9"

        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_args: object) -> None:
            pass

        payload = b'{"errors":[],"response":[]}'

        def read(self, size: int) -> bytes:
            result = self.payload[:size]
            self.payload = self.payload[size:]
            return result

    monkeypatch.setattr(
        "football.product.api_football.open_bounded", lambda *_args, **_kwargs: Response()
    )
    monkeypatch.setattr("football.product.api_football.require_vpn_off", lambda: None)
    result = ApiFootballClient("secret").competitions()
    assert (result.remaining_day, result.remaining_minute) == (4, 9)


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

    db_url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL / DATABASE_URL not set")

    from psycopg import connect

    with connect(db_url, autocommit=True) as conn:
        conn.execute(
            "DELETE FROM football.provider_request_budgets WHERE provider_code = 'api_football'"
        )

    normal = PostgresApiFootballBudget(db_url, floor=20, daily_limit=25, minute_limit=10)
    reserve = PostgresApiFootballBudget(db_url, floor=0, daily_limit=25, minute_limit=10)
    try:
        # 5 usable normal requests (25 - 20 = 5), concurrent workers cannot overspend
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(normal.before_request) for _ in range(8)]
            ok = []
            blocked = 0
            for fut in futures:
                try:
                    ok.append(fut.result())
                except ApiFootballError:
                    blocked += 1
        assert len(ok) == 5
        assert blocked == 3

        # Normal caller is now blocked by the 20-request reserve; reserve caller can still proceed
        with pytest.raises(ApiFootballError, match="quota or cooldown active"):
            normal.before_request()
        res_6 = reserve.before_request()
        assert res_6.sequence == 6
    finally:
        normal.close()
        reserve.close()
        with connect(db_url, autocommit=True) as conn:
            conn.execute(
                "DELETE FROM football.provider_request_budgets WHERE provider_code = 'api_football'"
            )
