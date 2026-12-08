"""V3 R08_ID prevention: provisional team admission (AUTHORIZE_PROVISIONAL_TEAM_ADMISSION_V1).

Every inserted product team is recorded PROVISIONAL by the database, whichever
writer inserts it. The resolver crosswalks a team whose provider schedule aligns
with an existing canonical team (schedule_corroborated_crosswalk_v1), confirms one
whose matches meet no canonical team, and the merge trigger keeps the ledger in step
with merges and their reversals.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import team_admission
from football.product import team_identity_reconciliation as reconciliation
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import isolated_database

# An hour ahead of the real clock, so teams admitted during the test are due.
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(hours=2)
COMPETITION = UUID(int=7100)
SEASON = UUID(int=7101)
CLUB = UUID(int=7102)  # the canonical club, CONFIRMED before the ledger
COPY = UUID(int=7103)  # a provider's new ID for the same club
NEW_CLUB = UUID(int=7104)  # a genuinely new club
OPPONENTS = [UUID(int=7110 + n) for n in range(3)]
FEED = UUID(int=7130)  # a provider feeding the canonical fixtures
NEWCOMER = UUID(int=7131)  # the provider that minted the new IDs
FEED_SNAPSHOT = UUID(int=7132)
NEW_SNAPSHOT = UUID(int=7133)
KICKOFF = NOW - timedelta(days=60)


def _team(c: psycopg.Connection[Any], team: UUID, name: str) -> None:
    c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
    c.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
        (team, name, KICKOFF),
    )


def _map(c: psycopg.Connection[Any], team: UUID, provider: UUID, native: str) -> None:
    snapshot = FEED_SNAPSHOT if provider == FEED else NEW_SNAPSHOT
    c.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
        (team, provider, native, KICKOFF, KICKOFF, snapshot),
    )


def _observe(
    c: psycopg.Connection[Any], match: str, home: str, away: str, kickoff: datetime
) -> None:
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (semantic_sha256,
               provider_code,provider_match_id,provider_competition_id,source_snapshot_id,
               kickoff_at,canonical_status,observed_at,stale_after,provider_home_team_id,
               provider_home_team_name,provider_away_team_id,provider_away_team_name,last_fetched_at)
           VALUES (%s,'newcomer_test',%s,'league-1',%s,%s,'FINISHED',%s,%s,%s,%s,%s,%s,%s)""",
        (
            hashlib.sha256(match.encode()).hexdigest(),
            match,
            NEW_SNAPSHOT,
            kickoff,
            KICKOFF,
            NOW,
            home,
            f"name {home}",
            away,
            f"name {away}",
            NOW,
        ),
    )


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        c.execute(
            """INSERT INTO football.providers (id,code,name,source_type)
               VALUES (%s,'feed_test','Feed','http_api'),
                      (%s,'newcomer_test','Newcomer','http_api')""",
            (FEED, NEWCOMER),
        )
        c.execute(
            """INSERT INTO football.source_snapshots (id,provider_id,source_identity,
                   source_revision,acquired_at,manifest_path,manifest_sha256,status)
               VALUES (%s,%s,'admission-test','v1',%s,'tests/a.json',%s,'validated'),
                      (%s,%s,'admission-test','v1',%s,'tests/a.json',%s,'validated')""",
            (FEED_SNAPSHOT, FEED, KICKOFF, "a" * 64, NEW_SNAPSHOT, NEWCOMER, KICKOFF, "b" * 64),
        )
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        c.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
            (SEASON, COMPETITION),
        )
        c.execute(
            """INSERT INTO football.product_competitions (competition_id,name,country,continent,
                   competition_type,season_label,availability_status,source_roles,updated_at)
               VALUES (%s,'Test League','Test','Other','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                       '{}'::jsonb,%s)""",
            (COMPETITION, KICKOFF),
        )
        for team, name in (
            (CLUB, "Club United"),
            *((o, f"Opponent {n}") for n, o in enumerate(OPPONENTS)),
        ):
            _team(c, team, name)
        # These existed before the ledger, as every production team does.
        c.execute(
            """UPDATE football.team_identity_admissions
               SET state='CONFIRMED',decided_at=%s,rule='PRE_ADMISSION_LEDGER_V1',
                   evidence='{}'::jsonb,evidence_sha256=%s""",
            (NOW, "0" * 64),
        )
        for n, opponent in enumerate(OPPONENTS):
            _map(c, opponent, NEWCOMER, f"opp-{n}")
        # Three rounds: every team plays at least the contract's three aligned matches.
        for n in range(9):
            opponent = OPPONENTS[n % 3]
            fixture = UUID(int=7200 + n)
            kickoff = KICKOFF + timedelta(days=7 * n)
            c.execute(
                "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
                (fixture, COMPETITION, SEASON),
            )
            c.execute(
                """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                       away_team_id,kickoff_at,status,home_score,away_score,
                       forecast_availability,updated_at)
                   VALUES (%s,%s,%s,%s,%s,'FINISHED',1,0,'NOT_ENOUGH_HISTORY',%s)""",
                (fixture, COMPETITION, CLUB, opponent, kickoff, KICKOFF),
            )
            # The newcomer reports the same match under its own ID for the club.
            _observe(c, f"m-{n}", "copy-1", f"opp-{n % 3}", kickoff)
        c.execute("SET application_name = 'newcomer-sync'")
        _team(c, COPY, "Club Utd")
        _map(c, COPY, NEWCOMER, "copy-1")
        c.commit()
        yield c


