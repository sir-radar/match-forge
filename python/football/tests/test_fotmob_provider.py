"""Offline contracts for the optional FotMob integration; never call a live provider."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

import pytest
from football.providers.base import HttpResponseV1
from football.providers.fotmob import (
    FotmobAccessError,
    FotmobClient,
    FotmobPayloadError,
    FotmobResponse,
    normalize_daily_matches,
)


class StubTransport:
    def __init__(self, payload: Any) -> None:
        self.raw = json.dumps(payload).encode("utf-8")
        self.calls: list[tuple[str, float, int]] = []

    def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
        self.calls.append((url, timeout_seconds, max_bytes))
        return self.raw


def test_league_score_string_is_preserved_and_conflicts_rejected() -> None:
    row = match(home_score=None, away_score=None)
    row["status"].update(finished=True, scoreStr="2 - 1", reason={"short": "FT"})
    result = normalize_daily_matches(response([row]))[0]
    assert (result.home_score, result.away_score, result.result_score_basis) == (
        2,
        1,
        "REGULATION_90",
    )
    row["home"]["score"] = 3
    with pytest.raises(FotmobPayloadError, match="contradict"):
        normalize_daily_matches(response([row]))


class ResponseTransport(StubTransport):
    def __init__(self, payload: Any, *, content_type: str = "application/json") -> None:
        super().__init__(payload)
        self.content_type = content_type

    def get_response(self, url: str, *, timeout_seconds: float, max_bytes: int) -> HttpResponseV1:
        self.calls.append((url, timeout_seconds, max_bytes))
        return HttpResponseV1(
            payload=self.raw,
            status=200,
            content_type=self.content_type,
            etag=None,
            last_modified=None,
            cache_control="public, max-age=10",
        )


def match(
    match_id: int = 5795427,
    *,
    status: dict[str, Any] | None = None,
    home_score: int | None = 2,
    away_score: int | None = 1,
) -> dict[str, Any]:
    return {
        "id": match_id,
        "home": {"id": 8455, "name": "Chelsea", "score": home_score},
        "away": {"id": 10204, "name": "Brighton", "score": away_score},
        "status": status
        or {
            "utcTime": "2026-10-09T20:00:00.000Z",
            "started": True,
            "finished": False,
            "cancelled": False,
            "liveTime": {"short": "72'"},
        },
    }


def response(matches: list[dict[str, Any]]) -> FotmobResponse:
    return FotmobResponse(
        resource_url="https://www.fotmob.com/api/data/matches?date=20261009",
        fetched_at=datetime(2026, 10, 9, 20, 42, tzinfo=UTC),
        sha256="a" * 64,
        raw=b"{}",
        data={"leagues": [{"id": 47, "name": "Premier League", "matches": matches}]},
    )


def test_access_is_disabled_and_never_calls_transport() -> None:
    stub = StubTransport({"leagues": []})
    client = FotmobClient(transport=stub)
    with pytest.raises(FotmobAccessError, match="development provider"):
        client.matches_by_date(date(2026, 10, 9))
    assert stub.calls == []


@pytest.mark.parametrize("stage", ["Apertura", "Clausura"])
def test_league_transport_preserves_native_split_season(stage: str) -> None:
    season = f"2024/2025 - {stage}"
    stub = StubTransport({"details": {"id": 337, "selectedSeason": season}})
    client = FotmobClient(transport=stub, access_approved=True)

    result = client.league("337", season)

    assert result.data == {"details": {"id": 337, "selectedSeason": season}}
    assert stub.calls == [
        (
            f"https://www.fotmob.com/api/data/leagues?id=337&season=2024%2F2025+-+{stage}",
            10.0,
            4_000_000,
        )
    ]


def test_league_transport_rejects_unknown_stage_before_request() -> None:
    stub = StubTransport({})
    client = FotmobClient(transport=stub, access_approved=True)
    with pytest.raises(ValueError, match="invalid FotMob season"):
        client.league("337", "2024/2025 - Final")
    assert stub.calls == []


def test_fetch_preserves_auditable_source_and_uses_fixed_endpoints() -> None:
    stub = StubTransport({"leagues": []})
    client = FotmobClient(transport=stub, access_approved=True)
    result = client.matches_by_date(date(2026, 10, 9))
    assert result.sha256 == hashlib.sha256(stub.raw).hexdigest()
    assert result.raw == stub.raw
    assert result.fetched_at.utcoffset() is not None
    assert stub.calls == [
        ("https://www.fotmob.com/api/data/matches?date=20261009", 10.0, 4_000_000)
    ]
    client.match_details("5795427")
    client.fixtures(47)
    client.league(47, "2025/2026")
    client.table(47)
    client.search("Chelsea & Brighton")
    assert stub.calls[1][0].endswith("matchDetails?matchId=5795427")
    assert stub.calls[2][0].endswith("fixtures?id=47")
    assert stub.calls[3][0].endswith("leagues?id=47&season=2025%2F2026")
    assert stub.calls[4][0].endswith("tltable?leagueId=47")
    assert stub.calls[5][0].endswith("search/suggest?term=Chelsea+%26+Brighton")


def test_live_snapshot_keeps_provider_ids_and_utc_kickoff() -> None:
    rows = normalize_daily_matches(response([match()]))
    assert len(rows) == 1
    row = rows[0]
    assert (row.provider_match_id, row.provider_competition_id) == ("5795427", "47")
    assert (row.provider_home_team_id, row.provider_away_team_id) == ("8455", "10204")
    assert row.status == "LIVE"
    assert row.clock == "72'"
    assert row.minute == 72
    assert row.added_time is None
    assert row.kickoff_at == datetime(2026, 10, 9, 20, 0, tzinfo=UTC)
    assert row.to_dict()["kickoff_at"] == "2026-10-09T20:00:00+00:00"
    assert row.to_dict()["source_updated_at"] is None
    assert row.home_score == 2 and row.away_score == 1
    assert row.provider_competition_name == "Premier League"


@pytest.mark.parametrize(
    ("flags", "reason", "expected"),
    [
        ((False, False, False), None, "SCHEDULED"),
        ((True, False, False), None, "LIVE"),
        ((True, True, False), "FT", "FINISHED"),
        ((False, False, True), "PST", "POSTPONED"),
        ((True, False, False), "ABD", "ABANDONED"),
        ((False, False, True), "Can", "CANCELLED"),
        # FotMob's own short codes, as retained in production observations.
        ((False, False, True), "PP", "POSTPONED"),
        ((True, False, True), "Ab", "ABANDONED"),
    ],
)
def test_fixture_statuses(
    flags: tuple[bool, bool, bool], reason: str | None, expected: str
) -> None:
    status: dict[str, Any] = {
        "utcTime": "2026-10-09T20:00:00Z",
        "started": flags[0],
        "finished": flags[1],
        "cancelled": flags[2],
        "scoreStr": "1 - 0",
    }
    if reason:
        status["reason"] = {"short": reason}
    row = normalize_daily_matches(
        response([match(status=status, home_score=None, away_score=None)])
    )[0]
    assert row.status == expected
    # An unplayed match has no score, whatever placeholder FotMob sends.
    played = expected not in {"SCHEDULED", "POSTPONED", "CANCELLED"}
    assert (row.home_score, row.away_score) == ((1, 0) if played else (None, None))


def test_unknown_cancellation_reason_fails_closed() -> None:
    status = {"utcTime": "2026-10-09T20:00:00Z", "started": False, "finished": False}
    status |= {"cancelled": True, "reason": {"short": "Xyz"}}
    with pytest.raises(FotmobPayloadError, match="unknown FotMob cancellation reason"):
        normalize_daily_matches(response([match(status=status)]))


def test_fail_closed_on_ambiguous_kickoff_or_duplicate_ids() -> None:
    unzoned = match()
    unzoned["status"]["utcTime"] = "2026-10-09T20:00:00"
    with pytest.raises(FotmobPayloadError, match="timezone"):
        normalize_daily_matches(response([unzoned]))
    with pytest.raises(FotmobPayloadError, match="duplicate"):
        normalize_daily_matches(response([match(), match()]))


def test_missing_flags_bad_identifiers_and_scores_rejected() -> None:
    bad = match()
    del bad["status"]["finished"]
    with pytest.raises(FotmobPayloadError, match="boolean finished"):
        normalize_daily_matches(response([bad]))
    with pytest.raises(FotmobPayloadError, match="numeric identifier"):
        normalize_daily_matches(response([match(match_id=True)]))
    with pytest.raises(FotmobPayloadError, match="invalid match score"):
        normalize_daily_matches(response([match(home_score=-1)]))


def test_provider_does_not_accept_unvalidated_params_or_broken_json() -> None:
    client = FotmobClient(transport=StubTransport({}), access_approved=True)
    with pytest.raises(ValueError, match="season"):
        client.league(47, "../../bad")
    with pytest.raises(ValueError, match="transfers page"):
        client.transfers(0)
    with pytest.raises(ValueError, match="search term"):
        client.search("\n")
    with pytest.raises(FotmobPayloadError, match="numeric identifier"):
        client.match_details("7&evil=true")
    stub = StubTransport({})
    stub.raw = b"<html>not JSON</html>"
    with pytest.raises(FotmobPayloadError, match="not JSON"):
        FotmobClient(transport=stub, access_approved=True).matches_by_date(date(2026, 10, 9))


def test_byte_limit_checked_even_for_injected_transport() -> None:
    stub = StubTransport({"leagues": []})
    with pytest.raises(FotmobPayloadError, match="byte limit"):
        FotmobClient(transport=stub, access_approved=True, max_bytes=2).matches_by_date(
            date(2026, 10, 9)
        )


def test_cache_control_and_content_type_are_validated() -> None:
    response_transport = ResponseTransport({"leagues": []})
    result = FotmobClient(transport=response_transport, access_approved=True).matches_by_date(
        date(2026, 10, 9)
    )
    assert result.cache_max_age_seconds == 10

    html = ResponseTransport({"leagues": []}, content_type="text/html")
    with pytest.raises(FotmobPayloadError, match="content type"):
        FotmobClient(transport=html, access_approved=True).matches_by_date(date(2026, 10, 9))


def test_half_time_suspended_and_added_time_are_preserved() -> None:
    status = {
        "utcTime": "2026-10-09T20:00:00Z",
        "started": True,
        "finished": False,
        "cancelled": False,
        "reason": {"short": "HT"},
        "liveTime": {"short": "45+3'"},
    }
    row = normalize_daily_matches(response([match(status=status)]))[0]
    assert (row.status, row.minute, row.added_time, row.period) == ("HALF_TIME", 45, 3, "HT")


def test_phase_label_uses_reported_long_clock_without_inventing_elapsed_time() -> None:
    status = {
        "utcTime": "2026-10-09T20:00:00Z",
        "started": True,
        "finished": False,
        "cancelled": False,
        "reason": {"short": "HT"},
        "liveTime": {"short": "HT", "long": "45:00 + 3:52"},
    }
    row = normalize_daily_matches(response([match(status=status)]))[0]
    assert (row.clock, row.minute, row.added_time, row.period) == ("HT", 45, 3, "HT")


def test_phase_label_without_numeric_provider_clock_keeps_minute_missing() -> None:
    status = {
        "utcTime": "2026-10-09T20:00:00Z",
        "started": True,
        "finished": False,
        "cancelled": False,
        "reason": {"short": "HT"},
        "liveTime": {"short": "HT", "long": "Half time"},
    }
    row = normalize_daily_matches(response([match(status=status)]))[0]
    assert (row.clock, row.minute, row.added_time, row.period) == ("HT", None, None, "HT")


def test_finished_score_basis_is_explicit_only_when_provider_proves_it() -> None:
    status = {
        "utcTime": "2026-10-09T20:00:00Z",
        "started": True,
        "finished": True,
        "cancelled": False,
        "reason": {"short": "FT"},
    }
    row = normalize_daily_matches(response([match(status=status)]))[0]
    assert row.result_score_basis == "REGULATION_90"


def test_daily_group_uses_explicit_primary_competition_id() -> None:
    original = response([match()])
    assert isinstance(original.data, dict)
    data: dict[str, Any] = {
        "leagues": [{**original.data["leagues"][0], "id": 943230, "primaryId": 42}]
    }
    raw = json.dumps(data).encode()
    grouped = FotmobResponse(
        "daily", original.fetched_at, hashlib.sha256(raw).hexdigest(), raw, data
    )
    assert normalize_daily_matches(grouped)[0].provider_competition_id == "42"
    assert data["leagues"][0]["id"] == 943230
    data["leagues"][0]["primaryId"] = True
    with pytest.raises(FotmobPayloadError):
        normalize_daily_matches(grouped)


def test_reported_half_time_clock_also_sets_status_when_reason_is_absent() -> None:
    status = {
        "utcTime": "2026-10-09T20:00:00Z",
        "started": True,
        "finished": False,
        "cancelled": False,
        "liveTime": {"short": "HT", "long": "45:00 + 3:52"},
    }
    row = normalize_daily_matches(response([match(status=status)]))[0]
    assert (row.status, row.period, row.minute, row.added_time) == ("HALF_TIME", "HT", 45, 3)


class RefusingTransport:
    def __init__(self, status: int = 401) -> None:
        self.status = status
        self.calls: list[str] = []

    def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
        from football.providers.base import ProviderFetchError

        self.calls.append(url)
        raise ProviderFetchError(f"provider fetch failed for {url}; http_status={self.status}")


class PageTransport:
    """Serves public pages carrying the server-rendered state FotMob embeds."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
        from football.providers.base import ProviderFetchError

        self.calls.append(url)
        path = url.removeprefix("https://www.fotmob.com")
        if path not in self.pages:
            raise ProviderFetchError(f"provider fetch failed for {url}; http_status=404")
        page = self.pages[path]
        if isinstance(page, str):
            return page.encode()
        state = json.dumps({"props": {"pageProps": page}, "buildId": "b"})
        return (
            f'<html><script id="__NEXT_DATA__" type="application/json">{state}</script></html>'
        ).encode()


