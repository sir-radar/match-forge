"""Applying and reversing a canonical-team merge, and what readers see at each cutoff."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.team_merge import apply_merge, reverse_merge

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_team_merge import (
    COMPETITION,
    HIST_PROVIDER,
    HISTORICAL,
    HISTORICAL_OPPONENTS,
    KICKOFF,
    OPERATIONAL,
    OPERATIONAL_OPPONENTS,
    OPS_PROVIDER,
    OPS_SNAPSHOT,
    SNAPSHOT,
    SNAPSHOTS,
    _fixture,
    _fixture_id,
    _seed,
)

APPROVAL = "docs/evidence/owner-decision-approve-team-merge-contract-2026-11-17.json"
# A match only the historical source holds: after the merge it is the survivor's form.
HISTORICAL_ONLY = UUID(int=9500)
HISTORICAL_ONLY_KICKOFF = KICKOFF - timedelta(days=300)


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        _make_history_eligible(c)
        c.commit()
        yield c


def _make_history_eligible(c: psycopg.Connection[Any]) -> None:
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
    _fixture(
        c,
        HISTORICAL_ONLY,
        HISTORICAL,
        HISTORICAL_OPPONENTS[0],
        HISTORICAL_ONLY_KICKOFF,
        "hist_test",
        (3, 3),
    )
    _record_history(c)


def _record_history(c: psycopg.Connection[Any]) -> None:
    c.execute(
        "SELECT football.record_product_history_decisions(ARRAY(SELECT fixture_id "
        "FROM football.product_team_match_history ORDER BY fixture_id))"
    )


def _now(c: psycopg.Connection[Any]) -> datetime:
    row = c.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    return row[0]


def _history(c: psycopg.Connection[Any], team: UUID, at: datetime) -> set[tuple[UUID, UUID]]:
    """(fixture, team ID the history names for this side) for every eligible row."""
    rows = c.execute(
        """SELECT fixture_id,CASE WHEN home_team_id=%s THEN home_team_id ELSE away_team_id END
           FROM football.product_eligible_team_history_at(%s,ARRAY[%s]::uuid[])""",
        (team, at, team),
    ).fetchall()
    return {(row[0], row[1]) for row in rows}


def _form(c: psycopg.Connection[Any], team: UUID, at: datetime) -> dict[UUID, UUID]:
    rows = c.execute(
        """SELECT fixture_id,home_team_id FROM football.product_official_team_results_at(
               %s,ARRAY[%s]::uuid[],%s,30)""",
        (at, team, KICKOFF + timedelta(days=365)),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def test_history_is_eligible_before_any_merge(connection: psycopg.Connection[Any]) -> None:
    at = _now(connection)
    historical = _history(connection, HISTORICAL, at)
    operational = _history(connection, OPERATIONAL, at)
    # Each ID sees its own copies; the club's form is split across them.
    assert {fixture for fixture, _ in historical} == {
        *(_fixture_id("historical", n) for n in range(4)),
        HISTORICAL_ONLY,
    }
    assert {fixture for fixture, _ in operational} == {
        _fixture_id("operational", n) for n in range(4)
    }


def test_plan_writes_nothing_and_apply_is_idempotent(connection: psycopg.Connection[Any]) -> None:
    planned = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=False)
    connection.commit()
    assert planned["status"] == "PLANNED" and planned["gate"]["passed"]
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_merge_decisions"
    ).fetchone() == (0,)

    applied = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)
    connection.commit()
    assert applied["status"] == "APPLIED" and applied["resolved_pairs"] == 4
    again = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)
    connection.commit()
    assert again["status"] == "ALREADY_APPLIED"
    assert again["decision_id"] == applied["decision_id"]
    assert connection.execute(
        """SELECT count(*) FILTER (WHERE resolution_status='DUPLICATE_RESOLVED' AND active),
                  count(*) FROM football.fixture_identity_resolutions"""
    ).fetchone() == (4, 4)


def test_readers_follow_the_merge_at_their_cutoff_and_back_after_reversal(
    connection: psycopg.Connection[Any],
) -> None:
    before = _now(connection)
    form_before = _form(connection, OPERATIONAL, before)
    apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)
    connection.commit()
    merged = _now(connection)

    # The survivor's history now includes the match only the historical source held,
    # under the survivor's ID, and each duplicated match once.
    history = _history(connection, OPERATIONAL, merged)
    assert history == {
        *((_fixture_id("operational", n), OPERATIONAL) for n in range(4)),
        (HISTORICAL_ONLY, OPERATIONAL),
    }
    assert _history(connection, HISTORICAL, merged) == set()
    # An earlier cutoff still sees what it saw.
    assert _history(connection, OPERATIONAL, before) == {
        (_fixture_id("operational", n), OPERATIONAL) for n in range(4)
    }
    assert {fixture for fixture, _ in _history(connection, HISTORICAL, before)} == {
        *(_fixture_id("historical", n) for n in range(4)),
        HISTORICAL_ONLY,
    }

    # Form covers the absorbed ID's fixtures and names the survivor.
    form = _form(connection, OPERATIONAL, merged)
    assert form[HISTORICAL_ONLY] == OPERATIONAL
    assert set(form) == set(form_before) | {HISTORICAL_ONLY}
    assert _form(connection, OPERATIONAL, before) == form_before

    # A fixture stored with the absorbed ID names the survivor from the merge on.
    team_at = "SELECT football.product_fixture_team_at(%s,%s,%s)"
    assert connection.execute(team_at, (HISTORICAL_ONLY, HISTORICAL, merged)).fetchone() == (
        OPERATIONAL,
    )
    assert connection.execute(team_at, (HISTORICAL_ONLY, HISTORICAL, before)).fetchone() == (
        HISTORICAL,
    )
    connection.commit()

    plan = reverse_merge(connection, HISTORICAL, APPROVAL, confirm=False)
    connection.commit()
    assert plan["status"] == "PLANNED" and plan["resolutions_to_deactivate"] == 4
    reversed_ = reverse_merge(connection, HISTORICAL, APPROVAL, confirm=True)
    connection.commit()
    assert reversed_["status"] == "REVERSED"
    after = _now(connection)
    # Each copy counts under its own ID again; nothing was deleted.
    assert _history(connection, OPERATIONAL, after) == _history(connection, OPERATIONAL, before)
    assert _history(connection, HISTORICAL, after) == _history(connection, HISTORICAL, before)
    assert _form(connection, OPERATIONAL, after) == form_before
    assert connection.execute(
        """SELECT count(*) FILTER (WHERE active), count(*)
           FROM football.fixture_identity_resolutions"""
    ).fetchone() == (0, 4)
    # The merged interval is still visible at its own cutoff.
    assert (HISTORICAL_ONLY, OPERATIONAL) in _history(connection, OPERATIONAL, merged)
    assert reverse_merge(connection, HISTORICAL, APPROVAL, confirm=True)["status"] == "NOT_MERGED"
    connection.rollback()


def test_apply_refuses_a_failed_gate_and_held_resolutions(
    connection: psycopg.Connection[Any],
) -> None:
    refused = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=False)
    assert refused["status"] == "PLANNED"
    connection.execute(
        "UPDATE football.product_fixtures SET home_score=0 WHERE fixture_id=%s",
        (_fixture_id("historical", 1),),
    )
    gate = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)
    assert gate["status"] == "REFUSED_GATE"
    connection.rollback()
    # A copy already quarantined by another decision is never overwritten.
    connection.execute(
        """INSERT INTO football.fixture_identity_resolutions
           (canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
            resolution_status,resolution_reason,evidence_json,evidence_sha256,
            resolution_version,created_at)
           VALUES(%s,%s,%s,'AMBIGUOUS_QUARANTINED','test','{}',repeat('0',64),'test',
                  clock_timestamp())""",
        (_fixture_id("historical", 2),) * 3,
    )
    connection.commit()
    held = apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)
    connection.commit()
    assert held["status"] == "REFUSED_HELD"
    assert held["blocked"] == [
        f"RESOLUTION_HELD:{_fixture_id('historical', 2)}:AMBIGUOUS_QUARANTINED"
    ]
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_merge_decisions"
    ).fetchone() == (0,)
    assert SNAPSHOT
