"""ProductTeamMergeV1: append-only merge decisions and read-only merge evidence."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import team_merge
from football.product.fixture_reconciliation import _without_new_forecast_absorption
from football.product.team_identity_reconciliation import hidden
from football.product.team_merge import census, football_season, preview
from psycopg.conninfo import make_conninfo
from psycopg.errors import RaiseException
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import DATABASE_URL, isolated_database

COMPETITION = UUID(int=9100)
SEASON = UUID(int=9101)
HISTORICAL = UUID(int=9102)  # e.g. openfootball's "TSG 1899 Hoffenheim"
OPERATIONAL = UUID(int=9103)  # e.g. API-Football's "1899 Hoffenheim"
# Real duplicates split their opponents too (Bayer Leverkusen / Bayer 04 Leverkusen).
HISTORICAL_OPPONENTS = [UUID(int=9110 + n) for n in range(4)]
OPERATIONAL_OPPONENTS = [UUID(int=9140 + n) for n in range(4)]
THIRD = UUID(int=9120)
HIST_PROVIDER = UUID(int=9130)
OPS_PROVIDER = UUID(int=9131)
SNAPSHOT = UUID(int=9132)
OPS_SNAPSHOT = UUID(int=9133)
SNAPSHOTS = {HIST_PROVIDER: SNAPSHOT, OPS_PROVIDER: OPS_SNAPSHOT}
KICKOFF = datetime(2024, 9, 14, 13, 30, tzinfo=UTC)
GATE = {"min_pairs_per_season": 3}


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        _qualify_seeded_pairs(c)
        _record_history(c)
        c.commit()
        yield c


def _fixture_id(side: str, n: int) -> UUID:
    return UUID(int=(9200 if side == "historical" else 9300) + n)


def _seed(c: psycopg.Connection[Any]) -> None:
    c.execute(
        """INSERT INTO football.providers (id,code,name,source_type)
           VALUES (%s,'hist_test','Historical','http_api'),
                  (%s,'ops_test','Operational','http_api')""",
        (HIST_PROVIDER, OPS_PROVIDER),
    )
    c.execute(
        """INSERT INTO football.source_snapshots (id,provider_id,source_identity,source_revision,
               acquired_at,manifest_path,manifest_sha256,status)
           VALUES (%s,%s,'team-merge-test','v1',%s,'tests/team-merge.json',%s,'validated'),
                  (%s,%s,'team-merge-test','v1',%s,'tests/team-merge.json',%s,'validated')""",
        (
            SNAPSHOT,
            HIST_PROVIDER,
            KICKOFF - timedelta(days=30),
            "a" * 64,
            OPS_SNAPSHOT,
            OPS_PROVIDER,
            KICKOFF - timedelta(days=30),
            "c" * 64,
        ),
    )
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, COMPETITION)
    )
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,'Test League','Test','Other','LEAGUE','2024','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s)""",
        (COMPETITION, KICKOFF),
    )
    teams = [HISTORICAL, OPERATIONAL, THIRD, *HISTORICAL_OPPONENTS, *OPERATIONAL_OPPONENTS]
    for team in teams:
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
            (team, f"Team {team.int}", KICKOFF),
        )
    # Different providers know each ID; neither provider maps both.
    for team, provider, native in (
        (HISTORICAL, HIST_PROVIDER, "h1"),
        (OPERATIONAL, OPS_PROVIDER, "o1"),
    ):
        c.execute(
            """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (team, provider, native, KICKOFF, KICKOFF, SNAPSHOTS[provider]),
        )
    # Four matches recorded twice: same competition, kickoff, side and score.
    for n in range(4):
        for side, team, opponent, code in (
            ("historical", HISTORICAL, HISTORICAL_OPPONENTS[n], "hist_test"),
            ("operational", OPERATIONAL, OPERATIONAL_OPPONENTS[n], "ops_test"),
        ):
            kickoff = KICKOFF + timedelta(days=7 * n)
            _fixture(c, _fixture_id(side, n), team, opponent, kickoff, code, (2, n))


def _fixture(
    c: psycopg.Connection[Any],
    fixture: UUID,
    home: UUID,
    away: UUID,
    kickoff: datetime,
    provider_code: str,
    score: tuple[int, int],
) -> None:
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,result_score_basis,
               forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'FINISHED',%s,%s,'REGULATION_90','NOT_ENOUGH_HISTORY',%s,
                   'VERIFIED')""",
        (fixture, COMPETITION, home, away, kickoff, *score, kickoff + timedelta(hours=3)),
    )
    c.execute(
        """INSERT INTO football.product_team_match_history (fixture_id,competition_id,
               home_team_id,away_team_id,kickoff_at,home_goals,away_goals,source_provider_code,
               source_snapshot_id,source_kickoff_precision)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'EXACT')""",
        (fixture, COMPETITION, home, away, kickoff, *score, provider_code, SNAPSHOT),
    )


