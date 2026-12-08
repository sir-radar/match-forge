"""Declarative HTML/PDF result tables and the WE League scoresheet adapter.

Fixtures are synthetic: layout-faithful tables with fictional teams, and PDFs
generated here, so no publisher's bytes are copied into the repository.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

import pytest
from football.contracts.observations_v2 import FixtureObservationV2, ResultObservationV2
from football.contracts.observations_v3 import PeriodScoreObservationV3
from football.product import official_formats
from football.product.official_sources import ADAPTERS, ParseOptions
from football.providers.normalization.common import NormalizationResult

from tests.support.official_pdf import text_pdf

JL_MAPPING: dict[str, Any] = {
    "version": 1,
    "columns": {
        "date": "試合日",
        "time": "K/O時刻",
        "home": "ホーム",
        "away": "アウェイ",
        "score": "スコア",
        "round": "節",
    },
    "date_formats": ["%y/%m/%d"],
}
# The column order and Japanese headers of a J.League-style results search page.
JL_HTML = """<html><body>
<table><tr><th>シーズン</th><td>2030</td></tr></table>
<table>
<tr><th>シーズン</th><th>大会</th><th>節</th><th>試合日</th><th>K/O時刻</th><th>ホーム</th>
    <th>スコア</th><th>アウェイ</th><th>スタジアム</th></tr>
<tr><td>2030</td><td>Ｊ１</td><td>第１節第１日</td><td>30/03/01(金・祝)</td><td>14:03</td>
    <td>アルファ</td><td>２－０</td><td>ベータ</td><td>A</td></tr>
<tr><td>2030</td><td>Ｊ１</td><td>第１節第２日</td><td>30/03/02(土)</td><td>19:00</td>
    <td>ガンマ</td><td></td><td>デルタ</td><td>B</td></tr>
<tr><td>2030</td><td>Ｊ１</td><td>第２節</td><td>30/03/09(土)</td><td>15:00</td>
    <td>デルタ</td><td>1-1(PK4-3)</td><td>アルファ</td><td>C</td></tr>
