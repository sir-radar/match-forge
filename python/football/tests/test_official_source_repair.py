"""Repair guidance and automatic repair derived from inspected official-source pages.

Pages are synthetic and layout-faithful; no publisher bytes are copied here.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from football.contracts.observations_v2 import FixtureObservationV2, ResultObservationV2
from football.product import official_source_repair as repair
from football.product.external_source_http import Page
from football.product.official_sources import ADAPTERS, ParseOptions
from football.providers.normalization.common import NormalizationResult


def _page(url: str, raw: bytes, content_type: str = "text/html") -> Page:
    return Page(url, content_type, raw.decode(), len(raw), 1, raw)


RESULTS = (
    b"<table><tr><th>Date</th><th>Home Team</th><th>Score</th><th>Away Team</th></tr>"
    b"<tr><td>01/08/2030</td><td>Alpha</td><td>2-1</td><td>Beta</td></tr></table>"
)


def test_a_results_table_gets_a_suggested_mapping() -> None:
    tables = repair.tables_summary(_page("https://fa.org/results/", RESULTS))
    assert tables[0]["kind"] == "RESULTS"
    assert tables[0]["sample_rows"] == [["01/08/2030", "Alpha", "2-1", "Beta"]]
    assert tables[0]["suggested_mapping"] == {
        "version": 1,
        "columns": {"date": "Date", "home": "Home Team", "away": "Away Team", "score": "Score"},
        "date_formats": ["%d/%m/%Y"],
        "table_index": 0,
    }
    task = repair.development_task(
        _page("https://fa.org/results/", RESULTS), tables, [], "a" * 64, False
    )
    assert task["title"] == "Declare the results-table mapping"


def test_link_candidates_respect_gender_domain_and_name() -> None:
    raw = (
        b"<a href='/category/womens-national-league/'>Womens National League</a>"
        b"<a href='https://fa.org/national-league-results/'>National League results</a>"
        b"<a href='https://other.org/womens-national-league/'>Elsewhere</a>"
        b"<a href='/womens-national-league-fixtures/'>WNL fixtures</a>"
        b"<a href='/about/'>About</a>"
    )
    page = _page("https://fa.org/category/bpl/", raw)
    women = repair.link_candidates(page, {"name": "Women's National League", "gender": "WOMEN"})
    assert [item["url"] for item in women] == [
        "https://fa.org/womens-national-league-fixtures/",
        "https://fa.org/category/womens-national-league/",
    ]
    assert women[0]["role"] == "FIXTURE_SCHEDULE"
    men = repair.link_candidates(page, {"name": "National League", "gender": "MEN"})
    assert [item["url"] for item in men] == ["https://fa.org/national-league-results/"]


def test_a_news_page_gets_a_specific_task_with_candidates() -> None:
    page = _page("https://fa.org/news/", b"<p>News</p>")
    candidates = [{"url": "https://fa.org/wnl/"}]
    task = repair.development_task(page, repair.tables_summary(page), candidates, "b" * 64, False)
    assert "announcement" in task["body"] and "https://fa.org/wnl/" in task["body"]
    assert repair.tables_summary(_page("https://fa.org/x.json", b"{}", "application/json")) == []


# A Danish association results page: weekday-prefixed dates, a section row and a
# hidden summary cell after the mapped columns.
RESULTS_HTML = """<html><body>
<table><tr><th>Pos</th><th>Hold</th><th>K</th><th>Point</th></tr>
<tr><td>1</td><td>Alfa IF</td><td>3</td><td>9</td></tr></table>
<table>
<tr><th></th><th>Kampnr</th><th>Dato</th><th>Tid</th><th>Hjemme</th><th>Ude</th><th>Resultat</th></tr>
<tr><td>Runde 2</td></tr>
<tr><td></td><td>101</td><td>ons. 09-09 2030</td><td>17:00</td><td>Alfa IF</td><td>Beta BK</td>
    <td>0 - 7</td><td>09. sep. Alfa IF 0 Beta BK 7</td></tr>
<tr><td></td><td>102</td><td>tor. 10-09 2030</td><td>18:00</td><td>Gamma FC</td><td>Delta</td>
    <td>2 - 2</td><td>10. sep. Gamma FC 2 Delta 2</td></tr>
<tr><td></td><td>103</td><td>lør. 20-02 2031</td><td>15:00</td><td>Delta</td><td>Alfa IF</td>
    <td></td><td>20. feb. Delta Alfa IF</td></tr>