def _qualify_seeded_pairs(c: psycopg.Connection[Any]) -> None:
    # Identity trust has its own tests; here every retained mapping is trusted.
    c.execute(
        """CREATE OR REPLACE FUNCTION football.product_mapping_trusted(
               kind text, mapping_key uuid, canonical_key uuid)
           RETURNS boolean LANGUAGE sql STABLE AS 'SELECT true'"""
    )
    for provider, native in ((HIST_PROVIDER, "league-h"), (OPS_PROVIDER, "league-o")):
        c.execute(
            """INSERT INTO football.competition_provider_mappings
                   (competition_id,provider_id,provider_competition_id,provider_competition_scope,
                    first_seen_at,last_seen_at,mapping_method,mapping_confidence,
                    source_snapshot_id)
               VALUES (%s,%s,%s,'',%s,%s,'explicit_crosswalk',1,%s)""",
            (COMPETITION, provider, native, KICKOFF, KICKOFF, SNAPSHOTS[provider]),
        )
    for opponents, provider, prefix in (
        (HISTORICAL_OPPONENTS, HIST_PROVIDER, "hx"),
        (OPERATIONAL_OPPONENTS, OPS_PROVIDER, "ox"),
    ):
        for n, team in enumerate(opponents):
            c.execute(
                """INSERT INTO football.team_provider_mappings (team_id,provider_id,
                       provider_team_id,first_seen_at,last_seen_at,mapping_method,
                       mapping_confidence,source_snapshot_id)
                   VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
                (team, provider, f"{prefix}{n}", KICKOFF, KICKOFF, SNAPSHOTS[provider]),
            )
    # Each copy comes from its own provider's snapshot.
    c.execute(
        "UPDATE football.product_team_match_history SET source_snapshot_id=%s "
        "WHERE fixture_id=ANY(%s)",
        (OPS_SNAPSHOT, [_fixture_id("operational", n) for n in range(4)]),
    )


def _record_history(c: psycopg.Connection[Any]) -> None:
    c.execute(
        "SELECT football.record_product_history_decisions(ARRAY(SELECT fixture_id "
        "FROM football.product_team_match_history ORDER BY fixture_id))"
    )


def _merge(c: psycopg.Connection[Any], survivor: UUID, absorbed: UUID, **changes: Any) -> UUID:
    evidence = changes.pop(
        "evidence",
        {"contract": "ProductTeamMergeV1", "gate": {"passed": True}, "thresholds": GATE},
    )
    row = c.execute(
        """INSERT INTO football.product_team_merge_decisions (disposition,survivor_team_id,
               absorbed_team_id,evidence,evidence_sha256,approval_reference,reverses_decision_id)
           VALUES (%s,%s,%s,%s,%s,'owner-decision:test',%s) RETURNING decision_id""",
        (
            changes.get("disposition", "MERGED"),
            survivor,
            absorbed,
            Jsonb(evidence),
            changes.get("sha", "b" * 64),
            changes.get("reverses"),
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def _resolve(c: psycopg.Connection[Any], team: UUID, at: str = "infinity") -> UUID:
    row = c.execute(
        "SELECT football.product_team_merge_at(%s,%s::timestamptz)", (team, at)
    ).fetchone()
    assert row is not None
    return row[0]


def test_preview_passes_the_gate_and_names_the_rows_a_merge_retires(
    connection: psycopg.Connection[Any],
) -> None:
    result = preview(connection, OPERATIONAL, HISTORICAL, 3)
    evidence = result["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    assert len(evidence["pairs"]) == 4
    assert len(result["impact"]["split_opponents"]) == 4
    assert evidence["seasons"] == [
        {
            "competition_id": str(COMPETITION),
            "season": "2024-25",
            "survivor_fixtures": 4,
            "absorbed_fixtures": 4,
            "overlapping_fixtures": [4, 4],
            "exact_pairs": 4,
            "required_pairs": 3,
        }
    ]
    # The survivor keeps its own copy; the absorbed copy leaves eligible history.
    assert sorted(
        row["fixture_id"] for row in result["impact"]["history_rows_becoming_ineligible"]
    ) == [str(_fixture_id("historical", n)) for n in range(4)]
    # Read-only: nothing was recorded, and the digest is reproducible.
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_merge_decisions"
    ).fetchone() == (0,)
    assert (
        preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence_sha256"]
        == result["evidence_sha256"]
    )


def test_preview_pairs_history_only_copies_like_the_census(
    connection: psycopg.Connection[Any],
) -> None:
    # The historical source's copies have eligible history but no serving fixture,
    # as for most openfootball rows. The census pairs them, so the preview must too.
    connection.execute(
        "DELETE FROM football.product_fixtures WHERE fixture_id=ANY(%s)",
        ([_fixture_id("historical", n) for n in range(4)],),
    )
    assert census(connection, 3)["candidate_team_pairs"] == 1
    result = preview(connection, OPERATIONAL, HISTORICAL, 3)
    evidence = result["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    assert len(evidence["pairs"]) == 4
    assert {pair["status"][0] for pair in evidence["pairs"]} == {"FINISHED"}
    assert evidence["seasons"][0]["absorbed_fixtures"] == 4
    assert sorted(
        row["fixture_id"] for row in result["impact"]["history_rows_becoming_ineligible"]
    ) == [str(_fixture_id("historical", n)) for n in range(4)]


def test_preview_refuses_conflicts_meetings_shared_providers_and_thin_seasons(
    connection: psycopg.Connection[Any],
) -> None:
    # Four fixtures a side: a threshold of 5 asks for all four, which all pair.
    assert preview(connection, OPERATIONAL, HISTORICAL, 5)["evidence"]["gate"]["passed"]
    # One copy moved an hour against a split opponent: a date-level pair needs the
    # same opponent (V3 R08_ID), so only three of the four pair and the season is thin;
    # the two unpaired copies of that match also hold the merge (they would be served
    # twice after it).
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=kickoff_at+interval '1 hour' "
        "WHERE fixture_id=%s",
        (_fixture_id("operational", 3),),
    )
    assert preview(connection, OPERATIONAL, HISTORICAL, 5)["evidence"]["gate"][
        "failures"
    ] == sorted(
        [
            f"SEASON_BELOW_THRESHOLD:{COMPETITION}:2024-25:3",
            f"UNPAIRED_SAME_DATE:{_fixture_id('historical', 3)}",
            f"UNPAIRED_SAME_DATE:{_fixture_id('operational', 3)}",
        ]
    )
    connection.execute(
        "UPDATE football.product_fixtures SET home_score=0 WHERE fixture_id=%s",
        (_fixture_id("historical", 0),),
    )
    # Two IDs that play each other are two clubs.
    _fixture(
        connection,
        UUID(int=9400),
        HISTORICAL,
        OPERATIONAL,
        KICKOFF + timedelta(days=60),
        "ops_test",
        (1, 1),
    )
    connection.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,'h2',%s,%s,'deterministic',1,%s)""",
        (OPERATIONAL, HIST_PROVIDER, KICKOFF, KICKOFF, SNAPSHOT),
    )
    failures = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["gate"]["failures"]
    assert f"SCORE_CONFLICT:{_fixture_id('historical', 0)}" in failures
    assert "TEAMS_MEET:1" in failures
    assert "PROVIDER_ID_CONFLICT:hist_test" in failures
    connection.rollback()


def test_preview_ignores_unpaired_history_after_eligibility_is_revoked(
    connection: psycopg.Connection[Any],
) -> None:
    historical = _fixture_id("historical", 3)
    operational = _fixture_id("operational", 3)
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=kickoff_at+interval '1 hour' "
        "WHERE fixture_id=%s",
        (operational,),
    )
    failures = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["gate"]["failures"]
    assert failures == sorted(
        [f"UNPAIRED_SAME_DATE:{historical}", f"UNPAIRED_SAME_DATE:{operational}"]
    )

    connection.execute(
        "UPDATE football.product_fixtures SET status='AWARDED' WHERE fixture_id=%s",
        (historical,),
    )
    _record_history(connection)
    assert connection.execute(
        "SELECT eligible FROM football.product_match_history_decisions "
        "WHERE fixture_id=%s ORDER BY decided_at DESC,decision_id DESC LIMIT 1",
        (historical,),
    ).fetchone() == (False,)
    assert preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["gate"]["passed"]