def league_page(league_id: int, rows: list[dict[str, Any]], season: str = "2026/2027") -> Any:
    return {
        "details": {"id": league_id, "name": f"League {league_id}", "selectedSeason": season},
        "fixtures": {"allMatches": rows},
        "appFallback": {},
    }


def web_client(pages: dict[str, Any], **options: Any) -> tuple[FotmobClient, Any, Any]:
    api, web = RefusingTransport(), PageTransport(pages)
    client = FotmobClient(
        access_approved=True,
        transport=api,
        web_transport=web,
        web_min_interval_seconds=0,
        **options,
    )
    return client, api, web


def test_api_refusal_falls_back_to_public_league_pages_with_same_native_ids() -> None:
    today, other = match(101), match(102)
    other["status"] = dict(other["status"], utcTime="2026-10-10T12:00:00Z")
    client, api, web = web_client(
        {"/leagues/47": league_page(47, [today, other]), "/leagues/87": "<html>moved</html>"},
        web_league_ids=lambda day: ["87", "47", "47"],
    )
    first = client.matches_by_date(date(2026, 10, 9))
    second = client.matches_by_date(date(2026, 10, 10))
    rows = normalize_daily_matches(first)
    assert [row.provider_match_id for row in rows] == ["101"]
    assert rows[0].provider_competition_id == "47"
    assert [row.provider_match_id for row in normalize_daily_matches(second)] == ["102"]
    # The API is tried once per run; each league page is read once and reused.
    assert len(api.calls) == 1
    assert web.calls == ["https://www.fotmob.com/leagues/47", "https://www.fotmob.com/leagues/87"]
    assert first.acquisition_method == "WEB_LEAGUE_PAGES"
    listing = json.loads(first.raw)
    assert listing["sources"][0]["url"] == "https://www.fotmob.com/leagues/47"
    assert "layout changed" in listing["skipped"][0]["reason"]
    assert client.acquisition.to_dict()["api"] == "REFUSED"


