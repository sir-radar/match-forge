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
    embedded_soccerway_schedule,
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


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_public_catalog_only_returns_source_host_competition_route_candidates(scheme: str) -> None:
    page = f"""<urlset xmlns="{scheme}://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://www.soccerway.com/england/test-league/</loc></url>
        <url><loc>https://www.soccerway.com/england/test-league/results/</loc></url>
        <url><loc>https://other.example/england/other-league/</loc></url>
    </urlset>""".encode()
    source = SoccerwaySource(transport=Transport(page))
    response, routes = SoccerwayClient(source).competition_catalog()
    assert routes == {"england/test-league"}
    assert response.raw == page and response.feeds == ()
    assert response.resource_url == "https://www.soccerway.com/sitemap/core.xml"


def test_competition_schedule_pages_are_independent_of_results() -> None:
    upcoming = HEADER + match("Future01", "1")
    page = _page(1, 1).replace(
        f"`{HEADER}`, allEventsCount: 999".encode(),
        f"`{upcoming}`, allEventsCount: 3".encode(),
    )
    transport = Transport(page)
    pages = {
        "tf_1_198_League01_190_1_0_en_1": ["Future01", "Future02"],
        "tf_1_198_League01_190_2_0_en_1": ["Future03"],
    }
    calls: list[str] = []

    def feed(url: str, headers: Mapping[str, str]) -> HttpResponseV1:
        assert headers["x-fsign"] == "Sign0001"
        key = url.rsplit("/", 1)[-1]
        calls.append(key)
        return HttpResponseV1(
            (HEADER + "".join(match(native, "1") for native in pages[key])).encode(),
            200,
            "text/plain",
            None,
            None,
        )

    source = SoccerwaySource(transport=transport, feed_transport=feed)
    client = SoccerwayClient(source)
    responses = client.competition_fixtures("england/test")
    assert transport.urls == ["https://www.soccerway.com/england/test/fixtures/"]
    assert calls == list(pages)
    rows = [row for response in responses for row in normalize_soccerway_matches(response)]
    assert {row.provider_match_id for row in rows} == {"Future01", "Future02", "Future03"}
    assert {row.status for row in rows} == {"SCHEDULED"}


@pytest.mark.parametrize("expected,complete", [(1, True), (3, False)])
def test_schedule_reads_retained_results_page(expected: int, complete: bool) -> None:
    upcoming = HEADER + match("Future01", "1")
    page = _page(1, 1).replace(
        f"`{HEADER}`, allEventsCount: 999".encode(),
        f"`{upcoming}`, allEventsCount: {expected}".encode(),
    )
    transport = Transport(page)
    client = SoccerwayClient(SoccerwaySource(transport=transport))
    response = client.competition_results("england/test")[0]
    assert embedded_soccerway_schedule(response.raw) == (upcoming, complete)

    assert transport.urls == ["https://www.soccerway.com/england/test/results/"]


def test_daily_listing_window_and_signed_feed_request() -> None:
    client, feeds = _client(_page(1, 1), {})
    assert client.requestable(date(2026, 11, 15)) and not client.requestable(date(2026, 11, 14))
    client.matches_by_date(date(2026, 11, 21))
    assert feeds == ["https://global.flashscore.ninja/2020/x/feed/f_1_-1_0_en_1"]
    with pytest.raises(ValueError, match="seven"):
        client.matches_by_date(date(2026, 11, 14))


def test_upcoming_daily_listing_window_uses_the_public_positive_offsets() -> None:
    client, feeds = _client(_page(1, 1), {"f_1_1_0_en_1": [4]})
    assert client.requestable(date(2026, 11, 23))
    assert client.requestable(date(2026, 11, 29))
    assert not client.requestable(date(2026, 11, 30))
    response = client.matches_by_date(date(2026, 11, 23))
    assert [row.provider_match_id for row in normalize_soccerway_matches(response)] == ["Pg000004"]
    assert feeds == ["https://global.flashscore.ninja/2020/x/feed/f_1_1_0_en_1"]
    with pytest.raises(ValueError, match="seven"):
        client.matches_by_date(date(2026, 11, 30))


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