def test_census_counts_consistent_duplicates_and_ignores_coincidences(
    connection: psycopg.Connection[Any],
) -> None:
    # A different match at the same kickoff with the same score is a coincidence.
    _fixture(
        connection, UUID(int=9401), THIRD, OPERATIONAL_OPPONENTS[1], KICKOFF, "ops_test", (2, 0)
    )
    # The coincidence also has fully qualified provider evidence.
    for provider, team, identifier in ((OPS_PROVIDER, THIRD, "third"),):
        connection.execute(
            """INSERT INTO football.team_provider_mappings
                (team_id,provider_id,provider_team_id,first_seen_at,last_seen_at,mapping_method,
                 mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (team, provider, identifier, KICKOFF, KICKOFF, OPS_SNAPSHOT),
        )
    connection.execute(
        "UPDATE football.product_team_match_history SET source_snapshot_id=%s WHERE fixture_id=%s",
        (OPS_SNAPSHOT, UUID(int=9401)),
    )
    result = census(connection, 3)
    assert result["same_match_pairs"] == 5
    assert result["candidate_team_pairs"] == 1
    assert result["candidates"][0]["teams"] == sorted([str(HISTORICAL), str(OPERATIONAL)])
    assert result["candidates"][0]["shared_pairs"] == 4
    # Each split opponent shares only one match, so no pair is consistent on both
    # sides yet; the coincidence never is.
    assert result["consistent_fixture_pairs"] == 0
    assert census(connection, 2)["candidate_team_pairs"] == 1
    connection.rollback()


def test_date_level_pairs_need_the_same_opponent(connection: psycopg.Connection[Any]) -> None:
    """V3 R08_ID: same date and score pair a shifted copy only against the same opponent."""
    shifted = _fixture_id("operational", 3)
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=kickoff_at+interval '1 hour' "
        "WHERE fixture_id=%s",
        (shifted,),
    )
    assert preview(connection, OPERATIONAL, HISTORICAL, 5)["evidence"]["gate"]["failures"]
    # The same opponent on both copies: the shifted copy is the same match again.
    connection.execute(
        "UPDATE football.product_fixtures SET away_team_id=%s WHERE fixture_id=%s",
        (HISTORICAL_OPPONENTS[3], shifted),
    )
    assert preview(connection, OPERATIONAL, HISTORICAL, 5)["evidence"]["gate"]["passed"]
    # Two different matches of one matchday with the same score are a coincidence.
    _fixture(
        connection,
        UUID(int=9402),
        THIRD,
        OPERATIONAL_OPPONENTS[2],
        KICKOFF + timedelta(hours=3),
        "ops_test",
        (2, 0),
    )
    _record_history(connection)
    rows = connection.execute(team_merge._HISTORY_PAIRS, (None,)).fetchall()
    assert all(THIRD not in (row[3], row[4], row[5], row[6]) for row in rows)
    connection.rollback()


def test_merge_resolves_at_its_knowledge_time_and_reverses_append_only(
    connection: psycopg.Connection[Any],
) -> None:
    before = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    merged = _merge(connection, OPERATIONAL, HISTORICAL)
    connection.commit()
    assert _resolve(connection, HISTORICAL) == OPERATIONAL
    assert _resolve(connection, OPERATIONAL) == OPERATIONAL
    # A cutoff before the decision still sees the absorbed ID as itself.
    assert _resolve(connection, HISTORICAL, before.isoformat()) == HISTORICAL
    # Rows are never rewritten or removed.
    for statement in (
        "UPDATE football.product_team_merge_decisions SET approval_reference='x'",
        "DELETE FROM football.product_team_merge_decisions",
        "TRUNCATE football.product_team_merge_decisions",
    ):
        with pytest.raises(RaiseException, match="append-only"):
            connection.execute(statement)
        connection.rollback()
    reversal = _merge(connection, OPERATIONAL, HISTORICAL, disposition="REVERSED", reverses=merged)
    connection.commit()
    assert _resolve(connection, HISTORICAL) == HISTORICAL
    assert connection.execute(
        "SELECT array_agg(disposition ORDER BY decided_at) "
        "FROM football.product_team_merge_decisions"
    ).fetchone() == (["MERGED", "REVERSED"],)
    # A reversal names the merge in force, once.
    with pytest.raises(RaiseException, match="reversal must name"):
        _merge(connection, OPERATIONAL, HISTORICAL, disposition="REVERSED", reverses=merged)
    connection.rollback()
    assert reversal


def test_merge_refuses_chains_double_merges_and_ungated_evidence(
    connection: psycopg.Connection[Any],
) -> None:
    with pytest.raises(RaiseException, match="passed gate"):
        _merge(
            connection,
            OPERATIONAL,
            HISTORICAL,
            evidence={
                "contract": "ProductTeamMergeV1",
                "gate": {"passed": False},
                "thresholds": GATE,
            },
        )
    connection.rollback()
    _merge(connection, OPERATIONAL, HISTORICAL)
    connection.commit()
    with pytest.raises(RaiseException, match="already merged"):
        _merge(connection, THIRD, HISTORICAL, sha="c" * 64)
    connection.rollback()
    # Absorbing the survivor would make a chain; merging into an absorbed ID too.
    with pytest.raises(RaiseException, match="chains are not allowed"):
        _merge(connection, THIRD, OPERATIONAL, sha="d" * 64)
    connection.rollback()
    with pytest.raises(RaiseException, match="itself absorbed"):
        _merge(connection, HISTORICAL, THIRD, sha="e" * 64)
    connection.rollback()
    # A third ID of the same club merges into the same survivor.
    _merge(connection, OPERATIONAL, THIRD, sha="f" * 64)
    connection.commit()
    assert _resolve(connection, THIRD) == OPERATIONAL
    assert json.loads(json.dumps(GATE)) == GATE


def _bare_fixture(
    c: psycopg.Connection[Any],
    fixture: UUID,
    home: UUID,
    away: UUID,
    kickoff: datetime,
    score: tuple[int, int],
) -> None:
    """A finished copy without a history row (the history guard allows one per slot)."""
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,result_score_basis,
               forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'FINISHED',%s,%s,'REGULATION_90','NOT_ENOUGH_HISTORY',%s,
                   'VERIFIED')""",
        (fixture, COMPETITION, home, away, kickoff, *score, kickoff),
    )


