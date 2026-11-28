"""The ProductTeamMergeAutomationPolicyV1 worker: dry runs, gates, apply, reversal, recovery."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import team_reconciliation as worker
from football.product.team_merge import apply_merge

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_team_merge import (
    COMPETITION,
    HISTORICAL,
    HISTORICAL_OPPONENTS,
    KICKOFF,
    OPERATIONAL,
    OPERATIONAL_OPPONENTS,
    OPS_SNAPSHOT,
    SEASON,
    _fixture,
    _qualify_seeded_pairs,
    _record_history,
    _seed,
)

FOTMOB_SNAPSHOT = UUID(int=9700)
FIFTH_HISTORICAL, FIFTH_OPERATIONAL = UUID(int=9701), UUID(int=9702)
PAIR = ",".join(sorted(map(str, (HISTORICAL, OPERATIONAL))))


@pytest.fixture
def url() -> Iterator[str]:
    with isolated_database() as database, psycopg.connect(database) as c:
        _seed(c)
        # The policy's census needs 5 shared matches; the shared seed has 4.
        for fixture, team, opponent, code in (
            (FIFTH_HISTORICAL, HISTORICAL, HISTORICAL_OPPONENTS[0], "hist_test"),
            (FIFTH_OPERATIONAL, OPERATIONAL, OPERATIONAL_OPPONENTS[0], "ops_test"),
        ):
            _fixture(c, fixture, team, opponent, KICKOFF + timedelta(days=28), code, (1, 1))
        _qualify_seeded_pairs(c)
        c.execute(
            "UPDATE football.product_team_match_history SET source_snapshot_id=%s "
            "WHERE fixture_id=%s",
            (OPS_SNAPSHOT, FIFTH_OPERATIONAL),
        )
        _record_history(c)
        # The operational ID holds the live-sync provider, so it is the survivor.
        provider = c.execute(
            """INSERT INTO football.providers (id,code,name,source_type)
               VALUES (gen_random_uuid(),'fotmob','FotMob','http_api')
               ON CONFLICT (code) DO UPDATE SET code=EXCLUDED.code RETURNING id"""
        ).fetchone()
        assert provider is not None
        c.execute(
            """INSERT INTO football.source_snapshots (id,provider_id,source_identity,
                   source_revision,acquired_at,manifest_path,manifest_sha256,status)
               VALUES (%s,%s,'team-reconciliation-test','v1',%s,'tests/fotmob.json',%s,
                       'validated')""",
            (FOTMOB_SNAPSHOT, provider[0], KICKOFF - timedelta(days=30), "f" * 64),
        )
        c.execute(
            """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,'8226',%s,%s,'deterministic',1,%s)""",
            (OPERATIONAL, provider[0], KICKOFF, KICKOFF, FOTMOB_SNAPSHOT),
        )
        c.commit()
        yield database


@pytest.fixture
def connection(url: str) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(url, autocommit=True) as c:
        yield c


def _config(
    tmp_path: Path, *, backup: str = "PASS", deployed_days: float = 8
) -> worker.WorkerConfig:
    root = tmp_path / "repo"
    (root / "docs/evidence").mkdir(parents=True)
    (root / "docs/project-status.json").write_text(
        json.dumps({"owner_decisions": [worker.POLICY_DECISION]})
    )
    (root / worker.POLICY_EVIDENCE).write_text(
        json.dumps({"decision_id": worker.POLICY_DECISION, "status": "APPROVED"})
    )
    state = tmp_path / "state.json"
    point = {
        "captured_at": datetime.now(UTC).isoformat(),
        "restore_rehearsal": backup,
        "snapshot_id": "test",
    }
    state.write_text(
        json.dumps(
            {
                "backups": {
                    "destinations": [{"role": "PRIMARY", "available": True, "latest_point": point}]
                }
            }
        )
    )
    return worker.WorkerConfig(root, state, datetime.now(UTC) - timedelta(days=deployed_days))


def _outcomes(c: psycopg.Connection[Any], run_id: str) -> dict[str, list[str]]:
    rows = c.execute(
        """SELECT outcome,reasons FROM football.product_team_reconciliation_outcomes
           WHERE run_id=%s AND group_key=%s ORDER BY recorded_at""",
        (run_id, PAIR),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def _decisions(c: psycopg.Connection[Any]) -> list[tuple[str, str]]:
    return [
        (row[0], row[1])
        for row in c.execute(
            """SELECT disposition,approval_reference FROM football.product_team_merge_decisions
               ORDER BY decided_at"""
        ).fetchall()
    ]


def _activate(c: psycopg.Connection[Any], config: worker.WorkerConfig) -> None:
    assert worker.activate(c, config, "owner-test", confirm=True)["status"] == "ACTIVATED"


def test_dry_run_classifies_and_writes_only_the_audit(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    result = worker.run(connection, _config(tmp_path), apply=False)
    assert result["status"] == "COMPLETED"
    assert result["summary"]["eligible"] == 1
    assert _outcomes(connection, result["run_id"]) == {"ELIGIBLE": []}
    assert _decisions(connection) == []
    gates = {gate["gate"]: gate["passed"] for gate in result["gates"]}
    assert gates["ACTIVATED"] is False


def test_apply_is_blocked_until_the_owner_activates(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    result = worker.run(connection, _config(tmp_path), apply=True)
    assert result["status"] == "BLOCKED"
    assert "ACTIVATED" in result["stop_reason"]
    assert _decisions(connection) == []
    status = connection.execute(
        "SELECT status FROM football.product_team_reconciliation_runs WHERE run_id=%s",
        (result["run_id"],),
    ).fetchone()
    assert status == ("BLOCKED",)


@pytest.mark.parametrize(
    ("backup", "deployed_days", "failed"),
    [("FAIL", 8, "VERIFIED_BACKUP"), ("PASS", 3, "CLEAN_SYNC_7_DAYS")],
)
def test_activation_refuses_while_a_gate_fails(
    connection: psycopg.Connection[Any],
    tmp_path: Path,
    backup: str,
    deployed_days: float,
    failed: str,
) -> None:
    config = _config(tmp_path, backup=backup, deployed_days=deployed_days)
    result = worker.activate(connection, config, "owner-test", confirm=True)
    assert result["status"] == "REFUSED"
    assert result["failed_gates"] == [failed]
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_reconciliation_activations"
    ).fetchone() == (0,)


def test_activated_apply_merges_checks_and_never_repeats(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    config = _config(tmp_path)
    _activate(connection, config)
    result = worker.run(connection, config, apply=True)
    assert result["status"] == "COMPLETED", result
    assert list(_outcomes(connection, result["run_id"])) == ["APPLIED"]
    checks = connection.execute(
        """SELECT checks FROM football.product_team_reconciliation_outcomes
           WHERE run_id=%s AND outcome='APPLIED'""",
        (result["run_id"],),
    ).fetchone()
    assert checks is not None
    assert all(v for k, v in checks[0].items() if k != "survivor_checks")
    [(disposition, reference)] = _decisions(connection)
    assert disposition == "MERGED"
    assert reference.startswith(f"{worker.POLICY_VERSION}:{worker.POLICY_DECISION}:run=")
    # The merged pair leaves the census, so a retry finds nothing to merge again.
    again = worker.run(connection, _config(tmp_path / "again"), apply=True)
    assert again["status"] == "COMPLETED", again["gates"]
    assert again["summary"]["candidate_team_pairs"] == 0
    assert _outcomes(connection, again["run_id"]) == {}
    assert len(_decisions(connection)) == 1


def test_failed_post_merge_check_reverses_and_stops(
    connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    _activate(connection, config)
    real = worker.post_merge_checks

    def failing(*args: Any) -> dict[str, Any]:
        return real(*args) | {"absorbed_has_no_eligible_history": False}

    monkeypatch.setattr(worker, "post_merge_checks", failing)
    result = worker.run(connection, config, apply=True)
    assert result["status"] == "STOPPED"
    assert "absorbed_has_no_eligible_history" in result["stop_reason"]
    outcomes = _outcomes(connection, result["run_id"])
    assert set(outcomes) == {"FAILED", "REVERSED"}
    assert [d for d, _ in _decisions(connection)] == ["MERGED", "REVERSED"]
    # Nothing was deleted: the merged resolutions are inactive, not gone.
    assert connection.execute(
        """SELECT count(*),count(*) FILTER (WHERE active)
           FROM football.fixture_identity_resolutions
           WHERE resolution_version LIKE 'team-merge:%'"""
    ).fetchone() == (5, 0)


def test_interrupted_merge_is_checked_on_the_next_pass(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    # A pass crashed after apply_merge committed and before its outcome was written.
    crashed = connection.execute(
        """INSERT INTO football.product_team_reconciliation_runs (policy_version,mode,status)
           VALUES (%s,'APPLY','RUNNING') RETURNING run_id""",
        (worker.POLICY_VERSION,),
    ).fetchone()
    assert crashed is not None
    reference = f"{worker.POLICY_VERSION}:{worker.POLICY_DECISION}:run={crashed[0]}:evidence=x"
    assert (
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, reference, confirm=True)["status"]
        == "APPLIED"
    )
    result = worker.run(connection, _config(tmp_path), apply=False)
    assert result["status"] == "COMPLETED"
    assert connection.execute(
        "SELECT status FROM football.product_team_reconciliation_runs WHERE run_id=%s",
        (crashed[0],),
    ).fetchone() == ("INTERRUPTED",)
    # Only the unchecked merge is recorded; the merged pair has left the census.
    assert set(_outcomes(connection, result["run_id"])) == {"ALREADY_APPLIED"}
    assert worker._unchecked_policy_merges(connection) == []


def test_a_second_worker_does_not_run_concurrently(
    connection: psycopg.Connection[Any], url: str, tmp_path: Path
) -> None:
    with psycopg.connect(url, autocommit=True) as other:
        assert other.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (worker.WORKER_LOCK,)
        ).fetchone() == (True,)
        assert worker.run(connection, _config(tmp_path), apply=True) == {"status": "BUSY"}
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_reconciliation_runs"
    ).fetchone() == (0,)


def test_undetermined_survivor_is_held(connection: psycopg.Connection[Any], tmp_path: Path) -> None:
    # Both IDs now hold a live-sync provider and neither has upcoming fixtures.
    connection.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           SELECT %s,id,'9999',%s,%s,'deterministic',1,%s FROM football.providers
           WHERE code='fotmob'""",
        (HISTORICAL, KICKOFF, KICKOFF, FOTMOB_SNAPSHOT),
    )
    result = worker.run(connection, _config(tmp_path), apply=False)
    assert _outcomes(connection, result["run_id"]) == {"HELD": ["SURVIVOR_UNDETERMINED"]}