def test_outage_is_not_a_refusal_and_api_mode_never_reads_pages() -> None:
    from football.providers.base import ProviderFetchError

    pages = {"/leagues/47": league_page(47, [match()])}
    client, _, web = web_client(pages, web_league_ids=lambda day: ["47"])
    client._transport = RefusingTransport(503)
    with pytest.raises(ProviderFetchError, match="503"):
        client.matches_by_date(date(2026, 8, 1))
    strict, _, strict_web = web_client(pages, acquisition="api")
    with pytest.raises(ProviderFetchError, match="401"):
        strict.league(47)
    assert web.calls == [] and strict_web.calls == []


def test_web_pages_must_be_the_requested_league_season_and_match() -> None:
    client, _, _ = web_client(
        {
            "/leagues/47": league_page(48, []),
            "/leagues/47?season=2023%2F2024": league_page(47, []),
            "/match/5": {"general": {"matchId": "6"}, "header": {}, "content": {}},
            "/match/7": {"general": {"matchId": 7}, "header": {}, "content": {}, "seo": {}},
        },
        acquisition="web",
    )
    with pytest.raises(FotmobPayloadError, match="different league"):
        client.league(47)
    with pytest.raises(FotmobPayloadError, match="different season"):
        client.league(47, "2023/2024")
    with pytest.raises(FotmobPayloadError, match="different match"):
        client.match_details(5)
    details = client.match_details(7)
    assert details.acquisition_method == "WEB_PAGE"
    assert details.resource_url == "https://www.fotmob.com/match/7"
    assert "seo" not in details.data and json.loads(details.raw) == details.data
    assert details.sha256 == hashlib.sha256(details.raw).hexdigest()