def _duplicate(c: psycopg.Connection[Any], member: UUID, representative: UUID) -> None:
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               resolution_reason,evidence_json,evidence_sha256,resolution_version,active,
               created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','test','{}'::jsonb,%s,'test',true,
                   clock_timestamp())""",
        (representative, member, representative, "d" * 64),
    )


def _active_duplicates(c: psycopg.Connection[Any]) -> set[tuple[UUID, UUID]]:
    return set(
        c.execute(
            """SELECT member_fixture_id,representative_fixture_id
               FROM football.fixture_identity_resolutions
               WHERE active AND resolution_status='DUPLICATE_RESOLVED'"""
        ).fetchall()
    )


def test_settled_copies_resolve_one_extra_copy_into_their_representative(
    connection: psycopg.Connection[Any],
) -> None:
    """SETTLED_DUPLICATE_COPIES_V1: a copy pairing with two copies already settled as one
    match is not ambiguous; it is resolved into their representative, and the merge
    leaves no chain."""
    settled = UUID(int=9350)
    _bare_fixture(connection, settled, OPERATIONAL, OPERATIONAL_OPPONENTS[0], KICKOFF, (2, 0))
    _duplicate(connection, settled, _fixture_id("operational", 0))
    connection.commit()
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    members = {
        (pair["absorbed_fixture_id"], pair["survivor_fixture_id"]): pair["member_fixture_id"]
        for pair in evidence["pairs"]
    }
    historical = str(_fixture_id("historical", 0))
    assert members[(historical, str(_fixture_id("operational", 0)))] == historical
    assert members[(historical, str(settled))] is None
    applied = team_merge.apply_merge(
        connection, OPERATIONAL, HISTORICAL, 3, "owner-decision:test", confirm=True
    )
    assert applied["status"] == "APPLIED", applied
    assert _active_duplicates(connection) == {
        (settled, _fixture_id("operational", 0)),
        *((_fixture_id("historical", n), _fixture_id("operational", n)) for n in range(4)),
    }


def _third_representative(c: psycopg.Connection[Any], days: int = 7) -> UUID:
    """The survivor's copy of match 1 is already served as a third ID's copy, which is
    not eligible history."""
    third = UUID(int=9351)
    _bare_fixture(c, third, THIRD, OPERATIONAL_OPPONENTS[1], KICKOFF + timedelta(days=days), (2, 1))
    _duplicate(c, _fixture_id("operational", 1), third)
    c.commit()
    return third


def test_an_eligible_copy_takes_over_from_a_third_ids_unusable_representative(
    connection: psycopg.Connection[Any],
) -> None:
    """EXTEND_TEAM_MERGE_GATES_FOR_UNRELIABLE_KICKOFFS_V1 (Kasimpasa, 29 November 2020):
    every copy ends up served as the one copy that is eligible history."""
    third = _third_representative(connection)
    absorbed = _fixture_id("historical", 1)
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    pair = next(p for p in evidence["pairs"] if p["absorbed_fixture_id"] == str(absorbed))
    assert (pair["representative_fixture_id"], pair["member_fixture_id"]) == (
        str(absorbed),
        str(third),
    )
    applied = team_merge.apply_merge(
        connection, OPERATIONAL, HISTORICAL, 3, "owner-decision:test", confirm=True
    )
    assert applied["status"] == "APPLIED", applied
    assert {(_fixture_id("operational", 1), third), (third, absorbed)} <= _active_duplicates(
        connection
    )
    connection.commit()  # The commit-time backstop accepts it.
    assert preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["gate"]["passed"]
    team_merge.reverse_merge(connection, HISTORICAL, "test reversal", confirm=True)
    connection.commit()
    assert _active_duplicates(connection) == {(_fixture_id("operational", 1), third)}


def test_a_representative_on_another_date_never_yields(
    connection: psycopg.Connection[Any],
) -> None:
    _third_representative(connection, days=8)
    pairs = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["pairs"]
    assert team_merge._blocking_resolutions(connection, pairs)[0] == [
        f"RESOLUTION_HELD:{_fixture_id('operational', 1)}:DUPLICATE_RESOLVED"
    ]


def test_a_season_without_usable_kickoffs_asks_for_no_pairs(
    connection: psycopg.Connection[Any],
) -> None:
    """EXTEND_TEAM_MERGE_GATES_FOR_UNRELIABLE_KICKOFFS_V1: one ID's 2025-26 copies are an
    hour early and flagged, or date-only; only another season can prove the club."""
    start = datetime(2025, 8, 9, 14, tzinfo=UTC)
    early = [UUID(int=9360 + n) for n in range(3)]
    for n, fixture in enumerate(early):
        kickoff = start + timedelta(days=7 * n)
        _bare_fixture(
            connection, fixture, HISTORICAL, HISTORICAL_OPPONENTS[n],
            kickoff - timedelta(hours=1), (1, n),
        )  # fmt: skip
        _bare_fixture(
            connection, UUID(int=9370 + n), OPERATIONAL, OPERATIONAL_OPPONENTS[n], kickoff, (1, n)
        )
    connection.commit()
    below = f"SEASON_BELOW_THRESHOLD:{COMPETITION}:2025-26:0"

    def failures(minimum: int = 3) -> list[str]:
        gate: dict[str, list[str]] = preview(connection, OPERATIONAL, HISTORICAL, minimum)[
            "evidence"
        ]["gate"]
        return gate["failures"]

    assert failures() == [below]  # Plain kickoff disagreement is never excused.
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (datetime(2025, 8, 9, 23, 59, 59, 999999, tzinfo=UTC), early[0]),
    )
    connection.execute(
        """INSERT INTO football.product_result_quarantines (fixture_id,reason,evidence)
           VALUES (%s,'OPERATOR_HOLD','{"categories":"KICKOFF_ERROR"}')""",
        (early[1],),
    )
    assert failures() == [below]  # One copy still has a usable kickoff.
    connection.execute(
        """INSERT INTO football.product_result_quarantines (fixture_id,reason,evidence)
           VALUES (%s,'OPERATOR_HOLD',
                   '{"categories":"DUPLICATE_OF_ELIGIBLE_TWIN+KICKOFF_ERROR"}')""",
        (early[2],),
    )
    assert failures() == []
    assert below in failures(5)  # No season shows the minimum.
    connection.execute(
        "UPDATE football.product_fixtures SET home_score=4 WHERE fixture_id=%s", (early[2],)
    )
    assert failures() == [below]  # The copies disagree on a score.


def test_a_third_ids_representative_settles_the_pair_with_its_history(
    connection: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A survivor copy already served as a third ID's eligible copy resolves the absorbed
    copy there too."""
    third = _third_representative(connection)
    absorbed = _fixture_id("historical", 1)
    monkeypatch.setattr(team_merge, "_in_history", lambda c, terminals: {absorbed, third})
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    pair = next(p for p in evidence["pairs"] if p["absorbed_fixture_id"] == str(absorbed))
    assert (pair["representative_fixture_id"], pair["member_fixture_id"]) == (
        str(third),
        str(absorbed),
    )
    assert team_merge._blocking_resolutions(connection, evidence["pairs"])[0] == []


def test_both_copies_served_as_a_third_ids_copy_settle_the_pair(
    connection: psycopg.Connection[Any],
) -> None:
    """SHARED_REPRESENTATIVE_SETTLES_PAIR_V1: a club split over three IDs whose two
    copies of a match already resolve into the third ID's copy is not held."""
    third = UUID(int=9352)
    _bare_fixture(
        connection, third, THIRD, OPERATIONAL_OPPONENTS[1], KICKOFF + timedelta(days=7), (2, 1)
    )
    _duplicate(connection, _fixture_id("operational", 1), third)
    _duplicate(connection, _fixture_id("historical", 1), third)
    connection.commit()
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert team_merge._blocking_resolutions(connection, evidence["pairs"])[0] == []


