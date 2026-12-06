"""V3 R08_ID: RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1 team-side rules.

- An earlier duplicate resolution of the pair's own two copies, whichever copy it
  kept, is the same decision and no longer holds the merge.
- An active duplicate resolution whose copies differ only in one side's club makes
  those two teams a candidate pair, so a club's unnamed third ID is discovered.
- A schedule quarantine whose twin's opponent is an already merged copy of the same
  opponent is explained by the pair, like a twin with the identical opponent.
- AUTONOMOUS_DUPLICATE_PREREQUISITES_V1: a provisional provider-identity quarantine on
  a copy the pair explains is superseded by the merge and restored by its reversal;
  one the pair does not explain stays on its row and holds nothing; targeted discovery
  names the opponents' pair when both clubs of a match are split.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
from football.product import team_identity_reconciliation as reconciliation
from football.product.team_merge import _team_pair, apply_merge, preview, reverse_merge
from psycopg.types.json import Jsonb

from tests.integration.test_team_merge import (
    COMPETITION,
    HISTORICAL,
    HISTORICAL_OPPONENTS,
    KICKOFF,
    OPERATIONAL,
    OPERATIONAL_OPPONENTS,
    SEASON,
    _fixture,
    _fixture_id,
    _merge,
)
from tests.integration.test_team_merge_apply import APPROVAL
from tests.integration.test_team_merge_apply import connection as connection  # noqa: F401


def _resolution(
    c: psycopg.Connection[Any],
    member: UUID,
    representative: UUID,
    status: str,
    reason: str = "test",
) -> None:
    c.execute(
        "UPDATE football.fixture_identity_resolutions SET active=false "
        "WHERE member_fixture_id=%s AND active",
        (member,),
    )
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'test',true,clock_timestamp())""",
        (
            representative,
            member,
            representative,
            status,
            COMPETITION,
            reason,
            Jsonb({}),
            "c" * 64,
        ),  # fmt: skip
    )


def test_an_earlier_resolution_of_the_pairs_own_copies_is_kept(
    connection: psycopg.Connection[Any],
) -> None:
    # The same-event resolver already kept the HISTORICAL copy of match 0.
    _resolution(
        connection,
        _fixture_id("operational", 0),
        _fixture_id("historical", 0),
        "DUPLICATE_RESOLVED",
    )
    connection.commit()
    applied = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)
    connection.commit()
    assert applied["status"] == "APPLIED", applied
    assert (applied["blocked"], applied["already_resolved"], applied["resolved_pairs"]) == (
        [],
        1,
        3,
    )
    kept = connection.execute(
        """SELECT representative_fixture_id FROM football.fixture_identity_resolutions
           WHERE active AND member_fixture_id=%s""",
        (_fixture_id("operational", 0),),
    ).fetchone()
    assert kept == (_fixture_id("historical", 0),)


