"""ProductFixtureSameEventV2 on a disposable database (Issue #496).

The schedule evidence, edges, resolution writes, UNIQUE supersession, reversal and
downstream exclusion run in SQL, so they are checked here against real tables.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_reconciliation, official_sources
from football.product.competition_structure import RoundStructure
from football.product.external_predictions import ImportedPrediction, import_predictions
from football.product.fixture_reconciliation import drain_same_event_queue
from football.product.fixture_same_event import (
    MIN_CORROBORATING_KICKOFFS,
    RESOLUTION_VERSION,
    census,
    classify_clusters,
    resolve_new_fixtures,
    resolve_same_event_fixtures,
    reverse,
    team_evidence,
)
from football.product.resolution_cases import case_detail
from psycopg import Connection
from psycopg.types.json import Jsonb

from tests.integration.test_migration_20261122024430 import _feed, _reader, _scope
from tests.integration.test_team_identity_correction import isolated_database

LEAGUE = UUID(int=49600)
SEASON = UUID(int=49601)
PROVIDER_A, PROVIDER_B = UUID(int=49602), UUID(int=49603)
SNAPSHOT, SNAPSHOT_B = UUID(int=49604), UUID(int=49605)
SNAPSHOTS = {PROVIDER_A: SNAPSHOT, PROVIDER_B: SNAPSHOT_B}
SATURDAY = datetime(2026, 11, 21, 15, tzinfo=UTC)
# One club under each provider's ID: Tottenham / Tottenham Hotspur, Ipswich / Ipswich Town.
SPURS_A, SPURS_B = UUID(int=49610), UUID(int=49611)
IPSWICH_A, IPSWICH_B = UUID(int=49612), UUID(int=49613)
# Earlier opponents, split the same way, and two clubs that only coincide.
OPPONENTS_A = [UUID(int=49620 + n) for n in range(4)]
OPPONENTS_B = [UUID(int=49630 + n) for n in range(4)]
BODO, LUDOGORETS = UUID(int=49640), UUID(int=49641)
UNION_SG, PLZEN = UUID(int=49642), UUID(int=49643)

_SERVED = """SELECT count(*) FROM football.product_serving_fixtures
             WHERE competition_id=%s AND kickoff_at=%s"""


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _seed(c: Connection[Any]) -> None:
    c.execute(
        """INSERT INTO football.providers (id,code,name,source_type)
           VALUES (%s,'same_event_a','Provider A','http_api'),
                  (%s,'same_event_b','Provider B','http_api')""",
        (PROVIDER_A, PROVIDER_B),
    )
    c.execute(
        """INSERT INTO football.source_snapshots (id,provider_id,source_identity,source_revision,
               acquired_at,manifest_path,manifest_sha256,status)
           VALUES (%s,%s,'same-event-test','v1',%s,'tests/same-event.json',%s,'validated'),
                  (%s,%s,'same-event-test','v1',%s,'tests/same-event.json',%s,'validated')""",
        (
            SNAPSHOT, PROVIDER_A, SATURDAY - timedelta(days=60), "e" * 64,
            SNAPSHOT_B, PROVIDER_B, SATURDAY - timedelta(days=60), "f" * 64,
        ),
    )  # fmt: skip
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (LEAGUE,))
    c.execute("INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, LEAGUE))
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,'Premier League','England','Europe','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s)""",
        (LEAGUE, SATURDAY),
    )
    teams = [
        SPURS_A, SPURS_B, IPSWICH_A, IPSWICH_B, BODO, LUDOGORETS, UNION_SG, PLZEN,
        *OPPONENTS_A, *OPPONENTS_B,
    ]  # fmt: skip
    for team in teams:
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
            (team, f"Team {team.int}", SATURDAY),
        )


def _fixture(
    c: Connection[Any],
    number: int,
    home: UUID,
    away: UUID,
    kickoff: datetime,
    *,
    score: tuple[int, int] | None,
    verified: bool,
    provider: UUID | None = None,
) -> UUID:
    fixture = UUID(int=49700 + number)
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, LEAGUE, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,result_score_basis,
               forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'NOT_ENOUGH_HISTORY',%s,%s)""",
        (
            fixture,
            LEAGUE,
            home,
            away,
            kickoff,
            "FINISHED" if score else "SCHEDULED",
            *(score or (None, None)),
            "REGULATION_90" if score else "UNKNOWN",
            kickoff + timedelta(hours=3),
            "VERIFIED" if verified else "PROVISIONAL",
        ),
    )
    if provider is not None:
        c.execute(
            """INSERT INTO football.match_provider_mappings (match_id,provider_id,
                   provider_match_id,first_seen_at,last_seen_at,mapping_method,
                   mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (fixture, provider, str(number), kickoff, kickoff, SNAPSHOTS[provider]),
        )
    return fixture