def test_seasons_ask_for_pairs_only_where_both_ids_play(
    connection: psycopg.Connection[Any],
) -> None:
    """SEASON_OVERLAP_WINDOW_V1: one ID covering August and the other March of the same
    season cannot pair; another season must still show the minimum."""
    august, march = datetime(2025, 8, 9, 14, tzinfo=UTC), datetime(2026, 3, 7, 14, tzinfo=UTC)
    for n in range(3):
        for team, start, code, base in (
            (HISTORICAL, august, "hist_test", 9360),
            (OPERATIONAL, march, "ops_test", 9370),
        ):
            _fixture(
                connection,
                UUID(int=base + n),
                team,
                THIRD,
                start + timedelta(days=7 * n),
                code,
                (1, n),
            )
    _record_history(connection)
    connection.commit()
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    later = next(row for row in evidence["seasons"] if row["season"] == "2025-26")
    assert (later["overlapping_fixtures"], later["required_pairs"]) == ([0, 0], 0)
    unproven = preview(connection, OPERATIONAL, HISTORICAL, 5)["evidence"]["gate"]["failures"]
    assert f"SEASON_WINDOWS_DISJOINT:{COMPETITION}:2025-26" in unproven


def test_exclusions_hold_only_disputed_results_and_upcoming_copies(
    connection: psycopg.Connection[Any],
) -> None:
    """CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1: a quarantine that only marks a duplicate
    copy, and an upcoming fixture no other ID of the club could also hold, leave the
    merge alone; a disputed result or an upcoming copy under the other ID still hold."""
    from football.product.team_identity_reconciliation import _exclusions

    teams = (OPERATIONAL, HISTORICAL)
    quarantine = """INSERT INTO football.product_result_quarantines (fixture_id,reason,evidence)
                    VALUES (%s,'OPERATOR_HOLD',%s)"""
    connection.execute(
        quarantine,
        (_fixture_id("historical", 0), Jsonb({"categories": "DUPLICATE_OF_ELIGIBLE_TWIN"})),
    )
    release = """UPDATE football.product_result_quarantines SET released_at=clock_timestamp(),
                     release_reason='test' WHERE released_at IS NULL"""
    for categories, holds in (
        ("DUPLICATE_OF_INELIGIBLE_TWIN+KICKOFF_ERROR", False),
        ("KICKOFF_ERROR", True),
        ("CONFIRMED_CORRUPT_SCORE", True),
        ("DUPLICATE_OF_INELIGIBLE_TWIN+CONFIRMED_CORRUPT_SCORE", True),
    ):
        connection.execute(
            quarantine, (_fixture_id("historical", 1), Jsonb({"categories": categories}))
        )
        expected = [f"QUARANTINED_RESULT:{HISTORICAL}"] if holds else []
        assert _exclusions(connection, teams) == expected, categories
        connection.execute(release)

    upcoming = datetime.now(UTC) + timedelta(days=3)
    for fixture, team, offset in (
        (UUID(int=9380), HISTORICAL, 0),
        (UUID(int=9381), OPERATIONAL, 30),
    ):
        connection.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, COMPETITION, SEASON),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at,
                   identity_status)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s,'PROVISIONAL')""",
            (fixture, COMPETITION, team, THIRD, upcoming + timedelta(days=offset), upcoming),
        )
    # Thirty days apart: no other ID of the club could hold the same match.
    assert _exclusions(connection, teams) == []
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (upcoming + timedelta(hours=2), UUID(int=9381)),
    )
    assert sorted(_exclusions(connection, teams)) == [
        f"PROVISIONAL_UPCOMING_FIXTURE:{HISTORICAL}",
        f"PROVISIONAL_UPCOMING_FIXTURE:{OPERATIONAL}",
    ]


def test_football_season_buckets_july_to_june() -> None:
    assert football_season(datetime(2024, 7, 1, tzinfo=UTC)) == "2024-25"
    assert football_season(datetime(2025, 6, 30, tzinfo=UTC)) == "2024-25"
    assert football_season(datetime(2099, 8, 1, tzinfo=UTC)) == "2099-00"


def _forecast(c: psycopg.Connection[Any], fixture: UUID) -> None:
    forecast_id = uuid4()
    row = c.execute(
        "SELECT kickoff_at FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone()
    assert row is not None
    created_at = row[0] - timedelta(days=1)  # MVP forecasts are stored before kickoff
    c.execute(
        """INSERT INTO football.product_forecasts
           (forecast_id,semantic_sha256,fixture_id,model_label,model_algorithm_version,
            model_artifact_sha256,created_at,football_cutoff,knowledge_cutoff,knowledge_mode,
            expected_home_goals,expected_away_goals,probabilities,score_matrix,payload_sha256,
            publication_mode,forecast_horizon,predictive_input_snapshot_sha256,
            context_snapshot_sha256,revision_reason_codes,new_information_ids)
           VALUES (%s,md5(%s::text)||md5(%s::text),%s,'MVP_FORECAST','test-only',%s,%s,%s,%s,
                   'bitemporal',1.2,1.1,'{}','[]',%s,'MVP_OWNER_AUTHORIZED','24H',%s,%s,
                   '["INITIAL_FORECAST"]','[]')""",
        (
            forecast_id, forecast_id, fixture, fixture, "f" * 64, created_at, created_at,
            created_at, "1" * 64, "2" * 64, "3" * 64,
        ),
    )  # fmt: skip


def _unverify(c: psycopg.Connection[Any], fixture: UUID) -> None:
    c.execute(
        "UPDATE football.product_fixtures SET identity_status='PROVISIONAL' WHERE fixture_id=%s",
        (fixture,),
    )


def _resolve_into(c: psycopg.Connection[Any], member: UUID, representative: UUID) -> None:
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (
               canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
               resolution_status,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','test','{}',repeat('a',64),'test',true,now())""",
        (representative, member, representative),
    )


def test_lineage_serves_a_forecast_bearing_absorbed_copy(
    connection: psycopg.Connection[Any],
) -> None:
    held = _fixture_id("historical", 0)
    _forecast(connection, held)
    _forecast(connection, _fixture_id("operational", 0))
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    pair = next(p for p in evidence["pairs"] if p["absorbed_fixture_id"] == str(held))
    assert pair["representative_fixture_id"] == str(_fixture_id("operational", 0))
    assert pair["member_fixture_id"] == str(held)
    assert pair["forecasts"] == [True, True]


