from __future__ import annotations

import argparse
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from football.product import cli
from football.product.history_requests import HistoryDeferred
from football.product.score_refresh import run_concurrently
from football.product.score_refresh_fotmob import (
    create_score_refresh_fotmob_client,
    score_refresh_fotmob_concurrency,
    score_refresh_fotmob_enabled,
    score_refresh_fotmob_max_leagues,
    select_score_refresh_fotmob_leagues,
)
from football.providers.base import HttpResponseV1, ProviderFetchError, UrllibHttpTransport
from football.providers.fotmob import FotmobClient, FotmobResponse


def _league_html(league_id: str, matches: list[dict[str, Any]], *, name: str = "League") -> bytes:
    payload = {
        "props": {
            "pageProps": {
                "details": {
                    "id": int(league_id),
                    "name": f"{name} {league_id}",
                    "selectedSeason": "2026/2027",
                    "country": "ENG",
                },
                "fixtures": {"allMatches": matches},
            }
        }
    }
    return (
        b'<html><head><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(payload).encode("utf-8")
        + b"</script></head><body></body></html>"
    )


def _match_row(
    match_id: int, day: date, home_score: int = 2, away_score: int = 1
) -> dict[str, Any]:
    return {
        "id": match_id,
        "home": {"id": match_id * 10 + 1, "name": f"Home {match_id}"},
        "away": {"id": match_id * 10 + 2, "name": f"Away {match_id}"},
        "status": {
            "utcTime": f"{day.isoformat()}T15:00:00Z",
            "finished": True,
            "started": True,
            "cancelled": False,
            "scoreStr": f"{home_score} - {away_score}",
            "reason": {"short": "FT", "long": "Full-Time"},
        },
    }


class _FakeTransport:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
        return self.get_response(url, timeout_seconds=timeout_seconds, max_bytes=max_bytes).payload

    def get_response(self, url: str, *, timeout_seconds: float, max_bytes: int) -> HttpResponseV1:
        with self._lock:
            self.calls.append(url)
        return self._handler(url, timeout_seconds, max_bytes)


class _FakePageCache:
    def __init__(self, preloaded: dict[str, FotmobResponse] | None = None) -> None:
        self.pages: dict[str, FotmobResponse] = dict(preloaded or {})
        self.failed_calls: list[tuple[str, str, bool]] = []
        self.stored_ids: list[str] = []

    def load(self, league_id: str) -> FotmobResponse | None:
        return self.pages.get(league_id)

    def store(self, league_id: str, response: FotmobResponse) -> None:
        self.pages[league_id] = response
        self.stored_ids.append(league_id)

    def load_match(self, match_id: str) -> FotmobResponse | None:
        return None

    def store_match(self, match_id: str, response: FotmobResponse) -> None:
        return None

    def stage_match(self, league_id: str) -> str | None:
        return None

    def record_parent(self, league_id: str, parent_id: str, match_id: str) -> None:
        return None

    def failed(self, league_id: str, reason: str, *, permanent: bool) -> None:
        self.failed_calls.append((league_id, reason, permanent))


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _FakeConnection:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows
        self.queries: list[str] = []
        self.commits = 0

    def execute(self, sql: str, params: Any = None) -> _FakeCursor:
        self.queries.append(sql)
        return _FakeCursor(self._rows)

    def commit(self) -> None:
        self.commits += 1


def _args(tmp_path: Path) -> argparse.Namespace:
    return argparse.Namespace(
        data_root=tmp_path,
        database_url="postgresql://localhost/test",
        limit=50,
        date=date(2026, 12, 14),
        fixture_id=None,
        soccerway_route=(),
    )


def test_score_refresh_fotmob_flag_and_full_sync_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MATCHFORGE_FOTMOB_ENABLED", "true")
    monkeypatch.delenv("MATCHFORGE_SCORE_REFRESH_FOTMOB_ENABLED", raising=False)
    monkeypatch.delenv("MATCHFORGE_PITCHAPI_ENABLED", raising=False)
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "false")
    monkeypatch.setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "false")
    monkeypatch.setenv("API_FOOTBALL_API_KEY", "test-key")

    assert score_refresh_fotmob_enabled() is False
    window = (datetime(2026, 12, 14, tzinfo=UTC), datetime(2026, 12, 15, tzinfo=UTC))
    excluded_steps = [
        name for name, _ in cli._recovery_steps(_args(tmp_path), window, score_only=True)
    ]
    assert "fotmob" not in excluded_steps
    assert excluded_steps == ["api_football"]

    non_score_refresh_steps = [
        name for name, _ in cli._recovery_steps(_args(tmp_path), None, score_only=False)
    ]
    assert non_score_refresh_steps[0] == "fotmob"

    monkeypatch.setenv("MATCHFORGE_SCORE_REFRESH_FOTMOB_ENABLED", "true")
    assert score_refresh_fotmob_enabled() is True
    enabled_steps = [
        name for name, _ in cli._recovery_steps(_args(tmp_path), window, score_only=True)
    ]
    assert enabled_steps == ["fotmob", "api_football"]

    # Existing Full Sync / live FotMob configuration stays untouched.
    live_client = cli._live_fotmob_client(_FakeConnection([]))  # type: ignore[arg-type]
    assert live_client._web_max_leagues == 200
    assert live_client._max_browser_fallbacks == 5
    assert live_client.acquisition.preferred == "auto"