def forecast(c: Connection[Any], fixture: UUID, created_at: datetime) -> UUID:
    """Publish one MVP forecast for the fixture, issued at ``created_at``."""
    forecast_id = uuid4()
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
            created_at, "1" * 64, forecast_id.hex * 2, "3" * 64,
        ),
    )  # fmt: skip
    return forecast_id


def _earlier_schedule(c: Connection[Any], weeks: int) -> None:
    """Both providers record Tottenham's and Ipswich's earlier matches, opponents split too."""
    for week in range(1, weeks + 1):
        kickoff = SATURDAY - timedelta(days=7 * week)
        opponent = week - 1
        _fixture(c, 10 * week, SPURS_A, OPPONENTS_A[opponent], kickoff, score=(week, 0),
                 verified=True)  # fmt: skip
        _fixture(c, 10 * week + 1, SPURS_B, OPPONENTS_B[opponent], kickoff, score=(week, 0),
                 verified=False)  # fmt: skip
        later = kickoff + timedelta(hours=2)
        _fixture(c, 10 * week + 2, OPPONENTS_A[opponent], IPSWICH_A, later, score=(0, week),
                 verified=True)  # fmt: skip
        _fixture(c, 10 * week + 3, OPPONENTS_B[opponent], IPSWICH_B, later, score=(0, week),
                 verified=False)  # fmt: skip


def _tottenham_ipswich(c: Connection[Any]) -> tuple[UUID, UUID]:
    verified = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                        provider=PROVIDER_A)  # fmt: skip
    split = _fixture(c, 2, SPURS_B, IPSWICH_B, SATURDAY, score=(2, 0), verified=False,
                     provider=PROVIDER_B)  # fmt: skip
    return verified, split


def _served(c: Connection[Any]) -> int:
    row = c.execute(_SERVED, (LEAGUE, SATURDAY)).fetchone()
    assert row is not None
    return int(row[0])


def _census(c: Connection[Any], *, apply: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    output = io.StringIO()
    summary = census(c, output, start=None, end=None, apply=apply, batch_size=50)
    records = [json.loads(line) for line in output.getvalue().splitlines()]
    return summary, [record for record in records if record.get("kind") != "summary"]


def test_schedule_evidence_counts_agreements_and_contradictions(
    connection: Connection[Any],
) -> None:
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    evidence = team_evidence(connection, [(SPURS_A, SPURS_B), (IPSWICH_B, IPSWICH_A)])
    spurs = evidence[frozenset((SPURS_A, SPURS_B))]
    assert len(spurs.agreeing) == MIN_CORROBORATING_KICKOFFS
    assert (spurs.contradictions, spurs.different) == (0, False)
    assert len(evidence[frozenset((IPSWICH_A, IPSWICH_B))].agreeing) == 3
    # The full-history scan finds the same pairs.
    assert team_evidence(connection, None)[frozenset((SPURS_A, SPURS_B))] == spurs


def test_both_sides_split_resolves_once_supersedes_unique_and_reverses(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    verified, split = _tottenham_ipswich(connection)
    connection.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,resolution_reason,
               evidence_json,evidence_sha256,resolution_version,active,created_at)
           VALUES (%s,%s,%s,'UNIQUE','one real match',%s,%s,'RealFixtureIdentityV1',true,%s)""",
        (split, split, split, Jsonb({}), "0" * 64, SATURDAY),
    )
    connection.commit()
    assert _served(connection) == 2

    summary, records = _census(connection, apply=False)
    (cluster,) = [r for r in records if set(r["fixtures"]) == {str(verified), str(split)}]
    assert cluster["classification"] == "AUTO_ELIGIBLE"
    assert cluster["links"][0]["home"] == cluster["links"][0]["away"] == "CORROBORATED"
    assert summary["member_rows_written"] == 0 and _served(connection) == 2

    held = case_detail(connection, tmp_path, f"fixture_record:{split}")["same_event"]
    assert (held["status"], held["representative_fixture_id"]) == ("AUTO_ELIGIBLE", str(verified))
    assert held["round_structure_rule_version"] == RoundStructure.rule_version

    with connection.transaction():
        assert resolve_new_fixtures(connection, [split]) == 1
    assert _served(connection) == 1
    resolved = case_detail(connection, tmp_path, f"fixture_record:{split}")["same_event"]
    assert resolved["status"] == "AUTO_RESOLVED" and "--reverse" in resolved["reversal"]
    assert connection.execute(
        """SELECT representative_fixture_id,resolution_version,
                  evidence_json->>'round_structure_rule_version' FROM
           football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
        (split,),
    ).fetchone() == (verified, RESOLUTION_VERSION, RoundStructure.rule_version)

    # Replays, the scoped pass and the full census write nothing more.
    with connection.transaction():
        assert resolve_new_fixtures(connection, [split, verified]) == 0
        assert resolve_same_event_fixtures(connection) == 0
    assert _census(connection, apply=True)[0]["member_rows_written"] == 0
    assert _served(connection) == 1

    # Reversal restores the UNIQUE row and is never re-applied automatically.
    assert reverse(connection, [split]) == 1
    assert connection.execute(
        """SELECT resolution_status,resolution_version FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND active""",
        (split,),
    ).fetchone() == ("UNIQUE", "RealFixtureIdentityV1")
    with connection.transaction():
        assert resolve_new_fixtures(connection, [split]) == 0
    assert _served(connection) == 2