def test_audit_tables_are_append_only(connection: psycopg.Connection[Any], tmp_path: Path) -> None:
    result = worker.run(connection, _config(tmp_path), apply=False)
    with pytest.raises(psycopg.Error):
        connection.execute(
            "DELETE FROM football.product_team_reconciliation_outcomes WHERE run_id=%s",
            (result["run_id"],),
        )


def test_group_rules_without_a_database() -> None:
    a, b, c = (UUID(int=n) for n in (1, 2, 3))
    groups = worker.census_groups([{"teams": [str(a), str(b)]}, {"teams": [str(b), str(c)]}])
    assert groups == [(a, b, c)]
    held = worker.classify_group(None, groups[0], {})  # type: ignore[arg-type]
    assert held.reasons == ["MULTI_ID_GROUP"] and not held.eligible
    assert worker.names_share_a_word("Club Queretaro", "Queretaro FC")
    assert not worker.names_share_a_word("Club Queretaro", "Gallos Blancos")
    assert worker.names_share_a_word("FC Juarez", "FC Juárez")
    assert not worker.names_share_a_word("FC", "Club")


def test_a_duplicate_created_after_a_merge_blocks_clean_sync(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    config = _config(tmp_path)
    assert (
        apply_merge(connection, OPERATIONAL, HISTORICAL, 3, "owner-test", confirm=True)["status"]
        == "APPLIED"
    )
    assert worker._clean_sync_gate(connection, config.sync_prevention_deployed_at).passed
    # A provider then re-creates the absorbed copy of a match the survivor holds.
    recurrence, kickoff = UUID(int=9703), KICKOFF + timedelta(days=60)
    for fixture, team in ((UUID(int=9704), OPERATIONAL), (recurrence, HISTORICAL)):
        connection.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, COMPETITION, SEASON),
        )
        connection.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at,
                   identity_status)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s,'VERIFIED')""",
            (fixture, COMPETITION, team, OPERATIONAL_OPPONENTS[1], kickoff, KICKOFF),
        )
    gate = worker._clean_sync_gate(connection, config.sync_prevention_deployed_at)
    assert not gate.passed and gate.detail["recurrences"] == 1


def test_evidence_changed_after_classification_is_held_not_applied(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """V3 R07: a run applies only the cohort it froze; a concurrent change is held."""
    config = _config(tmp_path)
    _activate(connection, config)
    sixth_historical, sixth_operational = UUID(int=9703), UUID(int=9704)

    def classify_then_change(
        c: psycopg.Connection[Any],
    ) -> tuple[dict[str, Any], list[worker.Classification]]:
        found, classified = worker.classify(c)
        # Another writer records a sixth shared match before the merge is applied.
        for fixture, team, opponent, code in (
            (sixth_historical, HISTORICAL, HISTORICAL_OPPONENTS[1], "hist_test"),
            (sixth_operational, OPERATIONAL, OPERATIONAL_OPPONENTS[1], "ops_test"),
        ):
            _fixture(c, fixture, team, opponent, KICKOFF + timedelta(days=35), code, (2, 0))
        c.execute(
            "UPDATE football.product_team_match_history SET source_snapshot_id=%s "
            "WHERE fixture_id=%s",
            (OPS_SNAPSHOT, sixth_operational),
        )
        _record_history(c)
        return found, classified

    result = worker.run(connection, config, apply=True, classify_fn=classify_then_change)
    assert result["status"] == "COMPLETED", result
    cohort = result["summary"]["cohort"]
    assert cohort["size"] == 1 and len(cohort["sha256"]) == 64
    # Exactly one outcome for the frozen member, and no merge on changed evidence.
    assert _outcomes(connection, result["run_id"]) == {"HELD": ["APPLY_REFUSED_EVIDENCE_CHANGED"]}
    assert _decisions(connection) == []

    # The next run classifies the changed evidence afresh and applies it.
    again = worker.run(connection, _config(tmp_path / "again"), apply=True)
    assert again["status"] == "COMPLETED", again
    assert again["summary"]["cohort"]["sha256"] != cohort["sha256"]
    assert list(_outcomes(connection, again["run_id"])) == ["APPLIED"]
    assert [d for d, _ in _decisions(connection)] == ["MERGED"]