</table></body></html>""".encode()


def _parse(code: str, raw: bytes, settings: object = None) -> NormalizationResult:
    return ADAPTERS[code].parse(
        raw,
        publisher="example",
        competition=None,
        season=None,
        kickoff_timezone=None,
        options=ParseOptions(settings, "https://example.org/x", "REGULATION_90"),  # type: ignore[arg-type]
    )


def _of[T](result: NormalizationResult, kind: type[T]) -> list[T]:
    return [item for item in result.observations if isinstance(item, kind)]


def test_results_table_mapping_is_inferred_from_headers_and_dates() -> None:
    [settings] = repair.infer_table_settings(RESULTS_HTML, pdf=False)
    assert settings == {
        "version": 1,
        "columns": {
            "match_id": "Kampnr",
            "date": "Dato",
            "time": "Tid",
            "home": "Hjemme",
            "away": "Ude",
            "score": "Resultat",
        },
        "date_formats": ["%d-%m %Y"],
        "table_index": 1,
    }
    result = _parse("HTML_RESULTS_TABLE", RESULTS_HTML, settings)
    fixtures = _of(result, FixtureObservationV2)
    assert [(item.kickoff_at.date().isoformat(), item.status) for item in fixtures] == [
        ("2030-09-09", "FINISHED"),
        ("2030-09-10", "FINISHED"),
        ("2031-02-20", "SCHEDULED"),
    ]
    assert [(r.home_goals, r.away_goals) for r in _of(result, ResultObservationV2)] == [
        (0, 7),
        (2, 2),
    ]


def test_ambiguous_or_standings_tables_get_no_mapping() -> None:
    # Every day is 12 or less: day/month and month/day read the cells differently.
    ambiguous = (
        b"<table><tr><th>Date</th><th>Home</th><th>Away</th><th>Score</th></tr>"
        b"<tr><td>03/04/2030</td><td>A1</td><td>B1</td><td>1-0</td></tr>"
        b"<tr><td>05/06/2030</td><td>B1</td><td>A1</td><td>1-1</td></tr></table>"
    )
    assert repair.infer_table_settings(ambiguous, pdf=False) == []
    standings = b"<table><tr><th>Team</th><th>P</th><th>W</th><th>Pts</th></tr></table>"
    assert repair.infer_table_settings(standings, pdf=False) == []


def _ld(event: dict[str, object]) -> bytes:
    return b'<html><script type="application/ld+json">' + json.dumps(event).encode() + b"</script>"


def test_structured_events_keep_exact_offsets_and_only_finished_scores() -> None:
    page = _ld(
        {
            "@context": "https://schema.org",
            "@type": "SportsEvent",
            "url": "https://example.org/m/1",
            "startDate": "2030-11-20T19:30:00+0000",
            "homeTeam": {"@type": "SportsTeam", "name": "Alpha FC"},
            "awayTeam": {"@type": "SportsTeam", "name": "Beta FC"},
            "eventStatus": "https://schema.org/EventScheduled",
        }
    )
    result = _parse("STRUCTURED_MATCH_DATA", page)
    [fixture] = _of(result, FixtureObservationV2)
    assert fixture.kickoff_precision == "EXACT"
    assert fixture.kickoff_at == datetime(2030, 11, 20, 19, 30, tzinfo=UTC)
    assert _of(result, ResultObservationV2) == []

    feed = json.dumps(
        {
            "kit": {"home": "#ffffff", "away": "#000000"},
            "matches": [
                {
                    "id": 1,
                    "date": "2030-08-01",
                    "homeTeam": "Alpha",
                    "awayTeam": "Beta",
                    "status": "FINISHED",
                    "score": {"fullTime": {"home": 2, "away": 1}},
                },
                {
                    "id": 2,
                    "date": "2030-08-02",
                    "homeTeam": "Gamma",
                    "awayTeam": "Delta",
                    "status": "IN_PLAY",
                    "homeScore": 1,
                    "awayScore": 0,
                },
                {
                    "id": 3,
                    "date": "2030-08-03",
                    "homeTeam": "Beta",
                    "awayTeam": "Alpha",
                    "status": "POSTPONED",
                },
            ],
        }
    ).encode()
    result = _parse("STRUCTURED_MATCH_DATA", feed)
    assert sorted(item.status for item in _of(result, FixtureObservationV2)) == [
        "FINISHED",
        "POSTPONED",
        "SCHEDULED",
    ]
    [final] = _of(result, ResultObservationV2)
    assert (final.home_goals, final.away_goals) == (2, 1)


def test_structured_administrative_score_is_not_a_played_final() -> None:
    for status in ("AWARDED", "Forfeit", "forfeited"):
        feed = json.dumps(
            {
                "id": 1,
                "date": "2030-08-01",
                "homeTeam": "Alpha",
                "awayTeam": "Beta",
                "status": status,
                "isFinished": True,
                "homeScore": 3,
                "awayScore": 0,
            }
        ).encode()
        result = _parse("STRUCTURED_MATCH_DATA", feed)

        [fixture] = _of(result, FixtureObservationV2)
        assert fixture.status == "AWARDED", status
        assert _of(result, ResultObservationV2) == []


def test_structured_efl_single_match_keeps_native_fixture_and_regulation_score() -> None:
    packet = {
        "matchID": "g1234",
        "matchType": "Regular",
        "published": 1,
        "competitionID": 11,
        "seasonID": 2030,
        "kickOffUTC": "2030-11-20T15:00:00.000Z",
        "period": "FullTime",
        "homeTeamID": "t1",
        "awayTeamID": "t2",
        "teamData": [
            {"side": "Away", "teamID": "t2", "teamName": "Beta FC", "score": "1"},
            {"side": "Home", "teamID": "t1", "teamName": "Alpha FC", "score": "0"},
        ],
    }
    adapter = ADAPTERS["STRUCTURED_MATCH_DATA"]
    raw = json.dumps({"success": True, "body": packet}).encode()
    options = ParseOptions(score_basis="REGULATION_90")
    result = adapter.parse(
        raw, publisher="efl", competition="11", season="2030/31", options=options
    )
    [fixture] = _of(result, FixtureObservationV2)
    [final] = _of(result, ResultObservationV2)
    assert (fixture.fixture.provider_native_id, fixture.kickoff_precision) == ("g1234", "EXACT")
    assert fixture.kickoff_at == datetime(2030, 11, 20, 15, tzinfo=UTC)
    assert (final.home_goals, final.away_goals, final.score_basis) == (0, 1, "REGULATION_90")
    for competition, season in (("10", "2030/31"), ("11", "2029/30")):
        wrong_scope = adapter.parse(
            raw,
            publisher="efl",
            competition=competition,
            season=season,
            options=options,
        )
        assert _of(wrong_scope, FixtureObservationV2) == []

    for update in ({"homeTeamID": "t2"}, {"published": 0}, {"matchType": "Cup"}):
        changed = json.dumps({"success": True, "body": packet | update}).encode()
        refused = adapter.parse(
            changed,
            publisher="efl",
            competition="11",
            season="2030/31",
            options=options,
        )
        assert _of(refused, FixtureObservationV2) == []


def test_structured_final_with_conflicting_score_fields_keeps_only_the_fixture() -> None:
    feed = json.dumps(
        [
            {
                "id": match_id,
                "date": "2030-08-01",
                "homeTeam": home,
                "awayTeam": "Beta",
                "status": "FINISHED",
                "score": {
                    "regular": {"home": 3, "away": 0},
                    "total": {"home": 3, "away": total_away},
                },
            }
            for match_id, home, total_away in [(1, "Alpha", 1), (2, "Gamma", 0)]
        ]
    ).encode()

    result = _parse("STRUCTURED_MATCH_DATA", feed)

    assert [f.fixture.provider_native_id for f in _of(result, FixtureObservationV2)] == ["1", "2"]
    [final] = _of(result, ResultObservationV2)
    assert final.fixture.provider_native_id == "2"
    assert (final.home_goals, final.away_goals) == (3, 0)
    [finding] = result.findings
    assert finding.rule_code == "MF_NORM_OFFICIAL_SCORE_CONFLICT"
    assert finding.field_path == "match:1/score"


def test_followed_links_rank_fixture_lists_and_reject_other_genders_and_hosts() -> None:
    scope = {"name": "Example Premier League", "scope_code": "premier", "gender": "MEN"}
    page = b"""<html>
      <a href="/news/2030/preview-of-matchday-3">Preview</a>
      <a href="/premier-league/fixtures-results">Fixtures &amp; results</a>
      <a href="/womens-league/fixtures">Women's fixtures</a>
      <a href="https://other.example.com/fixtures">Elsewhere</a>
      <a href="/shop">Shop</a>
      <script>fetch("https://api.example.org/v1/schedule?season=2030")</script>
    </html>"""
    links = repair.follow_links(scope, "https://example.org/", page, "example.org", 6)
    assert [link.url for link in links] == [
        "https://example.org/premier-league/fixtures-results",
        "https://api.example.org/v1/schedule?season=2030",
    ]


def test_competition_gender_and_age_must_agree_with_the_scope() -> None:
    women = {"name": "Women's National League", "gender": "WOMEN", "age_category": "SENIOR"}
    men = {"name": "Premier League", "gender": "MEN", "age_category": "SENIOR"}
    under20 = {"name": "Paraense Under-20", "gender": "MEN", "age_category": "U20"}
    assert repair.compatible(women, "Frauen Bundesliga")
    assert repair.compatible(women, "Liga F")
    assert not repair.compatible(women, "Bundesliga")
    assert not repair.compatible(men, "FA WSL")
    assert not repair.compatible(men, "Primera División U19")
    assert repair.compatible(under20, "Campeonato Paraense U20")
    assert not repair.compatible(under20, "Campeonato Paraense")
    # Links are only penalised when they name another group explicitly.
    assert repair.conflicts(men, "/a-league-women/fixtures")
    assert not repair.conflicts(under20, "/paraense/tabela")


def test_team_keys_ignore_club_affixes() -> None:
    assert repair.same_team(repair.team_key("FC Midtjylland"), repair.team_key("Midtjylland"))
    assert not repair.same_team(repair.team_key("Real Madrid"), repair.team_key("Atlético Madrid"))


def test_unchanged_failures_back_off_to_a_week() -> None:
    now = datetime(2030, 1, 1, tzinfo=UTC)
    assert repair.next_attempt(1, now) - now == timedelta(hours=6)
    assert repair.next_attempt(3, now) - now == timedelta(hours=24)
    assert repair.next_attempt(20, now) - now == timedelta(days=7)
    assert len(repair.engine_digest()) == 64


def test_competition_division_must_agree_with_the_scope() -> None:
    second = {"name": "2. Bundesliga", "scope_code": "second_bundesliga", "gender": "MEN"}
    top = {"name": "Bundesliga", "scope_code": "bundesliga", "gender": "MEN"}
    segunda = {"name": "LaLiga Hypermotion", "scope_code": "segunda", "gender": "MEN"}
    assert repair.compatible(second, "2. Bundesliga")
    assert not repair.compatible(second, "Bundesliga")
    assert not repair.compatible(top, "2. Bundesliga")
    assert repair.compatible(top, "Bundesliga")
    assert not repair.compatible(segunda, "La Liga")
    assert repair.compatible(segunda, "Segunda División")


def test_scheduler_hashes_the_same_engine_files() -> None:
    import re
    from pathlib import Path

    schedule = Path(repair.__file__).resolve().parents[5] / (
        "go/api/internal/app/official_source_schedule.go"
    )
    block = re.search(
        r"officialRepairEngineFiles = \[\]string\{(.*?)\}", schedule.read_text(), re.S
    )
    assert block is not None
    assert tuple(re.findall(r'"([^"]+)"', block[1])) == repair._ENGINE_FILES


def test_captured_api_calls_widen_to_a_season_window() -> None:
    from datetime import date

    url = "https://api.example.org/v2/matches?from=2026-11-22%2000:00:00Z&to=2026-11-22&page.size=20&competitionID=10"
    widened = repair.widen(url, date(2026, 11, 22))
    assert widened is not None
    assert "from=2026-03-27+00%3A00%3A00Z" in widened or "from=2026-03-27+00:00:00Z" in widened
    assert (
        "to=2027-07-20" in widened and "page.size=200" in widened and "competitionID=10" in widened
    )
    assert (
        repair.widen("https://api.example.org/v2/matches?competition=1", date(2026, 11, 22)) is None
    )


def test_competition_names_must_share_a_distinctive_word() -> None:
    europa = {"name": "UEFA Europa League", "publisher_code": "uefa", "gender": "MEN"}
    catalogue = {"name": "APF competition catalogue", "publisher_code": "apf", "gender": "MEN"}
    laliga = {"name": "LaLiga EA Sports", "publisher_code": "laliga", "gender": "MEN"}
    assert not repair.compatible(europa, "UEFA Nations League")
    assert repair.compatible(europa, "UEFA Europa League")
    assert repair.compatible(catalogue, "Division Profesional - Clausura")
    assert repair.compatible(laliga, "La Liga")


def test_known_api_families_are_built_from_the_page_and_recentred() -> None:
    from datetime import date

    page = (
        b"var base = 'https://match.uefa.com/'; competitionId = '14'; {&quot;seasonYear&quot;:2027}"
    )
    [endpoint] = repair.family_endpoints(page, date(2026, 11, 22))
    assert "competitionId=14&seasonYear=2027&fromDate=2026-11-01&toDate=2026-12-13" in endpoint
    moved = repair.recenter(endpoint, date(2027, 2, 1))
    assert "fromDate=2027-01-11&toDate=2027-02-22" in moved
    assert repair.family_endpoints(b"competitionId = '14'", date(2026, 11, 22)) == []


def test_mapping_thresholds_are_documented_constants() -> None:
    # Fixture identity: at least 3 identical fixtures and half the comparable ones,
    # or 15 identical fixtures; never when another competition is close or mixed in.
    assert (repair.MIN_FIXTURE_MATCHES, repair.MIN_FIXTURE_SHARE, repair.STRONG_MATCHES) == (
        3,
        0.5,
        15,
    )
    assert (repair.AMBIGUOUS_SHARE, repair.MIXED_SHARE) == (0.8, 0.2)


def test_an_api_family_states_its_score_basis() -> None:
    basis = repair.family_basis("https://match.uefa.com/v5/matches?competitionId=1")
    assert basis is not None and basis[0] == "REGULATION_90"
    assert repair.family_basis("https://api.example.org/v1/matches") is None


def test_team_directories_come_from_json_names_and_script_switches() -> None:
    script = (
        b'function t(e){switch(e){case"aaaa1111bbbb":case"cccc2222dddd":'
        b'return"central-coast-mariners";case"eeee3333ffff":return"macarthur-fc"}}'
    )
    feed = json.dumps(
        {"currentRoundMatches": [{"homeTeam": {"id": "eeee3333ffff", "name": "Macarthur"}}]}
    ).encode()
    directory = repair.team_directory_from([script, feed])
    assert directory == {
        "aaaa1111bbbb": "central coast mariners",
        "cccc2222dddd": "central coast mariners",
        "eeee3333ffff": "Macarthur",
    }


def test_records_naming_teams_by_id_read_through_the_stored_directory() -> None:
    feed = json.dumps(
        {
            "matches": [
                {
                    "id": "m1",
                    "kickoff": "2030-11-01T04:00:00.000Z",
                    "home": {"id": "aaaa1111bbbb"},
                    "away": {"id": "eeee3333ffff"},
                    "status": "played",
                    "score": {"fullTime": {"home": 1, "away": 1}},
                }
            ]
        }
    ).encode()
    assert _of(_parse("STRUCTURED_MATCH_DATA", feed), FixtureObservationV2) == []
    settings = {
        "version": 1,
        "team_names": {"aaaa1111bbbb": "Central Coast", "eeee3333ffff": "Macarthur"},
    }
    result = _parse("STRUCTURED_MATCH_DATA", feed, settings)
    assert [(r.home_goals, r.away_goals) for r in _of(result, ResultObservationV2)] == [(1, 1)]


def test_acronyms_and_provider_aliases_name_one_competition() -> None:
    assert repair.names_agree("MLS", "Major League Soccer")
    assert repair.names_agree("Major League Soccer", "MLS")
    assert not repair.names_agree("UEFA Europa League", "UEFA Nations League")


def test_date_windows_are_read_and_rewritten_with_their_time_suffix() -> None:
    efl = (
        "https://multi-club-matches.example/v2/matches/?from=2026-03-27"
        "&to=2027-07-20+23:59:59Z&page.size=200&competitionID=10"
    )
    assert repair.date_window(efl) == (date(2026, 3, 27), date(2027, 7, 20))
    assert repair.page_size(efl) == 200
    narrowed = repair.rewindow(efl, date(2026, 11, 1), date(2026, 11, 30))
    assert "from=2026-11-01&to=2026-11-30+23:59:59Z&page.size=200" in narrowed
    mls = "https://stats.example/matches?match_date[gte]=2026-11-21&match_date[lte]=2026-12-04"
    assert repair.date_window(mls) == (date(2026, 11, 21), date(2026, 12, 4))
    assert repair.page_size(mls) is None
    season = "https://api.example/matches?competition=8&season=2026&_limit=200"
    assert repair.date_window(season) is None
    assert repair.rewindow(season, date(2026, 1, 1), date(2026, 1, 31)) == season


def test_resource_identity_ignores_window_season_and_page_size() -> None:
    league = (
        "https://multi-club-matches.example/v2/matches/?from=2026-03-27"
        "&to=2027-07-20+23:59:59Z&page.size=200&competitionID=10"
    )
    trophy = (
        "https://multi-club-matches.example/v2/matches?from=2026-11-01+00:00:00Z"
        "&to=2026-11-30+23:59:59Z&competitionID=10&seasonID=2026&page.size=100"
    )
    cup = league.replace("competitionID=10", "competitionID=12")
    assert repair.resource_identity(league) == repair.resource_identity(trophy)
    assert repair.resource_identity(league) != repair.resource_identity(cup)


def _feed(pages: dict[str, object]) -> tuple[Callable[[str], Page], list[str]]:
    from urllib.parse import parse_qsl, urlsplit

    asked: list[str] = []

    def read(url: str) -> Page:
        asked.append(url)
        query = dict(parse_qsl(urlsplit(url).query))
        key = next((k for k in ("_next", "page_token", "round") if k in query), "")
        body = json.dumps(pages[f"{key}={query[key]}" if key else ""]).encode()
        return Page(url, "application/json", "", len(body), 1, body)

    return read, asked


def _match(week: int, home: str) -> dict[str, object]:
    return {"week": week, "home": {"name": home}, "away": {"name": "Away"}}


def test_feeds_follow_their_pagination_cursor_to_the_last_page() -> None:
    from football.product.official_sources import _read_feed

    read, asked = _feed(
        {
            "": {"data": [_match(1, "A")], "pagination": {"_next": "c2"}},
            "_next=c2": {"data": [_match(2, "B")], "pagination": {"_next": "c3"}},
            "_next=c3": {"data": [_match(3, "C")], "pagination": {"_next": None}},
        }
    )
    page, complete = _read_feed(
        read, "https://api.example.org/v2/matches?season=2026&_limit=200", lambda: None
    )
    assert complete and len(asked) == 3
    assert [item["data"][0]["week"] for item in json.loads(page.raw)] == [1, 2, 3]
    assert page.url == asked[0] and page.requests == 3


def test_a_week_pinned_feed_reads_the_season_when_the_open_query_does() -> None:
    from football.product.official_sources import _read_feed

    read, asked = _feed(
        {
            "": {"data": [_match(1, "A"), _match(2, "B")], "meta": {"page_token": "t2"}},
            "page_token=t2": {"data": [_match(3, "C")], "meta": {"page_token": None}},
        }
    )
    url = "https://api.example.org/v1/matches?season_id=s&week=15&per_page=100"
    page, complete = _read_feed(read, url, lambda: None)
    assert complete and all("week=" not in item for item in asked)
    assert repair.round_values(json.loads(page.raw)) == {1, 2, 3}


def test_a_round_pinned_feed_is_swept_until_a_round_has_no_matches() -> None:
    from football.product.official_sources import _read_feed

    read, asked = _feed(
        {
            "": [_match(1, "A")],
            "round=1": [_match(1, "A")],
            "round=2": [_match(2, "B")],
            "round=3": [],
        }
    )
    page, complete = _read_feed(
        read, "https://api.example.org/matches?season=1&round=12", lambda: None
    )
    assert complete and asked[-1].endswith("round=3")
    assert repair.round_values(json.loads(page.raw)) == {1, 2}


def test_a_feed_without_a_cursor_is_read_once_and_unchanged() -> None:
    from football.product.official_sources import _read_feed

    read, asked = _feed({"": {"data": [_match(1, "A")]}})
    page, complete = _read_feed(read, "https://api.example.org/matches", lambda: None)
    assert not complete and len(asked) == 1  # a full page may still be truncated
    assert json.loads(page.raw) == {"data": [_match(1, "A")]}


def test_pagination_stops_at_the_page_bound_and_reports_it() -> None:
    from football.product.official_sources import _read_feed

    pages: dict[str, object] = {"": {"pagination": {"_next": "c1"}, "data": [_match(1, "A")]}}
    for n in range(1, repair.MAX_PAGES + 5):
        pages[f"_next=c{n}"] = {"pagination": {"_next": f"c{n + 1}"}, "data": [_match(1, "A")]}
    read, asked = _feed(pages)
    _page, complete = _read_feed(read, "https://api.example.org/matches", lambda: None)
    assert not complete and len(asked) == repair.MAX_PAGES


def test_a_next_link_elsewhere_is_not_followed() -> None:
    url = "https://api.example.org/matches?page=1"
    assert (
        repair.next_page(url, {"links": {"next": "https://evil.example.net/matches?page=2"}})
        is None
    )
    assert repair.next_page(url, {"links": {"next": "/matches?page=2"}}) == (
        "https://api.example.org/matches?page=2"
    )


def test_links_named_in_serialized_page_state_are_followed() -> None:
    page = (
        b'<html><script type="application/json">{"u":"https:\\u002F\\u002Fapi.example.org'
        b'\\u002Fseasons\\u002F2030\\u002Fmatches.json"}</script></html>'
    )
    scope = {"name": "Example League", "publisher_code": "x", "scope_code": "x"}
    links = repair.follow_links(scope, "https://www.example.org/matchday", page, "example.org", 5)
    assert "https://api.example.org/seasons/2030/matches.json" in [link.url for link in links]


def _round_page(number: int, day: date, scored: bool) -> bytes:
    score = '"home_score": 1, "away_score": 0, "status": "FullTime",' if scored else ""
    return (
        '<html><script id="__NEXT_DATA__" type="application/json">{"props": {"matches": ['
        f'{{"id": {number}, "date": "{day.isoformat()}T19:00:00+00:00", {score}'
        f'"home_team": {{"name": "Home {number}"}}, "away_team": {{"name": "Away {number}"}}}}'
        "]}}</script></html>"
    ).encode()


def test_a_round_named_in_the_path_is_swept_and_settled_rounds_are_reused(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from football.product.external_source_http import SourceAccessError
    from football.product.official_sources import RoundStore, _read_feed

    today = date.today()
    days = {
        1: today - timedelta(days=30),
        2: today - timedelta(days=1),
        3: today + timedelta(days=20),
    }
    asked: list[str] = []

    def read(url: str) -> Page:
        asked.append(url)
        number = int(url.rsplit("-", 1)[1])
        if number not in days:
            raise SourceAccessError("HTTP_ERROR", "Source returned HTTP 404")
        body = _round_page(number, days[number], scored=days[number] < today)
        return Page(url, "text/html", "", len(body), 1, body)

    url = "https://www.example.org/league/results/2030-31/jornada-2"
    store = RoundStore(tmp_path)
    page, complete = _read_feed(read, url, lambda: None, store)
    assert complete and [u.rsplit("/", 1)[1] for u in asked] == [
        "jornada-1",
        "jornada-2",
        "jornada-3",
        "jornada-4",
    ]
    assert page.raw.count(b"__NEXT_DATA__") == 3
    asked.clear()
    _read_feed(read, url, lambda: None, store)
    # Round 1 is settled and round 3 lies ahead; only the round in play and the end are read.
    assert [u.rsplit("/", 1)[1] for u in asked] == ["jornada-2", "jornada-4"]


def test_a_missing_first_round_is_still_a_failure() -> None:
    import pytest
    from football.product.external_source_http import SourceAccessError
    from football.product.official_sources import _read_feed

    def read(url: str) -> Page:
        raise SourceAccessError("HTTP_ERROR", "Source returned HTTP 404")

    with pytest.raises(SourceAccessError):
        _read_feed(read, "https://www.example.org/results/2030-31/gameweek-5", lambda: None)


def test_path_round_helpers() -> None:
    url = "https://www.example.org/laliga/resultados/2026-27/jornada-15"
    assert repair.path_round(url) == 15
    assert repair.with_path_round(url, 1).endswith("/2026-27/jornada-1")
    assert repair.path_round("https://www.example.org/results/2026-27") is None


def test_previous_season_steps_plain_seasons_only() -> None:
    step = repair.previous_season
    assert (
        step("https://x.org/results/2026-27/jornada-1") == "https://x.org/results/2025-26/jornada-1"
    )
    assert step("https://x.org/s/2025-2026/all") == "https://x.org/s/2024-2025/all"
    assert step("https://x.org/m?season=2026&page=1") == "https://x.org/m?season=2025&page=1"
    assert step("https://x.org/m?seasonId=20262027") == "https://x.org/m?seasonId=20252026"
    assert step("https://x.org/m?season=DFL-SEA-0001K9") is None
    assert step("https://x.org/m?from=2026-01-01") is None


def test_laliga_scopes_are_read_from_their_current_season_route() -> None:
    assert repair.season_label(date(2026, 12, 5)) == "2026-27"
    assert repair.season_label(date(2027, 6, 30)) == "2026-27"
    assert repair.season_label(date(2027, 7, 1)) == "2027-28"
    assert repair.season_route("laliga", "segunda", date(2026, 12, 5)) == (
        "https://www.laliga.com/laliga-hypermotion/resultados/2026-27/jornada-1"
    )
    assert repair.season_route("laliga", "liga_f", date(2026, 12, 5)) is None


def test_a_season_route_falls_back_to_the_last_season_until_the_next_is_published() -> None:
    from football.product.external_source_http import SourceAccessError
    from football.product.official_sources import _fetch_resource

    season = repair.season_label(date.today())
    last = repair.previous_season(f"https://x.org/{season}/x").split("/")[3]  # type: ignore[union-attr]
    asked: list[str] = []

    def read(url: str) -> Page:
        asked.append(url)
        number = int(url.rsplit("-", 1)[1])
        if f"/{last}/" not in url or number > 2:
            raise SourceAccessError("HTTP_ERROR", "Source returned HTTP 404")
        body = _round_page(number, date.today() - timedelta(days=60 - number), scored=True)
        return Page(url, "text/html", "", len(body), 1, body)

    scope = {"publisher_code": "laliga", "scope_code": "primera", "url": "https://www.laliga.com/"}
    page, complete = _fetch_resource(scope, lambda _url: read, None)
    assert complete and page.raw.count(b"__NEXT_DATA__") == 2
    assert asked[0].endswith(f"/laliga-easports/resultados/{season}/jornada-1")
    assert all(f"/{last}/" in url for url in asked[1:])


def test_a_sibling_competition_resource_is_not_taken_for_a_scope() -> None:
    gold = {
        "name": "Concacaf Gold Cup",
        "url": "https://www.concacaf.com/competitions/gold-cup/matches",
        "siblings": [("w_champions_cup", "Concacaf W Champions Cup")],
    }
    assert (
        repair.sibling_named(
            gold, "https://www.concacaf.com/competitions/caribbean-cup/matches/1/a-vs-b"
        )
        == "caribbean-cup"
    )
    assert repair.sibling_named(gold, "https://www.concacaf.com/competitions/gold-cup/x") is None
    second: dict[str, Any] = {
        "name": "2. Bundesliga",
        "url": "https://www.bundesliga.com/en/2bundesliga",
        "siblings": [("bundesliga", "Bundesliga")],
    }
    assert repair.sibling_named(second, "https://www.bundesliga.com/en/bundesliga") is None
    clubs = {f"club {n}" for n in range(18)}
    second["sibling_teams"] = {"bundesliga": clubs}
    assert repair.sibling_teams(second, set(list(clubs)[:16]) | {"other 1"}) == "bundesliga"
    # A cup draws clubs from several leagues: a quarter from one sibling is no match.
    cup = set(list(clubs)[:6]) | {f"lower {n}" for n in range(18)}
    assert repair.sibling_teams(second, cup) is None
    champions = {
        "name": "Concacaf Champions Cup",
        "url": "https://x.org/a/b",
        "siblings": [("w_champions_cup", "Concacaf W Champions Cup")],
    }
    assert repair.sibling_named(champions, "https://x.org/w-champions-cup/m") == "w_champions_cup"


def test_a_season_too_large_to_read_whole_fails_instead_of_looking_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product import official_sources
    from football.product.external_source_http import SourceAccessError

    monkeypatch.setattr(official_sources, "MAX_SWEEP_BYTES", 1)

    def read(url: str) -> Page:
        body = _round_page(int(url.rsplit("-", 1)[1]), date(2030, 9, 1), scored=True)
        return Page(url, "text/html", "", len(body), 1, body)

    with pytest.raises(SourceAccessError) as raised:
        official_sources._read_feed(read, "https://x.org/r/2030-31/jornada-1", lambda: None)
    assert raised.value.code == "FEED_TOO_LARGE"