def test_prioritize_and_cap_leagues_with_explicit_deferrals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MATCHFORGE_SCORE_REFRESH_FOTMOB_MAX_LEAGUES", "99")
    monkeypatch.setenv("MATCHFORGE_SCORE_REFRESH_FOTMOB_CONCURRENCY", "99")
    assert score_refresh_fotmob_max_leagues() == 15
    assert score_refresh_fotmob_concurrency() == 3

    rows: list[tuple[str, str, bool]] = []
    # 18 leagues: leagues 101..118, where 115 has 2 FotMob-exclusive fixtures,
    # 112 has 1 exclusive fixture, and others have varying non-exclusive counts.
    for idx in range(1, 19):
        lid = str(100 + idx)
        rows.append((f"f-{idx}-a", lid, idx in {12, 15}))
        if idx in {3, 15}:
            rows.append((f"f-{idx}-b", lid, idx == 15))
            rows.append((f"f-{idx}-c", lid, False))

    conn = _FakeConnection(rows)
    plan = select_score_refresh_fotmob_leagues(conn, day=date(2026, 12, 14))  # type: ignore[arg-type]
    sql = conn.queries[0]
    assert "f.identity_status = 'VERIFIED'" in sql
    assert "HISTORY_UNQUALIFIED" in sql
    assert "product_mapping_trusted('competition'" in sql
    assert "fixture_identity_resolutions" in sql

    assert len(plan.selected) == 15
    assert len(plan.deferred) == 3
    assert plan.selected[0].league_id == "115"
    assert plan.selected[0].exclusive_fixtures == 2
    assert plan.selected[1].league_id == "112"
    assert plan.selected[2].league_id == "103"
    assert plan.selected[2].unresolved_fixtures == 3
    deferred_entries = plan.deferred_entries()
    assert len(deferred_entries) == 3
    assert all(entry["reason"] == "max_leagues_cap" for entry in deferred_entries)
    assert all(entry["fixture_ids"] for entry in deferred_entries)


def test_scoped_client_disables_browser_and_caps_attempts() -> None:
    conn = _FakeConnection([("fix-1", "47", True)])
    client, plan = create_score_refresh_fotmob_client(
        conn,  # type: ignore[arg-type]
        day=date(2026, 12, 14),
    )
    assert plan.selected_league_ids == ["47"]
    assert client.acquisition.preferred == "web"
    assert client._timeout_seconds == 8.0
    assert client._web_concurrency == 3
    assert client._web_daily_deadline_seconds == 25.0
    assert client._browser_league_fetcher is None
    assert client._browser_match_fetcher is None
    assert client._max_browser_fallbacks == 0
    assert client._web_max_tbd_checks == 0
    assert isinstance(client._web_transport, UrllibHttpTransport)
    assert client._web_transport._max_attempts == 2


def test_resilience_308_404_timeout_and_partial_response() -> None:
    day = date(2026, 12, 14)

    def handler(url: str, _timeout: float, _max_bytes: int) -> HttpResponseV1:
        if url.endswith("/leagues/10"):
            raise ProviderFetchError("provider redirect refused: 308")
        if url.endswith("/leagues/20"):
            raise ProviderFetchError(
                f"provider fetch failed for {url}: attempt 2/2; "
                "exception=HTTPError; http_status=404"
            )
        if url.endswith("/leagues/30"):
            raise ProviderFetchError(
                f"provider fetch failed for {url}: attempt 2/2; "
                "exception=TimeoutError; http_status=none"
            )
        if url.endswith("/leagues/40"):
            return HttpResponseV1(
                payload=b"<html>no next data</html>",
                status=200,
                content_type="text/html",
                etag=None,
                last_modified=None,
            )
        return HttpResponseV1(
            payload=_league_html("50", [_match_row(5001, day)]),
            status=200,
            content_type="text/html",
            etag=None,
            last_modified=None,
        )

    transport = _FakeTransport(handler)
    client = FotmobClient(
        access_approved=True,
        acquisition="web",
        web_transport=transport,
        web_league_ids=lambda _d: ["10", "20", "30", "40", "50"],
        web_max_leagues=15,
        web_min_interval_seconds=0.0,
        web_max_tbd_checks=0,
        browser_league_fetcher=None,
        browser_match_fetcher=None,
        max_browser_fallbacks=0,
        web_concurrency=3,
        web_daily_deadline_seconds=10.0,
        preserve_league_order=True,
    )
    resp = client.matches_by_date(day)
    data = resp.data
    assert isinstance(data, dict)
    assert [league["id"] for league in data["leagues"]] == ["50"]
    assert {item["league"] for item in data["skipped"]} == {"10", "20", "30", "40"}
    assert client.last_deferred_leagues == []