def test_round_stage_conflict_blocks_write_and_agreement_records_rule(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    verified, split = _tottenham_ipswich(connection)
    connection.execute(
        "UPDATE football.product_fixtures SET round_name='Clausura - 21' WHERE fixture_id=%s",
        (verified,),
    )
    connection.execute(
        "UPDATE football.product_fixtures SET round_name='Apertura - 21' WHERE fixture_id=%s",
        (split,),
    )
    connection.commit()

    conflict = case_detail(connection, tmp_path, f"fixture_record:{split}")["same_event"]
    assert conflict["status"] == "CONFLICT"
    assert conflict["reasons"] == ["ROUND_CONFLICT"]
    assert conflict["round_structure_rule_version"] == RoundStructure.rule_version
    with connection.transaction():
        assert resolve_new_fixtures(connection, [split]) == 0

    with connection.transaction():
        connection.execute(
            "UPDATE football.product_fixtures SET round_name=%s WHERE fixture_id=%s",
            ("Clausura - Round 21", split),
        )
        assert resolve_new_fixtures(connection, [split]) == 1
    assert connection.execute(
        """SELECT representative_fixture_id, resolution_version,
                  evidence_json->>'round_structure_rule_version'
           FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
        (split,),
    ).fetchone() == (verified, RESOLUTION_VERSION, RoundStructure.rule_version)


def test_resolved_member_leaves_eligible_history_once(connection: Connection[Any]) -> None:
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    verified, split = _tottenham_ipswich(connection)
    for fixture, home, away in ((verified, SPURS_A, IPSWICH_A), (split, SPURS_B, IPSWICH_B)):
        connection.execute(
            """INSERT INTO football.product_team_match_history (fixture_id,competition_id,
                   home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
                   source_provider_code,source_snapshot_id,source_kickoff_precision)
               VALUES (%s,%s,%s,%s,%s,2,0,'same_event_a',%s,'EXACT')""",
            (fixture, LEAGUE, home, away, SATURDAY, SNAPSHOT),
        )
    with connection.transaction():
        assert resolve_new_fixtures(connection, [split]) == 1
    duplicate = connection.execute(
        "SELECT football.product_fixture_is_duplicate_member(%s),"
        " football.product_fixture_is_duplicate_member(%s)",
        (split, verified),
    ).fetchone()
    assert duplicate == (True, False)


def _seed_final_occurrence(c: Connection[Any]) -> tuple[UUID, UUID]:
    c.execute(
        """UPDATE football.product_teams SET name='Stabæk U19' WHERE team_id=ANY(%s)""",
        ([IPSWICH_A, IPSWICH_B],),
    )
    c.execute("UPDATE football.product_teams SET name='HJK U19' WHERE team_id=%s", (SPURS_A,))
    representative = _fixture(
        c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(5, 1), verified=True, provider=PROVIDER_A
    )
    member = _fixture(
        c, 2, SPURS_A, IPSWICH_B, SATURDAY, score=None, verified=False, provider=PROVIDER_B
    )
    c.execute(
        """UPDATE football.product_fixtures SET status='LIVE',home_score=4,away_score=1
           WHERE fixture_id=%s""",
        (member,),
    )
    mapping = c.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,'home',%s,%s,'explicit_crosswalk',1,%s) RETURNING id""",
        (SPURS_A, PROVIDER_A, SATURDAY, SATURDAY, SNAPSHOT),
    ).fetchone()
    resource = c.execute(
        """INSERT INTO football.source_resources (source_snapshot_id,provider_path,sha256,
               size_bytes,media_type,parse_status,validation_status,acquired_at)
           VALUES (%s,'schedule.json',%s,5,'application/json','parsed','valid',%s)
           RETURNING id""",
        (SNAPSHOT, "a" * 64, SATURDAY),
    ).fetchone()
    assert mapping and resource
    c.execute(
        """INSERT INTO football.product_identity_admissions (entity_type,mapping_id,canonical_id,
               provider_code,provider_entity_id,disposition,reason,source_snapshot_id,
               source_observed_at,evidence,evidence_sha256)
           VALUES ('team',%s,%s,'same_event_a','home','CROSSWALK','test source IDs',%s,%s,%s,%s)""",
        (
            mapping[0], SPURS_A, SNAPSHOT, SATURDAY,
            Jsonb({"source_resource_id": str(resource[0]), "sha256": "a" * 64,
                   "provider_entity_id": "home"}), "b" * 64,
        ),
    )  # fmt: skip
    c.execute(
        """INSERT INTO football.product_match_history_decisions (fixture_id,competition_id,
               home_team_id,away_team_id,kickoff_at,home_goals,away_goals,source_provider_code,
               source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
           VALUES (%s,%s,%s,%s,%s,5,1,'same_event_a',%s,'EXACT',true,'test final',%s)""",
        (representative, LEAGUE, SPURS_A, IPSWICH_A, SATURDAY, SNAPSHOT, SATURDAY),
    )
    _retain_occurrence(c, "same_event_a", representative, status="FINISHED", score=(5, 1))
    _retain_occurrence(c, "same_event_b", member, status="LIVE", score=(4, 1))
    return representative, member


@pytest.mark.parametrize(("goals", "expected"), [((5, 1), 1), ((5, 2), 0)])
def test_scoped_official_final_resolves_only_a_matching_verified_scheduled_duplicate(
    connection: Connection[Any], tmp_path: Path, goals: tuple[int, int], expected: int
) -> None:
    connection.execute(
        """UPDATE football.product_teams SET name=CASE
               WHEN team_id=%s THEN 'Tottenham FC'
               WHEN team_id=%s THEN 'Tottenham' ELSE 'Ipswich' END
           WHERE team_id=ANY(%s)""",
        (SPURS_A, SPURS_B, [SPURS_A, SPURS_B, IPSWICH_A]),
    )
    chosen = _fixture(
        connection,
        1,
        SPURS_A,
        IPSWICH_A,
        SATURDAY,
        score=(5, 1),
        verified=True,
        provider=PROVIDER_A,
    )
    member = _fixture(connection, 2, SPURS_B, IPSWICH_A, SATURDAY, score=None, verified=True)
    connection.execute(
        """INSERT INTO football.match_provider_mappings
             (match_id,provider_id,provider_match_id,first_seen_at,last_seen_at,mapping_method,
              mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,'2',%s,%s,'explicit_crosswalk',1,%s)""",
        (member, PROVIDER_B, SATURDAY, SATURDAY, SNAPSHOT_B),
    )
    _retain_occurrence(
        connection,
        "same_event_b",
        member,
        status="SCHEDULED",
        score=(None, None),
        away_name="Ipswich",
    )
    for provider, code in ((PROVIDER_A, "same_event_a"), (PROVIDER_B, "same_event_b")):
        source = SNAPSHOTS[provider]
        mapping = connection.execute(
            """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,'away',%s,%s,'explicit_crosswalk',1,%s) RETURNING id""",
            (IPSWICH_A, provider, SATURDAY, SATURDAY, source),
        ).fetchone()
        resource = connection.execute(
            """INSERT INTO football.source_resources (source_snapshot_id,provider_path,sha256,
                   size_bytes,media_type,parse_status,validation_status,acquired_at)
               VALUES (%s,'schedule.json',%s,5,'application/json','parsed','valid',%s)
               RETURNING id""",
            (source, "a" * 64, SATURDAY),
        ).fetchone()
        assert mapping and resource
        connection.execute(
            """INSERT INTO football.product_identity_admissions
                   (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,
                    disposition,reason,source_snapshot_id,
                   source_observed_at,evidence,evidence_sha256)
               VALUES ('team',%s,%s,%s,'away','CROSSWALK','test source IDs',%s,%s,%s,%s)""",
            (
                mapping[0],
                IPSWICH_A,
                code,
                source,
                SATURDAY,
                Jsonb(
                    {
                        "source_resource_id": str(resource[0]),
                        "sha256": "a" * 64,
                        "provider_entity_id": "away",
                    }
                ),
                "b" * 64,
            ),
        )
    connection.execute(
        """INSERT INTO football.product_match_history_decisions (fixture_id,competition_id,
               home_team_id,away_team_id,kickoff_at,home_goals,away_goals,source_provider_code,
               source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
           VALUES (%s,%s,%s,%s,%s,5,1,'same_event_a',%s,'EXACT',true,'test final',%s)""",
        (chosen, LEAGUE, SPURS_A, IPSWICH_A, SATURDAY, SNAPSHOT, SATURDAY),
    )
    _scope(connection, chosen)
    report = official_sources.sync_scope(
        connection,
        "example_fa",
        "league",
        tmp_path,
        run_id=None,
        scheduled=True,
        reader=_reader(_feed((SATURDAY, "Tottenham", "Ipswich", *goals))),
    )
    params = {"snapshot_id": report["snapshot_id"], "target": (member, "1"), "duplicate_only": True}
    if expected:
        for attempt in (1, 0):
            resolved = official_sources.reconcile_results(
                connection, "example_fa", "league", tmp_path, **params
            )
            assert resolved["duplicates_resolved"] == attempt
    else:
        with pytest.raises(ValueError, match="does not qualify the scheduled duplicate"):
            official_sources.reconcile_results(
                connection, "example_fa", "league", tmp_path, **params
            )
    assert _served(connection) == 2 - expected
    assert connection.execute(
        """SELECT home_goals,away_goals FROM
           football.product_eligible_fixture_history_at(statement_timestamp(),%s::uuid[])""",
        ([chosen, member],),
    ).fetchall() == [(5, 1)]
    assert connection.execute(
        "SELECT count(*) FROM football.official_result_applications"
    ).fetchone() == (0,)
    assert connection.execute(
        "SELECT match_id FROM football.match_provider_mappings WHERE provider_id=%s",
        (PROVIDER_B,),
    ).fetchall() == [(member,)]


def _retain_occurrence(
    c: Connection[Any],
    provider: str,
    fixture: UUID | None,
    *,
    status: str,
    score: tuple[int | None, int | None],
    away_name: str = "Stabaek U19",
    native_away: str = "away",
) -> None:
    native, snapshot = ("1", SNAPSHOT) if provider == "same_event_a" else ("2", SNAPSHOT_B)
    observed = SATURDAY + timedelta(hours=2 if status == "FINISHED" else 1)
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (semantic_sha256,
               provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
               source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,observed_at,
               stale_after,last_fetched_at,provider_home_team_id,provider_home_team_name,
               provider_away_team_id,provider_away_team_name,result_score_basis)
           VALUES (%s,%s,%s,'league',%s,%s,%s,%s,%s,%s,%s,%s,%s,'home','HJK U19',%s,%s,%s)""",
        (
            ("c" if provider == "same_event_a" else "d" if status == "LIVE" else "e") * 64,
            provider, native, fixture, snapshot, SATURDAY, status, *score,
            observed, observed, observed,
            native_away, away_name, "REGULATION_90" if status == "FINISHED" else "UNKNOWN",
        ),
    )  # fmt: skip


def test_unbound_final_reprocesses_only_the_proven_occurrence(connection: Connection[Any]) -> None:
    representative, member = _seed_final_occurrence(connection)
    assert _served(connection) == 2
    assert resolve_new_fixtures(connection, [member]) == 0
    _retain_occurrence(connection, "same_event_b", None, status="FINISHED", score=(5, 1))
    assert resolve_new_fixtures(connection, [member]) == 1
    assert resolve_new_fixtures(connection, [member]) == 0
    assert _served(connection) == 1
    resolution = connection.execute(
        """SELECT representative_fixture_id,evidence_json->'occurrence_evidence'
           FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
        (member,),
    ).fetchone()
    assert resolution and resolution[0] == representative
    assert len(resolution[1]["source_finals"]) == 2
    assert connection.execute(
        "SELECT match_id FROM football.match_provider_mappings WHERE provider_id=%s",
        (PROVIDER_B,),
    ).fetchone() == (member,)
    assert connection.execute(
        "SELECT count(*) FROM football.product_identity_admissions"
    ).fetchone() == (1,)
    assert reverse(connection, [member]) == 1
    assert resolve_new_fixtures(connection, [member]) == 0
    assert _served(connection) == 2