def _state(c: psycopg.Connection[Any], team: UUID) -> tuple[Any, ...]:
    row = c.execute(
        """SELECT state,pathway,target_team_id,rule FROM football.team_identity_admissions
           WHERE team_id=%s""",
        (team,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def test_every_inserted_team_is_admitted_provisionally_and_the_ledger_is_guarded(
    connection: psycopg.Connection[Any],
) -> None:
    assert _state(connection, COPY) == ("PROVISIONAL", "newcomer-sync", None, None)
    assert _state(connection, CLUB)[0] == "CONFIRMED"
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        connection.execute(
            "DELETE FROM football.team_identity_admissions WHERE team_id=%s", (COPY,)
        )
    connection.rollback()
    with pytest.raises(psycopg.errors.RaiseException, match="cannot move"):
        connection.execute(
            "UPDATE football.team_identity_admissions SET state='PROVISIONAL',decided_at=NULL "
            "WHERE team_id=%s",
            (CLUB,),
        )
    connection.rollback()


def test_aligned_schedule_proposes_a_crosswalk_and_the_confirmed_club_survives(
    connection: psycopg.Connection[Any],
) -> None:
    (assessed,) = team_admission.assess_due(connection, NOW)
    assert (assessed.team, assessed.outcome, assessed.target) == (COPY, "CROSSWALK", CLUB), (
        assessed.reason,
        [(n["alignment_reason"], n["alignment"]) for n in assessed.evidence["natives"]],
    )
    assert assessed.evidence["rule"] == team_admission.RULE_CROSSWALK
    assert team_admission.record(connection, [assessed]) == {"crosswalk_proposed": 1}
    connection.commit()
    assert team_admission.proposals(connection) == [(COPY, CLUB)]
    assert CLUB in {
        team for pair in reconciliation.discover(connection, None, [(COPY, CLUB)]) for team in pair
    }
    # A provisional ID never survives the canonical club it duplicates.
    assert reconciliation._survivor(connection, (COPY, CLUB)) == (CLUB, [])
    # Never confirmed while the crosswalk is pending.
    assert _state(connection, COPY)[0] == "PROVISIONAL"


def test_a_merge_crosswalks_the_admission_and_its_reversal_restores_it(
    connection: psycopg.Connection[Any],
) -> None:
    evidence = {"contract": "ProductTeamMergeV1", "gate": {"passed": True}, "thresholds": {}}
    decision = connection.execute(
        """INSERT INTO football.product_team_merge_decisions (contract,disposition,
               survivor_team_id,absorbed_team_id,evidence,evidence_sha256,approval_reference)
           VALUES ('ProductTeamMergeV1','MERGED',%s,%s,%s,%s,'test') RETURNING decision_id""",
        (CLUB, COPY, Jsonb(evidence), "1" * 64),
    ).fetchone()[0]
    assert _state(connection, COPY) == ("CROSSWALKED", "newcomer-sync", CLUB, "ProductTeamMergeV1")
    connection.execute(
        """INSERT INTO football.product_team_merge_decisions (contract,disposition,
               survivor_team_id,absorbed_team_id,evidence,evidence_sha256,approval_reference,
               reverses_decision_id)
           VALUES ('ProductTeamMergeV1','REVERSED',%s,%s,%s,%s,'test',%s)""",
        (CLUB, COPY, Jsonb(evidence), "1" * 64, decision),
    )
    assert _state(connection, COPY) == ("PROVISIONAL", "newcomer-sync", None, None)
    connection.rollback()


def test_a_club_meeting_no_canonical_team_is_confirmed_after_the_waiting_period(
    connection: psycopg.Connection[Any],
) -> None:
    connection.execute("SET application_name = 'newcomer-sync'")
    _team(connection, NEW_CLUB, "Brand New FC")
    _map(connection, NEW_CLUB, NEWCOMER, "new-1")
    for n in range(4):
        # Kickoffs no canonical fixture holds.
        _observe(
            connection, f"n-{n}", "new-1", f"opp-{n % 3}", KICKOFF + timedelta(days=7 * n, hours=3)
        )
    connection.commit()
    early = team_admission.assess(connection, NEW_CLUB, NOW, NOW)
    assert (early.outcome, early.reason) == ("DEFER", "AWAITING_OTHER_PROVIDERS")
    later = team_admission.assess(connection, NEW_CLUB, NOW - timedelta(days=8), NOW)
    assert (later.outcome, later.reason) == ("CONFIRM", "NO_CANONICAL_TEAM_ALIGNS")
    assert team_admission.record(connection, [later]) == {"confirmed": 1}
    assert _state(connection, NEW_CLUB)[0::3] == ("CONFIRMED", team_admission.RULE_NEW_CLUB)
    connection.rollback()


def test_a_name_twin_of_a_confirmed_club_is_held_for_reconciliation_not_confirmed(
    connection: psycopg.Connection[Any],
) -> None:
    # NAME_TWIN_ADMISSION_GUARD_V1: a provider covering only other matches of the same
    # club mints an ID whose schedule meets no canonical fixture.
    connection.execute("SET application_name = 'newcomer-sync'")
    _team(connection, NEW_CLUB, "Club United FC")
    _map(connection, NEW_CLUB, NEWCOMER, "new-1")
    fixture, kickoff = UUID(int=7300), KICKOFF + timedelta(days=3)
    connection.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, SEASON),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,
               forecast_availability,updated_at)
           VALUES (%s,%s,%s,%s,%s,'FINISHED',2,0,'NOT_ENOUGH_HISTORY',%s)""",
        (fixture, COMPETITION, NEW_CLUB, OPPONENTS[0], kickoff, KICKOFF),
    )
    for n in range(4):
        _observe(connection, f"t-{n}", "new-1", f"opp-{n % 3}", kickoff + timedelta(days=7 * n))
    connection.commit()
    later = team_admission.assess(connection, NEW_CLUB, NOW - timedelta(days=8), NOW)
    assert (later.outcome, later.reason) == ("DEFER", f"NAME_TWIN_IN_COMPETITION:{CLUB}")
    assert team_admission.record(connection, [later]) == {"deferred": 1}
    assert (NEW_CLUB, CLUB) in team_admission.proposals(connection)
    # The opponent it played shares its match day: only the club is a twin.
    assert team_admission.name_twins(connection, NEW_CLUB) == [CLUB]
    connection.rollback()