def _live_listing() -> SoccerwayResponse:
    return response(
        HEADER
        + "AA÷Live0001¬AD÷1795273200¬AB÷2¬CR÷2¬AC÷12¬AE÷Home¬AF÷Away¬PX÷HmL1¬PY÷AwL1"
        + "¬AG÷0¬AH÷0¬AT÷0¬AU÷0¬~"
    )


def _changes(row: str) -> SoccerwayResponse:
    return response("SA÷1¬~" + row + "¬~")


@pytest.mark.parametrize(
    "invalid_row",
    ["AA÷Live0001¬AG÷2¬AG÷3¬AR÷1795274100", "AA÷Live0001¬AG÷2¬AR÷invalid"],
)
def test_invalid_second_delta_does_not_consume_the_first(invalid_row: str) -> None:
    from football.providers.soccerway import apply_live_changes, listing_matches

    matches = listing_matches(_live_listing())
    valid = "AA÷Live0001¬AG÷1¬AT÷1¬AR÷1795274000"
    with pytest.raises(ValueError):
        apply_live_changes(matches, _changes(f"{valid}¬~{invalid_row}"))

    assert matches["Live0001"].updated_at is None
    assert matches["Live0001"].cells["AG"] == "0"
    assert apply_live_changes(matches, _changes(valid))["Live0001"]["AG"] == "1"


def test_live_changes_merge_into_the_listed_match_in_source_order() -> None:
    from football.providers.soccerway import (
        apply_live_changes,
        listing_matches,
        live_observation,
    )

    matches = listing_matches(_live_listing())
    listed = live_observation(matches["Live0001"], datetime(2026, 11, 22, tzinfo=UTC), None)
    assert listed is not None
    assert (listed.status, listed.home_score, listed.away_score) == ("LIVE", 0, 0)
    assert listed.source_updated_at is None
    # Home scores: the change names only the facts that changed.
    changed = apply_live_changes(matches, _changes("AA÷Live0001¬AG÷1¬AT÷1¬AR÷1795274000"))
    row = live_observation(
        matches["Live0001"], datetime(2026, 11, 22, tzinfo=UTC), changed["Live0001"]
    )
    assert row is not None and (row.home_score, row.away_score) == (1, 0)
    assert row.source_updated_at == datetime.fromtimestamp(1795274000, UTC)
    # An older change arriving later is ignored.
    assert apply_live_changes(matches, _changes("AA÷Live0001¬AG÷0¬AR÷1795273999")) == {}
    # Half time keeps the score.
    changed = apply_live_changes(matches, _changes("AA÷Live0001¬AC÷38¬AR÷1795274100"))
    row = live_observation(
        matches["Live0001"], datetime(2026, 11, 22, tzinfo=UTC), changed["Live0001"]
    )
    assert row is not None and (row.status, row.home_score) == ("HALF_TIME", 1)


def test_same_clock_complete_live_goal_advances_without_replaying_old_score() -> None:
    from football.providers.soccerway import apply_live_changes, listing_matches, live_observation

    matches = listing_matches(_live_listing())
    stamp = "AR÷1795274000"
    initial = f"AA÷Live0001¬AC÷12¬{stamp}¬AG÷0¬AH÷0¬AT÷0¬AU÷0"
    assert apply_live_changes(matches, _changes(initial))
    assert not apply_live_changes(matches, _changes(f"AA÷Live0001¬{stamp}¬AG÷1¬AT÷1"))
    assert not apply_live_changes(matches, _changes(f"AA÷Live0001¬{stamp}¬AG÷1¬AH÷0¬AT÷2¬AU÷0"))
    row = f"AA÷Live0001¬AC÷12¬{stamp}¬AG÷1¬AH÷0¬AT÷1¬AU÷0"
    changed = apply_live_changes(matches, _changes(row))
    assert "Live0001" in changed
    observed = live_observation(matches["Live0001"], response(row).fetched_at, changed["Live0001"])
    assert observed is not None and (observed.home_score, observed.away_score) == (1, 0)
    assert observed.source_updated_at == datetime.fromtimestamp(1795274000, UTC)
    assert not apply_live_changes(matches, _changes(initial))
    assert not apply_live_changes(matches, _changes(row))