@pytest.mark.parametrize(
    ("score", "away_name", "native_away"),
    [
        ((4, 1), "Stabæk U19", "away"),
        ((5, 1), "Stabæk U21", "away"),
        ((5, 1), "Stabæk U19", "different"),
    ],
)
def test_occurrence_final_requires_agreeing_retained_evidence(
    connection: Connection[Any], score: tuple[int, int], away_name: str, native_away: str
) -> None:
    representative, member = _seed_final_occurrence(connection)
    _retain_occurrence(
        connection, "same_event_b", None, status="FINISHED", score=score,
        away_name=away_name, native_away=native_away,
    )  # fmt: skip
    decision, _ = next(classify_clusters(connection, [[representative, member]]))
    assert decision["classification"] == "REVIEW_REQUIRED"
    assert resolve_new_fixtures(connection, [member]) == 0
    assert _served(connection) == 2


def test_one_corroborated_side_is_not_enough(connection: Connection[Any]) -> None:
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    verified, _ = _tottenham_ipswich(connection)
    # Another Ipswich ID with no shared schedule.
    stranger = UUID(int=49699)
    connection.execute("INSERT INTO football.teams (id) VALUES (%s)", (stranger,))
    connection.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,'X',%s)",
        (stranger, SATURDAY),
    )
    other = _fixture(connection, 3, SPURS_B, stranger, SATURDAY, score=(2, 0), verified=False,
                     provider=PROVIDER_B)  # fmt: skip
    with connection.transaction():
        resolve_new_fixtures(connection, [other])
    assert connection.execute(
        "SELECT count(*) FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s",
        (other,),
    ).fetchone() == (0,)
    _, records = _census(connection, apply=False)
    assert not [r for r in records if str(other) in r["fixtures"] and str(verified) in r["fixtures"]
                and r["classification"] == "AUTO_ELIGIBLE"]  # fmt: skip