</table></body></html>""".encode()


def _parse(
    code: str, raw: bytes, mapping: object = None, url: str | None = None
) -> NormalizationResult:
    return ADAPTERS[code].parse(
        raw,
        publisher="example",
        competition=None,
        season="2030",
        kickoff_timezone="Asia/Tokyo",
        options=ParseOptions(mapping, url, "REGULATION_90"),  # type: ignore[arg-type]
    )


def _of[T](result: NormalizationResult, kind: type[T]) -> list[T]:
    return [item for item in result.observations if isinstance(item, kind)]


def test_html_table_maps_declared_columns_and_refuses_unplain_scores() -> None:
    result = _parse("HTML_RESULTS_TABLE", JL_HTML, JL_MAPPING)
    fixtures = _of(result, FixtureObservationV2)
    results = _of(result, ResultObservationV2)
    assert [f.fixture.source_record_key for f in fixtures] == ["table:1/row/2", "table:1/row/3"]
    assert fixtures[0].kickoff_at == datetime(2030, 3, 1, 5, 3, tzinfo=UTC)
    assert fixtures[0].round == "第1節第1日"
    assert [f.status for f in fixtures] == ["FINISHED", "SCHEDULED"]
    assert [(r.home_goals, r.away_goals, r.score_basis) for r in results] == [
        (2, 0, "REGULATION_90")
    ]
    # A penalty note is not a plain final score; the row is refused, not guessed.
    assert [f.field_path for f in result.findings] == ["table:1/row/4"]
    assert "not a plain final score" in result.findings[0].message


def test_html_table_without_its_timezone_keeps_dates_only() -> None:
    result = ADAPTERS["HTML_RESULTS_TABLE"].parse(
        JL_HTML,
        publisher="example",
        competition=None,
        season=None,
        options=ParseOptions(JL_MAPPING, None, "REGULATION_90"),
    )
    assert {f.kickoff_precision for f in _of(result, FixtureObservationV2)} == {"DATE_ONLY"}
    assert Counter(f.rule_code for f in result.findings)["MF_NORM_TIMEZONE_REQUIRED"] == 2


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"columns": {"date": "Date", "home": "Home", "away": "Away"}}, "score column"),
        ({"columns": JL_MAPPING["columns"] | {"code": "x"}}, "Columns may map only"),
        ({"date_formats": ["%H:%M"]}, "may use only"),
        ({"version": 2}, "version 1"),
        ({"script": "import os"}, "known keys only"),
    ],
)
def test_mapping_accepts_only_declarative_settings(change: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        official_formats.TableMapping.parse(JL_MAPPING | change)


def test_layout_change_is_reported_not_misread() -> None:
    renamed = JL_HTML.replace("スコア".encode(), "結果".encode())
    result = _parse("HTML_RESULTS_TABLE", renamed, JL_MAPPING)
    assert _of(result, FixtureObservationV2) == []
    assert "No table has every mapped column header" in result.findings[0].message


def test_pdf_table_reads_a_text_layer_table() -> None:
    raw = text_pdf(
        [
            [(40, "Match"), (90, "Date"), (170, "Home"), (300, "Score"), (360, "Away")],
            [(40, "101"), (90, "05/10/2030"), (170, "Alpha FC"), (300, "3-1"), (360, "Beta")],
            [(40, "102"), (90, "06/10/2030"), (170, "Gamma"), (300, "-"), (360, "Delta")],
        ]
    )
    mapping = {
        "version": 1,
        "columns": {
            "match_id": "Match",
            "date": "Date",
            "home": "Home",
            "away": "Away",
            "score": "Score",
        },
        "date_formats": ["%d/%m/%Y"],
    }
    result = _parse("PDF_RESULTS_TABLE", raw, mapping)
    fixtures = _of(result, FixtureObservationV2)
    assert [f.fixture.provider_native_id for f in fixtures] == ["101", "102"]
    assert [(r.home_goals, r.away_goals) for r in _of(result, ResultObservationV2)] == [(3, 1)]
    assert {f.kickoff_precision for f in fixtures} == {"DATE_ONLY"}


def test_scanned_pdf_is_extraction_unavailable() -> None:
    result = _parse("WELEAGUE_SCORESHEET_PDF", text_pdf([], scanned=True))
    assert [f.rule_code for f in result.findings] == ["MF_NORM_EXTRACTION_UNAVAILABLE"]
    assert _of(result, FixtureObservationV2) == []
    garbage = _parse("WELEAGUE_SCORESHEET_PDF", b"%PDF-1.4 not really")
    assert garbage.observations == ()


def _scoresheet(
    first: tuple[int, int], second: tuple[int, int], total: tuple[int, int], duration: str = "90min"
) -> bytes:
    return text_pdf(
        [
            [(40, "Japan Women's Empowerment Professional Football League")],
            [(300, "Scoresheet")],
            [(40, "2030/31 WE LEAGUE"), (160, "3rd Day 5th Sec")],
            [(40, "on 12 October 2030"), (150, "13:00 Kick-Off"), (260, "Example Stadium")],
            [(40, f"[Duration of match] {duration}")],
            [
                (40, "(Home Team)"),
                (250, str(first[0])),
                (270, "1st Half"),
                (330, str(first[1])),
                (450, "(Visiting Team)"),
            ],
            [
                (90, "Alpha Ladies"),
                (250, str(second[0])),
                (270, "2nd Half"),
                (330, str(second[1])),
                (400, "Beta Women"),
            ],
            [(200, "KICK OFF"), (250, str(total[0])), (400, str(total[1]))],
        ]
    )


def test_scoresheet_reads_halves_final_score_and_document_id() -> None:
    result = _parse(
        "WELEAGUE_SCORESHEET_PDF",
        _scoresheet((0, 2), (3, 2), (3, 4)),
        url="https://weleague.jp/files/2030/match_pdf/2030101201.pdf",
    )
    (fixture,) = _of(result, FixtureObservationV2)
    (final,) = _of(result, ResultObservationV2)
    assert fixture.fixture.provider_native_id == "2030101201"
    assert fixture.kickoff_at == datetime(2030, 10, 12, 4, tzinfo=UTC)
    assert fixture.round == "3rd Day 5th Sec"
    assert (final.home_goals, final.away_goals) == (3, 4)
    halves = [(p.period, p.home_goals, p.away_goals) for p in _of(result, PeriodScoreObservationV3)]
    assert halves == [("FIRST_HALF", 0, 2), ("SECOND_HALF", 3, 2)]
    assert result.findings == ()


@pytest.mark.parametrize(
    ("sheet", "message"),
    [
        (_scoresheet((0, 2), (3, 2), (3, 5)), "do not add up"),
        (_scoresheet((1, 1), (0, 0), (1, 1), duration="120min"), "score-basis review"),
    ],
)
def test_scoresheet_refuses_inconsistent_or_extra_time_scores(sheet: bytes, message: str) -> None:
    result = _parse("WELEAGUE_SCORESHEET_PDF", sheet)
    assert _of(result, ResultObservationV2) == []
    assert message in result.findings[0].message


def test_structured_feed_reads_completion_from_the_match_period() -> None:
    # The shape of a feed that states completion only as the period and keeps
    # each side's goals on the team record.
    feed = b"""{"pagination": {"_limit": 100, "_next": null}, "data": [
      {"matchId": "1", "period": "FullTime", "resultType": "NormalResult",
       "kickoff": "2030-08-21T20:00:00Z",
       "homeTeam": {"id": "3", "name": "Alpha", "score": 3},
       "awayTeam": {"id": "4", "name": "Beta", "score": 1}},
      {"matchId": "2", "period": "PreMatch", "kickoff": "2030-08-28T20:00:00Z",
       "homeTeam": {"id": "4", "name": "Beta"}, "awayTeam": {"id": "3", "name": "Alpha"}}]}"""
    result = _parse("STRUCTURED_MATCH_DATA", feed)
    assert len(_of(result, FixtureObservationV2)) == 2
    results = _of(result, ResultObservationV2)
    assert [(r.home_goals, r.away_goals) for r in results] == [(3, 1)]


def test_matches_nested_in_a_match_record_are_not_fixtures_of_the_feed() -> None:
    # Ekstraklasa nests each pairing's earlier meetings inside the match record.
    feed = b"""{"data": [{"match_id": "m1", "home_team_name": "Alpha",
      "away_team_name": "Beta", "date": "2030-07-24", "local_time": "18:00:00",
      "status": "played", "home_score": 2, "away_score": 1,
      "h2h_facts": {"h2h_last_5": [{"match_id": "old", "home_team_name": "Beta",
        "away_team_name": "Alpha", "date": "2029-03-01", "local_time": "18:00:00",
        "status": "played", "home_score": 0, "away_score": 0}]}}]}"""
    result = _parse("STRUCTURED_MATCH_DATA", feed)
    fixtures = _of(result, FixtureObservationV2)
    assert [f.provenance.provider_native_id for f in fixtures] == ["m1"]  # not "old"
    assert [(r.home_goals, r.away_goals) for r in _of(result, ResultObservationV2)] == [(2, 1)]


def test_liga_portugal_scores_count_only_in_the_confirmed_final_state() -> None:
    def record(code: int, state: int) -> str:
        return (
            f'{{"fixtureCode": "{code}", "matchDate": "2030-12-05T15:30:00Z", '
            f'"homeTeam": {{"name": "Alpha{code}"}}, "awayTeam": {{"name": "Beta{code}"}}, '
            f'"homeTeamGoals": 2, "awayTeamGoals": 0, "fixtureStateTypeId": {state}}}'
        )

    feed = (
        "[" + ",".join(record(c, s) for c, s in ((1, 5), (2, 4), (3, 3), (4, 0))) + "]"
    ).encode()
    result = _parse("STRUCTURED_MATCH_DATA", feed)
    assert len(_of(result, FixtureObservationV2)) == 4
    assert [(r.home_goals, r.away_goals) for r in _of(result, ResultObservationV2)] == [(2, 0)]


def test_dfl_season_feed_reads_nested_teams_and_full_time_scores() -> None:
    # The shape of the DFL season matches.json: records keyed by match id.
    feed = b"""{"DFL-MAT-1": {"matchId": "DFL-MAT-1", "matchday": 1,
      "kickOff": "2030-08-28T18:32:36+0000", "plannedKickOff": "2030-08-28T18:30:00+0000",
      "matchStatus": "FINAL_WHISTLE",
      "score": {"home": {"fulltime": 2, "halftime": 0, "live": 2},
                "away": {"fulltime": 1, "halftime": 1, "live": 1}},
      "teams": {"home": {"nameFull": "Alpha FC", "nameShort": "Alpha"},
                "away": {"nameFull": "Beta SC", "nameShort": "Beta"}}},
     "DFL-MAT-2": {"matchId": "DFL-MAT-2", "matchday": 2, "matchStatus": "PRE_MATCH",
      "plannedKickOff": "2030-09-04T18:30:00+0000",
      "teams": {"home": {"nameFull": "Beta SC"}, "away": {"nameFull": "Alpha FC"}}}}"""
    result = _parse("STRUCTURED_MATCH_DATA", feed)
    fixtures = _of(result, FixtureObservationV2)
    assert len(fixtures) == 2
    assert [(r.home_goals, r.away_goals) for r in _of(result, ResultObservationV2)] == [(2, 1)]


def test_a_page_restating_its_matches_as_json_ld_yields_each_match_once() -> None:
    # LaLiga pages carry schema.org JSON-LD (short names, no id or score) and
    # __NEXT_DATA__ records (full names, id, score) for the same matches.
    page = b"""<html><script type="application/ld+json">{"@type": "SportsEvent",
      "startDate": "2030-05-23T19:00:00+00:00", "eventStatus": "EventScheduled",
      "homeTeam": {"name": "RC Deportivo"}, "awayTeam": {"name": "Elche CF"}}</script>
      <script type="application/ld+json">{"@type": "SportsEvent",
      "startDate": "2030-05-23T19:00:00+00:00",
      "homeTeam": {"name": "Athletic Club"}, "awayTeam": {"name": "Getafe CF"}}</script>
      <script id="__NEXT_DATA__" type="application/json">{"props": {"pageProps": {"matches": [
      {"id": 1, "date": "2030-05-23T19:00:00+00:00", "status": "FullTime",
       "home_score": 2, "away_score": 0,
       "home_team": {"name": "Real Club Deportivo de A Coruna SAD"},
       "away_team": {"name": "Elche Club de Futbol SAD"}},
      {"id": 2, "date": "2030-05-23T19:00:00+00:00", "status": "FullTime",
       "home_score": 1, "away_score": 1,
       "home_team": {"name": "Athletic Club"}, "away_team": {"name": "Getafe Club de Futbol SAD"}}
      ]}}}</script></html>"""
    result = _parse("STRUCTURED_MATCH_DATA", page)
    assert sorted(
        str(f.provenance.provider_native_id) for f in _of(result, FixtureObservationV2)
    ) == [
        "1",
        "2",
    ]
    assert len(_of(result, ResultObservationV2)) == 2


def test_separate_documents_are_never_pruned_by_reused_object_ids() -> None:
    # Many small JSON-LD documents precede the page data; each is freed before
    # the next is parsed, so their object ids recur in later documents.
    events = "".join(
        f'<script type="application/ld+json">{{"@type": "SportsEvent", "startDate": '
        f'"2030-05-{day:02d}T19:00:00+00:00", "homeTeam": {{"name": "Home {day}"}}, '
        f'"awayTeam": {{"name": "Away {day}"}}}}</script>'
        for day in range(1, 21)
    )
    data = ",".join(
        f'{{"id": {day}, "date": "2030-06-{day:02d}T19:00:00+00:00", "status": "FullTime", '
        f'"home_score": 1, "away_score": 0, "home_team": {{"name": "Club {day}"}}, '
        f'"away_team": {{"name": "Rival {day}"}}}}'
        for day in range(1, 21)
    )
    page = (
        f'<html>{events}<script id="__NEXT_DATA__" type="application/json">'
        f'{{"props": {{"matches": [{data}]}}}}</script></html>'
    ).encode()
    result = _parse("STRUCTURED_MATCH_DATA", page)
    assert len(_of(result, FixtureObservationV2)) == 40
    assert len(_of(result, ResultObservationV2)) == 20


# Source detection: which adapter (and inferred mapping) admits a publisher resource.
SCOPE: dict[str, Any] = {
    "publisher_code": "example",
    "scope_code": "league",
    "source_competition_code": None,
    "season_label": "2030",
    "kickoff_timezone": "Europe/London",
    "score_basis": "REGULATION_90",
    "url": "https://www.example.org/results",
}
EN_HTML = b"""<html><body><table>
<tr><th>Date</th><th>Time</th><th>Home</th><th>Score</th><th>Away</th></tr>
<tr><td>21/03/2030</td><td>15:00</td><td>Alpha</td><td>2-0</td><td>Beta</td></tr>
<tr><td>28/03/2030</td><td>15:00</td><td>Beta</td><td></td><td>Alpha</td></tr>
</table></body></html>"""


def _page(raw: bytes, url: str = "https://www.example.org/results") -> Any:
    from football.product.external_source_http import Page

    return Page(url, "text/html", "", len(raw), 1, raw)


def test_detection_infers_a_mapping_only_when_the_scope_declares_none() -> None:
    from football.product import official_sources as sources

    adapter, inferred, tried, result = sources._detect(_page(EN_HTML), SCOPE)
    assert adapter is not None and adapter.code == "HTML_RESULTS_TABLE"
    assert inferred is not None and tried["HTML_RESULTS_TABLE"]["inferred_mapping"] == inferred
    assert (tried["HTML_RESULTS_TABLE"]["fixtures"], tried["HTML_RESULTS_TABLE"]["results"]) == (
        2,
        1,
    )
    assert result is not None
    # Day/month and month/day read 01/03 and 08/03 differently: no mapping is guessed.
    ambiguous = EN_HTML.replace(b"21/03", b"01/03").replace(b"28/03", b"08/03")
    assert sources._detect(_page(ambiguous), SCOPE)[0] is None
    # A declared mapping is used as is and never reported as inferred.
    adapter, inferred, _tried, _ = sources._detect(
        _page(JL_HTML), SCOPE | {"extraction": JL_MAPPING}
    )
    assert adapter is not None and adapter.code == "HTML_RESULTS_TABLE" and inferred is None


def test_unparsed_resources_become_an_adapter_task_not_a_retry(tmp_path: Any) -> None:
    from football.product import official_sources as sources

    page = _page(
        b"<html><body><p>News</p><a href='/fixtures'>Fixtures</a></body></html>", SCOPE["url"]
    )
    adapter, _inferred, tried, _ = sources._detect(page, SCOPE)
    assert adapter is None
    assert tried["HTML_RESULTS_TABLE"] == {"skipped": "No results table with recognisable headers"}
    inspection: dict[str, Any] = {
        "attempts": [
            {"url": SCOPE["url"], "access": "OK"},
            {"url": "https://www.example.org/fixtures", "access": "OK"},
            {"url": "https://www.example.org/denied", "access": "ACCESS_DENIED"},
        ]
    }
    survey = sources._Survey(readable=page, readable_tried=tried, links=1)
    status, code, reason = sources._unparsed_outcome(SCOPE, survey, tmp_path, inspection)
    assert (status, code) == ("ADAPTER_REQUIRED", "NO_SUPPORTED_ADAPTER")
    assert (
        "Read 2 publisher resource(s)" in reason
        and "STRUCTURED_MATCH_DATA: parsed no fixtures" in reason
    )
    # The fixture route that parsed nothing is rendered by the browser: it needs an adapter.
    assert inspection["diagnosis"]["code"] == "FIXTURE_ROUTE_CLIENT_RENDERED"
    assert inspection["diagnosis"]["routes"] == [SCOPE["url"], "https://www.example.org/fixtures"]
    assert (tmp_path / inspection["raw_path"]).read_bytes() == page.raw
    assert inspection["development_task"]["title"].endswith("for example/league")


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("AUTH_REQUIRED", "ACCESS_RESTRICTED"),
        ("UNSUPPORTED_CONTENT", "ADAPTER_REQUIRED"),
        ("TIMEOUT", "INSPECTION_REQUIRED"),
    ],
)
def test_access_errors_map_to_their_admission_outcome(code: str, status: str) -> None:
    from football.product import official_sources as sources
    from football.product.external_source_http import SourceAccessError

    outcome = sources._access_outcome(SourceAccessError(code, "refused"))
    assert outcome[:2] == (status, code)