def test_a_final_waits_for_the_change_that_states_its_score() -> None:
    from football.providers.soccerway import (
        apply_live_changes,
        listing_matches,
        live_observation,
    )

    matches = listing_matches(_live_listing())
    at = datetime(2026, 11, 22, tzinfo=UTC)
    # The source sends the full-time stage first and the score seconds later.
    changed = apply_live_changes(matches, _changes("AA÷Live0001¬AB÷3¬AC÷3¬AR÷1795280000"))
    assert live_observation(matches["Live0001"], at, changed["Live0001"]) is None
    changed = apply_live_changes(
        matches, _changes("AA÷Live0001¬AB÷3¬AC÷3¬AG÷0¬AH÷0¬AT÷0¬AU÷0¬AR÷1795280006")
    )
    final = live_observation(matches["Live0001"], at, changed["Live0001"])
    assert final is not None
    assert (final.status, final.home_score, final.away_score, final.result_score_basis) == (
        "FINISHED",
        0,
        0,
        "REGULATION_90",
    )


def test_a_split_final_accepts_a_complete_score_at_the_same_source_clock() -> None:
    from football.providers.soccerway import apply_live_changes, listing_matches, live_observation

    at = datetime(2026, 11, 22, tzinfo=UTC)
    matches = listing_matches(_live_listing())
    stage_only = _changes("AA÷Live0001¬AC÷3¬AR÷1795280000")
    delta = apply_live_changes(matches, stage_only)["Live0001"]
    assert live_observation(matches["Live0001"], at, delta) is None
    assert not apply_live_changes(matches, _changes("AA÷Live0001¬AT÷2¬AR÷1795280000"))
    assert not apply_live_changes(matches, _changes("AA÷Live0001¬PX÷wrong¬AT÷2¬AU÷1¬AR÷1795280000"))
    assert not apply_live_changes(matches, _changes("AA÷Live0001¬AT÷2¬AU÷1¬AR÷1795280000"))
    score = _changes("AA÷Live0001¬AG÷2¬AH÷1¬AT÷2¬AU÷1¬AR÷1795280000")
    delta = apply_live_changes(matches, score)["Live0001"]
    observed = live_observation(matches["Live0001"], at, delta)
    assert observed is not None
    assert (observed.status, observed.home_score, observed.away_score) == ("FINISHED", 2, 1)
    assert not apply_live_changes(matches, _changes("AA÷Live0001¬AT÷3¬AU÷1¬AR÷1795280000"))


def test_live_change_feed_is_an_allowed_signed_family() -> None:
    client, feeds = _client(_page(1, 1), {})
    client.matches_by_date(date(2026, 11, 22))
    client.live_changes()
    assert feeds[-1] == "https://global.flashscore.ninja/2020/x/feed/r_1_1"


def test_dated_listing_bounds_do_not_limit_archive_rows() -> None:
    from football.providers.soccerway import listing_matches

    requested = date(2026, 11, 25)
    epoch = int(datetime(2026, 11, 25, tzinfo=UTC).timestamp())
    feed = response(
        HEADER
        + match("TooEarly", "1").replace("1795273200", str(epoch - 2 * 86400))
        + match("Before01", "1").replace("1795273200", str(epoch - 1))
        + match("InScope1", "1").replace("1795273200", str(epoch))
        + match("After001", "1").replace("1795273200", str(epoch + 86400))
        + match("TooLate1", "1").replace("1795273200", str(epoch + 2 * 86400))
    )
    rejected: dict[str, str] = {}
    assert {r.provider_match_id for r in normalize_soccerway_matches(feed, rejected)} == {
        "TooEarly",
        "Before01",
        "InScope1",
        "After001",
        "TooLate1",
    }
    assert [
        r.provider_match_id
        for r in normalize_soccerway_matches(feed, rejected, requested_day=requested)
    ] == ["Before01", "InScope1", "After001"]
    assert set(rejected) == {"TooEarly", "TooLate1"}
    assert set(listing_matches(feed, requested_day=requested)) == {
        "Before01",
        "InScope1",
        "After001",
    }
