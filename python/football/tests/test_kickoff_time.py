from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from football.contracts.observations_v2 import FixtureObservationV2
from football.product import kickoff_time
from football.product.official_sources import ADAPTERS


def test_verified_zone_follows_historical_daylight_saving() -> None:
    summer = kickoff_time.resolve(date(2024, 8, 17), "15:00", "Europe/London")
    winter = kickoff_time.resolve(date(2024, 12, 26), "15:00", "Europe/London")
    assert summer.kickoff_at == datetime(2024, 8, 17, 14, tzinfo=UTC)
    assert winter.kickoff_at == datetime(2024, 12, 26, 15, tzinfo=UTC)
    assert summer.precision == winter.precision == "EXACT"
    # Brazil stopped observing daylight saving in 2019.
    before = kickoff_time.resolve(date(2018, 12, 2), "17:00", "America/Sao_Paulo")
    after = kickoff_time.resolve(date(2023, 12, 3), "17:00", "America/Sao_Paulo")
    assert before.kickoff_at == datetime(2018, 12, 2, 19, tzinfo=UTC)
    assert after.kickoff_at == datetime(2023, 12, 3, 20, tzinfo=UTC)


def test_unknown_zone_keeps_date_only_and_never_invents_midnight() -> None:
    result = kickoff_time.resolve(date(2026, 10, 9), "19:30", None)
    assert result.precision == "DATE_ONLY"
    assert result.issue == kickoff_time.TIMEZONE_REQUIRED
    assert result.local_time == "19:30"
    assert result.kickoff_at == kickoff_time.date_only(date(2026, 10, 9))
    assert result.kickoff_at.time() != datetime.min.time()
    assert kickoff_time.resolve(date(2026, 10, 9), "", "Europe/Madrid").issue is None


@pytest.mark.parametrize(
    ("day", "wall", "issue"),
    [
        (date(2026, 3, 29), "02:30", kickoff_time.LOCAL_TIME_NONEXISTENT),
        (date(2026, 10, 25), "02:30", kickoff_time.LOCAL_TIME_AMBIGUOUS),
        (date(2026, 10, 25), "24:10", kickoff_time.LOCAL_TIME_INVALID),
        (date(2026, 10, 25), "tbc", kickoff_time.LOCAL_TIME_INVALID),
    ],
)
def test_daylight_saving_gaps_and_overlaps_are_not_guessed(
    day: date, wall: str, issue: str
) -> None:
    result = kickoff_time.resolve(day, wall, "Europe/Madrid")
    assert (result.precision, result.issue) == ("DATE_ONLY", issue)


def test_explicit_offset_wins_only_when_it_agrees_with_the_verified_zone() -> None:
    stated = kickoff_time.resolve(date(2026, 9, 30), "19:30+02:00", None)
    assert stated.kickoff_at == datetime(2026, 9, 30, 17, 30, tzinfo=UTC)
    agrees = kickoff_time.resolve(date(2026, 9, 30), "19:30 +0200", "Europe/Madrid")
    assert agrees.kickoff_at == stated.kickoff_at
    conflict = kickoff_time.resolve(date(2026, 9, 30), "19:30+01:00", "Europe/Madrid")
    assert (conflict.precision, conflict.issue) == ("DATE_ONLY", kickoff_time.OFFSET_CONFLICT)
    assert kickoff_time.resolve(date(2026, 9, 30), "17:30Z", None).kickoff_at == stated.kickoff_at


def test_late_local_kickoff_crosses_the_utc_date_boundary() -> None:
    result = kickoff_time.resolve(date(2026, 11, 15), "20:10", "America/Bogota")
    assert result.kickoff_at == datetime(2026, 11, 16, 1, 10, tzinfo=UTC)
    assert result.local_date == date(2026, 11, 15)


def test_timezone_names_are_validated() -> None:
    assert kickoff_time.valid_timezone("America/Argentina/Buenos_Aires")
    assert not kickoff_time.valid_timezone("Mars/Olympus")
    assert not kickoff_time.valid_timezone("../etc/passwd")


CSV = (
    b"Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
    b"SP1,30/09/2026,19:30,Sestao,Terrassa,4,1\n"
    b"SP1,25/10/2026,02:30,Late,Night,0,0\n"
    b"SP1,01/10/2026,,Dated,Only,1,1\n"
)


def _fixtures(zone: str | None) -> tuple[list[FixtureObservationV2], list[str]]:
    result = ADAPTERS["FOOTBALL_DATA_CSV"].parse(
        CSV, publisher="rfef", competition="SP1", season="2026", kickoff_timezone=zone
    )
    fixtures = [item for item in result.observations if isinstance(item, FixtureObservationV2)]
    return fixtures, [finding.rule_code for finding in result.findings]


def test_official_csv_keeps_rows_date_only_until_a_timezone_is_verified() -> None:
    fixtures, findings = _fixtures(None)
    # SP1 has a country default for the legacy provider; official scopes ignore it.
    assert [item.kickoff_precision for item in fixtures] == ["DATE_ONLY"] * 3
    assert findings.count("MF_NORM_TIMEZONE_REQUIRED") == 2


def test_official_csv_uses_the_verified_scope_timezone() -> None:
    fixtures, findings = _fixtures("Europe/Madrid")
    assert fixtures[0].kickoff_at == datetime(2026, 9, 30, 17, 30, tzinfo=UTC)
    assert [item.kickoff_precision for item in fixtures] == ["EXACT", "DATE_ONLY", "DATE_ONLY"]
    assert findings == ["MF_NORM_LOCAL_TIME_AMBIGUOUS"]
