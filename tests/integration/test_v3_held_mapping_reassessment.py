"""V3 R08_ID: held natives are reassessed from retained evidence through the existing
schedule corroboration, admission and ingestion paths."""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from football.product import team_admission
from football.product.domain import stable_id
from football.product.identity_admission import SCHEDULE_CORROBORATION
from football.product.operational_identity import TRUSTED_BINDING_RULE
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.schedule_corroboration import (
    _observed,
    corroborate_competition,
    repair_retained_mappings,
    settle_native_collisions,
)
from football.product.soccerway_recovery import recover_soccerway_results
from football.providers.soccerway import normalize_soccerway_matches
from psycopg.conninfo import make_conninfo

from tests.integration.test_soccerway_recovery import (
    FakeClient,
    _feed,
    _response,
    _schedule,
    _seed,
    connection,  # noqa: F401 - pytest fixture
    isolate_score_backfill,  # noqa: F401 - pytest fixture
)

COMPETITION = "TstLg001"


def _hold(
    sync: OperationalProviderSync,
    name: str,
    row: tuple[Any, ...],
    *,
    home_id: bool = True,
    cancelled: bool = False,
) -> str:
    """Retain one Soccerway match and record the resolver's REVIEW_REQUIRED hold."""
    response = _response(name, _feed([row]))
    snapshot = sync._record_response(name, response)
    observation = normalize_soccerway_matches(response)[0]
    if not home_id:
        # Some provider listings carry no team ID; such a native can never pair.
        observation = replace(observation, provider_home_team_id=None)
    if cancelled:
        observation = replace(observation, status="CANCELLED", home_score=None, away_score=None)
    sync._store_observation(observation, snapshot, None)
    sync._record_mapping_decision(
        observation, snapshot, None, "REVIEW_REQUIRED", "no exact canonical candidate", {}
    )
    sync.connection.commit()
    return observation.provider_match_id