def test_two_clubs_whose_results_coincide_are_never_linked(connection: Connection[Any]) -> None:
    """Bodø/Glimt and Ludogorets drew away at the same European kickoffs three times."""
    for week in range(1, MIN_CORROBORATING_KICKOFFS + 2):
        kickoff = SATURDAY - timedelta(days=7 * week)
        _fixture(connection, 100 + week, UNION_SG, BODO, kickoff, score=(1, 1), verified=True)
        _fixture(connection, 110 + week, PLZEN, LUDOGORETS, kickoff, score=(1, 1), verified=True)
    # Their opponents are one provider's two different teams.
    for team, native in ((UNION_SG, "1393"), (PLZEN, "559")):
        connection.execute(
            """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,
                   source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (team, PROVIDER_A, native, SATURDAY, SATURDAY, SNAPSHOT),
        )
    evidence = team_evidence(connection, [(BODO, LUDOGORETS)])[frozenset((BODO, LUDOGORETS))]
    assert evidence.agreeing == frozenset()
    assert evidence.contradictions == MIN_CORROBORATING_KICKOFFS + 1


def test_identical_copies_and_a_split_copy_resolve_as_one_triplicate(
    connection: Connection[Any],
) -> None:
    """Como-Cagliari: two copies with both IDs equal, a third with Como under another ID."""
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    scheduled = _fixture(connection, 4, SPURS_B, IPSWICH_A, SATURDAY, score=None, verified=True,
                         provider=PROVIDER_B)  # fmt: skip
    provisional = _fixture(connection, 5, SPURS_B, IPSWICH_A, SATURDAY, score=(2, 0),
                           verified=False, provider=PROVIDER_B)  # fmt: skip
    final = _fixture(connection, 6, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    assert _served(connection) == 3
    with connection.transaction():
        assert resolve_new_fixtures(connection, [provisional]) == 2
    rows = connection.execute(
        """SELECT member_fixture_id,representative_fixture_id
           FROM football.fixture_identity_resolutions
           WHERE active AND resolution_version=%s ORDER BY member_fixture_id""",
        (RESOLUTION_VERSION,),
    ).fetchall()
    assert rows == [(scheduled, final), (provisional, final)]
    assert _served(connection) == 1


def test_contradictory_final_scores_are_held(connection: Connection[Any]) -> None:
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    _fixture(connection, 7, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
             provider=PROVIDER_A)  # fmt: skip
    disputed = _fixture(connection, 8, SPURS_A, IPSWICH_B, SATURDAY, score=(2, 1),
                        verified=False, provider=PROVIDER_B)  # fmt: skip
    with connection.transaction():
        assert resolve_new_fixtures(connection, [disputed]) == 0
    _, records = _census(connection, apply=False)
    (cluster,) = [r for r in records if str(disputed) in r["fixtures"]]
    assert cluster["classification"] == "CONFLICT"
    assert "SCORE_CONFLICT" in cluster["reasons"]
    assert _served(connection) == 2


@pytest.mark.parametrize("both_owned,contradicted", [(False, False), (True, False), (False, True)])
def test_prediction_ownership_applies_only_to_proven_same_events(
    connection: Connection[Any], both_owned: bool, contradicted: bool
) -> None:
    weaker = _fixture(
        connection,
        1,
        SPURS_A,
        IPSWICH_A,
        SATURDAY,
        score=(2, 0),
        verified=True,
        provider=PROVIDER_A,
    )
    owned = _fixture(
        connection,
        2,
        SPURS_A,
        IPSWICH_A,
        SATURDAY,
        score=(2, int(contradicted)),
        verified=True,
        provider=PROVIDER_B,
    )
    picks = [
        ImportedPrediction(
            source_page=f"https://example.test/picks/{native}",
            prediction_date=SATURDAY.date(),
            original_date_text=SATURDAY.date().isoformat(),
            competition="Premier League",
            home_team="Team 49610",
            away_team="Team 49612",
            market="RESULT_1X2",
            selection="HOME_WIN",
            provider_code=provider,
            provider_fixture_id=native,
            kickoff_at=SATURDAY,
        )
        for provider, native in (
            [("same_event_a", "1"), ("same_event_b", "2")]
            if both_owned
            else [("same_event_b", "2")]
        )
    ]
    import_predictions(connection, picks, collected_at=SATURDAY - timedelta(hours=1))
    before = connection.execute(
        "SELECT prediction_id,fixture_id,collected_at FROM football.external_predictions "
        "ORDER BY prediction_id"
    ).fetchall()

    [[decision, _]] = list(classify_clusters(connection, [[weaker, owned]]))
    if contradicted:
        assert decision["classification"] == "CONFLICT"
        assert resolve_new_fixtures(connection, [weaker, owned]) == 0
    else:
        representative = weaker if both_owned else owned
        assert decision["representative_fixture_id"] == str(representative)
        assert resolve_new_fixtures(connection, [weaker, owned]) == 1
        assert resolve_new_fixtures(connection, [weaker, owned]) == 0
        assert connection.execute(
            """SELECT DISTINCT effective_fixture_id FROM football.external_prediction_effective"""
        ).fetchall() == [(representative,)]

    assert (
        connection.execute(
            "SELECT prediction_id,fixture_id,collected_at FROM football.external_predictions "
            "ORDER BY prediction_id"
        ).fetchall()
        == before
    )


@pytest.mark.parametrize("forecasts_on", ["owned", "both"])
def test_forecast_holder_survives_and_absorbed_forecasts_follow_it(
    connection: Connection[Any], forecasts_on: str
) -> None:
    """The copy holding forecasts is kept; forecasts on the absorbed copy follow it."""
    first = _fixture(connection, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    owned = _fixture(connection, 2, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_B)  # fmt: skip
    holders = (owned, first) if forecasts_on == "both" else (owned,)
    issued = {forecast(connection, fixture, SATURDAY - timedelta(days=1)) for fixture in holders}

    [[decision, _]] = list(classify_clusters(connection, [[first, owned]]))
    representative = first if forecasts_on == "both" else owned
    assert decision["representative_fixture_id"] == str(representative)
    assert resolve_new_fixtures(connection, [first, owned]) == 1
    served = connection.execute(
        "SELECT forecast_id FROM football.product_prematch_forecasts WHERE fixture_id=%s",
        (representative,),
    ).fetchall()
    assert {row[0] for row in served} == issued


COPY, COPY_SEASON, OTHER_SEASON = UUID(int=49690), UUID(int=49691), UUID(int=49692)


def _anchor(c: Connection[Any], fixture: UUID, competition: UUID, season: UUID) -> None:
    """Point a fixture's permanent anchor at another competition season."""
    c.execute(
        "INSERT INTO football.competitions (id) VALUES (%s) ON CONFLICT DO NOTHING", (competition,)
    )
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
        (season, competition),
    )
    c.execute(
        "UPDATE football.matches SET competition_id=%s,season_id=%s WHERE id=%s",
        (competition, season, fixture),
    )


