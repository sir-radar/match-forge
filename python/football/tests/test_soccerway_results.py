from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime

import pytest
from football.providers.base import HttpResponseV1
from football.providers.soccerway import (
    SoccerwayClient,
    SoccerwayIncomplete,
    SoccerwayResponse,
    normalize_soccerway_matches,
    payload_identifiers,
    response_competitions,
)
from football.providers.sources.soccerway import SoccerwaySource

HEADER = "SA÷1¬~ZA÷ENGLAND: Test League¬ZEE÷League01¬ZB÷198¬ZY÷England¬ZL÷/england/test/¬~"


def match(native: str, stage: str, extra: str = "", home: str = "Home", away: str = "Away") -> str:
    return (
        f"AA÷{native}¬AD÷1795273200¬AB÷3¬CR÷3¬AC÷{stage}¬AE÷{home}¬AF÷{away}"
        f"¬PX÷Hm{native}¬PY÷Aw{native}{extra}¬~"
    )


def response(feed: str) -> SoccerwayResponse:
    raw = feed.encode()
    return SoccerwayResponse("test", datetime(2026, 11, 22, tzinfo=UTC), "x", raw, "t", (feed,))


def test_stage_table_sets_status_and_explicit_score_basis() -> None:
    feed = HEADER + "".join(
        (
            match("Ft000001", "3", "¬AG÷2¬AH÷0¬AT÷2¬AU÷0¬BC÷2¬BD÷0"),
            match("Aet00001", "10", "¬AG÷0¬AH÷1¬AT÷0¬AU÷0¬REA÷0¬REB÷1"),
            # The current result carries the shootout winner's extra goal; the
            # played score is the result after extra time.
            match("Pen00001", "11", "¬AS÷1¬AZ÷0¬AG÷3¬AT÷1¬REA÷2¬RPA÷3¬AZ÷0¬AH÷2¬AU÷1¬REB÷2¬RPB÷1"),
            match("Pen00002", "11", "¬AG÷1¬AH÷2¬AT÷1¬AU÷1¬RPA÷3¬RPB÷4"),
            match("Post0001", "4"),
            match("Award001", "54", "¬AG÷0¬AH÷3¬AT÷0¬AU÷3"),
            match("Aband001", "37", "¬AG÷0¬AH÷1¬AT÷0¬AU÷1"),
            match("Wait0001", "42", "¬AG÷1¬AH÷1"),
        )
    )
    rows = {row.provider_match_id: row for row in normalize_soccerway_matches(response(feed))}
    facts = {
        native: (row.status, row.home_score, row.away_score, row.result_score_basis)
        for native, row in rows.items()
    }
    assert facts == {
        "Ft000001": ("FINISHED", 2, 0, "REGULATION_90"),
        "Aet00001": ("FINISHED", 0, 1, "EXTRA_TIME"),
        "Pen00001": ("FINISHED", 2, 2, "PENALTY_SHOOTOUT"),
        "Pen00002": ("FINISHED", 1, 1, "PENALTY_SHOOTOUT"),
        "Post0001": ("POSTPONED", None, None, "UNKNOWN"),
        # An award or abandonment is never reported as a played score.
        "Award001": ("AWARDED", None, None, "UNKNOWN"),
        "Aband001": ("ABANDONED", None, None, "UNKNOWN"),
    }
    assert rows["Ft000001"].provider_competition_id == "League01"
    assert rows["Ft000001"].kickoff_at == datetime.fromtimestamp(1795273200, UTC)


@pytest.mark.parametrize(
    ("stage", "extra", "reason"),
    [
        ("3", "¬AG÷2¬AH÷1¬AT÷2¬AU÷0", "contradicts"),
        ("10", "¬AG÷0¬AH÷1¬AT÷0¬AU÷0", "absent"),
        ("11", "¬AG÷3¬AH÷2¬AT÷2¬AU÷2¬REA÷2¬RPA÷5¬RPB÷3", "incomplete"),
        ("99", "", "verified stage table"),
    ],
)
def test_malformed_match_is_quarantined_without_losing_the_listing(
    stage: str, extra: str, reason: str
) -> None:
    feed = HEADER + match("Bad00001", stage, extra) + match("Good0001", "3", "¬AG÷1¬AH÷1¬AT÷1¬AU÷1")
    rejected: dict[str, str] = {}
    rows = normalize_soccerway_matches(response(feed), rejected)
    assert [row.provider_match_id for row in rows] == ["Good0001"]
    assert reason in rejected["Bad00001"]
    with pytest.raises(ValueError, match=reason):
        normalize_soccerway_matches(response(feed))


def test_same_side_ids_and_unheaded_matches_are_refused() -> None:
    same = HEADER + "AA÷Same0001¬AD÷1¬AB÷1¬AC÷1¬AE÷A¬AF÷B¬PX÷Team0001¬PY÷Team0001¬~"
    with pytest.raises(ValueError, match="distinct"):
        normalize_soccerway_matches(response(same))
    with pytest.raises(ValueError, match="header"):
        normalize_soccerway_matches(response("SA÷1¬~" + match("Nohead01", "1")))