def test_web_daily_fails_when_every_league_page_fails_or_scope_is_missing() -> None:
    from football.providers.base import ProviderFetchError

    client, _, _ = web_client({}, acquisition="web", web_league_ids=lambda day: ["47"])
    with pytest.raises(ProviderFetchError, match="every FotMob league page failed"):
        client.matches_by_date(date(2026, 8, 1))
    unscoped, _, _ = web_client({}, acquisition="web")
    with pytest.raises(ProviderFetchError, match="league scope"):
        unscoped.matches_by_date(date(2026, 8, 1))


@pytest.mark.parametrize(
    ("utc_time", "flags", "expected"),
    [
        # An API row at midnight is a real kickoff unless flagged.
        ("2027-02-06T00:00:00Z", {}, datetime(2027, 2, 6, tzinfo=UTC)),
        (
            "2027-02-06T00:00:00Z",
            {"kickoffTimeUnconfirmed": True},
            datetime(2027, 2, 6, 23, 59, 59, 999999, tzinfo=UTC),
        ),
        (
            "2027-02-06T14:00:00Z",
            {"matchDateTbd": True},
            datetime(2027, 2, 6, 23, 59, 59, 999999, tzinfo=UTC),
        ),
        ("2027-02-06T00:15:00Z", {}, datetime(2027, 2, 6, 0, 15, tzinfo=UTC)),
        (
            "2026-10-09T00:00:00Z",
            {"started": True, "finished": True, "reason": {"short": "FT"}},
            datetime(2026, 10, 9, tzinfo=UTC),
        ),
    ],
)
def test_unset_kickoff_time_stays_date_only(
    utc_time: str, flags: dict[str, Any], expected: datetime
) -> None:
    status = {"utcTime": utc_time, "started": False, "finished": False, "cancelled": False}
    row = match(status={**status, **flags}, home_score=None, away_score=None)
    assert normalize_daily_matches(response([row]))[0].kickoff_at == expected


class FakeCache:
    """In-memory stand-in for the retained-snapshot store the sync attaches."""

    def __init__(self, *, api_due: bool = True, stages: dict[str, str] | None = None) -> None:
        self.due = api_due
        self.stages = stages or {}
        self.refusals: list[str] = []
        self.parents: list[tuple[str, str]] = []
        self.failures: list[tuple[str, bool]] = []
        self.matches: dict[str, FotmobResponse] = {}

    def load(self, league_id: str) -> FotmobResponse | None:
        return None

    def store(self, league_id: str, response: FotmobResponse) -> None:
        pass

    def failed(self, league_id: str, reason: str, *, permanent: bool) -> None:
        self.failures.append((league_id, permanent))

    def load_match(self, match_id: str) -> FotmobResponse | None:
        return self.matches.get(match_id)

    def store_match(self, match_id: str, response: FotmobResponse) -> None:
        self.matches[match_id] = response

    def api_due(self) -> bool:
        return self.due

    def api_refused(self, reason: str) -> None:
        self.refusals.append(reason)

    def api_recovered(self) -> None:
        self.due = True

    def stage_match(self, league_id: str) -> str | None:
        return self.stages.get(league_id)

    def record_parent(self, league_id: str, parent_id: str, match_id: str) -> None:
        self.parents.append((league_id, parent_id))


def match_page(match_id: int, league: int, parent: int, tbd: bool | None = None) -> Any:
    status: dict[str, Any] = {"utcTime": "2026-10-10T00:00:00Z"}
    if tbd is not None:
        status["matchDateTbd"] = tbd
    return {
        "general": {"matchId": str(match_id), "leagueId": league, "parentLeagueId": parent},
        "header": {"status": status},
        "content": {},
    }


def test_api_refusal_is_remembered_across_runs_and_backs_off() -> None:
    pages = {"/leagues/47": league_page(47, [match(101)])}
    client, api, _ = web_client(pages, web_league_ids=lambda day: ["47"])
    cache = FakeCache()
    client.attach_page_cache(cache)
    client.matches_by_date(date(2026, 10, 9))
    assert len(api.calls) == 1 and len(cache.refusals) == 1
    # The next run sees the backoff and does not probe the API at all.
    later, later_api, _ = web_client(pages, web_league_ids=lambda day: ["47"])
    later.attach_page_cache(FakeCache(api_due=False))
    later.matches_by_date(date(2026, 10, 9))
    assert later_api.calls == [] and later.acquisition.api == "COOLING"


def test_stage_id_reads_the_parent_league_its_match_page_names() -> None:
    stage_row = match(201)
    client, _, web = web_client(
        {
            "/leagues/943230": {"appFallback": {}},
            "/match/6106396": match_page(6106396, 943230, 42),
            "/leagues/42": league_page(42, [stage_row]),
        },
        acquisition="web",
        web_league_ids=lambda day: ["943230"],
    )
    cache = FakeCache(stages={"943230": "6106396"})
    client.attach_page_cache(cache)
    rows = normalize_daily_matches(client.matches_by_date(date(2026, 10, 9)))
    assert [(row.provider_match_id, row.provider_competition_id) for row in rows] == [("201", "42")]
    assert cache.parents == [("943230", "42")] and cache.failures == [("943230", True)]
    # The parent's match page is retained for the next run.
    assert "6106396" in cache.matches and len(web.calls) == 3


