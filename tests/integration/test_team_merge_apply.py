"""Applying and reversing a canonical-team merge, and what readers see at each cutoff."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.team_identity_reconciliation import (
    _team_history,
    duplicate_dates,
    snapshot,
    verify,
)
from football.product.team_merge import apply_merge, census, reverse_merge
from football.providers.fotmob import FotmobLiveScore
from psycopg.conninfo import make_conninfo
from psycopg.errors import RaiseException

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_team_merge import (
    COMPETITION,
    HIST_PROVIDER,
    HISTORICAL,
    HISTORICAL_OPPONENTS,
    KICKOFF,
    OPERATIONAL,
    SEASON,
    SNAPSHOT,
    THIRD,
    _fixture,
    _fixture_id,
    _qualify_seeded_pairs,
    _record_history,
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
    _qualify_seeded_pairs(c)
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


def _whole_history(c: psycopg.Connection[Any], team: UUID) -> list[tuple[Any, ...]]:
    return c.execute(
        """SELECT competition_id, kickoff_at::date, count(*)
           FROM football.product_eligible_history_at(statement_timestamp())
           WHERE %s IN (home_team_id,away_team_id) GROUP BY 1,2""",
        (team,),
    ).fetchall()


def test_merge_checks_read_the_same_history_as_the_whole_history(
    connection: psycopg.Connection[Any],
) -> None:
    c = connection
    # A later decision moves one match onto another's day: a slot the team holds twice.
    c.execute(
        """INSERT INTO football.product_match_history_decisions
           SELECT r.* FROM (SELECT d.*, lead(d.kickoff_at) OVER (ORDER BY d.kickoff_at) AS next
                            FROM football.product_match_history_decisions d
                            WHERE d.eligible AND %s IN (d.home_team_id,d.away_team_id)
                            ORDER BY d.kickoff_at LIMIT 1) moved,
                LATERAL jsonb_populate_record(
                    NULL::football.product_match_history_decisions,
                    to_jsonb(moved) || jsonb_build_object('decision_id', gen_random_uuid(),
                        'kickoff_at', moved.next + interval '1 minute')) r""",
        (OPERATIONAL,),
    )
    c.commit()
    for team in (OPERATIONAL, HISTORICAL):
        whole = _whole_history(c, team)
        slots = {(row[0], row[1]) for row in whole if row[2] > 1}
        assert whole and duplicate_dates(c, team) == slots
        assert bool(slots) == (team == OPERATIONAL)
        assert _team_history(c, team)[0] == sum(row[2] for row in whole)
        # ``verify`` names history left on a team that should have been absorbed.
        before = snapshot(c, [team])
        assert f"ABSORBED_HISTORY_LEFT:{sum(row[2] for row in whole)}" in verify(
            c, team, team, before
        )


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
    assert census(connection, 3, knowledge_time=before)["candidate_team_pairs"] == 1
    assert census(connection, 3, knowledge_time=merged)["candidate_team_pairs"] == 0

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


def test_form_excludes_merge_members_before_limit_and_uses_merge_cutoff(
    connection: psycopg.Connection[Any],
) -> None:
    query = """SELECT fixture_id,home_team_id FROM football.product_official_team_results_at(
                   %s,ARRAY[%s]::uuid[],%s,5)"""
    cutoff = KICKOFF + timedelta(days=365)
    historical_latest = [(_fixture_id("historical", n), HISTORICAL) for n in reversed(range(4))]
    operational_latest = [(_fixture_id("operational", n), OPERATIONAL) for n in reversed(range(4))]
    before = _now(connection)
    before_rows = connection.execute(query, (before, HISTORICAL, cutoff)).fetchall()
    assert set(before_rows) == {*historical_latest, (HISTORICAL_ONLY, HISTORICAL)}

    assert (
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)["status"]
        == "APPLIED"
    )
    merged = _now(connection)
    expected = [*operational_latest, (HISTORICAL_ONLY, OPERATIONAL)]
    assert connection.execute(query, (merged, OPERATIONAL, cutoff)).fetchall() == expected
    assert connection.execute(query, (before, HISTORICAL, cutoff)).fetchall() == before_rows

    assert reverse_merge(connection, HISTORICAL, APPROVAL, confirm=True)["status"] == "REVERSED"
    assert connection.execute(query, (merged, OPERATIONAL, cutoff)).fetchall() == expected
    assert connection.execute(query, (_now(connection), HISTORICAL, cutoff)).fetchall() == [
        *historical_latest,
        (HISTORICAL_ONLY, HISTORICAL),
    ]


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


def test_merge_refreshes_upcoming_absorbed_fixtures_but_preserves_past(
    connection: psycopg.Connection[Any],
) -> None:
    # Exercise the fixture trigger independently of the eligible-history trigger.
    connection.execute(
        """CREATE OR REPLACE FUNCTION football.product_mapping_trusted(
               kind text, mapping_key uuid, canonical_key uuid)
           RETURNS boolean LANGUAGE sql STABLE AS 'SELECT false'"""
    )
    _record_history(connection)
    connection.commit()
    fixtures = [(UUID(int=9510), HISTORICAL, 2), (UUID(int=9512), HISTORICAL, -2)]
    for fixture, home, days in fixtures:
        connection.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, COMPETITION, SEASON),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures (
                fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                status, forecast_availability, updated_at, identity_status)
            VALUES (%s,%s,%s,%s,clock_timestamp() + make_interval(days=>%s),
                    'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp(),'VERIFIED')""",
            (fixture, COMPETITION, home, THIRD, days),
        )
    connection.commit()
    query = """SELECT fixture_id, generation FROM football.product_forecast_refresh_work
               WHERE fixture_id=ANY(%s)"""
    keys = [fixture for fixture, _, _ in fixtures]
    before = dict(connection.execute(query, (keys,)).fetchall())
    assert (
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)["status"]
        == "APPLIED"
    )
    merged = dict(connection.execute(query, (keys,)).fetchall())
    assert merged[keys[0]] > before[keys[0]]
    assert keys[1] not in merged
    assert reverse_merge(connection, HISTORICAL, APPROVAL, confirm=True)["status"] == "REVERSED"
    reversed_ = dict(connection.execute(query, (keys,)).fetchall())
    assert reversed_[keys[0]] > merged[keys[0]]
    assert keys[1] not in reversed_
    connection.commit()