def test_impact_counts_the_forecasts_each_team_is_served(
    connection: psycopg.Connection[Any],
) -> None:
    """Counted by one lookup per fixture; must equal the join over every forecast."""
    _forecast(connection, _fixture_id("historical", 0))
    _forecast(connection, _fixture_id("operational", 0))
    _forecast(connection, _fixture_id("operational", 1))
    counts = {
        team: connection.execute(
            """SELECT count(*) FROM football.product_prematch_forecasts pf
               JOIN football.product_fixtures f USING (fixture_id)
               WHERE %s IN (f.home_team_id, f.away_team_id)""",
            (team,),
        ).fetchone()
        for team in (OPERATIONAL, HISTORICAL)
    }
    impact = team_merge._impact(connection, OPERATIONAL, HISTORICAL)["teams"]
    assert (impact["survivor"]["forecasts"],) == counts[OPERATIONAL] != (0,)
    assert (impact["absorbed"]["forecasts"],) == counts[HISTORICAL]
    assert isinstance(impact["survivor"]["forecasts"], int)


def test_an_unverified_survivor_copy_swaps_or_holds(
    connection: psycopg.Connection[Any],
) -> None:
    held, survivor = _fixture_id("historical", 0), _fixture_id("operational", 0)
    _forecast(connection, held)
    _unverify(connection, survivor)
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    pair = next(p for p in evidence["pairs"] if p["absorbed_fixture_id"] == str(held))
    assert pair["representative_fixture_id"] == str(held)
    # An unverified copy's forecasts follow it into a verified one: the swap serves both.
    _forecast(connection, survivor)
    evidence = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert evidence["gate"] == {"passed": True, "failures": []}
    # Another season at another kickoff: lineage serves neither direction, so it holds.
    pair = {
        "absorbed_fixture": held,
        "survivor_fixture": survivor,
        "competition_id": COMPETITION,
        "kickoff_at": KICKOFF,
        "absorbed_status": "FINISHED",
        "survivor_status": "FINISHED",
        "absorbed_home": 2,
        "absorbed_away": 0,
        "survivor_home": 2,
        "survivor_away": 0,
        "same_side": True,
        "same_kickoff": False,
        "absorbed_in_history": True,
        "survivor_in_history": True,
        "absorbed_forecasts": True,
        "survivor_forecasts": True,
        "absorbed_lineage": (SEASON, True, True),
        "survivor_lineage": (uuid4(), True, False),
    }
    outcome = team_merge._classify_pair(pair)
    assert outcome.failures == (f"FORECASTS_ON_ABSORBED_COPY:{held}",)


def test_a_served_copy_is_never_resolved_into_a_history_only_copy() -> None:
    """Cottbus–Nürnberg (16 Oct 2026): the survivor's copy was an archive row with no
    product fixture; hiding the served copy behind it stranded its final (#900)."""
    served, archive = uuid4(), uuid4()
    pair = {
        "absorbed_fixture": served,
        "survivor_fixture": archive,
        "competition_id": COMPETITION,
        "kickoff_at": KICKOFF,
        "absorbed_status": "FINISHED",
        "survivor_status": "FINISHED",
        "absorbed_home": 1,
        "absorbed_away": 1,
        "survivor_home": 1,
        "survivor_away": 1,
        "same_side": True,
        "same_kickoff": True,
        "absorbed_in_history": False,
        "survivor_in_history": True,
        "absorbed_forecasts": False,
        "survivor_forecasts": False,
        "absorbed_lineage": (SEASON, True, False),
        "survivor_lineage": (SEASON, False, False),
    }
    # The archive row keeps the eligible history; nothing hides the served copy.
    outcome = team_merge._classify_pair(pair)
    assert outcome.failures == () and outcome.ineligible is None
    assert outcome.record["member_fixture_id"] is None
    assert outcome.record["representative_fixture_id"] == str(archive)
    # When the served copy is eligible history it represents; the archive row retires.
    pair["absorbed_in_history"] = True
    outcome = team_merge._classify_pair(pair)
    assert outcome.record["representative_fixture_id"] == str(served)
    assert outcome.record["member_fixture_id"] == str(archive)
    assert outcome.ineligible == {
        "fixture_id": str(archive),
        "representative_fixture_id": str(served),
    }


def test_an_applied_merge_leaves_every_forecast_served(
    connection: psycopg.Connection[Any],
) -> None:
    held = _fixture_id("historical", 0)
    _forecast(connection, held)
    before = hidden(connection, OPERATIONAL, HISTORICAL)
    applied = team_merge.apply_merge(
        connection, OPERATIONAL, HISTORICAL, 3, "owner-decision:test", confirm=True
    )
    assert applied["status"] == "APPLIED", applied
    connection.commit()  # the forecast backstop runs at commit
    after = hidden(connection, OPERATIONAL, HISTORICAL)
    assert before == after == {"forecast": frozenset(), "result": frozenset()}
    assert connection.execute(
        """SELECT l.fixture_id FROM football.product_forecast_lineage l
           JOIN football.product_prematch_forecasts p ON p.forecast_id=l.forecast_id
           WHERE l.origin_fixture_id=%s""",
        (held,),
    ).fetchall() == [(_fixture_id("operational", 0),)]


def test_hidden_names_a_forecast_lineage_does_not_serve(
    connection: psycopg.Connection[Any],
) -> None:
    held, other = _fixture_id("historical", 0), _fixture_id("operational", 0)
    _forecast(connection, held)
    _resolve_into(connection, held, other)
    assert hidden(connection, OPERATIONAL, HISTORICAL)["forecast"] == frozenset()
    _unverify(connection, other)
    assert len(hidden(connection, OPERATIONAL, HISTORICAL)["forecast"]) == 1
    connection.rollback()  # the backstop would refuse this state at commit


def _refused(c: psycopg.Connection[Any], reason: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match=reason):
        c.commit()
    c.rollback()


def _set_active(c: psycopg.Connection[Any], member: UUID, active: bool) -> None:
    c.execute(
        "UPDATE football.fixture_identity_resolutions SET active=%s WHERE member_fixture_id=%s",
        (active, member),
    )


def test_the_database_refuses_a_resolution_that_hides_forecasts(
    connection: psycopg.Connection[Any],
) -> None:
    held, other = _fixture_id("historical", 0), _fixture_id("operational", 0)
    _forecast(connection, held)
    _unverify(connection, other)
    connection.commit()
    _resolve_into(connection, held, other)
    _refused(connection, "FORECASTS_UNVERIFIED")
    # Served by lineage under a verified successor: allowed.
    member, representative = _fixture_id("historical", 1), _fixture_id("operational", 1)
    _forecast(connection, member)
    _resolve_into(connection, member, representative)
    connection.commit()
    # Reactivating a recorded pair is judged like a new resolution.
    _set_active(connection, member, False)
    _unverify(connection, representative)
    connection.commit()
    _set_active(connection, member, True)
    _refused(connection, "FORECASTS_UNVERIFIED")