@pytest.mark.parametrize(
    ("tbd", "expected"),
    [
        (False, datetime(2026, 10, 10, tzinfo=UTC)),
        (True, datetime(2026, 10, 10, 23, 59, 59, 999999, tzinfo=UTC)),
    ],
)
def test_match_page_decides_whether_a_midnight_kickoff_is_real(
    tbd: bool, expected: datetime
) -> None:
    row = match(301)
    row["status"] = {
        "utcTime": "2026-10-10T00:00:00Z",
        "started": False,
        "finished": False,
        "cancelled": False,
    }
    client, _, _ = web_client(
        {"/leagues/47": league_page(47, [row]), "/match/301": match_page(301, 47, 47, tbd)},
        acquisition="web",
        web_league_ids=lambda day: ["47"],
    )
    client.attach_page_cache(FakeCache())
    rows = normalize_daily_matches(client.matches_by_date(date(2026, 10, 10)))
    assert rows[0].kickoff_at == expected


def test_web_daily_preserves_season_label_and_country_code() -> None:
    page = league_page(47, [match(302)], season="2026/2027")
    page["details"]["country"] = "ENG"
    client, _, _ = web_client(
        {"/leagues/47": page},
        acquisition="web",
        web_league_ids=lambda day: ["47"],
    )
    client.attach_page_cache(FakeCache())
    response = client.matches_by_date(date(2026, 10, 9))
    assert isinstance(response.data, Mapping)
    assert response.data["leagues"][0]["season"] == "2026/2027"
    assert response.data["leagues"][0]["ccode"] == "ENG"
    rows = normalize_daily_matches(response)
    assert rows[0].season_label == "2026/2027"
    assert rows[0].country_code == "ENG"
    assert "country_code" not in rows[0].to_dict()


def test_prefetch_web_leagues_deduplicates_and_serves_cached_days() -> None:
    pages = {
        "/leagues/47": league_page(47, [match(401)]),
        "/leagues/87": league_page(87, [match(402)]),
    }
    client, _, web = web_client(
        pages,
        acquisition="web",
        web_league_ids=lambda _day: ["47", "87"],
    )
    cache = FakeCache()
    client.attach_page_cache(cache)
    client.prefetch_web_leagues([date(2026, 10, 9), date(2026, 10, 10)], max_workers=2)
    assert len(web.calls) == 2
    assert set(client._league_pages) == {("47", None), ("87", None)}
    client.matches_by_date(date(2026, 10, 9))
    client.matches_by_date(date(2026, 10, 10))
    assert len(web.calls) == 2


def test_discover_sitemap_leagues_parses_index_and_shards() -> None:
    class SitemapWeb:
        def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
            if url.endswith("/sitemap/en/leagues.xml"):
                return (
                    b"<sitemapindex><sitemap><loc>https://www.fotmob.com/sitemap/en/leagues/1.xml"
                    b"</loc></sitemap></sitemapindex>"
                )
            return (
                b"<urlset>"
                b"<url><loc>https://www.fotmob.com/leagues/47/overview/premier-league?season=2025%2F2026</loc></url>"
                b"<url><loc>https://www.fotmob.com/leagues/47/overview/premier-league?season=2024%2F2025</loc></url>"
                b"<url><loc>https://www.fotmob.com/leagues/87/overview/laliga</loc></url>"
                b"</urlset>"
            )

    client = FotmobClient(
        access_approved=True,
        acquisition="web",
        web_transport=SitemapWeb(),
        web_min_interval_seconds=0.0,
    )
    leagues = client.discover_sitemap_leagues()
    assert leagues == [
        {"league_id": "47", "slug": "premier-league", "seasons": ["2025/2026", "2024/2025"]},
        {"league_id": "87", "slug": "laliga", "seasons": []},
    ]
    assert client.acquisition.sitemap_leagues_discovered == 2


def test_infer_season_from_league_page_matches_id_or_kickoff() -> None:
    from football.providers.fotmob import infer_season_from_league_page

    page = league_page(47, [match(501)], season="2026/2027")
    assert (
        infer_season_from_league_page(page, datetime(2026, 10, 9, 20, 0, tzinfo=UTC), "501")
        == "2026/2027"
    )
    assert (
        infer_season_from_league_page(page, datetime(2026, 10, 10, 12, 0, tzinfo=UTC), "999")
        == "2026/2027"
    )
    assert (
        infer_season_from_league_page(page, datetime(2024, 1, 1, 12, 0, tzinfo=UTC), "999") is None
    )