def test_concurrent_merge_writes_one_decision(connection: psycopg.Connection[Any]) -> None:
    conninfo = make_conninfo(**connection.info.get_parameters(), password=connection.info.password)

    def run(_: int) -> dict[str, Any]:
        with psycopg.connect(conninfo) as c:
            return apply_merge(c, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, range(2)))
    assert {result["status"] for result in results} == {"APPLIED", "ALREADY_APPLIED"}
    assert len({result["decision_id"] for result in results}) == 1


def test_merge_rolls_back_after_a_fixture_resolution_fails(
    connection: psycopg.Connection[Any],
) -> None:
    connection.execute("""
        CREATE FUNCTION football.refuse_test_merge_resolution() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'fixture resolution failed';
        END;
        $$;
        CREATE TRIGGER refuse_test_merge_resolution BEFORE INSERT
        ON football.fixture_identity_resolutions
        FOR EACH ROW EXECUTE FUNCTION football.refuse_test_merge_resolution();
    """)
    before = _history(connection, HISTORICAL, _now(connection))
    with pytest.raises(RaiseException, match="fixture resolution failed"):
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_merge_decisions"
    ).fetchone() == (0,)
    assert _history(connection, HISTORICAL, _now(connection)) == before


def test_provider_reuses_existing_fixture_representative_without_rebinding_native_ids(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    member, representative = _fixture_id("historical", 0), _fixture_id("operational", 0)
    connection.execute(
        "UPDATE football.product_fixtures SET away_team_id=%s WHERE fixture_id=%s",
        (HISTORICAL_OPPONENTS[0], representative),
    )
    connection.execute(
        """INSERT INTO football.match_provider_mappings (
               match_id,provider_id,provider_match_id,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id
           ) VALUES (%s,%s,'known-match',%s,%s,'deterministic',1,%s)""",
        (member, HIST_PROVIDER, KICKOFF, KICKOFF, SNAPSHOT),
    )
    connection.commit()
    row = FotmobLiveScore(
        provider_match_id="known-match",
        provider_competition_id="league-h",
        provider_home_team_id="h1",
        provider_away_team_id="hx0",
        home_team_name="Historical",
        away_team_name="Opponent",
        kickoff_at=KICKOFF,
        status="FINISHED",
        provider_status=None,
        home_score=2,
        away_score=0,
        clock=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        cache_expires_at=None,
        observed_at=KICKOFF + timedelta(hours=3),
        provider_competition_name="Test League",
        result_score_basis="REGULATION_90",
    )
    sync = OperationalProviderSync(connection, tmp_path, provider_code="hist_test")
    assert sync._resolve_fixture(row) == member
    assert (
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)["status"]
        == "APPLIED"
    )
    assert sync._resolve_fixture(row) == representative
    assert connection.execute(
        """SELECT match_id FROM football.match_provider_mappings
           WHERE provider_id=%s AND provider_match_id='known-match' AND valid_to IS NULL""",
        (HIST_PROVIDER,),
    ).fetchone() == (member,)
    assert reverse_merge(connection, HISTORICAL, APPROVAL, confirm=True)["status"] == "REVERSED"
    assert sync._resolve_fixture(row) == member


