"""R09_STATS: Football-Data statistics parse into typed observations; absence is never zero."""

from __future__ import annotations

from datetime import date, datetime
from uuid import uuid4

from football.product.fixture_statistics import (
    BINDING_MISMATCH,
    QUALIFIED,
    UNBOUND,
    UNQUALIFIED,
    Binding,
    PublicationSummary,
    classify_binding,
    definition,
    parse_count,
    row_observations,
)
from football.product.football_data_uk import parse_csv_resource, parse_statistics_csv

CSV = (
    b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,Referee,HC,AC,HY,AY,HR,AR\n"
    b"E0,01/10/2016,A,B,2,1,  M  Dean ,7,3,2,1,0,1\n"
    b"E0,02/10/2016,C,D,,,,1,1,0,0,0,0\n"
    b"E0,03/10/2016,E,F,0,0,,0,0,,,x,0\n"
)


def test_rows_keep_the_score_importer_identity() -> None:
    stats = parse_statistics_csv(CSV, source_path="mmz4281/1617/E0.csv")
    scores = parse_csv_resource(CSV, source_path="mmz4281/1617/E0.csv", season="2016-2017")
    assert [row.provider_match_id for row in stats] == [m.provider_match_id for m in scores]
    assert [row.provider_match_id for row in stats] == [
        "mmz4281/1617/E0.csv#2",
        "mmz4281/1617/E0.csv#4",
    ]


def test_counts_distinguish_zero_absence_and_malformed_values() -> None:
    assert parse_count("0") == 0
    assert parse_count(" 12 ") == 12
    assert parse_count("5.0") == 5
    assert parse_count("") is None and parse_count(None) is None
    assert parse_count("-1") == "MALFORMED" and parse_count("100") == "MALFORMED"


def test_observations_publish_only_complete_valid_metrics() -> None:
    first, third = parse_statistics_csv(CSV, source_path="E0.csv")
    summary = PublicationSummary()
    full = row_observations(first, summary)
    assert {(o["metric"], o["home_value"], o["away_value"], o["text_value"]) for o in full} == {
        ("corners", 7, 3, None),
        ("yellow_cards", 2, 1, None),
        ("red_cards", 0, 1, None),
        ("referee", None, None, "M Dean"),
    }
    partial = row_observations(third, summary)
    assert [(o["metric"], o["home_value"]) for o in partial] == [("corners", 0)]
    assert summary.metrics["yellow_cards"] == {"OFFERED": 1, "MISSING": 1}
    assert summary.metrics["red_cards"] == {"OFFERED": 1, "MALFORMED": 1}
    assert definition("corners") == "football_data_uk:HC/AC"


def test_only_a_qualified_binding_that_agrees_with_history_publishes() -> None:
    (row, _) = parse_statistics_csv(CSV, source_path="E0.csv")
    fixture = uuid4()
    day = date(2016, 10, 1)
    assert classify_binding(row, None) == UNBOUND
    assert classify_binding(row, Binding(fixture, False, 2, 1, day)) == UNQUALIFIED
    assert classify_binding(row, Binding(fixture, None, 2, 1, day)) == UNQUALIFIED
    assert classify_binding(row, Binding(fixture, True, 1, 1, day)) == BINDING_MISMATCH
    assert classify_binding(row, Binding(fixture, True, 2, 1, date(2016, 10, 5))) == (
        BINDING_MISMATCH
    )
    assert classify_binding(row, Binding(fixture, True, 2, 1, date(2016, 9, 30))) == QUALIFIED
    assert row.day == datetime(2016, 10, 1)