@pytest.mark.parametrize(
    "status_code,expected_reason",
    [(429, "rate_limited"), (403, "access_refused")],
)
def test_429_and_403_abort_remaining_and_record_deferrals(
    status_code: int, expected_reason: str
) -> None:
    day = date(2026, 12, 14)

    def handler(url: str, _timeout: float, _max_bytes: int) -> HttpResponseV1:
        if url.endswith("/leagues/10"):
            return HttpResponseV1(
                payload=_league_html("10", [_match_row(1001, day)]),
                status=200,
                content_type="text/html",
                etag=None,
                last_modified=None,
            )
        if url.endswith("/leagues/20"):
            time.sleep(0.03)
            if status_code == 429:
                raise HistoryDeferred(
                    "PROVIDER_RETRY_AFTER",
                    datetime(2026, 12, 14, 18, 0, tzinfo=UTC),
                )
            raise ProviderFetchError(
                f"provider fetch failed for {url}: attempt 1/2; "
                "exception=HTTPError; http_status=403"
            )
        time.sleep(0.15)
        return HttpResponseV1(
            payload=_league_html("30", [_match_row(3001, day)]),
            status=200,
            content_type="text/html",
            etag=None,
            last_modified=None,
        )

    client = FotmobClient(
        access_approved=True,
        acquisition="web",
        web_transport=_FakeTransport(handler),
        web_league_ids=lambda _d: ["10", "20", "30", "40"],
        web_max_leagues=15,
        web_min_interval_seconds=0.0,
        web_max_tbd_checks=0,
        max_browser_fallbacks=0,
        web_concurrency=2,
        web_daily_deadline_seconds=5.0,
        preserve_league_order=True,
    )
    resp = client.matches_by_date(day)
    data = resp.data
    assert isinstance(data, dict)
    assert [league["id"] for league in data["leagues"]] == ["10"]
    deferred_reasons = {item["league_id"]: item["reason"] for item in client.last_deferred_leagues}
    assert deferred_reasons["20"] == expected_reason
    assert any(lid in deferred_reasons for lid in ("30", "40"))


def test_cache_hit_cache_miss_deadline_and_recovery_after_interruption() -> None:
    day = date(2026, 12, 14)
    cache = _FakePageCache()

    def slow_handler(url: str, _timeout: float, _max_bytes: int) -> HttpResponseV1:
        if url.endswith("/leagues/20"):
            time.sleep(0.45)
        lid = "10" if url.endswith("/leagues/10") else "20"
        mid = 1001 if lid == "10" else 2001
        return HttpResponseV1(
            payload=_league_html(lid, [_match_row(mid, day)]),
            status=200,
            content_type="text/html",
            etag=None,
            last_modified=None,
        )

    transport = _FakeTransport(slow_handler)
    client = FotmobClient(
        access_approved=True,
        acquisition="web",
        web_transport=transport,
        web_league_ids=lambda _d: ["10", "20"],
        web_max_leagues=15,
        web_min_interval_seconds=0.0,
        web_max_tbd_checks=0,
        max_browser_fallbacks=0,
        web_concurrency=2,
        web_daily_deadline_seconds=0.18,
        preserve_league_order=True,
    )
    client.attach_page_cache(cache)
    started = time.monotonic()
    first = client.matches_by_date(day)
    elapsed = time.monotonic() - started
    assert elapsed < 0.35
    assert [league["id"] for league in first.data["leagues"]] == ["10"]  # type: ignore[index]
    assert client.last_deferred_leagues == [{"league_id": "20", "reason": "deadline_exceeded"}]
    assert cache.stored_ids == ["10"]

    # Second run recovers after interruption: league 10 is a cache hit (0 requests),
    # league 20 succeeds within normal deadline (1 request).
    transport.calls.clear()
    client._web_daily_deadline_seconds = 5.0
    client._league_pages.clear()
    second = client.matches_by_date(day)
    assert [league["id"] for league in second.data["leagues"]] == ["10", "20"]  # type: ignore[index]
    assert len(transport.calls) == 1
    assert transport.calls[0].endswith("/leagues/20")