def test_changes_downstream_of_a_served_member_cannot_hide_it(
    connection: psycopg.Connection[Any],
) -> None:
    member, representative = _fixture_id("historical", 1), _fixture_id("operational", 1)
    _forecast(connection, member)
    _resolve_into(connection, member, representative)
    connection.commit()
    # The representative becomes unverified, moves season, or is quarantined.
    _unverify(connection, representative)
    _refused(connection, "FORECASTS_UNVERIFIED")
    season = uuid4()
    connection.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (season, COMPETITION)
    )
    connection.commit()
    connection.execute(
        "UPDATE football.matches SET season_id=%s WHERE id=%s", (season, representative)
    )
    connection.commit()  # a parallel season row at the same kickoff is the same event
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=kickoff_at+interval '1 hour' "
        "WHERE fixture_id=%s",
        (representative,),
    )
    _refused(connection, "NO_LINEAGE")
    connection.execute(
        """INSERT INTO football.fixture_identity_resolutions (
               canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
               resolution_status,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,'AMBIGUOUS_QUARANTINED','test','{}',repeat('a',64),'test-q',
                   true,now())""",
        (representative, representative, representative),
    )
    _refused(connection, "NO_LINEAGE")


def test_dependents_written_onto_a_hidden_copy_must_be_served(
    connection: psycopg.Connection[Any],
) -> None:
    member, representative = _fixture_id("historical", 0), _fixture_id("operational", 0)
    _unverify(connection, representative)
    _resolve_into(connection, member, representative)  # nothing to hide yet
    connection.commit()
    _forecast(connection, member)
    _refused(connection, "FORECASTS_UNVERIFIED")


def test_a_rolled_back_savepoint_takes_its_hiding_write_with_it(
    connection: psycopg.Connection[Any],
) -> None:
    held, other = _fixture_id("historical", 0), _fixture_id("operational", 0)
    _forecast(connection, held)
    _unverify(connection, other)
    connection.commit()
    connection.execute("SAVEPOINT interrupted")
    _resolve_into(connection, held, other)
    connection.execute("ROLLBACK TO SAVEPOINT interrupted")
    connection.commit()  # the outer transaction keeps nothing to refuse
    assert hidden(connection, OPERATIONAL, HISTORICAL)["forecast"] == frozenset()


def test_an_untouched_legacy_hidden_copy_does_not_block_other_work(
    connection: psycopg.Connection[Any],
) -> None:
    held, other = _fixture_id("historical", 0), _fixture_id("operational", 0)
    connection.execute("SET session_replication_role = replica")  # seed pre-backstop state
    _forecast(connection, held)
    _unverify(connection, other)
    _resolve_into(connection, held, other)
    connection.execute("SET session_replication_role = DEFAULT")
    connection.commit()
    season = uuid4()  # a change reaching the legacy copy's representative
    connection.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (season, COMPETITION)
    )
    connection.execute("UPDATE football.matches SET season_id=%s WHERE id=%s", (season, other))
    connection.commit()


def test_a_concurrent_commit_cannot_leave_lineage_stale(
    connection: psycopg.Connection[Any],
) -> None:
    upstream, middle = _fixture_id("historical", 0), _fixture_id("operational", 0)
    downstream = _fixture_id("historical", 1)
    _forecast(connection, upstream)
    _unverify(connection, downstream)
    connection.execute(  # the same final on every copy: only the forecasts are at stake
        "UPDATE football.product_fixtures SET away_score=0 WHERE fixture_id=%s", (downstream,)
    )
    connection.commit()
    errors: list[BaseException] = []

    def resolve_upstream() -> None:
        # Started while the other writer is uncommitted; it waits for that commit and
        # must then judge the chain that commit created.
        try:
            _resolve_into(connection, upstream, middle)
            connection.commit()
        except psycopg.Error as error:
            connection.rollback()
            errors.append(error)

    url = make_conninfo(DATABASE_URL, dbname=connection.info.dbname)
    with psycopg.connect(url) as other:
        _resolve_into(other, middle, downstream)  # nothing on middle to hide
        writer = threading.Thread(target=resolve_upstream)
        writer.start()
        writer.join(timeout=2)  # usually blocked behind the uncommitted writer
        try:
            other.commit()
        except psycopg.Error as error:  # the writer committed first: this one is judged
            other.rollback()
            errors.append(error)
        writer.join(timeout=60)
    assert not writer.is_alive()
    # Whichever commits second sees the other's chain and is refused.
    assert len(errors) == 1 and isinstance(errors[0], psycopg.errors.CheckViolation)
    assert "FORECASTS_UNVERIFIED" in str(errors[0])


def test_a_resolution_never_hides_a_contradicting_final(
    connection: psycopg.Connection[Any],
) -> None:
    member, representative = _fixture_id("historical", 0), _fixture_id("operational", 0)
    connection.execute(
        "UPDATE football.product_fixtures SET home_score=home_score+1 WHERE fixture_id=%s",
        (representative,),
    )
    connection.commit()
    _resolve_into(connection, member, representative)
    _refused(connection, "RESULT_CONFLICT")


def test_crosswalk_keeps_verified_forecasts_off_unverified_copies(
    connection: psycopg.Connection[Any],
) -> None:
    held, other = _fixture_id("historical", 0), _fixture_id("operational", 0)
    plain = (_fixture_id("historical", 1), _fixture_id("operational", 1))
    _forecast(connection, held)
    pair = (None, None, None, KICKOFF, "FINISHED", KICKOFF, "FINISHED", KICKOFF)
    rows = [
        (held, other, *pair[2:], True),  # the forecast copy would be the member
        (other, held, *pair[2:], True),  # the forecast copy stays representative
        (*plain, *pair[2:], False),
    ]
    with connection.cursor() as cursor:
        assert _without_new_forecast_absorption(cursor, rows) == rows  # lineage serves all
        _unverify(connection, other)
        kept = _without_new_forecast_absorption(cursor, rows)
    assert [(row[0], row[1]) for row in kept] == [(other, held), plain]
    # A final the representative contradicts is never hidden either.
    connection.execute(
        "UPDATE football.product_fixtures SET away_score=5 WHERE fixture_id=%s", (plain[1],)
    )
    with connection.cursor() as cursor:
        assert _without_new_forecast_absorption(cursor, [rows[2]]) == []
    connection.rollback()


