"""V3 R08_ID: group merges, the quarantine scope rule and the survivor tie-break.

APPROVE_TEAM_GROUP_MERGE_QUARANTINE_SCOPE_AND_SURVIVOR_TIEBREAK_V1: three IDs of
one club merge into one survivor atomically when every member passes on its own;
one failing member holds the whole group; a quarantine the duplicate caused is
superseded and comes back on reversal; with every survivor check abstaining the
ID with more eligible history survives.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import team_identity_reconciliation as reconciliation
from football.product.team_merge import _team_pair, reverse_merge
from psycopg.types.json import Jsonb

from tests.integration.provider_control import admit_provider
from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_team_merge import (
    COMPETITION,
    HISTORICAL,
    KICKOFF,
    OPERATIONAL,
    OPS_SNAPSHOT,
    SEASON,
    _fixture_id,
    _record_history,
    _seed,
)
from tests.integration.test_team_merge import _fixture as _fixture_with_history
from tests.integration.test_team_merge_apply import _make_history_eligible

THIRD_COPY = UUID(int=9160)  # a third provider's ID for the same club
THIRD_OPPONENTS = [UUID(int=9170 + n) for n in range(4)]
TWIN_OPPONENT = UUID(int=9180)
TWINS = (UUID(int=9650), UUID(int=9651))  # HISTORICAL and OPERATIONAL copies of one match
TWIN_KICKOFF = KICKOFF + timedelta(days=100)


def _third_id(n: int) -> UUID:
    return UUID(int=9600 + n)


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        _make_history_eligible(c)
        for team in (THIRD_COPY, *THIRD_OPPONENTS, TWIN_OPPONENT):
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            c.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
                (team, f"Team {team.int}", KICKOFF),
            )
        # A third source records the club's four matches again under its own IDs.
        admit_provider(c, "third_test")
        for n in range(4):
            _fixture_with_history(
                c,
                _third_id(n),
                THIRD_COPY,
                THIRD_OPPONENTS[n],
                KICKOFF + timedelta(days=7 * n),
                "third_test",
                (2, n),
            )
        c.execute(
            "UPDATE football.product_team_match_history SET source_snapshot_id=%s "
            "WHERE fixture_id=ANY(%s)",
            (OPS_SNAPSHOT, [_third_id(n) for n in range(4)]),
        )
        _record_history(c)
        c.commit()
        yield c


PAIRS = {_team_pair(HISTORICAL, OPERATIONAL): 0, _team_pair(OPERATIONAL, THIRD_COPY): 0}


def _members(c: psycopg.Connection[Any]) -> list[reconciliation.PairEvaluation]:
    members = reconciliation.evaluate(c, dict(PAIRS), {"candidates": []})
    assert len(members) == 2 and len({member.group for member in members}) == 1
    return members


def test_group_merges_every_member_into_one_survivor_atomically(
    connection: psycopg.Connection[Any],
) -> None:
    members = _members(connection)
    # Every survivor check abstains; HISTORICAL has more eligible history (tie-break).
    assert {member.survivor for member in members} == {HISTORICAL}
    assert all(member.eligible for member in members), [m.reasons for m in members]

    # The worker applies the plan as saved between its phases.
    restored = [reconciliation.PairEvaluation.from_record(m.record()) for m in members]
    assert [r.record() for r in restored] == [m.record() for m in members]
    result = reconciliation.run_batch(connection, restored, 3)

    assert result["stopped"] is None
    assert [row["apply"]["status"] for row in result["applied"]] == ["APPLIED", "APPLIED"]
    decisions = connection.execute(
        """SELECT absorbed_team_id,approval_reference,decision_id,evidence_sha256
           FROM football.product_team_merge_decisions
           WHERE disposition='MERGED' AND survivor_team_id=%s ORDER BY absorbed_team_id""",
        (HISTORICAL,),
    ).fetchall()
    assert {row[0] for row in decisions} == {OPERATIONAL, THIRD_COPY}
    assert all(row[1].startswith(reconciliation.GROUP_CONTRACT) for row in decisions)
    persisted = {str(row[0]): (str(row[2]), row[3]) for row in decisions}
    counts_sql = """SELECT (SELECT count(*) FROM football.product_team_merge_decisions),
                           (SELECT count(*) FROM football.fixture_identity_resolutions)"""
    counts = connection.execute(counts_sql).fetchone()
    # A rerun of the same plan (a worker stopped before saving) changes nothing and
    # counts the committed group against the limit, leaving later units alone.
    later_pair = reconciliation.PairEvaluation.from_record(
        restored[0].record() | {"group": None, "group_teams": []}
    )
    again = reconciliation.run_batch(connection, [*restored, later_pair], 2)
    assert again["stopped"] is None
    assert [row["apply"]["status"] for row in again["applied"]] == [
        "ALREADY_APPLIED",
        "ALREADY_APPLIED",
    ]
    assert not any(row.get("reversed") for row in again["applied"])
    assert {
        row["apply"]["absorbed_team_id"]: (
            row["apply"]["decision_id"],
            row["apply"]["evidence_sha256"],
        )
        for row in again["applied"]
    } == persisted
    assert connection.execute(counts_sql).fetchone() == counts
    assert connection.execute(
        "SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'"
    ).fetchone() == (0,)

    truncated = reconciliation.run_batch(connection, restored[:1], 3)
    assert truncated["applied"][0]["apply"]["status"] == "REFUSED_LINEAGE_CHANGED"
    substituted = reconciliation.PairEvaluation.from_record(
        restored[0].record() | {"evidence_sha256": "f" * 64}
    )
    refused = reconciliation.run_batch(connection, [substituted, restored[1]], 3)
    assert refused["applied"][0]["apply"]["status"] == "REFUSED_LINEAGE_CHANGED"
    substituted = reconciliation.PairEvaluation.from_record(
        restored[0].record() | {"teams": [str(HISTORICAL), str(TWIN_OPPONENT)]}
    )
    refused = reconciliation.run_batch(connection, [substituted, restored[1]], 3)
    assert refused["applied"][0]["apply"]["status"] == "REFUSED_LINEAGE_CHANGED"
    assert connection.execute(counts_sql).fetchone() == counts
    # Re-planning the merged club finds nothing left to do.
    assert all(
        "EARLIER_MERGE_DECISION" in " ".join(member.reasons) for member in _members(connection)
    )
    reverse_merge(connection, THIRD_COPY, "test reversal", confirm=True)
    connection.commit()
    reversed_counts = connection.execute(counts_sql).fetchone()
    refused = reconciliation.run_batch(connection, restored, 3)
    assert refused["applied"][0]["apply"]["status"] == "REFUSED_LINEAGE_CHANGED"
    assert connection.execute(counts_sql).fetchone() == reversed_counts


def test_one_failing_member_holds_the_whole_group(connection: psycopg.Connection[Any]) -> None:
    for n in range(4):
        connection.execute(
            "UPDATE football.product_fixtures SET home_score=9 WHERE fixture_id=%s",
            (_third_id(n),),
        )
    connection.commit()
    members = _members(connection)
    assert not any(member.eligible for member in members)
    assert all("GROUP_MEMBER_HELD" in member.reasons for member in members)
    assert reconciliation.run_batch(connection, members, 10) == {
        "applied": [],
        "stopped": None,
        "review_required": False,
        "reversals": [],
        "lock_waits": 0,
        "longest_unit_seconds": 0.0,
    }
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_merge_decisions"
    ).fetchone() == (0,)


def test_a_member_awaiting_evidence_leaves_the_others_to_merge(
    connection: psycopg.Connection[Any],
) -> None:
    """CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1: a member held only for evidence still to
    come (here unscored copies) does not hold the members that pass; a conflict does."""
    connection.execute(
        """UPDATE football.product_fixtures SET status='SCHEDULED',home_score=NULL,
               away_score=NULL WHERE fixture_id=ANY(%s)""",
        ([_third_id(n) for n in range(4)],),
    )
    connection.commit()
    members = {
        member.absorbed: member
        for member in reconciliation.evaluate(connection, dict(PAIRS), {"candidates": []})
    }
    passing = next(member for member in members.values() if member.eligible)
    pending = members[THIRD_COPY]
    assert not pending.eligible and "GROUP_MEMBER_PENDING" in pending.reasons
    assert any(reason.startswith("UNSCORED_PAIR") for reason in pending.reasons)
    assert passing.group_teams == tuple(sorted({passing.survivor, passing.absorbed}))
    result = reconciliation.run_batch(connection, list(members.values()), 3)
    assert [row["apply"]["status"] for row in result["applied"]] == ["APPLIED"]
    assert connection.execute(
        "SELECT array_agg(absorbed_team_id) FROM football.product_team_merge_decisions"
    ).fetchone() == ([passing.absorbed],)


def _quarantine(c: psycopg.Connection[Any], fixture: UUID) -> None:
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED',NULL,
                   'TEAM_TIMESTAMP_CONFLICT_AFTER_EXACT_CLUSTER_RESOLUTION',%s,%s,'test',true,
                   clock_timestamp())""",
        (fixture, fixture, fixture, Jsonb({}), "f" * 64),
    )