def _state(db: psycopg.Connection[Any], native: str) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT state,candidate_fixture_id FROM football.native_identity_states
           WHERE provider_code='soccerway' AND provider_match_id=%s""",
        (native,),
    ).fetchone()


def _bindings(db: psycopg.Connection[Any], native: str) -> list[tuple[Any, ...]]:
    return db.execute(
        """SELECT m.match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.provider_match_id=%s AND m.valid_to IS NULL""",
        (native,),
    ).fetchall()


def _scalar(db: psycopg.Connection[Any], query: str, *params: Any) -> Any:
    row = db.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def _prepared(
    db: psycopg.Connection[Any], root: Path
) -> tuple[OperationalProviderSync, list[UUID], list[tuple[Any, ...]]]:
    now = datetime.now(UTC)
    fixtures = _seed(db, root, now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]
    sync = OperationalProviderSync(db, root, provider_code="soccerway", minimum_interval_seconds=0)
    # Schedule corroboration admits the teams and competition and binds all but the last.
    recover_soccerway_results(sync, FakeClient(now, rows[:-1]), limit=8)
    return sync, fixtures, rows


def test_held_natives_bind_once_through_the_corroboration_contract(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, fixtures, rows = _prepared(connection, tmp_path)
    connection.execute(
        "DELETE FROM football.product_provider_fixture_observations WHERE provider_code='soccerway'"
    )
    connection.commit()
    target = _hold(sync, "held-final", rows[-1])
    # The provider reissued an already bound match under a new ID: never a second binding.
    reissued = _hold(sync, "reissue", ("SwREISSUE", *rows[-2][1:]))
    # A genuine rematch of the same pairing days later matches no held fixture.
    home, away, kickoff, x, y = rows[-1][1:]
    rematch = _hold(sync, "rematch", ("SwREMATCH", home, away, kickoff + timedelta(days=3), y, x))
    unnamed = _hold(sync, "no-team-id", ("SwNOTEAM", *rows[-1][1:]), home_id=False)

    result = repair_retained_mappings(sync)
    assert result["checked"] == 1
    assert result["applied"] == 1
    assert result["refused"] == 1
    assert result["refusal_reasons"] == {
        "CORROBORATION_REFUSED: provider match or canonical fixture already has a different "
        "binding": 1
    }
    assert _state(connection, target) == ("ACCEPTED", fixtures[-1])
    assert _bindings(connection, target) == [(fixtures[-1],)]
    assert connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixtures[-1],),
    ).fetchone() == ("FINISHED", rows[-1][4], rows[-1][5])
    assert connection.execute(
        """SELECT evidence->>'rule' FROM football.product_provider_mapping_decisions
           WHERE provider_code='soccerway' AND provider_match_id=%s
             AND disposition='AUTO_ACCEPTED'""",
        (target,),
    ).fetchall() == [(SCHEDULE_CORROBORATION,)]
    for native in (reissued, rematch, unnamed):
        assert _state(connection, native) == ("REVIEW_REQUIRED", None)
        assert _bindings(connection, native) == []
    assert connection.execute(
        """SELECT status,evidence->>'repair_version'
           FROM football.product_provider_competition_alignments
           WHERE provider_code='soccerway'"""
    ).fetchall() == [("ALIGNED", "RetainedMappingRepairV3")]

    # Unchanged replay: nothing is due and nothing is recorded.
    query = "SELECT count(*) FROM football.product_provider_mapping_decisions"
    decisions = _scalar(connection, query)
    assert repair_retained_mappings(sync)["checked"] == 0
    assert _scalar(connection, query) == decisions


def test_a_demoted_binding_is_requalified_once(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, _, rows = _prepared(connection, tmp_path)
    _, retained = _observed(sync, COMPETITION)
    native = rows[0][0]
    row, snapshot = retained[native]
    bound = _bindings(connection, native)
    assert len(bound) == 1
    # A later review demoted the native while its binding stayed active.
    sync._record_mapping_decision(
        row, snapshot, None, "REVIEW_REQUIRED", "no exact canonical candidate", {}
    )
    connection.commit()
    assert _state(connection, native) == ("REVIEW_REQUIRED", None)

    result = repair_retained_mappings(sync)
    assert result["replayed"] >= 1
    assert result["accepted_after_replay"] >= 1
    assert _state(connection, native) == ("ACCEPTED", bound[0][0])
    assert _bindings(connection, native) == bound
    query = """SELECT count(*) FROM football.product_provider_mapping_decisions
               WHERE provider_code='soccerway' AND provider_match_id=%s
                 AND evidence->>'rule'=%s"""
    assert _scalar(connection, query, native, TRUSTED_BINDING_RULE) == 1
    # The live resolver sees the same row again: nothing is demoted or repeated.
    counts = SyncCounts()
    sync._ingest_observations([row], snapshot, counts, create_missing=False)
    connection.commit()
    assert counts.failed == 0
    assert _state(connection, native) == ("ACCEPTED", bound[0][0])
    assert _scalar(connection, query, native, TRUSTED_BINDING_RULE) == 1


def test_a_reissued_native_supersedes_its_unplayed_binding(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, fixtures, rows = _prepared(connection, tmp_path)
    old = _hold(sync, "cancelled", ("SwOLD", *rows[-1][1:]), cancelled=True)
    repair_retained_mappings(sync)
    assert _bindings(connection, old) == [(fixtures[-1],)]
    new = _hold(sync, "replayed", ("SwNEW", *rows[-1][1:]))

    repair_retained_mappings(sync)
    assert _bindings(connection, old) == []
    assert _bindings(connection, new) == [(fixtures[-1],)]
    assert _state(connection, new) == ("ACCEPTED", fixtures[-1])
    assert connection.execute(
        """SELECT d.reason,d.evidence->>'reissued_as' FROM football.native_identity_states s
           JOIN football.product_provider_mapping_decisions d
             ON d.decision_id=s.latest_decision_id
           WHERE s.provider_code='soccerway' AND s.provider_match_id=%s""",
        (old,),
    ).fetchone() == ("provider reissued the match under a new native ID", new)
    # A played second native is a collision: held with its reason, never bound.
    clash = _hold(sync, "clash", ("SwCLASH", *rows[-1][1:]))
    result = repair_retained_mappings(sync)
    assert _bindings(connection, clash) == []
    # Both the clash and the superseded native collide with the played binding.
    assert result["deferred_reasons"].get("PROVIDER_NATIVE_COLLISION") == 2
    assert _bindings(connection, new) == [(fixtures[-1],)]
    assert _bindings(connection, old) == []


def test_existing_duplicate_bindings_are_settled_by_the_played_native(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, fixtures, rows = _prepared(connection, tmp_path)
    played = _hold(sync, "played", rows[-1])
    repair_retained_mappings(sync)
    assert _bindings(connection, played) == [(fixtures[-1],)]
    # A binding made before the guard: a cancelled listing on the same fixture.
    stale = _hold(sync, "stale", ("SwSTALE", *rows[-1][1:]), cancelled=True)
    connection.execute(
        """INSERT INTO football.match_provider_mappings (
               match_id,provider_id,provider_match_id,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id)
           SELECT m.match_id,m.provider_id,%s,clock_timestamp(),clock_timestamp(),
                  'deterministic',1,m.source_snapshot_id
           FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.provider_match_id=%s AND m.valid_to IS NULL""",
        (stale, played),
    )
    connection.commit()
    assert settle_native_collisions(sync) == {"superseded": 1, "held_ambiguous": 0}
    connection.commit()
    assert _bindings(connection, stale) == []
    assert _bindings(connection, played) == [(fixtures[-1],)]
    assert settle_native_collisions(sync) == {"superseded": 0, "held_ambiguous": 0}


def test_an_aligned_crosswalk_demoted_after_binding_is_readmitted_once(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, _, _ = _prepared(connection, tmp_path)
    trusted = """SELECT bool_and(
                     football.product_mapping_trusted('competition',m.id,m.competition_id))
                 FROM football.competition_provider_mappings m
                 JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
                 WHERE m.provider_competition_id=%s AND m.valid_to IS NULL"""
    assert _scalar(connection, trusted, COMPETITION) is True
    # A stricter re-qualification demoted the crosswalk after every fixture was bound.
    connection.execute(
        """INSERT INTO football.product_identity_admissions
               (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,disposition,
                reason,source_snapshot_id,source_observed_at,evidence,evidence_sha256)
           SELECT DISTINCT ON (a.mapping_id) a.entity_type,a.mapping_id,a.canonical_id,
                  a.provider_code,a.provider_entity_id,'UNRESOLVED',
                  'VERIFIABLE_CROSSWALK_AND_CONTEXT_REQUIRED',a.source_snapshot_id,
                  a.source_observed_at,'{}'::jsonb,repeat('0',64)
           FROM football.product_identity_admissions a
           JOIN football.competition_provider_mappings m ON m.id=a.mapping_id
           WHERE a.entity_type='competition' AND a.provider_code='soccerway'
             AND m.provider_competition_id=%s AND m.valid_to IS NULL
           ORDER BY a.mapping_id,a.decided_at DESC,a.decision_id DESC""",
        (COMPETITION,),
    )
    connection.commit()
    assert _scalar(connection, trusted, COMPETITION) is False
    bindings = "SELECT count(*) FROM football.match_provider_mappings WHERE valid_to IS NULL"
    before = _scalar(connection, bindings)

    outcome = corroborate_competition(sync, COMPETITION, SyncCounts())
    connection.commit()
    assert outcome["reason"] == "ALIGNED"
    assert outcome["applied"] == 0
    assert outcome["crosswalk_readmitted"] is True
    assert _scalar(connection, trusted, COMPETITION) is True
    assert _scalar(connection, bindings) == before
    anchors = """SELECT count(*) FROM football.product_provider_mapping_decisions
                 WHERE provider_code='soccerway' AND evidence->>'anchor'='EXISTING_ALIGNED_BINDING'
                   AND evidence->>'rule'=%s"""
    assert _scalar(connection, anchors, SCHEDULE_CORROBORATION) == 1

    # Trusted again: a replay records nothing more.
    assert corroborate_competition(sync, COMPETITION, SyncCounts())["crosswalk_readmitted"] is False
    connection.commit()
    assert _scalar(connection, anchors, SCHEDULE_CORROBORATION) == 1


def _legacy_team(
    db: psycopg.Connection[Any], provider: str, native: str, snapshot: UUID, *, scoped: bool
) -> UUID:
    """A team recorded CONFIRMED before the admission ledger, mapped from one native."""
    team = stable_id("provider-scoped-team", provider, native) if scoped else uuid4()
    db.execute("INSERT INTO football.teams (id,entity_kind) VALUES (%s,'club')", (team,))
    db.execute(
        """INSERT INTO football.team_identity_admissions (
               team_id,state,pathway,decided_at,rule,reason,evidence,evidence_sha256)
           VALUES (%s,'CONFIRMED','pre-admission-ledger',clock_timestamp(),
                   'PRE_ADMISSION_LEDGER_V1','Existed before the admission ledger.',
                   '{"rule": "PRE_ADMISSION_LEDGER_V1"}',repeat('a',64))""",
        (team,),
    )
    db.execute(
        """INSERT INTO football.product_teams (team_id,name,country,updated_at)
           VALUES (%s,%s,'Testland',clock_timestamp())""",
        (team, f"Placeholder {native}"),
    )
    _map(db, team, provider, native, snapshot)
    return team


def _map(
    db: psycopg.Connection[Any], team: UUID, provider: str, native: str, snapshot: UUID
) -> None:
    db.execute(
        """INSERT INTO football.team_provider_mappings (
               team_id,provider_id,provider_team_id,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id)
           SELECT %s,p.id,%s,clock_timestamp(),clock_timestamp(),'deterministic',1,%s
           FROM football.providers p WHERE p.code=%s""",
        (team, native, snapshot, provider),
    )


def test_legacy_provider_placeholders_return_to_admission(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    _prepared(connection, tmp_path)
    snapshot = _scalar(
        connection,
        """SELECT s.id FROM football.source_snapshots s JOIN football.providers p
           ON p.id=s.provider_id AND p.code='soccerway' ORDER BY s.id LIMIT 1""",
    )
    placeholder = _legacy_team(connection, "soccerway", "legacy-1", snapshot, scoped=True)
    canonical = _legacy_team(connection, "soccerway", "legacy-2", snapshot, scoped=False)
    vouched = _legacy_team(connection, "soccerway", "legacy-3", snapshot, scoped=True)
    # A second native also names this team: the routine never reopens it.
    _map(connection, vouched, "soccerway", "legacy-3b", snapshot)
    connection.commit()
    assert {team for team, _, _ in team_admission.legacy_placeholders(connection)} == {
        placeholder,
        vouched,
    }
    assert team_admission.reopen_legacy_placeholders(connection) == {"reopened": 1, "refused": 1}
    connection.commit()
    assert team_admission.states(connection, [placeholder, canonical, vouched]) == {
        placeholder: "PROVISIONAL",
        canonical: "CONFIRMED",
        vouched: "CONFIRMED",
    }
    assert connection.execute(
        """SELECT reason,evidence->>'decision',evidence->'reopened_from'->>'rule'
           FROM football.team_identity_admissions WHERE team_id=%s""",
        (placeholder,),
    ).fetchone() == (
        "LEGACY_PLACEHOLDER_REOPENED",
        "REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1",
        "PRE_ADMISSION_LEDGER_V1",
    )
    # Idempotent, and the transition stays closed outside the routine.
    assert team_admission.reopen_legacy_placeholders(connection) == {"reopened": 0, "refused": 1}
    connection.commit()
    try:
        with connection.transaction():
            connection.execute(
                """UPDATE football.team_identity_admissions
                   SET state='PROVISIONAL',decided_at=NULL,rule=NULL,evidence_sha256=NULL
                   WHERE team_id=%s""",
                (canonical,),
            )
        raise AssertionError("guard admitted a direct reopen")
    except psycopg.errors.RaiseException as error:
        assert "cannot move from CONFIRMED to PROVISIONAL" in str(error)
    # Assessment is bounded: a spent budget assesses nothing and leaves the team due.
    now = datetime.now(UTC)
    assert team_admission.assess_due(connection, now, timedelta(0)) == []
    assert placeholder in {team for team, _ in team_admission.due(connection, now)}


def test_concurrent_repair_passes_bind_a_held_native_once(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, fixtures, rows = _prepared(connection, tmp_path)
    target = _hold(sync, "held-final", rows[-1])
    url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=connection.info.dbname)
    barrier = threading.Barrier(2)
    applied: list[int] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            with psycopg.connect(url) as other:
                barrier.wait()
                outcome = repair_retained_mappings(
                    OperationalProviderSync(
                        other, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
                    )
                )
                applied.append(int(outcome["applied"]))
        except BaseException as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sum(applied) == 1
    assert _bindings(connection, target) == [(fixtures[-1],)]
    assert _state(connection, target) == ("ACCEPTED", fixtures[-1])
    assert (
        _scalar(
            connection,
            "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s",
            fixtures[-1],
        )
        == 1
    )


def test_a_manual_binding_still_supersedes_a_reissued_native(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    """An operator binds the replayed native; the abandoned listing must not stay bound."""
    sync, fixtures, rows = _prepared(connection, tmp_path)
    old = _hold(sync, "abandoned", ("SwABAND", *rows[-1][1:]), cancelled=True)
    repair_retained_mappings(sync)
    assert _bindings(connection, old) == [(fixtures[-1],)]
    response = _response("replayed-manual", _feed([("SwMANUAL", *rows[-1][1:])]))
    snapshot = sync._record_response("replayed-manual", response)
    replayed = normalize_soccerway_matches(response)[0]
    provider_id = _scalar(connection, "SELECT id FROM football.providers WHERE code='soccerway'")
    sync._settle_native_collision(
        replayed, snapshot, provider_id, fixtures[-1], "match_provider_mappings", "manual"
    )
    assert _bindings(connection, old) == []
    assert (
        _scalar(
            connection,
            """SELECT d.evidence->>'reissued_as' FROM football.native_identity_states s
           JOIN football.product_provider_mapping_decisions d
             ON d.decision_id=s.latest_decision_id
           WHERE s.provider_code='soccerway' AND s.provider_match_id=%s""",
            old,
        )
        == "SwMANUAL"
    )