def test_browser_extraction_reactive_fallback_and_reconciliation() -> None:
    from football.product.official_source_browser import Document
    from football.providers.fotmob_browser import (
        extract_dom_league_summary,
        fetch_league_via_browser,
        fetch_match_via_browser,
        reconcile_fotmob_pathways,
    )

    sample_league = league_page(47, [match(601), match(602)], season="2026/2027")
    html = (
        b"<html><head><title>Premier League</title></head><body>"
        b"<h1>Premier League</h1>"
        b"<select><option>2026/2027</option><option>2025/2026</option></select>"
        b'<a href="/matches/a-vs-b/601">Match 601</a>'
        b'<a href="/matches/c-vs-d/603">Match 603</a>'
        b'<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps({"props": {"pageProps": sample_league}}).encode()
        + b"</script></body></html>"
    )
    dom = extract_dom_league_summary(html)
    assert dom["heading"] == "Premier League"
    assert dom["seasons"] == ["2026/2027", "2025/2026"]
    assert dom["visible_match_ids"] == ["601", "603"]

    browser_resp = fetch_league_via_browser(
        "47",
        render_fn=lambda _url: [
            Document("https://www.fotmob.com/leagues/47", "RENDER", "text/html", html)
        ],
    )
    assert browser_resp.acquisition_method == "BROWSER_DOM"
    base_league = league_page(47, [match(601)], season="2026/2027")
    base_league["allAvailableSeasons"] = ["2026/2027"]
    reconciled = reconcile_fotmob_pathways(
        base_league,
        browser_resp.data,  # type: ignore[arg-type]
        entity_type="league",
    )
    assert reconciled["recovered"]["extra_match_ids"] == ["602", "603"]
    assert reconciled["recovered"]["extra_seasons"] == ["2025/2026"]

    # Reactive fallback triggers on Path B payload error, not on 404 stage IDs
    class BrokenWeb:
        def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
            return b"<html><body>No Next Data</body></html>"

    client = FotmobClient(
        access_approved=True,
        acquisition="web",
        web_transport=BrokenWeb(),
        web_min_interval_seconds=0.0,
        browser_league_fetcher=lambda lid, _s: browser_resp,
        browser_match_fetcher=lambda mid: fetch_match_via_browser(
            mid,
            render_fn=lambda _u: [
                Document(
                    f"https://www.fotmob.com/match/{mid}",
                    "RENDER",
                    "text/html",
                    (
                        b'<script id="__NEXT_DATA__" type="application/json">'
                        + json.dumps(
                            {"props": {"pageProps": match_page(int(mid), 47, 47)}}
                        ).encode()
                        + b"</script>"
                    ),
                )
            ],
        ),
    )
    res = client.league(47)
    assert res.acquisition_method == "BROWSER_DOM"
    assert client.acquisition.browser_activations == 1
    assert client.acquisition.browser_successes == 1
    mres = client.match_details(601)
    assert mres.acquisition_method == "BROWSER_DOM"
    assert client.acquisition.browser_activations == 2


def test_fotmob_discovery_helpers() -> None:
    from football.product.fotmob_discovery import _league_response_as_daily, _matching_league_rows
    from football.providers.fotmob import FotmobResponse

    page = league_page(47, [match(701)], season="2026/2027")
    page["details"]["country"] = "ENG"
    resp = FotmobResponse(
        resource_url="https://www.fotmob.com/leagues/47",
        fetched_at=datetime(2026, 10, 9, 12, 0, tzinfo=UTC),
        sha256="a" * 64,
        raw=b"{}",
        data=page,
    )
    rows = normalize_daily_matches(_league_response_as_daily(resp, "47"))
    assert len(rows) == 1 and rows[0].country_code == "ENG"
    assert len(_matching_league_rows(rows, datetime(2026, 10, 9, 20, 0, tzinfo=UTC))) == 1
    assert len(_matching_league_rows(rows, datetime(2026, 10, 20, 20, 0, tzinfo=UTC))) == 0


def test_freshness_class_and_age_from_headers() -> None:
    from football.providers.base import HttpResponseV1

    class CachedWeb:
        def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
            return self.get_response(
                url, timeout_seconds=timeout_seconds, max_bytes=max_bytes
            ).payload

        def get_response(
            self, url: str, *, timeout_seconds: float, max_bytes: int
        ) -> HttpResponseV1:
            payload_json = json.dumps({"props": {"pageProps": league_page(47, [match(801)])}})
            body = (
                f'<script id="__NEXT_DATA__" type="application/json">{payload_json}</script>'
            ).encode()
            return HttpResponseV1(
                payload=body,
                status=200,
                content_type="text/html",
                etag=None,
                last_modified=None,
                cache_control="public, s-maxage=3600",
                headers={"content-type": "text/html", "age": "142"},
            )

    client = FotmobClient(
        access_approved=True,
        acquisition="web",
        web_transport=CachedWeb(),
        web_min_interval_seconds=0.0,
    )
    resp = client.league(47)
    assert resp.source_freshness_class == "CACHED_DELAYED"
    assert resp.response_age_seconds == 142
    assert resp.cache_max_age_seconds == 3600


def test_extract_fotmob_enrichment_preserves_zero_vs_none_and_completeness() -> None:
    from football.product.fotmob_details import extract_fotmob_enrichment

    payload = {
        "general": {"leagueId": 47, "parentLeagueSeason": "2026/2027", "leagueRoundName": "15"},
        "header": {"status": {"halfTimeScore": "1 - 0", "scoreStr": "2 - 0"}},
        "content": {
            "stats": {
                "Periods": {
                    "All": {
                        "stats": [
                            {
                                "stats": [
                                    {"key": "corners", "title": "Corners", "stats": [0, 5]},
                                    {"key": "expected_goals", "title": "xG", "stats": [1.45, None]},
                                ]
                            }
                        ]
                    },
                    "FirstHalf": {
                        "stats": [
                            {"stats": [{"key": "corners", "title": "Corners", "stats": [0, 2]}]}
                        ]
                    },
                }
            },
            "matchFacts": {
                "infoBox": {
                    "Stadium": {"name": "Anfield", "city": "Liverpool"},
                    "Attendance": 60000,
                },
                "events": {"events": [{"type": "Goal", "time": 12}]},
            },
            "playerStats": {"999": {"name": "Player A", "teamId": 10}},
            "lineup": {"homeTeam": {"starters": []}, "awayTeam": {"starters": []}},
        },
    }
    res = extract_fotmob_enrichment(payload, match_status="FINISHED")
    assert res["statistics"]["FULL_MATCH"]["corners"]["home"] == 0
    assert res["statistics"]["FULL_MATCH"]["corners"]["away"] == 5
    assert res["statistics"]["FULL_MATCH"]["expected_goals"]["away"] is None
    assert res["statistics"]["FIRST_HALF"]["corners"]["home"] == 0
    assert res["match_info"]["venue"] == "Anfield"
    assert res["completeness"]["categories"]["statistics"] == "AVAILABLE_ACQUIRED"
    assert res["completeness"]["categories"]["shots"] == "NOT_PROVIDED"
    sched = extract_fotmob_enrichment({"content": {}}, match_status="SCHEDULED")
    assert sched["completeness"]["categories"]["statistics"] == "AWAITING_PUBLICATION"
    assert sched["completeness"]["completeness_pct"] is None