def _serving_only(c: psycopg.Connection[Any], fixture: UUID, home: UUID) -> None:
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,result_score_basis,
               forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'FINISHED',1,1,'REGULATION_90','NOT_ENOUGH_HISTORY',%s,
                   'VERIFIED')""",
        (fixture, COMPETITION, home, TWIN_OPPONENT, TWIN_KICKOFF, TWIN_KICKOFF),
    )


def test_a_quarantine_the_duplicate_caused_is_superseded_and_restored_on_reversal(
    connection: psycopg.Connection[Any],
) -> None:
    # HISTORICAL and OPERATIONAL recorded one match twice: the opponent "plays twice".
    _serving_only(connection, TWINS[0], HISTORICAL)
    _serving_only(connection, TWINS[1], OPERATIONAL)
    for fixture in TWINS:
        _quarantine(connection, fixture)
    connection.commit()
    club = (HISTORICAL, OPERATIONAL, THIRD_COPY)
    assert reconciliation.explained_quarantines(connection, club) == {str(f) for f in TWINS}
    # IDs that are not one club do not explain it.
    assert not reconciliation.explained_quarantines(connection, (HISTORICAL, THIRD_COPY))
    members = _members(connection)
    assert all(member.eligible for member in members), [m.reasons for m in members]

    assert reconciliation.run_batch(connection, members, 3)["stopped"] is None
    active = dict(
        connection.execute(
            """SELECT member_fixture_id,resolution_status FROM football.fixture_identity_resolutions
               WHERE active AND member_fixture_id=ANY(%s)""",
            (list(TWINS),),
        ).fetchall()
    )
    # The absorbed copy resolves to the survivor's; the survivor's copy serves again.
    assert active == {TWINS[1]: "DUPLICATE_RESOLVED", TWINS[0]: "UNIQUE"}

    for absorbed in (THIRD_COPY, OPERATIONAL):
        reverse_merge(connection, absorbed, "test reversal", confirm=True)
    connection.commit()
    restored = dict(
        connection.execute(
            """SELECT member_fixture_id,resolution_status FROM football.fixture_identity_resolutions
               WHERE active AND member_fixture_id=ANY(%s)""",
            (list(TWINS),),
        ).fetchall()
    )
    assert restored == {fixture: "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED" for fixture in TWINS}


def test_an_unrelated_quarantine_still_holds(connection: psycopg.Connection[Any]) -> None:
    _quarantine(connection, _fixture_id("historical", 1))
    connection.commit()
    members = _members(connection)
    assert not any(member.eligible for member in members)