def test_competition_headers_and_retained_identifiers() -> None:
    feed = HEADER + match("Ft000001", "3", "¬AG÷2¬AH÷0¬AT÷2¬AU÷0")
    competitions = response_competitions(response(feed))
    assert [(c.provider_competition_id, c.route) for c in competitions] == [
        ("League01", "england/test")
    ]
    assert payload_identifiers(feed.encode()) == {
        "competition": {"League01"},
        "team": {"HmFt000001", "AwFt000001"},
    }


def _page(rows: int, stated: int) -> bytes:
    environment = {
        "config": {
            "app": {
                "feed_sign": "Sign0001",
                "project": {"id": 2020},
                "project_type": {"id": 1},
                "feed_resolver": {"default_url": "https://global.flashscore.ninja"},
            }
        }
    }
    feed = HEADER + "".join(match(f"Pg{i:06d}", "3", "¬AG÷1¬AH÷0¬AT÷1¬AU÷0") for i in range(rows))
    return (
        "<script>window.environment = "
        + json.dumps(environment)
        + ";cjs.initialFeeds['results'] = {\n data: `"
        + feed
        + f"~`,\n allEventsCount: {stated},\n }};\n"
        + f"seasonId: 190,\ncjs.initialFeeds['fixtures'] = {{ data: `{HEADER}`, "
        + "allEventsCount: 999, };</script>"
    ).encode()


class Transport:
    def __init__(self, page: bytes) -> None:
        self.page = page
        self.urls: list[str] = []

    def get_response(self, url: str, *, timeout_seconds: float, max_bytes: int) -> HttpResponseV1:
        self.urls.append(url)
        return HttpResponseV1(self.page, 200, "text/html", None, None)

    def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
        raise AssertionError("metadata required")


def _client(page: bytes, pages: Mapping[str, list[int]]) -> tuple[SoccerwayClient, list[str]]:
    feeds: list[str] = []

    def feed(url: str, headers: Mapping[str, str]) -> HttpResponseV1:
        assert headers["x-fsign"] == "Sign0001"
        feeds.append(url)
        key = url.rsplit("/", 1)[1]
        body = HEADER + "".join(
            match(f"Pg{i:06d}", "3", "¬AG÷1¬AH÷0¬AT÷1¬AU÷0") for i in pages.get(key, [])
        )
        return HttpResponseV1(body.encode(), 200, "text/plain", None, None)

    source = SoccerwaySource(transport=Transport(page), feed_transport=feed)
    return SoccerwayClient(source, today=lambda: date(2026, 11, 22)), feeds


def test_complete_traversal_reads_pages_until_the_stated_count() -> None:
    client, feeds = _client(
        _page(100, 180),
        {
            "tr_1_198_League01_190_1_0_en_1": list(range(95, 160)),
            "tr_1_198_League01_190_2_0_en_1": list(range(150, 180)),
        },
    )
    responses = client.competition_results("england/test")
    assert len(responses) == 3 and len(feeds) == 2
    assert responses[0].resource_url == "https://www.soccerway.com/england/test/results/"
    ids = {row.provider_match_id for r in responses for row in normalize_soccerway_matches(r)}
    assert len(ids) == 180


def test_partial_traversal_is_never_complete() -> None:
    client, _ = _client(_page(100, 180), {"tr_1_198_League01_190_1_0_en_1": list(range(90, 120))})
    with pytest.raises(SoccerwayIncomplete, match="120 of 180"):
        client.competition_results("england/test")


def test_daily_listing_window_and_signed_feed_request() -> None:
    client, feeds = _client(_page(1, 1), {})
    assert client.requestable(date(2026, 11, 15)) and not client.requestable(date(2026, 11, 14))
    client.matches_by_date(date(2026, 11, 21))
    assert feeds == ["https://global.flashscore.ninja/2020/x/feed/f_1_-1_0_en_1"]
    with pytest.raises(ValueError, match="seven"):
        client.matches_by_date(date(2026, 11, 14))


class RoutedTransport(Transport):
    """The home page carries no feed header; results pages do (23 November 2026)."""

    def get_response(self, url: str, *, timeout_seconds: float, max_bytes: int) -> HttpResponseV1:
        self.urls.append(url)
        page = self.page if "/results/" in url else b"<script>window.cjs={};</script>"
        return HttpResponseV1(page, 200, "text/html", None, None)


def test_listing_signs_with_a_results_page_when_the_home_page_has_no_header() -> None:
    client, feeds = _client(_page(1, 1), {})
    transport = RoutedTransport(_page(1, 1))
    client._source._transport = transport
    client.matches_by_date(date(2026, 11, 22))
    assert transport.urls == [
        "https://www.soccerway.com/",
        "https://www.soccerway.com/england/premier-league/results/",
    ]
    assert feeds == ["https://global.flashscore.ninja/2020/x/feed/f_1_0_0_en_1"]
    client.matches_by_date(date(2026, 11, 21))
    assert len(transport.urls) == 2