def test_a_duplicate_resolution_surfaces_an_unnamed_copy_of_a_club(
    connection: psycopg.Connection[Any],
) -> None:
    copy, original = UUID(int=9701), UUID(int=9702)
    for team in (copy, original):
        connection.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        connection.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
            (team, "Same Club", KICKOFF),
        )
    kickoff = KICKOFF + timedelta(days=200)
    # Two serving copies of one match (no history rows: history refuses the conflict).
    for fixture, team in ((UUID(int=9711), copy), (UUID(int=9712), original)):
        connection.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, COMPETITION, SEASON),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,home_score,away_score,
                   forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'FINISHED',1,1,'NOT_ENOUGH_HISTORY',%s)""",
            (fixture, COMPETITION, team, HISTORICAL_OPPONENTS[0], kickoff, kickoff),
        )
    _resolution(connection, UUID(int=9711), UUID(int=9712), "DUPLICATE_RESOLVED")
    connection.commit()
    assert _team_pair(copy, original) in reconciliation.discover(connection)


def test_a_quarantine_with_an_already_merged_opponent_copy_is_explained(
    connection: psycopg.Connection[Any],
) -> None:
    kickoff = KICKOFF + timedelta(days=300)
    quarantined, twin = UUID(int=9721), UUID(int=9722)
    # Both the club and its opponent were recorded under two IDs.
    _fixture(
        connection, quarantined, HISTORICAL, HISTORICAL_OPPONENTS[1], kickoff, "hist_test", (0, 0)
    )
    _fixture(connection, twin, OPERATIONAL, OPERATIONAL_OPPONENTS[1], kickoff, "ops_test", (0, 0))
    _resolution(connection, quarantined, quarantined, "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED")
    connection.commit()
    pair = (HISTORICAL, OPERATIONAL)
    assert str(quarantined) not in reconciliation.explained_quarantines(connection, pair)
    _merge(connection, HISTORICAL_OPPONENTS[1], OPERATIONAL_OPPONENTS[1])
    connection.commit()
    assert str(quarantined) in reconciliation.explained_quarantines(connection, pair)


def test_a_copy_the_gate_cannot_pair_holds_the_merge_instead_of_failing_after_it(
    connection: psycopg.Connection[Any],
) -> None:
    """30 November 2026: Reggina/Reggina 1914 recorded one match at 13:00 and 20:30
    against Cittadella/AS Cittadella, two IDs of the opponent. The gate cannot pair a
    split opponent at a different kickoff, so the merge passed and then failed its
    SURVIVOR_MATCH_TWICE check. It is now held until the copies pair."""
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=kickoff_at+interval '2 hours' "
        "WHERE fixture_id=%s",
        (_fixture_id("operational", 0),),
    )
    connection.execute(
        "UPDATE football.product_team_match_history SET kickoff_at=kickoff_at+interval '2 hours' "
        "WHERE fixture_id=%s",
        (_fixture_id("operational", 0),),
    )
    connection.commit()
    gate = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["gate"]
    assert not gate["passed"]
    assert f"UNPAIRED_SAME_DATE:{_fixture_id('operational', 0)}" in gate["failures"]
    assert f"UNPAIRED_SAME_DATE:{_fixture_id('historical', 0)}" in gate["failures"]


PROVISIONAL = ("AMBIGUOUS_QUARANTINED", "PROVISIONAL_PROVIDER_IDENTITY")


def _active(c: psycopg.Connection[Any], fixture: UUID) -> tuple[Any, ...] | None:
    return c.execute(
        """SELECT resolution_status,resolution_reason FROM football.fixture_identity_resolutions
           WHERE active AND member_fixture_id=%s""",
        (fixture,),
    ).fetchone()


def test_a_provisional_identity_quarantine_the_pair_explains_is_superseded(
    connection: psycopg.Connection[Any],
) -> None:
    held = _fixture_id("operational", 1)
    # The twin's opponent is an already merged copy of the same club.
    _merge(connection, HISTORICAL_OPPONENTS[1], OPERATIONAL_OPPONENTS[1])
    _resolution(connection, held, held, *PROVISIONAL)
    # A provisional copy of another match, which no copy under the other ID explains.
    alone = UUID(int=9731)
    _fixture(connection, alone, OPERATIONAL, OPERATIONAL_OPPONENTS[2],
             KICKOFF + timedelta(days=400), "ops_test", (1, 0))  # fmt: skip
    _resolution(connection, alone, alone, *PROVISIONAL)
    connection.commit()
    pair = (OPERATIONAL, HISTORICAL)
    explained = reconciliation.explained_quarantines(connection, pair)
    assert str(held) in explained and str(alone) not in explained
    assert not [
        r for r in reconciliation._exclusions(connection, pair) if r.startswith("ACTIVE_RES")
    ]
    applied = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True,
                          superseded_quarantines=explained)  # fmt: skip
    connection.commit()
    assert applied["status"] == "APPLIED" and applied["blocked"] == [], applied
    assert _active(connection, held)[0] in {"UNIQUE", "DUPLICATE_RESOLVED"}  # type: ignore[index]
    assert _active(connection, alone) == PROVISIONAL
    reverse_merge(connection, HISTORICAL, APPROVAL, confirm=True)
    connection.commit()
    assert _active(connection, held) == PROVISIONAL


def test_targeted_discovery_names_the_opponents_when_both_clubs_are_split(
    connection: psycopg.Connection[Any],
) -> None:
    kickoff = KICKOFF + timedelta(days=300)
    quarantined, twin = UUID(int=9741), UUID(int=9742)
    _fixture(connection, quarantined, HISTORICAL, HISTORICAL_OPPONENTS[1], kickoff,
             "hist_test", (0, 0))  # fmt: skip
    # The other provider lists the match two and a half hours later on the same day.
    _fixture(connection, twin, OPERATIONAL, OPERATIONAL_OPPONENTS[1],
             kickoff + timedelta(minutes=150), "ops_test", (0, 0))  # fmt: skip
    _resolution(connection, quarantined, quarantined, *PROVISIONAL)
    connection.commit()
    found = {
        _team_pair(*row)
        for row in connection.execute(
            reconciliation._TARGETED_TWIN_PAIRS,
            {"left": [HISTORICAL], "right": [OPERATIONAL]},
        )
    }
    assert _team_pair(HISTORICAL_OPPONENTS[1], OPERATIONAL_OPPONENTS[1]) in found