def test_a_resolution_never_strands_the_only_final(connection: psycopg.Connection[Any]) -> None:
    member, representative = _fixture_id("historical", 0), _fixture_id("operational", 0)
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='SCHEDULED',home_score=NULL,away_score=NULL WHERE fixture_id=%s""",
        (representative,),
    )
    connection.commit()
    _resolve_into(connection, member, representative)
    _refused(connection, "RESULT_STRANDED")


def _awarded_survivor_copy(
    c: psycopg.Connection[Any], status: str = "AWARDED"
) -> tuple[UUID, UUID]:
    """The 30 April 2023 shape: the absorbed copy FINISHED but not eligible history (here
    unverified), the survivor copy AWARDED with the same score, so the merge serves the
    AWARDED copy and resolves the FINISHED one into it."""
    absorbed, survivor = _fixture_id("historical", 0), _fixture_id("operational", 0)
    _unverify(c, absorbed)
    c.execute(
        "UPDATE football.product_fixtures SET status=%s WHERE fixture_id=%s", (status, survivor)
    )
    _record_history(c)
    c.commit()
    return absorbed, survivor


def _review_claims(c: psycopg.Connection[Any], fixture: UUID) -> tuple[str | None, list[Any]]:
    row = c.execute(
        """SELECT s.status, coalesce(d.evidence->'conflicts','[]')
           FROM football.product_result_review_status s
           CROSS JOIN LATERAL (
               SELECT evidence FROM football.product_result_review_revisions r
               WHERE r.case_id=s.case_id AND r.origin='DETECTED'
               ORDER BY recorded_at DESC, revision_id DESC LIMIT 1) d
           WHERE s.fixture_id=%s""",
        (fixture,),
    ).fetchone()
    return (row[0], row[1]) if row else (None, [])


def _verify_merge(c: psycopg.Connection[Any]) -> list[str]:
    """R08's after-merge checks for merging HISTORICAL into OPERATIONAL."""
    from football.product import team_identity_reconciliation as reconciliation

    before = reconciliation.snapshot(c, [OPERATIONAL, HISTORICAL]) | {
        "hidden": {HISTORICAL: hidden(c, OPERATIONAL, HISTORICAL)}
    }
    applied = team_merge.apply_merge(
        c, OPERATIONAL, HISTORICAL, 3, "owner-decision:test", confirm=True
    )
    assert applied["status"] == "APPLIED", applied
    failures = reconciliation.verify(c, OPERATIONAL, HISTORICAL, before)
    lost = before["evidence"] - reconciliation.result_evidence(c, before["evidence_fixtures"])
    return failures + ([f"RESULT_EVIDENCE_LOST:{len(lost)}"] if lost else [])


def test_a_finished_copy_served_by_an_awarded_copy_merges_and_keeps_both_claims(
    connection: psycopg.Connection[Any],
) -> None:
    """#1163: the merge goes ahead; the FINISHED claim stays on its own copy, attributed
    to its source, and the served fixture's result review case lists it. Nothing is
    rewritten to make the statuses agree, and a reversal clears the claim again."""
    absorbed, survivor = _awarded_survivor_copy(connection)
    pair = next(
        p
        for p in preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["pairs"]
        if p["absorbed_fixture_id"] == str(absorbed)
    )
    assert pair["status"] == ["FINISHED", "AWARDED"]
    assert pair["representative_fixture_id"] == str(survivor)
    assert _verify_merge(connection) == []
    connection.commit()
    # Both claims are kept, each on its own copy with its own source.
    assert connection.execute(
        """SELECT fixture_id, status, home_score, away_score FROM football.product_fixtures
           WHERE fixture_id=ANY(%s) ORDER BY fixture_id""",
        ([absorbed, survivor],),
    ).fetchall() == [(absorbed, "FINISHED", 2, 0), (survivor, "AWARDED", 2, 0)]
    status, claims = _review_claims(connection, survivor)
    assert status == "NEEDS_ADMIN_REVIEW"
    assert claims == [
        {"kind": "RESULT_STATUS_CONFLICT", "provider": "hist_test", "provider_match_id": None,
         "fixture_id": str(absorbed), "status": "FINISHED", "score_basis": "REGULATION_90",
         "home": 2, "away": 0, "snapshot_id": str(SNAPSHOT),
         "observed_at": claims[0]["observed_at"]}
    ]  # fmt: skip
    # The AWARDED interpretation is served, and stays out of played-match history.
    assert connection.execute(
        """SELECT count(*) FROM football.product_eligible_team_history_at(
               statement_timestamp(), ARRAY[%s]::uuid[]) WHERE fixture_id=ANY(%s)""",
        (OPERATIONAL, [absorbed, survivor]),
    ).fetchone() == (0,)
    # Repeated synchronisation records nothing twice.
    for fixture in (survivor, absorbed):
        assert connection.execute(
            "SELECT football.refresh_result_review(%s)", (fixture,)
        ).fetchone() == ("UNCHANGED",)
    connection.execute(
        "UPDATE football.product_fixtures SET updated_at=now() WHERE fixture_id=%s", (absorbed,)
    )
    assert _review_claims(connection, survivor)[1] == claims
    # A reversal ends the shared identity, and with it the claim on the served fixture.
    team_merge.reverse_merge(connection, HISTORICAL, "owner-decision:test", confirm=True)
    assert _review_claims(connection, survivor) == ("NO_LONGER_CONFLICTING", [])


def test_a_lost_claim_or_an_unserved_final_still_fails_the_merge(
    connection: psycopg.Connection[Any],
) -> None:
    """#1163: the after-merge check passes only on a recorded, attributed claim."""
    _absorbed, survivor = _awarded_survivor_copy(connection)
    # Without the review record the FINISHED claim is not kept: the result is hidden.
    for table, trigger in (
        ("fixture_identity_resolutions", "detect_result_review_resolution"),
        ("product_fixture_successors", "detect_result_review_successor"),
        ("product_fixtures", "detect_result_review_fixture"),
    ):
        connection.execute(f"ALTER TABLE football.{table} DISABLE TRIGGER {trigger}")
    assert _verify_merge(connection) == ["RESULTS_HIDDEN:1"]
    connection.rollback()
    # Evidence that disappears is reported even when no result is hidden.
    from football.product import team_identity_reconciliation as reconciliation

    fixtures = [survivor]
    before = reconciliation.result_evidence(connection, fixtures)
    connection.execute(
        """UPDATE football.product_fixtures SET status='SCHEDULED',home_score=NULL,
               away_score=NULL,result_score_basis='UNKNOWN' WHERE fixture_id=%s""",
        (survivor,),
    )
    assert before - reconciliation.result_evidence(connection, fixtures) == {f"copy:{survivor}"}
    connection.rollback()


@pytest.mark.parametrize(
    ("status", "survivor_score", "failure"),
    [("ABANDONED", None, "FINAL_RESULT_UNSERVED"), ("AWARDED", 3, "SCORE_CONFLICT")],
)
def test_a_status_difference_never_excuses_an_unserved_final_or_a_score_conflict(
    connection: psycopg.Connection[Any], status: str, survivor_score: int | None, failure: str
) -> None:
    absorbed, survivor = _awarded_survivor_copy(connection, status)
    if survivor_score is not None:
        connection.execute(
            "UPDATE football.product_fixtures SET home_score=%s WHERE fixture_id=%s",
            (survivor_score, survivor),
        )
    gate = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]["gate"]
    assert f"{failure}:{absorbed}" in gate["failures"] and not gate["passed"]
