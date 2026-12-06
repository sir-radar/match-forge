"""Resolve Duplicates for one matchday (#887): alias and kickoff differences together.

Both teams listed under other identities and names, at another kickoff, consolidate
when the schedules corroborate the teams; a similar name alone is only reported; a
dry run changes nothing; a repeat is a no-op; a reversed decision is never redone.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_duplicate_reports as duplicates
from football.product import fixture_matchday_duplicates as matchday
from football.product.fixture_lineage import served_fixture_for
from football.product.fixture_same_event import MIN_CORROBORATING_KICKOFFS
from psycopg import Connection

from tests.integration.test_fixture_duplicate_reports import OWNER, _bridge, _served
from tests.integration.test_fixture_same_event import (
    BODO,
    IPSWICH_A,
    IPSWICH_B,
    LUDOGORETS,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SPURS_A,
    SPURS_B,
    _earlier_schedule,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database

NAMES = {SPURS_A: "Tottenham", SPURS_B: "Tottenham Hotspur FC", IPSWICH_A: "Ipswich",
         IPSWICH_B: "Ipswich Town", BODO: "Bodø/Glimt", LUDOGORETS: "Ludogorets"}  # fmt: skip
DAY = SATURDAY.date()


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        for team, name in NAMES.items():
            c.execute("UPDATE football.product_teams SET name=%s WHERE team_id=%s", (name, team))
        c.commit()
        yield c


def _pair(c: Connection[Any]) -> tuple[UUID, UUID]:
    """The final under one provider's teams; a copy under the other's, two hours late."""
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_B, IPSWICH_B, SATURDAY + timedelta(hours=2), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    return final, copy


def test_aliases_and_kickoff_differ_together_and_one_click_consolidates(
    connection: Connection[Any],
) -> None:
    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    issued = forecast(c, copy, SATURDAY - timedelta(days=1))
    # Two clubs that merely play on the same day are not candidates.
    other = _fixture(c, 5, BODO, LUDOGORETS, SATURDAY, score=None, verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    c.commit()

    dry = matchday.resolve_matchday(c, DAY, apply=False)
    assert dry["outcomes"] == {"ELIGIBLE": 1}, dry
    assert _served(c, final, copy, other) == {final, copy, other}

    result = matchday.resolve_matchday(c, DAY, "Europe/London")
    assert result["resolved"] == 1 and result["remaining"] == [], result
    assert {(a["side"], a["name"]) for a in result["aliases"]} == {
        ("home", "Tottenham Hotspur FC"), ("away", "Ipswich Town")
    }  # fmt: skip
    assert _served(c, final, copy, other) == {final, other}
    assert served_fixture_for(c, copy, SATURDAY + timedelta(hours=2)) == final
    # The forecast published on the copy is kept and follows the survivor.
    assert c.execute(
        "SELECT fixture_id FROM football.product_forecasts WHERE forecast_id=%s", (issued,)
    ).fetchone() == (copy,)
    event = c.execute(
        """SELECT actor FROM football.resolution_review_events
           WHERE action='RESOLVE_DUPLICATE' ORDER BY recorded_at DESC LIMIT 1"""
    ).fetchone()
    assert event == (matchday.ACTOR,)
    assert DAY.isoformat() in result["affected_dates"]

    again = matchday.resolve_matchday(c, DAY)
    assert again["resolved"] == 0 and again["remaining"] == [], again


def test_a_similar_name_alone_is_reported_not_merged(connection: Connection[Any]) -> None:
    c = connection
    final, copy = _pair(c)  # no corroborating schedule
    c.commit()
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 0
    [left] = result["remaining"]
    assert set(left["fixture_ids"]) == {str(final), str(copy)}
    assert left["blockers"] or left["refusal"], left
    assert {f["home"] for f in left["fixtures"]} == {"Tottenham", "Tottenham Hotspur FC"}
    assert _served(c, final, copy) == {final, copy}
    assert not c.execute("SELECT 1 FROM football.product_team_aliases").fetchone()


def test_a_reversed_resolution_is_never_redone(connection: Connection[Any]) -> None:
    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    c.commit()
    assert matchday.resolve_matchday(c, DAY)["resolved"] == 1
    [submission] = _bridge(c, "duplicate_status", {"fixture_id": str(copy)})["items"]
    _bridge(c, "duplicate_reverse", {"submission_request_id": submission["request_id"],
                                     "reason": "Two matches", "request_id": str(uuid4())},
            OWNER)  # fmt: skip
    c.commit()
    assert _served(c, final, copy) == {final, copy}
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 0
    assert [r["refusal"] for r in result["remaining"]] == ["PREVIOUSLY_REVERSED_DECISION"]
    assert _served(c, final, copy) == {final, copy}


def test_candidate_pairs_need_a_selected_day_copy_and_similar_sides() -> None:
    root, season = uuid4(), uuid4()

    def row(n: int, home: str, away: str, hours: int = 0) -> dict[str, Any]:
        return {"fixture_id": UUID(int=n), "kickoff_at": SATURDAY + timedelta(hours=hours),
                "root": root, "season_id": season, "home": UUID(int=100 + n),
                "away": UUID(int=200 + n), "home_name": home, "away_name": away,
                "home_aliases": [], "away_aliases": []}  # fmt: skip

    rows = [row(1, "Tottenham", "Ipswich"), row(2, "Tottenham Hotspur", "Ipswich Town", 2),
            row(3, "Arsenal", "Chelsea"), row(4, "Tottenham", "Ipswich", 40)]  # fmt: skip
    assert matchday.candidate_pairs(rows, {UUID(int=1)}) == [(UUID(int=1), UUID(int=2))]
    assert matchday.candidate_pairs(rows, {UUID(int=3)}) == []
    assert timedelta(hours=40) > duplicates.CROSS_KICKOFF_WINDOW
