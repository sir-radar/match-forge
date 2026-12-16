"""Governed physical deletion of consolidated duplicates (#883), on a real database."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_deletion as deletion
from football.product.resolution_dispositions import record_disposition
from psycopg import Connection, sql

from scripts import v3_roles
from tests.integration.test_fixture_duplicate_reports import _cleanup, _round, _served, _submit
from tests.integration.test_fixture_same_event import (
    BODO,
    IPSWICH_A,
    LUDOGORETS,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SPURS_A,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _matches(c: Connection[Any], fixture: UUID) -> int:
    row = c.execute("SELECT count(*) FROM football.matches WHERE id=%s", (fixture,)).fetchone()
    return int(row[0]) if row else 0


def _confirm(c: Connection[Any], sha: str) -> UUID:
    row = c.execute(
        """SELECT confirmation_id FROM football.record_owner_confirmation(
               'DELETION_MANIFEST', jsonb_build_object('manifest_sha256',%s::text),
               '{"tables":{},"backup_id":"b","rehearsal":{}}'::jsonb,
               clock_timestamp() + interval '10 minutes')""",
        (sha,),
    ).fetchone()
    assert row is not None
    c.commit()
    return UUID(str(row[0]))


def _revoke(c: Connection[Any]) -> None:
    c.execute("SELECT football.revoke_standing_deletion_authorization('test: owner revokes')")
    c.commit()


def _pair(c: Connection[Any], number: int, home: UUID, away: UUID) -> tuple[UUID, UUID]:
    final = _fixture(c, number, home, away, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, number + 1, home, away, SATURDAY + timedelta(hours=1), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _round(c, final, copy)
    return final, copy


def test_a_confirmed_manifest_deletes_a_consolidated_copy_and_keeps_evidence(
    connection: Connection[Any], tmp_path: Path
) -> None:
    c = connection
    _revoke(c)  # without the standing authorization, each manifest waits for the owner
    final, copy = _pair(c, 1, SPURS_A, IPSWICH_A)
    kept_final, kept_copy = _pair(c, 11, BODO, LUDOGORETS)
    forecast(c, kept_copy, SATURDAY - timedelta(days=1))
    c.commit()
    for pair in ((final, copy), (kept_final, kept_copy)):
        assert _submit(c, list(pair))["result"]["status"] == "CONSOLIDATED"
        c.commit()

    manifest = deletion.build_manifest(c)
    assert [entry["fixture_id"] for entry in manifest["fixtures"]] == [str(copy)]
    assert manifest["fixtures"][0]["survivor_id"] == str(final)
    # Its survivor publishes no forecast of its own, so the copy's forecast keeps it.
    assert manifest["retained"][str(kept_copy)] == ["FORECAST_NOT_ON_SURVIVOR"]
    c.rollback()

    prepared = deletion.prepare(c, tmp_path)
    assert prepared["status"] == "AWAITING_OWNER", prepared
    assert prepared["rehearsal"]["counts_match_manifest"] and prepared["rehearsal"]["rolled_back"]
    assert Path(prepared["backup_id"]).parts[0] == "fixture-deletion"
    sha = prepared["manifest_sha256"]
    # The rehearsal left everything in place; nothing runs before the owner confirms.
    assert c.execute("SELECT count(*) FROM football.matches WHERE id=%s", (copy,)).fetchone() == (
        1,
    )
    assert deletion.execute(c, sha)["status"] == "AWAITING_OWNER"
    assert deletion.prepare(c, tmp_path)["status"] == "AWAITING_OWNER"  # same manifest, reused

    confirmation = _confirm(c, sha)
    result = deletion.execute(c, sha)
    assert result["status"] == "EXECUTED" and result["deleted"] == 1, result
    assert c.execute("SELECT count(*) FROM football.matches WHERE id=%s", (copy,)).fetchone() == (
        0,
    )
    assert c.execute(
        "SELECT match_id FROM football.match_provider_mappings WHERE provider_id=%s "
        "AND provider_match_id='2'",
        (PROVIDER_B,),
    ).fetchone() == (final,)
    assert _served(c, final, kept_final) == {final, kept_final}
    assert _cleanup(c, copy) == [
        ("TERMINAL_REJECTED", "CONSOLIDATED_DUPLICATE_V1"),
        ("DELETED", "PROVIDER_INTEGRITY_DELETION_V1"),
    ]
    evidence = c.execute(
        """SELECT evidence FROM football.resolution_case_dispositions
           WHERE case_key=%s AND disposition='DELETED'""",
        (f"fixture_record:{copy}",),
    ).fetchone()
    assert evidence is not None
    assert evidence[0]["authorization"] == {"kind": "OWNER_CONFIRMATION", "id": str(confirmation)}
    assert evidence[0]["deleted_rows"]["product_fixtures"][0]["fixture_id"] == str(copy)
    # The retained copy and its forecast are untouched.
    assert c.execute(
        "SELECT count(*) FROM football.matches WHERE id=%s", (kept_copy,)
    ).fetchone() == (1,)
    # Nothing can recreate the deleted copy; writers are sent to the survivor.
    assert deletion.deleted_fixture(c, copy) == final
    with pytest.raises(psycopg.Error, match="deleted as a duplicate"):
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) "
            "SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s",
            (copy, final),
        )
    c.rollback()
    with pytest.raises(ValueError, match="EXECUTED"):
        deletion.execute(c, sha)
    c.rollback()
    assert deletion.prepare(c, tmp_path)["status"] == "NOTHING_TO_DELETE"


def test_a_deletion_without_a_rehearsed_manifest_in_execution_is_refused(
    connection: Connection[Any],
) -> None:
    c = connection
    final, copy = _pair(c, 21, SPURS_A, IPSWICH_A)
    c.commit()
    assert _submit(c, [final, copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()
    evidence = {
        key: "x"
        for key in ("backup_id", "rehearsal_receipt_sha256", "verification_assessment_id",
                    "dependency_check_sha256", "incident_id")
    }  # fmt: skip
    standing = deletion.standing_authorization(c)
    evidence |= {"manifest_sha256": "a" * 64,
                 "authorization": {"kind": "STANDING", "id": str(standing)}}  # fmt: skip
    with pytest.raises(psycopg.Error, match="not a stored, rehearsed manifest"):
        record_disposition(
            c, case_key=f"fixture_record:{copy}", rule=deletion.POLICY,
            actor="test", reason="no confirmation", evidence=evidence,
        )  # fmt: skip
    c.rollback()
    # A first disposition may not be a deletion either.
    with pytest.raises(psycopg.errors.CheckViolation, match="first disposition"):
        record_disposition(
            c, case_key="fixture_record:new", rule=deletion.POLICY, actor="test",
            reason="x", evidence=evidence, reconstruction={"subjects": []},
        )  # fmt: skip
    c.rollback()


def test_standing_authorization_deletes_automatically_keeps_archived_evidence_and_revokes(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1 and archival identity retention."""
    c = connection
    final, copy = _pair(c, 31, SPURS_A, IPSWICH_A)
    other_final, other_copy = _pair(c, 41, BODO, LUDOGORETS)
    c.commit()
    for pair in ((final, copy), (other_final, other_copy)):
        assert _submit(c, list(pair))["result"]["status"] == "CONSOLIDATED"
        c.commit()
    # Append-only evidence names the copy; it no longer pins it.
    c.execute("INSERT INTO football.product_result_review_cases (fixture_id) VALUES (%s)", (copy,))
    c.commit()
    # The evidence guard keeps the foreign key's rule: a fixture with evidence is
    # never deleted without its tombstone.
    with pytest.raises(psycopg.errors.ForeignKeyViolation, match="no tombstone"):
        c.execute("DELETE FROM football.matches WHERE id=%s", (copy,))
    c.rollback()

    report = deletion.run_cycle(c, tmp_path, limit=1)
    # One fixture per manifest: two rounds delete both, the third finds nothing left.
    assert report["deleted"] == 2 and report["status"] == "NOTHING_TO_DELETE", report
    assert _matches(c, copy) == 0 and _matches(c, other_copy) == 0
    assert c.execute(
        "SELECT count(*) FROM football.product_result_review_cases WHERE fixture_id=%s", (copy,)
    ).fetchone() == (1,)
    assert deletion.live_fixture_id(c, copy) == final
    statuses = [row[0] for row in c.execute(
        "SELECT status FROM football.fixture_deletion_manifests ORDER BY prepared_at")]  # fmt: skip
    assert statuses == ["EXECUTED", "EXECUTED"]
    evidence = c.execute(
        """SELECT evidence->'authorization' FROM football.resolution_case_dispositions
           WHERE case_key=%s AND disposition='DELETED'""",
        (f"fixture_record:{copy}",),
    ).fetchone()
    assert evidence is not None and evidence[0]["kind"] == "STANDING"
    # New evidence must name a live fixture, as the foreign key required.
    with pytest.raises(psycopg.errors.ForeignKeyViolation, match="not a live fixture"):
        c.execute(
            "INSERT INTO football.product_result_review_cases (fixture_id) VALUES (%s)",
            (other_copy,),
        )
    c.rollback()

    # Revoked: the next copy waits for the owner; nothing is deleted.
    late_final, late_copy = _pair(c, 51, SPURS_A, LUDOGORETS)
    c.commit()
    assert _submit(c, [late_final, late_copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()
    _revoke(c)
    assert deletion.standing_authorization(c) is None
    report = deletion.run_cycle(c, tmp_path)
    assert report["status"] == "AWAITING_OWNER" and report["deleted"] == 0, report
    assert _matches(c, late_copy) == 1


def test_a_revocation_stops_a_manifest_between_batches_and_a_new_grant_resumes_it(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = connection
    pairs = [_pair(c, 61, SPURS_A, IPSWICH_A), _pair(c, 71, BODO, LUDOGORETS)]
    c.commit()
    for pair in pairs:
        assert _submit(c, list(pair))["result"]["status"] == "CONSOLIDATED"
        c.commit()
    monkeypatch.setattr(deletion, "BATCH", 1)
    prepared = deletion.prepare(c, tmp_path)
    c.commit()
    assert prepared["status"] == "READY" and prepared["fixtures"] == 2, prepared
    applied = deletion._apply_batch
    calls: list[int] = []

    def revoke_before_second(*args: Any) -> dict[str, int]:
        calls.append(1)
        if len(calls) == 2:
            # The owner revokes from another session between the two batches.
            with psycopg.connect(c.info.dsn, password=c.info.password) as owner:
                owner.execute("SELECT football.revoke_standing_deletion_authorization('test')")
        return applied(*args)

    monkeypatch.setattr(deletion, "_apply_batch", revoke_before_second)
    result = deletion.execute(c, prepared["manifest_sha256"])
    assert result["status"] == "REVOKED" and result["deleted"] == 1, result
    assert sorted(_matches(c, copy) for _, copy in pairs) == [0, 1]
    monkeypatch.setattr(deletion, "_apply_batch", applied)
    # Nothing resumes while no authorization is in force.
    assert deletion.run_cycle(c, tmp_path)["status"] == "AWAITING_OWNER"
    c.execute(
        "SELECT football.grant_standing_deletion_authorization(%s, 'test: owner grants again')",
        (deletion.DECISION,),
    )
    c.commit()
    report = deletion.run_cycle(c, tmp_path)
    assert report["deleted"] == 1 and report["status"] == "NOTHING_TO_DELETE", report
    assert [_matches(c, copy) for _, copy in pairs] == [0, 0]


def _observe_statistic(c: Connection[Any], fixture: UUID, value: int) -> UUID:
    """A FINAL corners observation (seeded directly; projection has its own tests)."""
    c.execute("SET session_replication_role = replica")
    row = c.execute(
        """INSERT INTO football.fixture_statistic_observations (semantic_sha256,fixture_id,
               provider_code,provider_match_id,metric,period,capture_state,definition,
               home_value,away_value,original,source_snapshot_id,source_resource_id,known_at,
               parser_version)
           VALUES (encode(sha256(convert_to(%s::text,'UTF8')),'hex'),%s,'fotmob','m',
                   'corners','FULL_MATCH','FINAL','fotmob:statistics.corners',%s,1,'{}',
                   gen_random_uuid(),gen_random_uuid(),clock_timestamp(),'test')
           RETURNING observation_id""",
        (str(fixture), fixture, value),
    ).fetchone()
    c.execute("SET session_replication_role = origin")
    assert row is not None
    return UUID(str(row[0]))


def test_a_copys_statistics_are_decided_on_its_survivor_before_the_copy_is_deleted(
    connection: Connection[Any], tmp_path: Path
) -> None:
    c = connection
    final, copy = _pair(c, 81, SPURS_A, IPSWICH_A)
    c.commit()
    assert _submit(c, [final, copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()
    observation = _observe_statistic(c, copy, 7)
    # The copy's statistics were decided on the copy before it was consolidated.
    c.execute("SET session_replication_role = replica")
    c.execute(
        """INSERT INTO football.fixture_statistic_decisions (semantic_sha256,fixture_id,metric,
               period,rule_version,disposition,home_value,away_value,provider_families,
               observation_ids,evidence,reason,known_at)
           VALUES (repeat('e',64),%s,'corners','FULL_MATCH','test','SINGLE_SOURCE',7,1,
                   '{fotmob}',ARRAY[%s]::uuid[],'[]','test',clock_timestamp())""",
        (copy, observation),
    )
    c.execute("SET session_replication_role = origin")
    c.commit()
    # Statistics never keep a copy: they follow its tombstone to the survivor.
    assert [e["fixture_id"] for e in deletion.assess(c, [copy])["eligible"]] == [str(copy)]
    assert c.execute("SELECT football.consolidated_fixture(%s)", (copy,)).fetchone() == (final,)
    # The decision path refuses to cite the copy's observation for an unrelated fixture.
    with pytest.raises(psycopg.Error, match="invalid evidence"):
        c.execute(
            "SELECT football.decide_fixture_statistics(%s::jsonb)",
            (
                f'[{{"fixture_id":"{UUID(int=5)}","metric":"corners","period":"FULL_MATCH",'
                f'"observation_ids":["{observation}"]}}]',
            ),
        )
    c.rollback()
    # The survivor is qualified history (as a verified final is after the history refresh).
    c.execute(
        """INSERT INTO football.product_match_history_decisions (fixture_id, competition_id,
               home_team_id, away_team_id, kickoff_at, home_goals, away_goals,
               source_provider_code, source_snapshot_id, source_kickoff_precision, eligible,
               reason, source_known_at)
           SELECT f.fixture_id, f.competition_id, f.home_team_id, f.away_team_id, f.kickoff_at,
                  f.home_score, f.away_score, 'test', s.id, 'EXACT', true, 'test',
                  s.acquired_at
           FROM football.product_fixtures f CROSS JOIN LATERAL (
               SELECT id, acquired_at FROM football.source_snapshots LIMIT 1) s
           WHERE f.fixture_id=%s""",
        (final,),
    )
    c.commit()
    report = deletion.run_cycle(c, tmp_path)
    # Consolidated onto the survivor, citing the copy's observation; then deleted.
    decided = c.execute(
        """SELECT home_value, observation_ids FROM football.fixture_statistic_decisions
           WHERE fixture_id=%s AND metric='corners'""",
        (final,),
    ).fetchone()
    assert decided == (7, [observation]), report
    assert _matches(c, copy) == 0, report
    assert report["statistics"][0]["decisions_written"] == 1, report
    # The observation stays whole on the tombstoned copy, which maps to the survivor.
    assert c.execute("SELECT football.consolidated_fixture(%s)", (copy,)).fetchone() == (final,)
    assert c.execute(
        "SELECT fixture_id FROM football.fixture_statistic_observations WHERE observation_id=%s",
        (observation,),
    ).fetchone() == (copy,)


@contextmanager
def _as_worker(c: Connection[Any]) -> Iterator[None]:
    """Run as the operating worker, provisioned exactly as production (v3 role matrix)."""
    matrix = v3_roles.load_matrix()
    prefix = f"mf_del{uuid4().hex[:6]}_"
    c.commit()
    c.autocommit = True
    bootstrap = str(c.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
    passwords = {name: uuid4().hex for name, spec in matrix["roles"].items() if spec["login"]}
    v3_roles.run(c, v3_roles.provision_statements(matrix, prefix, bootstrap, passwords))
    try:
        c.autocommit = False
        c.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(prefix + "matchforge_worker")))
        yield
    finally:
        c.rollback()
        c.autocommit = True
        c.execute("RESET ROLE")
        v3_roles.run(c, v3_roles.rollback_statements(matrix, prefix, bootstrap))
        c.autocommit = False


def test_a_hidden_copy_with_only_a_match_row_is_deleted_by_the_worker_role(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """Production run cd8441d7: a resolved copy with no product fixture row aborted the cycle."""
    c = connection
    final, copy = _pair(c, 61, SPURS_A, IPSWICH_A)
    c.commit()
    assert _submit(c, [final, copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()
    c.execute("DELETE FROM football.product_fixtures WHERE fixture_id=%s", (copy,))
    c.commit()
    # Production runs the cycle as the worker role, which may not write the derived
    # successor lineage (run on 2026-12-06: permission denied on its direct delete).
    with _as_worker(c):
        report = deletion.run_cycle(c, tmp_path)
    assert report["deleted"] == 1, report
    assert _matches(c, copy) == 0 and deletion.live_fixture_id(c, copy) == final
    assert c.execute(
        "SELECT count(*) FROM football.product_fixture_successors WHERE member_fixture_id=%s",
        (copy,),
    ).fetchone() == (0,)
    # Lock-duration evidence: each receipt times its batches and their steps.
    for receipt in (
        c.execute("SELECT rehearsal, execution FROM football.fixture_deletion_manifests").fetchone()
        or ()
    ):
        assert receipt["batch_size"] == deletion.BATCH and receipt["longest_batch_ms"] >= 0
        assert "delete:matches" in receipt["timings_ms"], receipt


def test_prepare_enforces_budget_and_cleans_partial_backup(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Expired budget in prepare()/rehearse() returns BUDGET_SPENT without partial files."""
    c = connection
    final, copy = _pair(c, 101, SPURS_A, IPSWICH_A)
    c.commit()
    assert _submit(c, [final, copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()

    # Expire right after backup() finishes, before rehearse() starts.
    original_backup = deletion.backup

    def backup_then_expire(
        conn: Connection[Any],
        manifest: dict[str, Any],
        root: Path,
        *,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        res = original_backup(conn, manifest, root, deadline=deadline)
        monkeypatch.setattr(deletion, "_budget_expired", lambda _d: True)
        return res

    monkeypatch.setattr(deletion, "backup", backup_then_expire)
    prepared = deletion.prepare(c, tmp_path, budget=timedelta(seconds=30))
    assert prepared["status"] == "BUDGET_SPENT"
    assert c.execute("SELECT count(*) FROM football.fixture_deletion_manifests").fetchone() == (0,)
    assert list((tmp_path / "backups" / "fixture-deletion").glob("*.partial")) == []


def test_execute_enforces_budget_and_resumes_safely(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Budget expiry inside execute() leaves manifest EXECUTING for clean resume."""
    c = connection
    p1 = _pair(c, 111, SPURS_A, IPSWICH_A)
    p2 = _pair(c, 113, BODO, LUDOGORETS)
    c.commit()
    for pair in (p1, p2):
        assert _submit(c, list(pair))["result"]["status"] == "CONSOLIDATED"
        c.commit()

    monkeypatch.setattr(deletion, "BATCH", 1)
    prepared = deletion.prepare(c, tmp_path)
    assert prepared["status"] == "READY"
    sha = prepared["manifest_sha256"]

    applied = deletion._apply_batch
    calls = 0

    def apply_one_then_expire(*args: Any) -> dict[str, int]:
        nonlocal calls
        calls += 1
        res = applied(*args)
        if calls == 1:
            monkeypatch.setattr(deletion, "_budget_expired", lambda _d: True)
        return res

    monkeypatch.setattr(deletion, "_apply_batch", apply_one_then_expire)
    partial = deletion.execute(c, sha, budget=timedelta(seconds=30))
    assert partial["status"] == "BUDGET_SPENT" and partial["deleted"] == 1
    assert c.execute(
        "SELECT status FROM football.fixture_deletion_manifests WHERE manifest_sha256=%s",
        (sha,),
    ).fetchone() == ("EXECUTING",)

    monkeypatch.undo()
    resumed = deletion.run_cycle(c, tmp_path)
    assert resumed["deleted"] == 1 and resumed["status"] == "NOTHING_TO_DELETE"
    assert [_matches(c, p1[1]), _matches(c, p2[1])] == [0, 0]


def test_lock_contention_interrupts_cleanly_and_resumes(
    connection: Connection[Any], tmp_path: Path
) -> None:
    """Lock contention during rehearse/execute rolls back cleanly without corrupting data."""
    from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

    c = connection
    final, copy = _pair(c, 121, SPURS_A, IPSWICH_A)
    c.commit()
    assert _submit(c, [final, copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()

    manifest = deletion.build_manifest(c)
    c.commit()
    with psycopg.connect(c.info.dsn, password=c.info.password) as blocker:
        with blocker.transaction():
            acquire_locks(blocker, (IDENTITY_ADMISSION_LOCK,))
            with pytest.raises(deletion._BatchInterrupted, match="LockNotAvailable"):
                deletion.rehearse(c, manifest, lock_timeout_ms=100)
        blocker.commit()

    prepared = deletion.prepare(c, tmp_path)
    assert prepared["status"] == "READY"
    sha = prepared["manifest_sha256"]
    with psycopg.connect(c.info.dsn, password=c.info.password) as blocker:
        with blocker.transaction():
            acquire_locks(blocker, (IDENTITY_ADMISSION_LOCK,))
            interrupted = deletion.execute(c, sha, lock_timeout_ms=100)
            assert interrupted["status"] == "INTERRUPTED"
            assert interrupted["error"] == "LockNotAvailable"
        blocker.commit()

    resumed = deletion.run_cycle(c, tmp_path)
    assert resumed["deleted"] == 1 and _matches(c, copy) == 0


def test_deletion_and_identity_admission_make_concurrent_progress(
    connection: Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Governed deletion and provider identity admission make concurrent progress on PostgreSQL."""
    import json
    import threading
    from datetime import UTC, datetime

    from football.product.domain import stable_id
    from football.product.historical_backfill import HistoricalBackfillStore
    from football.product.identity_admission import admit_provider_mappings

    from tests.integration.historical_source_fixture import test_snapshot

    c = connection
    seeded_copies: list[UUID] = []
    for i in range(4):
        pair = _pair(c, 131 + i * 2, SPURS_A, IPSWICH_A)
        seeded_copies.append(pair[1])
        c.commit()
        assert _submit(c, list(pair))["result"]["status"] == "CONSOLIDATED"
        c.commit()

    now = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    payload = {
        "response": [
            {
                "league": {"id": 39, "country": "England", "season": 2026},
                "teams": {
                    "home": {"id": 50000 + i, "name": f"ConcH {i}"},
                    "away": {"id": 51000 + i, "name": f"ConcA {i}"},
                },
            }
            for i in range(25)
        ]
    }
    store = HistoricalBackfillStore(c, "api_football", "API-Football", "test-v1")
    snap = test_snapshot(
        store,
        tmp_path,
        source_identity="concurrent/af",
        source_revision="test",
        acquired_at=now,
        manifest_path="raw/af_conc.json",
        payload=json.dumps(payload).encode(),
    )
    provider_id = c.execute(
        "SELECT id FROM football.providers WHERE code = 'api_football'"
    ).fetchone()[0]
    for i in range(50):
        ext_id = str(50000 + i if i < 25 else 51000 + (i - 25))
        team_id = stable_id("team", "api_football", ext_id)
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
        c.execute(
            "INSERT INTO football.product_teams (team_id, name, country, updated_at) "
            "VALUES (%s, %s, 'England', %s)",
            (team_id, f"Conc Team {i}", now),
        )
        c.execute(
            """INSERT INTO football.team_provider_mappings
               (id, team_id, provider_id, provider_team_id, mapping_method,
                mapping_confidence, source_snapshot_id, valid_from, first_seen_at,
                last_seen_at)
               VALUES (%s, %s, %s, %s, 'deterministic', 1.0, %s, %s, %s, %s)""",
            (uuid4(), team_id, provider_id, ext_id, snap, now, now, now),
        )
    c.commit()
    monkeypatch.setattr(deletion, "BATCH", 1)

    del_out: dict[str, Any] = {}
    adm_out: list[dict[str, Any]] = []
    errors: list[Exception] = []

    def run_del() -> None:
        try:
            with psycopg.connect(c.info.dsn, password=c.info.password) as conn_del:
                del_out.update(deletion.run_cycle(conn_del, tmp_path, budget=timedelta(seconds=30)))
        except Exception as exc:
            errors.append(exc)

    def run_adm() -> None:
        try:
            with psycopg.connect(c.info.dsn, password=c.info.password) as conn_adm:
                adm_out.extend(
                    admit_provider_mappings(
                        conn_adm, tmp_path, "api_football", entity_types=("team",), commit_each=True
                    )
                )
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=run_del)
    t2 = threading.Thread(target=run_adm)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert errors == []
    assert int(del_out.get("deleted", 0)) >= 4
    assert all(_matches(c, copy) == 0 for copy in seeded_copies)
    assert len(adm_out) >= 50