def _scheduled_survivor_fixture(c: psycopg.Connection[Any]) -> tuple[UUID, FotmobLiveScore]:
    """A verified upcoming survivor fixture and the absorbed provider's view of it."""
    fixture, kickoff = UUID(int=9600), KICKOFF + timedelta(days=60)
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s,'VERIFIED')""",
        (fixture, COMPETITION, OPERATIONAL, THIRD, kickoff, KICKOFF),
    )
    # The historical provider knows the opponent, and still maps "h1" to the absorbed ID.
    c.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,'t1',%s,%s,'deterministic',1,%s)""",
        (THIRD, HIST_PROVIDER, KICKOFF, KICKOFF, SNAPSHOT),
    )
    c.commit()
    row = FotmobLiveScore(
        provider_match_id="new-match",
        provider_competition_id="league-h",
        provider_home_team_id="h1",
        provider_away_team_id="t1",
        home_team_name="Historical",
        away_team_name="Third",
        kickoff_at=kickoff,
        status="SCHEDULED",
        provider_status=None,
        home_score=None,
        away_score=None,
        clock=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        cache_expires_at=None,
        observed_at=kickoff - timedelta(days=2),
        provider_competition_name="Test League",
        result_score_basis="UNKNOWN",
    )
    return fixture, row


def test_provider_on_absorbed_id_reuses_survivor_fixture_until_reversal(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    fixture, row = _scheduled_survivor_fixture(connection)
    sync = OperationalProviderSync(connection, tmp_path, provider_code="hist_test")
    assert sync._resolve_fixture(row) is None
    assert (
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)["status"]
        == "APPLIED"
    )
    assert sync._resolve_fixture(row) == fixture
    assert reverse_merge(connection, HISTORICAL, APPROVAL, confirm=True)["status"] == "REVERSED"
    assert sync._resolve_fixture(row) is None


def test_provider_sync_binds_native_match_to_survivor_fixture_without_rebinding_teams(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    fixture, row = _scheduled_survivor_fixture(connection)
    assert (
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, APPROVAL, confirm=True)["status"]
        == "APPLIED"
    )
    fixtures_before = connection.execute(
        "SELECT count(*) FROM football.product_fixtures"
    ).fetchone()
    sync = OperationalProviderSync(connection, tmp_path, provider_code="hist_test")
    assert sync._resolve_fixture(row, SNAPSHOT) == fixture
    connection.commit()
    assert (
        connection.execute("SELECT count(*) FROM football.product_fixtures").fetchone()
        == fixtures_before
    )
    assert connection.execute(
        """SELECT match_id FROM football.match_provider_mappings
           WHERE provider_id=%s AND provider_match_id='new-match' AND valid_to IS NULL""",
        (HIST_PROVIDER,),
    ).fetchone() == (fixture,)
    # The native team binding still names the absorbed ID, so a reversal can use it.
    assert connection.execute(
        """SELECT team_id FROM football.team_provider_mappings
           WHERE provider_id=%s AND provider_team_id='h1' AND valid_to IS NULL""",
        (HIST_PROVIDER,),
    ).fetchall() == [(HISTORICAL,)]
    # A second observation resolves to the same fixture and writes no new binding.
    assert sync._resolve_fixture(row, SNAPSHOT) == fixture
    assert connection.execute(
        """SELECT count(*) FROM football.match_provider_mappings
           WHERE provider_id=%s AND provider_match_id='new-match'""",
        (HIST_PROVIDER,),
    ).fetchone() == (1,)