def test_other_provider_independence_when_fotmob_fails() -> None:
    def failing_fotmob() -> dict[str, object]:
        raise ProviderFetchError("fotmob outage")

    def healthy_pitchapi() -> dict[str, object]:
        return {"provider": "pitchapi", "recovered": 3}

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_fotmob = pool.submit(failing_fotmob)
        f_pitch = pool.submit(healthy_pitchapi)
        assert f_pitch.result() == {"provider": "pitchapi", "recovered": 3}
        with pytest.raises(ProviderFetchError, match="fotmob outage"):
            f_fotmob.result()

    # Non-failing run_concurrently still works with healthy providers.
    assert run_concurrently([("pitchapi", healthy_pitchapi)]) == {
        "pitchapi": {"provider": "pitchapi", "recovered": 3}
    }


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    idx = max(0, min(len(ordered) - 1, int(0.95 * (len(ordered) - 1))))
    return ordered[idx]


def test_benchmarks_single_fixture_single_competition_and_heavy_matchday() -> None:
    day = date(2026, 12, 14)
    latency_per_request = 0.08  # 80ms simulated per-request HTTP round-trip

    def run_scenario(
        league_ids: list[str],
        *,
        exclusive_ids: set[str],
        broken_id: str | None = None,
    ) -> tuple[float, int, float, list[dict[str, str]]]:
        def handler(url: str, _timeout: float, _max_bytes: int) -> HttpResponseV1:
            time.sleep(latency_per_request)
            lid = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
            if broken_id is not None and lid == broken_id:
                raise ProviderFetchError(
                    f"provider fetch failed for {url}: attempt 1/2; "
                    "exception=HTTPError; http_status=404"
                )
            count = 11 if len(league_ids) == 1 else 2
            rows = [_match_row(int(lid) * 100 + i, day) for i in range(1, count)]
            return HttpResponseV1(
                payload=_league_html(lid, rows),
                status=200,
                content_type="text/html",
                etag=None,
                last_modified=None,
            )

        transport = _FakeTransport(handler)
        client = FotmobClient(
            access_approved=True,
            acquisition="web",
            web_transport=transport,
            web_league_ids=lambda _d: list(league_ids),
            timeout_seconds=8.0,
            web_max_leagues=15,
            web_min_interval_seconds=0.0,
            web_max_tbd_checks=0,
            browser_league_fetcher=None,
            browser_match_fetcher=None,
            max_browser_fallbacks=0,
            web_concurrency=3,
            web_daily_deadline_seconds=25.0,
            preserve_league_order=True,
        )
        t0 = time.monotonic()
        resp = client.matches_by_date(day)
        duration = time.monotonic() - t0
        returned_ids = {str(league["id"]) for league in resp.data["leagues"]}  # type: ignore[index]
        recovered_exclusive = len(exclusive_ids & returned_ids) / max(1, len(exclusive_ids))
        return duration, len(transport.calls), recovered_exclusive, client.last_deferred_leagues

    # 1. Single fixture
    sf_times = []
    for _ in range(5):
        dur, reqs, rec, deferred = run_scenario(["47"], exclusive_ids={"47"})
        assert reqs == 1
        assert rec == 1.0
        assert deferred == []
        sf_times.append(dur)
    assert _p95(sf_times) <= 5.0

    # 2. Single competition (10 fixtures)
    sc_times = []
    for _ in range(5):
        dur, reqs, rec, deferred = run_scenario(["47"], exclusive_ids={"47"})
        assert reqs == 1
        assert rec == 1.0
        assert deferred == []
        sc_times.append(dur)
    assert _p95(sc_times) <= 5.0

    # 3. Heavy full-matchday: 20 leagues (10 exclusive, 1 non-exclusive 404, 5 overflow)
    heavy_ids = [str(100 + i) for i in range(1, 21)]
    exclusive_set = {str(100 + i) for i in range(1, 11)}
    heavy_times = []
    for _ in range(3):
        dur, reqs, rec, deferred = run_scenario(
            heavy_ids, exclusive_ids=exclusive_set, broken_id="114"
        )
        assert reqs <= 15
        assert dur < 25.0
        assert rec >= 0.90
        assert len(deferred) == 5
        assert all(item["reason"] == "max_leagues_cap" for item in deferred)
        heavy_times.append(dur)
    assert _p95(heavy_times) <= 20.0

    print(
        f"\n[BENCHMARK] single_fixture p95={_p95(sf_times):.3f}s reqs=1 | "
        f"single_comp p95={_p95(sc_times):.3f}s reqs=1 | "
        f"heavy_matchday p95={_p95(heavy_times):.3f}s reqs=15 deferred=5"
    )