def _classify(c: Connection[Any], fixtures: list[UUID]) -> dict[str, Any]:
    ((decision, _),) = list(classify_clusters(c, [fixtures]))
    return decision


def test_rehomed_anchor_season_is_not_a_season_conflict(connection: Connection[Any]) -> None:
    """A copy competition rehomed into its root keeps its own season on the anchor."""
    verified = _fixture(connection, 60, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                        verified=True, provider=PROVIDER_A)  # fmt: skip
    rehomed = _fixture(connection, 61, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                       verified=False, provider=PROVIDER_B)  # fmt: skip
    _anchor(connection, rehomed, COPY, COPY_SEASON)
    # Without a governed move the anchor in another competition is unexplained.
    decision = _classify(connection, [verified, rehomed])
    assert decision["classification"] == "CONFLICT"
    assert decision["reasons"] == ["ANCHOR_COMPETITION_UNRESOLVED"]
    connection.execute(
        """INSERT INTO football.competition_fixture_moves
               (redirect_id,relation,fixture_id,from_competition_id,to_competition_id)
           VALUES (%s,'product_fixtures',%s,%s,%s)""",
        (UUID(int=49693), rehomed, COPY, LEAGUE),
    )
    decision = _classify(connection, [verified, rehomed])
    assert decision["classification"] == "AUTO_ELIGIBLE", decision["reasons"]
    assert decision["representative_fixture_id"] == str(verified)
    with connection.transaction():
        assert resolve_new_fixtures(connection, [rehomed]) == 1
    assert _served(connection) == 1