def test_extract_fotmob_coaches_folds_accents_and_skips_missing() -> None:
    from football.product.domain import stable_id
    from football.product.fotmob_details import extract_fotmob_coaches

    payload = {
        "content": {
            "lineup": {
                "homeTeam": {
                    "formation": "4-3-3",
                    "coach": {"id": 9101, "name": "José Mourinho"},
                },
                "awayTeam": {"formation": "4-4-2"},
            }
        }
    }
    coaches = extract_fotmob_coaches(payload)
    assert len(coaches) == 1
    assert coaches[0]["side"] == "home"
    assert coaches[0]["native_coach_id"] == "9101"
    assert coaches[0]["canonical_coach_id"] == stable_id("coach", "fotmob", "9101")
    assert coaches[0]["normalized_name"] == "jose mourinho"
    assert coaches[0]["formation"] == "4-3-3"


def test_fotmob_browser_fetch_and_reconcile() -> None:
    from football.product.official_source_browser import Document
    from football.providers.fotmob_browser import (
        fetch_league_via_browser,
        fetch_match_via_browser,
        reconcile_fotmob_pathways,
    )

    html = (
        b'<html><body><a href="/matches/a-vs-b/901#43001">M1</a>'
        b"<option>2026/2027</option></body></html>"
    )
    league_json = json.dumps(
        {"details": {"id": 47}, "fixtures": {"allMatches": [{"id": 901}]}}
    ).encode()
    league_docs = [
        Document(
            url="https://www.fotmob.com/leagues/47",
            content_type="text/html",
            raw=html,
            method="RENDER",
        ),
        Document(
            url="https://www.fotmob.com/api/data/leagues?id=47",
            content_type="application/json",
            raw=league_json,
            method="GET",
        ),
    ]
    league_resp = fetch_league_via_browser(
        "47", season="2026/2027", render_fn=lambda _u: league_docs
    )
    assert isinstance(league_resp.data, dict)
    assert league_resp.data["details"]["id"] == 47
    assert "901" in league_resp.data["_browser_dom"]["visible_match_ids"]

    with pytest.raises(FotmobPayloadError):
        fetch_league_via_browser(
            "47",
            render_fn=lambda _u: [
                Document(
                    url="https://www.fotmob.com/leagues/47",
                    content_type="text/html",
                    raw=b"<html></html>",
                    method="RENDER",
                )
            ],
        )

    match_json = json.dumps(
        {"general": {"matchId": "43001"}, "content": {"stats": {"k": 1}}}
    ).encode()
    match_docs = [
        Document(
            url="https://www.fotmob.com/match/43001",
            content_type="text/html",
            raw=b"<html></html>",
            method="RENDER",
        ),
        Document(
            url="https://www.fotmob.com/api/data/matchDetails?matchId=43001",
            content_type="application/json",
            raw=match_json,
            method="GET",
        ),
    ]
    match_resp = fetch_match_via_browser("43001", render_fn=lambda _u: match_docs)
    assert isinstance(match_resp.data, dict)
    assert match_resp.data["general"]["matchId"] == "43001"

    with pytest.raises(FotmobPayloadError):
        fetch_match_via_browser(
            "43001",
            render_fn=lambda _u: [
                Document(
                    url="https://www.fotmob.com/match/43001",
                    content_type="text/html",
                    raw=b"<html></html>",
                    method="RENDER",
                )
            ],
        )

    league_diff = reconcile_fotmob_pathways(
        {"fixtures": {"allMatches": []}, "allAvailableSeasons": ["2025/2026"]},
        league_resp.data,
        entity_type="league",
    )
    assert "extra_match_ids" in league_diff["recovered"]
    assert league_diff["recovered"]["extra_seasons"] == ["2026/2027"]

    match_diff = reconcile_fotmob_pathways({"content": {}}, match_resp.data, entity_type="match")
    assert match_diff["discrepancies"] == ["match_missing_stats"]


