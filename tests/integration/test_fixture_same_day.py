"""Same-day duplicates (owner rule 2026-12-06): one pairing on one UTC day is one match.

A date-only copy (23:59:59.999999) and a copy an hour out beside the real kickoff merge
into one served fixture whose forecasts, predictions and finals stay served; anything
that contradicts one match is refused and changes nothing.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, time, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.fixture_lineage import served_fixture_for
from football.product.fixture_same_day import RESOLUTION_VERSION, resolve_same_day, reverse
from psycopg import Connection

from tests.integration.test_fixture_duplicate_reports import _soccerway
from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    OPPONENTS_A,
    SATURDAY,
    SPURS_A,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database

DATE_ONLY = SATURDAY.replace(hour=23, minute=59, second=59, microsecond=999999)


@pytest.fixture
def c() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _hidden_by_rule(c: Connection[Any]) -> set[UUID]:
    return {
        row[0]
        for row in c.execute(
            """SELECT member_fixture_id FROM football.fixture_identity_resolutions
               WHERE active AND resolution_version=%s""",
            (RESOLUTION_VERSION,),
        )
    }


def test_a_date_only_copy_merges_and_keeps_its_forecast_served(c: Connection[Any]) -> None:
    assert DATE_ONLY.timetz().replace(tzinfo=None) == time(23, 59, 59, 999999)
    real = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 1), verified=True)
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, DATE_ONLY, score=(2, 1), verified=True)
    issued = forecast(c, copy, SATURDAY - timedelta(days=1))
    c.commit()

    [record] = resolve_same_day(c)
    assert record["refusal"] is None and record["written"] == 1
    assert record["representative_id"] == str(real)
    c.commit()
    assert _hidden_by_rule(c) == {copy}
    # Forecasts and accepted predictions follow the merge across the kickoff time.
    lineage = c.execute(
        "SELECT forecast_id FROM football.product_prematch_forecasts WHERE fixture_id=%s",
        (real,),
    ).fetchall()
    assert issued in {row[0] for row in lineage}
    assert c.execute("SELECT football.external_fixture_representative(%s)", (copy,)).fetchone() == (
        real,
    )
    # The copy's provider still reporting the copy's kickoff routes to the served fixture.
    assert served_fixture_for(c, copy, DATE_ONLY) == real
    # The next sync finds nothing to do: no merge and reversal loop.
    assert resolve_same_day(c) == []

    assert reverse(c, [copy]) == 1
    c.commit()
    assert _hidden_by_rule(c) == set()


def test_scheduled_copies_an_hour_apart_merge_into_the_verified_one(c: Connection[Any]) -> None:
    verified = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True)
    shifted = _fixture(
        c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(hours=1), score=None, verified=False
    )
    c.commit()
    [record] = resolve_same_day(c)
    assert record["representative_id"] == str(verified) and record["written"] == 1
    c.commit()
    assert _hidden_by_rule(c) == {shifted}


def test_contradictions_are_refused_and_change_nothing(c: Connection[Any]) -> None:
    _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 1), verified=True)
    _fixture(c, 2, SPURS_A, IPSWICH_A, DATE_ONLY, score=(1, 1), verified=True)
    # Another day: one team also plays someone else that day.
    sunday = SATURDAY + timedelta(days=1)
    _fixture(c, 3, IPSWICH_A, SPURS_A, sunday, score=None, verified=True)
    _fixture(c, 4, IPSWICH_A, SPURS_A, sunday + timedelta(hours=2), score=None, verified=False)
    _fixture(c, 5, IPSWICH_A, OPPONENTS_A[0], sunday + timedelta(hours=5), score=None,
             verified=True)  # fmt: skip
    c.commit()
    refusals = {record["refusal"] for record in resolve_same_day(c)}
    assert refusals == {"FINAL_SCORES_DISAGREE", "TEAM_PLAYS_ANOTHER_FIXTURE_THAT_DAY"}
    c.commit()
    assert _hidden_by_rule(c) == set()


def test_the_backstop_refusal_is_recorded_without_blocking_other_days(
    c: Connection[Any],
) -> None:
    # Only the unverified copy holds the final, so the final must stay on it and the
    # verified copy's forecast would move onto an unverified fixture: refused unwritten.
    holder = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True)
    forecast(c, holder, SATURDAY - timedelta(days=1))
    _fixture(c, 2, SPURS_A, IPSWICH_A, DATE_ONLY, score=(2, 1), verified=False)
    sunday = SATURDAY + timedelta(days=1)
    _fixture(c, 3, IPSWICH_A, SPURS_A, sunday, score=None, verified=True)
    _fixture(c, 4, IPSWICH_A, SPURS_A, sunday + timedelta(hours=1), score=None, verified=False)
    c.commit()
    records = {record["day"]: record for record in resolve_same_day(c)}
    refused = records[SATURDAY.date().isoformat()]["refusal"]
    assert refused == "VERIFIED_DEPENDENTS_ON_UNVERIFIED_REPRESENTATIVE"
    assert records[sunday.date().isoformat()]["written"] == 1


def _kickoff(c: Connection[Any], fixture: UUID) -> datetime:
    row = c.execute(
        "SELECT kickoff_at FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone()
    assert row is not None
    return row[0]


def test_the_merged_fixture_takes_the_soccerway_kickoff_until_reversed(
    c: Connection[Any],
) -> None:
    # The copy holding the final is not assumed to hold the right kickoff.
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 1), verified=True)
    later = SATURDAY + timedelta(hours=1)
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, later, score=None, verified=True)
    _soccerway(c, copy, "sw-same-day", later)
    c.commit()

    [record] = resolve_same_day(c)
    assert record["refusal"] is None and record["representative_id"] == str(final)
    correction = record["kickoff_correction"]
    assert (correction["status"], correction["authority"]) == ("APPLIED", "SOCCERWAY")
    c.commit()
    assert _kickoff(c, final) == later
    assert c.execute(
        """SELECT status,prior_kickoff_at,kickoff_at,resolution_version
           FROM football.fixture_kickoff_corrections WHERE fixture_id=%s""",
        (final,),
    ).fetchone() == ("APPLIED", SATURDAY, later, RESOLUTION_VERSION)

    assert reverse(c, [copy]) == 1
    c.commit()
    assert _kickoff(c, final) == SATURDAY
    # A reversed merge is never redone automatically.
    [again] = resolve_same_day(c)
    assert again["refusal"] == "PREVIOUSLY_REVERSED_DECISION"
    assert _hidden_by_rule(c) == set()


def test_a_copy_listed_under_a_merged_away_team_is_the_same_match(c: Connection[Any]) -> None:
    split = UUID(int=49699)
    c.execute("INSERT INTO football.teams (id) VALUES (%s)", (split,))
    c.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,'Spurs',now())",
        (split,),
    )
    # The merge's own gate is tested in test_team_merge; seed only its outcome here.
    c.execute("SET LOCAL session_replication_role = replica")
    c.execute(
        """INSERT INTO football.product_team_merge_decisions (disposition,survivor_team_id,
               absorbed_team_id,evidence,evidence_sha256,approval_reference)
           VALUES ('MERGED',%s,%s,'{}',repeat('b',64),'test')""",
        (SPURS_A, split),
    )
    c.execute("SET LOCAL session_replication_role = DEFAULT")
    real = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 0), verified=True)
    later = SATURDAY + timedelta(minutes=30)
    copy = _fixture(c, 2, split, IPSWICH_A, later, score=(1, 0), verified=True)
    c.commit()

    [record] = resolve_same_day(c)
    assert record["refusal"] is None and record["representative_id"] == str(real)
    c.commit()
    assert _hidden_by_rule(c) == {copy}
    assert served_fixture_for(c, copy, later) == real