def test_provider_season_rows_conflict_only_when_dated_apart(
    connection: Connection[Any],
) -> None:
    """Providers keep their own season rows; a dated row excluding the kickoff conflicts."""
    verified = _fixture(connection, 62, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                        verified=True, provider=PROVIDER_A)  # fmt: skip
    other = _fixture(connection, 63, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_B)  # fmt: skip
    _anchor(connection, other, LEAGUE, OTHER_SEASON)
    connection.execute(
        "UPDATE football.seasons SET start_date=%s,end_date=%s WHERE id=%s",
        (date(2025, 8, 1), date(2026, 5, 31), OTHER_SEASON),
    )
    decision = _classify(connection, [verified, other])
    assert decision["classification"] == "CONFLICT"
    assert decision["reasons"] == ["SEASON_CONFLICT"]
    with connection.transaction():
        assert resolve_new_fixtures(connection, [other]) == 0
    assert _served(connection) == 2
    # The same provider row dated around the kickoff is one season under two rows.
    connection.execute(
        "UPDATE football.seasons SET start_date=%s,end_date=%s WHERE id=%s",
        (date(2026, 8, 1), date(2027, 5, 31), OTHER_SEASON),
    )
    assert _classify(connection, [verified, other])["classification"] == "AUTO_ELIGIBLE"
    with connection.transaction():
        assert resolve_new_fixtures(connection, [other]) == 1
    assert _served(connection) == 1