def test_fotmob_discovery_source_and_fixture_first(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import fotmob_discovery
    from football.providers.base import ProviderFetchError

    fid = uuid4()
    sync = MagicMock()
    sync._record_response.return_value = uuid4()
    page = FotmobResponse(
        resource_url="https://www.fotmob.com/leagues/47",
        fetched_at=datetime(2026, 10, 10, tzinfo=UTC),
        sha256="a" * 64,
        raw=b"{}",
        data=league_page(47, [match(801)]),
    )
    client = MagicMock()
    client.league.side_effect = [page, ProviderFetchError("down")]
    src_counts = fotmob_discovery.discover_source_first(sync, client, ["47", "48"])
    assert src_counts["leagues_checked"] == 2
    assert src_counts["errors"] == 1
    assert src_counts["observations"] == 1

    monkeypatch.setattr(
        fotmob_discovery,
        "_candidates_for_fixture_first",
        lambda _conn, _limit: [
            (fid, datetime(2026, 10, 10, 14, 0, tzinfo=UTC), "47", "2026/2027"),
            (uuid4(), datetime(2026, 10, 10, 14, 0, tzinfo=UTC), "48", "2026/2027"),
            (uuid4(), datetime(2026, 10, 10, 14, 0, tzinfo=UTC), "49", "2026/2027"),
        ],
    )
    monkeypatch.setattr(fotmob_discovery, "record_history_check", lambda *_a, **_k: None)
    client2 = MagicMock()
    client2.league.side_effect = [
        page,
        FotmobResponse(
            resource_url="https://www.fotmob.com/leagues/48",
            fetched_at=datetime(2026, 10, 10, tzinfo=UTC),
            sha256="b" * 64,
            raw=b"{}",
            data=league_page(48, []),
        ),
        ProviderFetchError("404"),
    ]
    fix_counts = fotmob_discovery.discover_fixture_first(sync, client2, limit=3)
    assert fix_counts["checked"] == 3
    assert fix_counts["unavailable"] == 2
    assert fix_counts["errors"] == 1


def test_fotmob_details_recovery_backlog_and_coach_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import fotmob_details
    from football.providers.base import ProviderFetchError

    fid = uuid4()
    sync = MagicMock()
    monkeypatch.setattr(
        fotmob_details,
        "due_fotmob_details",
        lambda _conn, limit=50: [
            (fid, "43001", datetime(2026, 10, 10, tzinfo=UTC), "FINISHED", "1", "2"),
            (uuid4(), "43002", datetime(2026, 10, 10, tzinfo=UTC), "FINISHED", "3", "4"),
        ],
    )
    monkeypatch.setattr(
        fotmob_details,
        "enrich_fotmob_fixture",
        MagicMock(side_effect=[{"stored_families": 2}, ProviderFetchError("429")]),
    )
    rec = fotmob_details.recover_fotmob_details(sync, MagicMock(), limit=2)
    assert rec == {"checked": 2, "enriched": 1, "failed": 1, "resources_stored": 2}

    row = tuple([f"n{i}" for i in range(19)] + ["REVIEW_REQUIRED", "no exact canonical candidate"])
    sync.connection.execute.return_value.fetchall.return_value = [row, row, row]
    sync.reconcile_retained_observation.side_effect = [fid, None, RuntimeError("boom")]
    rem = fotmob_details.remediate_fotmob_backlog(sync, limit=3)
    assert rem == {"checked": 3, "resolved": 1, "still_held": 1, "errors": 1}

    sync.connection.execute.return_value.fetchone.side_effect = [(12, 3, 2), (1,), (4,)]
    audit = fotmob_details.audit_fotmob_coach_integrity(sync.connection)
    assert audit == {
        "total_observations": 12,
        "distinct_coaches": 3,
        "teams_with_coach": 2,
        "conflicting_team_kickoffs": 1,
        "unbackfilled_fotmob_lineups": 4,
    }


def test_fotmob_details_enrich_and_coach_backfill(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import fotmob_details

    fid = uuid4()
    sync = MagicMock()
    sync._record_response.return_value = uuid4()
    sync.connection.execute.return_value.fetchall.return_value = []
    client = MagicMock()
    client.match_details.return_value = FotmobResponse(
        resource_url="https://www.fotmob.com/api/matchDetails?matchId=43001",
        fetched_at=datetime(2026, 10, 10, tzinfo=UTC),
        sha256="c" * 64,
        raw=b"{}",
        data={
            "general": {"leagueId": 47, "parentLeagueSeason": "2026/2027", "leagueRoundName": "15"},
            "header": {"status": {"halfTimeScore": "1 - 0", "scoreStr": "2 - 0"}},
            "content": {
                "stats": {
                    "Periods": {
                        "All": {
                            "stats": [
                                {"stats": [{"key": "corners", "title": "Corners", "stats": [2, 3]}]}
                            ]
                        }
                    }
                },
                "matchFacts": {"events": {"events": [{"type": "Goal", "time": 12}]}},
                "playerStats": {"999": {"name": "Player A", "teamId": 10}},
                "lineup": {
                    "homeTeam": {"coach": {"id": 9101, "name": "Coach Home"}, "starters": []},
                    "awayTeam": {"coach": {"id": 9102, "name": "Coach Away"}, "starters": []},
                },
            },
        },
    )
    monkeypatch.setattr(fotmob_details, "normalize_events", lambda *_a, **_k: {"events": []})
    monkeypatch.setattr(fotmob_details, "normalize_statistics", lambda *_a, **_k: {"stats": []})
    monkeypatch.setattr(fotmob_details, "mapped_fotmob_players", lambda *_a, **_k: {"999": uuid4()})
    monkeypatch.setattr(fotmob_details, "persist_fotmob_coach_observations", lambda *_a, **_k: 2)
    res = fotmob_details.enrich_fotmob_fixture(
        sync,
        client,
        fid,
        "43001",
        datetime(2026, 10, 10, tzinfo=UTC),
        home_provider_team_id="1",
        away_provider_team_id="2",
    )
    assert res["stored_families"] >= 1

    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        (
            uuid4(),
            uuid4(),
            datetime(2026, 10, 10, tzinfo=UTC),
            {"homeTeam": {"coach": {"id": 9101, "name": "Coach Home"}}},
            datetime(2026, 10, 10, tzinfo=UTC),
            None,
            uuid4(),
            "d" * 64,
        )
    ]
    conn.execute.return_value.rowcount = 1
    bf = fotmob_details.backfill_fotmob_coach_observations(conn, limit=10)
    assert bf == {"checked": 1, "inserted": 1}


def test_cli_dispatches_fotmob_remediation_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    from football.product import cli

    seen: list[tuple[str, int]] = []

    def fake_runner(args: object) -> int:
        seen.append((str(getattr(args, "command", "")), int(getattr(args, "limit", 0))))
        return 0

    monkeypatch.setattr(cli, "_run_fotmob_remediation_command", fake_runner)
    for command in ("fotmob-enrich-backfill", "fotmob-backlog-remediate", "fotmob-coach-backfill"):
        rc = cli.main(["--database-url", "postgresql://example/db", command, "--limit", "5"])
        assert rc == 0
    assert seen == [
        ("fotmob-enrich-backfill", 5),
        ("fotmob-backlog-remediate", 5),
        ("fotmob-coach-backfill", 5),
    ]
