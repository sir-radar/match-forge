"""JOINT_DEPENDENT_TEAM_MERGES: both clubs of a match recorded under two IDs.

Each club's copies of the match against the other are quarantined as an impossible
schedule, and only the other club's duplicate explains them, so neither pair could
merge alone. Each pair passes its own gate, the combined post-merge state settles the
quarantine, the two apply as one closure, and a refusal rolls the whole closure back.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import team_identity_reconciliation as reconciliation
from football.product import team_merge
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_v3_team_identity_reconciliation import (
    COMPETITION,
    EARLY_KICKOFF,
    OPPONENTS,
    PROVIDER_A,
    PROVIDER_B,
    _fixture,
    _mapping,
    _seed,
    _team,
)

X1, X2 = UUID(int=9801), UUID(int=9802)  # one club: provider A's and provider B's IDs
Y1, Y2 = UUID(int=9803), UUID(int=9804)  # its opponent, split the same way
MEETING = EARLY_KICKOFF + timedelta(days=200)


def _fid(n: int) -> UUID:
    return UUID(int=990000 + n)


def _quarantine(c: psycopg.Connection[Any], fixture: UUID) -> None:
    evidence = {"test": "impossible schedule"}
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED',%s,'test',%s,%s,'test',
                   true,clock_timestamp())""",
        (fixture, fixture, fixture, COMPETITION, Jsonb(evidence), "e" * 64),
    )


def _split_league(c: psycopg.Connection[Any]) -> None:
    _seed(c, late_name="Southampton")  # providers, competition, opponents (one club each)
    for team, name, provider, native in (
        (X1, "Riverton", PROVIDER_A, "x-a"),
        (X2, "Riverton", PROVIDER_B, "x-b"),
        (Y1, "Hillside", PROVIDER_A, "y-a"),
        (Y2, "Hillside", PROVIDER_B, "y-b"),
    ):
        _team(c, team, name)
        _mapping(c, team, provider, native)
    n = 0
    for offset, (first, second) in enumerate(((X1, X2), (Y1, Y2))):
        for week in range(6):  # anchored: the same opponent in both providers' copies
            kickoff = EARLY_KICKOFF + timedelta(days=7 * week, hours=3 * offset)
            _fixture(c, _fid(n), first, OPPONENTS[week], kickoff)
            _fixture(c, _fid(n + 1), second, OPPONENTS[week], kickoff)
            n += 2
    # Provider B's IDs hold one more match each, so the survivor is not a tie.
    _fixture(c, _fid(110), X2, OPPONENTS[6], EARLY_KICKOFF + timedelta(days=60))
    _fixture(c, _fid(111), Y2, OPPONENTS[7], EARLY_KICKOFF + timedelta(days=61))
    # The meeting, once per provider: each copy names the other club's own ID.
    _fixture(c, _fid(100), X1, Y1, MEETING)
    _fixture(c, _fid(101), X2, Y2, MEETING)
    _quarantine(c, _fid(100))
    c.commit()


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _split_league(c)
        yield c


def _plan(c: psycopg.Connection[Any]) -> tuple[list[reconciliation.PairEvaluation], dict[str, int]]:
    pairs = {(X1, X2): 0, (Y1, Y2): 0}
    held = reconciliation.evaluate(c, pairs, {"candidates": []})
    # Alone, each pair is held by the quarantine only the other merge explains.
    assert [item.status for item in held] == ["HELD", "HELD"]
    assert all(
        reconciliation._dependent_hold(reason) for item in held for reason in item.reasons
    ), [item.reasons for item in held]
    return reconciliation.resolve_dependent_holds(c, pairs, held)


def _root(c: psycopg.Connection[Any], team: UUID) -> UUID:
    row = c.execute(
        "SELECT football.product_team_merge_at(%s, statement_timestamp())", (team,)
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _quarantined(c: psycopg.Connection[Any]) -> bool:
    row = c.execute(
        """SELECT count(*) FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND active
             AND resolution_status='IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED'""",
        (_fid(100),),
    ).fetchone()
    return bool(row and row[0])


def test_both_sides_split_merge_as_one_closure(connection: psycopg.Connection[Any]) -> None:
    c = connection
    evaluations, stats = _plan(c)
    assert stats["closures"] == 1 and stats["closure_merges"] == 2
    assert all(item.eligible for item in evaluations)
    assert len({item.closure for item in evaluations}) == 1
    assert all(str(_fid(100)) in item.superseded for item in evaluations if X1 in item.teams)

    result = reconciliation.run_batch(c, evaluations, 1)  # a closure is never split

    assert result["stopped"] is None, result
    assert [r["apply"]["status"] for r in result["applied"]] == ["APPLIED", "APPLIED"]
    assert _root(c, X1) == _root(c, X2) and _root(c, Y1) == _root(c, Y2)
    assert not _quarantined(c)
    # Nothing is left to merge, and planning again changes nothing.
    pairs = reconciliation.merge_roots(c, {(X1, X2): 0, (Y1, Y2): 0})
    assert pairs == {}


def test_a_refused_member_rolls_the_whole_closure_back(
    connection: psycopg.Connection[Any],
) -> None:
    c = connection
    evaluations, _ = _plan(c)
    # Provider B's copy of Hillside's first match now disagrees: Y's gate fails at apply.
    c.execute("UPDATE football.product_fixtures SET home_score=4 WHERE fixture_id=%s", (_fid(13),))
    c.commit()

    result = reconciliation.run_batch(c, evaluations, 10)

    statuses = [r["apply"]["status"] for r in result["applied"]]
    assert statuses[0] == "APPLIED" and statuses[-1] != "APPLIED", statuses
    assert all(r["apply"].get("group_rolled_back") for r in result["applied"])
    assert _root(c, X1) != _root(c, X2) and _root(c, Y1) != _root(c, Y2)
    assert _quarantined(c)  # the quarantine stays until the closure can settle it


def test_a_quarantine_twin_proposes_the_split_club(connection: psycopg.Connection[Any]) -> None:
    """Nothing but the quarantine says X1 and X2 are one club: its twin shares the
    competition, the kickoff and the opponent's ID, so discovery proposes the pair."""
    c = connection
    pair = team_merge._team_pair(X1, X2)
    assert pair not in reconciliation.discover(c)
    _quarantine(c, _fid(0))  # X1 v the first opponent; X2's copy is _fid(1)
    c.commit()
    assert pair in reconciliation.discover(c)