def test_identical_provisional_copies_resolve_without_a_verified_member(
    connection: Connection[Any],
) -> None:
    first = _fixture(connection, 64, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(connection, 65, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    assert _classify(connection, [first, copy])["classification"] == "AUTO_ELIGIBLE"
    with connection.transaction():
        assert resolve_new_fixtures(connection, [copy]) == 1
    assert _served(connection) == 1


def test_split_provisional_copies_still_need_a_verified_member(
    connection: Connection[Any],
) -> None:
    _earlier_schedule(connection, MIN_CORROBORATING_KICKOFFS)
    first = _fixture(connection, 66, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_A)  # fmt: skip
    split = _fixture(connection, 67, SPURS_B, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_B)  # fmt: skip
    decision = _classify(connection, [first, split])
    assert "NO_VERIFIED_MEMBER" in decision["reasons"]
    assert _served(connection) == 2


def test_repeated_meetings_of_provisional_copies_are_never_merged(
    connection: Connection[Any],
) -> None:
    """The same pairing at another kickoff (replay, second meeting) is its own fixture."""
    for number, days in ((70, 0), (71, 3), (72, 364)):
        _fixture(connection, number, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=days),
                 score=(2, 0), verified=False, provider=PROVIDER_A)  # fmt: skip
    summary, records = _census(connection, apply=True)
    assert summary["member_rows_written"] == 0 and records == []
    served = connection.execute(
        "SELECT count(*) FROM football.product_serving_fixtures WHERE home_team_id=%s",
        (SPURS_A,),
    ).fetchone()
    assert served == (3,)


@pytest.mark.parametrize(
    ("status", "score", "reason"),
    [
        ("POSTPONED", None, "UNSETTLED_FIXTURE_STATUS"),
        ("CANCELLED", None, "UNSETTLED_FIXTURE_STATUS"),
        ("FINISHED", (1, 1), "SCORE_CONFLICT"),
    ],
)
def test_provisional_copies_hold_unresolved_reschedules_and_conflicts(
    connection: Connection[Any], status: str, score: tuple[int, int] | None, reason: str
) -> None:
    first = _fixture(connection, 73, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_A)  # fmt: skip
    other = _fixture(connection, 74, SPURS_A, IPSWICH_A, SATURDAY, score=score,
                     verified=False, provider=PROVIDER_B)  # fmt: skip
    connection.execute(
        "UPDATE football.product_fixtures SET status=%s WHERE fixture_id=%s", (status, other)
    )
    decision = _classify(connection, [first, other])
    assert decision["classification"] != "AUTO_ELIGIBLE"
    assert reason in decision["reasons"]
    with connection.transaction():
        assert resolve_new_fixtures(connection, [other]) == 0


def test_dated_season_rows_still_separate_provisional_copies(
    connection: Connection[Any],
) -> None:
    first = _fixture(connection, 75, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_A)  # fmt: skip
    other = _fixture(connection, 76, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_B)  # fmt: skip
    _anchor(connection, other, LEAGUE, OTHER_SEASON)
    connection.execute(
        "UPDATE football.seasons SET start_date=%s,end_date=%s WHERE id=%s",
        (date(2027, 8, 1), date(2028, 5, 31), OTHER_SEASON),
    )
    decision = _classify(connection, [first, other])
    assert decision["classification"] == "CONFLICT"
    assert decision["reasons"] == ["SEASON_CONFLICT"]


def _queue(c: Connection[Any], fixtures: list[UUID]) -> None:
    c.execute("DELETE FROM football.fixture_same_event_pending")
    c.execute(
        """INSERT INTO football.fixture_same_event_pending (fixture_id)
           SELECT unnest(%s::uuid[])""",
        (fixtures,),
    )
    c.commit()


def _queued(c: Connection[Any]) -> int:
    row = c.execute("SELECT count(*) FROM football.fixture_same_event_pending").fetchone()
    assert row is not None
    return int(row[0])


def test_backlog_drains_in_bounded_committed_batches(
    connection: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _fixture(connection, 66, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                     verified=False, provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(connection, 67, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0),
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _queue(connection, [first, copy])
    assert _served(connection) == 2

    # Inside an open transaction batches could not commit apart: nothing is claimed.
    assert drain_same_event_queue(connection) == (0, 0)
    connection.rollback()
    # A spent budget claims nothing.
    assert drain_same_event_queue(connection, budget_seconds=0) == (0, 0)
    assert _queued(connection) == 2
    connection.rollback()

    # The budget is checked between batches: one batch of one fixture, then stop.
    monkeypatch.setattr(fixture_reconciliation, "KICKOFF_REASSESSMENT_BATCH", 1)
    ticks = iter([0.0, 0.0, 5.0])
    assert drain_same_event_queue(connection, budget_seconds=1, clock=lambda: next(ticks)) == (
        1,
        1,
    )
    assert _queued(connection) == 1
    assert _served(connection) == 1
    connection.rollback()

    # The rest drains, each batch committed on its own; the duplicate is not rewritten.
    assert drain_same_event_queue(connection) == (1, 0)
    connection.rollback()  # a rollback here cannot undo committed batches
    assert _queued(connection) == 0
    assert _served(connection) == 1
