"""Integration tests for SoccerVital event linkage and historical repair."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.domain import canonical_json
from football.product.operational_store import (
    OperationalStoreMixin,
    relink_provider_resource_observations,
)
from football.product.soccervital_event_repair import (
    _semantic_sha256,
    apply_association_repair_batch,
    apply_penalty_repair_batch,
    preview_association_repair,
    preview_penalty_repair,
)
from football.providers.soccervital import SoccervitalResponse

from scripts import release_agent
from scripts import release_operation_worker as worker_mod
from scripts import release_operations as operations
from scripts.release_operation_scheduler import OperationScheduler
from tests.integration.provider_control import admit_provider

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture
def test_database_url() -> str:
    return os.environ["TEST_DATABASE_URL"]


def _seed_snapshot(db: psycopg.Connection, provider_code: str, identity: str) -> UUID:
    actual_provider_id = UUID(admit_provider(db, provider_code))
    snapshot_id = uuid4()
    db.execute(
        """INSERT INTO football.source_snapshots (
               id, provider_id, source_identity, source_revision, acquired_at,
               manifest_path, manifest_sha256, status, source_kind
           ) VALUES (%s, %s, %s, 'v1', %s, %s, %s, 'validated', 'REAL_PROVIDER')""",
        (snapshot_id, actual_provider_id, identity, NOW, f"test/{identity}.html", "a" * 64),
    )
    return snapshot_id


def _seed_fixture(db: psycopg.Connection, suffix: str) -> UUID:
    comp_id = uuid4()
    season_id = uuid4()
    home_id = uuid4()
    away_id = uuid4()
    fixture_id = uuid4()
    db.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
    db.execute(
        "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s)",
        (season_id, comp_id),
    )
    db.execute(
        """INSERT INTO football.product_competitions (
               competition_id, name, country, continent, competition_type, season_label,
               availability_status, source_roles, updated_at
           ) VALUES (%s, %s, 'Testland', 'Europe', 'LEAGUE', '2026/27',
                     'NO_RESULTS', '{}'::jsonb, %s)""",
        (comp_id, f"Test League {suffix}", NOW),
    )
    db.execute("INSERT INTO football.teams (id) VALUES (%s), (%s)", (home_id, away_id))
    db.execute(
        """INSERT INTO football.product_teams (team_id, name, country, updated_at)
           VALUES (%s, %s, 'Testland', %s), (%s, %s, 'Testland', %s)""",
        (home_id, f"Home {suffix}", NOW, away_id, f"Away {suffix}", NOW),
    )
    db.execute(
        "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
        (fixture_id, comp_id, season_id),
    )
    db.execute(
        """INSERT INTO football.product_fixtures (
               fixture_id, competition_id, home_team_id, away_team_id,
               kickoff_at, status, home_score, away_score, forecast_availability, updated_at
           ) VALUES (%s, %s, %s, %s, %s, 'FINISHED', 2, 1, 'NOT_ENOUGH_HISTORY', %s)""",
        (fixture_id, comp_id, home_id, away_id, NOW, NOW),
    )
    return fixture_id


def _insert_resource(
    db: psycopg.Connection,
    *,
    provider_match_id: str,
    resource_type: str,
    payload: object,
    snapshot_id: UUID,
    fixture_id: UUID | None = None,
    source_checksum: str | None = None,
    eligibility: str = "UNKNOWN",
) -> UUID:
    checksum = source_checksum or hashlib.sha256(provider_match_id.encode()).hexdigest()
    digest = hashlib.sha256(
        canonical_json(
            {
                "provider": "soccervital",
                "match": provider_match_id,
                "resource": resource_type,
                "payload": payload,
                "source_checksum": checksum,
            }
        )
    ).hexdigest()
    obs_id = uuid4()
    db.execute(
        """INSERT INTO football.product_provider_resource_observations (
               resource_observation_id, semantic_sha256, provider_code, provider_match_id,
               canonical_fixture_id, resource_type, availability_status,
               source_snapshot_id, source_checksum, observed_at, known_at,
               point_in_time_eligibility, development_only, payload, last_fetched_at
           ) VALUES (%s, %s, 'soccervital', %s, %s, %s, 'AVAILABLE',
                     %s, %s, %s, %s, %s, true, %s, %s)""",
        (
            obs_id,
            digest,
            provider_match_id,
            fixture_id,
            resource_type,
            snapshot_id,
            checksum,
            NOW,
            NOW,
            eligibility,
            json.dumps(payload, sort_keys=True),
            NOW,
        ),
    )
    return obs_id


def _seed_mapping_and_decision(
    db: psycopg.Connection,
    *,
    provider_match_id: str,
    fixture_id: UUID,
    snapshot_id: UUID,
    disposition: str,
) -> None:
    provider_id = db.execute(
        "SELECT id FROM football.providers WHERE code = 'soccervital'"
    ).fetchone()[0]
    db.execute(
        """INSERT INTO football.match_provider_mappings (
               match_id, provider_id, provider_match_id, valid_from,
               first_seen_at, last_seen_at, mapping_method, mapping_confidence,
               source_snapshot_id
           ) VALUES (%s, %s, %s, %s, %s, %s, 'explicit_crosswalk', 1.0, %s)""",
        (fixture_id, provider_id, provider_match_id, NOW, NOW, NOW, snapshot_id),
    )
    decision_digest = hashlib.sha256(
        f"soccervital:{provider_match_id}:{fixture_id}:{disposition}".encode()
    ).hexdigest()
    db.execute(
        """INSERT INTO football.product_provider_mapping_decisions (
               semantic_sha256, provider_code, provider_match_id, source_snapshot_id,
               candidate_fixture_id, disposition, reason, evidence, observed_at
           ) VALUES (%s, 'soccervital', %s, %s, %s, %s, 'test', '{}'::jsonb, %s)""",
        (decision_digest, provider_match_id, snapshot_id, fixture_id, disposition, NOW),
    )


def test_store_resource_upgrades_null_canonical_fixture_id(
    test_database_url: str, tmp_path: Path
) -> None:
    with psycopg.connect(test_database_url) as db:
        snap = _seed_snapshot(db, "soccervital", "events-store-upgrade")
        fixture = _seed_fixture(db, "upgrade")
        payload = {"events": [{"id": "soccervital:u1", "type": "GOAL", "penalty": False}]}
        resp = SoccervitalResponse(
            resource_url="https://www.soccervital.com/loadscorenew.php?team=1&static_id=9001",
            fetched_at=NOW,
            sha256="b" * 64,
            raw=b"<table></table>",
            content_type="text/html",
        )

        class _Store(OperationalStoreMixin):
            def __init__(self, conn: psycopg.Connection) -> None:
                self.connection = conn
                self.provider_code = "soccervital"
                self.data_root = tmp_path

        store = _Store(db)
        store._store_resource(
            "9001", None, "NORMALIZED_EVENTS", payload, resp, snap, eligibility="ELIGIBLE"
        )
        # Re-inserting same semantic payload with a resolved fixture_id upgrades NULL.
        store._store_resource(
            "9001", fixture, "NORMALIZED_EVENTS", payload, resp, snap, eligibility="ELIGIBLE"
        )
        linked = db.execute(
            """SELECT canonical_fixture_id FROM football.product_provider_resource_observations
                WHERE provider_code = 'soccervital' AND provider_match_id = '9001'"""
        ).fetchone()
        assert linked == (fixture,)

        # Does not overwrite existing non-NULL link.
        other_fixture = _seed_fixture(db, "other-upgrade")
        store._store_resource(
            "9001", other_fixture, "NORMALIZED_EVENTS", payload, resp, snap, eligibility="ELIGIBLE"
        )
        still_linked = db.execute(
            """SELECT canonical_fixture_id FROM football.product_provider_resource_observations
                WHERE provider_code = 'soccervital' AND provider_match_id = '9001'"""
        ).fetchone()
        assert still_linked == (fixture,)
        db.rollback()


def test_association_repair_batch_dry_run_preserves_review_and_is_idempotent(
    test_database_url: str,
) -> None:
    with psycopg.connect(test_database_url) as db:
        snap = _seed_snapshot(db, "soccervital", "events-repair-test")
        f1 = _seed_fixture(db, "r1")
        f2 = _seed_fixture(db, "r2")
        f_review = _seed_fixture(db, "review")
        f_disagree = _seed_fixture(db, "disagree")

        # Two eligible AUTO_ACCEPTED matches with both EVENTS and NORMALIZED_EVENTS.
        for mid, fix in (("8001", f1), ("8002", f2)):
            _insert_resource(
                db, provider_match_id=mid, resource_type="EVENTS", payload=[], snapshot_id=snap
            )
            _insert_resource(
                db,
                provider_match_id=mid,
                resource_type="NORMALIZED_EVENTS",
                payload={"events": []},
                snapshot_id=snap,
            )
            _seed_mapping_and_decision(
                db,
                provider_match_id=mid,
                fixture_id=fix,
                snapshot_id=snap,
                disposition="AUTO_ACCEPTED",
            )

        # REVIEW_REQUIRED match must never be auto-linked.
        _insert_resource(
            db,
            provider_match_id="8003",
            resource_type="NORMALIZED_EVENTS",
            payload={"events": []},
            snapshot_id=snap,
        )
        _seed_mapping_and_decision(
            db,
            provider_match_id="8003",
            fixture_id=f_review,
            snapshot_id=snap,
            disposition="REVIEW_REQUIRED",
        )

        # Match with no decision must never be auto-linked.
        _insert_resource(
            db,
            provider_match_id="8004",
            resource_type="NORMALIZED_EVENTS",
            payload={"events": []},
            snapshot_id=snap,
        )

        # Existing non-NULL association that disagrees with mapping must not be overwritten.
        _insert_resource(
            db,
            provider_match_id="8005",
            resource_type="NORMALIZED_EVENTS",
            payload={"events": []},
            snapshot_id=snap,
            fixture_id=f1,
            eligibility="ELIGIBLE",
        )
        _seed_mapping_and_decision(
            db,
            provider_match_id="8005",
            fixture_id=f_disagree,
            snapshot_id=snap,
            disposition="AUTO_ACCEPTED",
        )

        preview = preview_association_repair(db)
        assert preview["eligible_unique_auto_accepted_matches"] == 2
        assert preview["eligible_observations_to_update"] == 4
        assert preview["review_required_preserved"] == 1
        assert preview["no_decision_preserved"] == 1
        assert preview["disagreeing_existing_associations"] == 1

        # Apply batch size 1 to verify incremental progress and resumption.
        first = apply_association_repair_batch(db, batch_size=1)
        assert first["processed_matches"] == 1
        assert first["updated_rows"] == 2
        assert first["remaining_matches"] == 1

        second = apply_association_repair_batch(db, batch_size=1)
        assert second["processed_matches"] == 1
        assert second["updated_rows"] == 2
        assert second["remaining_matches"] == 0

        # Idempotent third pass.
        third = apply_association_repair_batch(db, batch_size=10)
        assert third["processed_matches"] == 0
        assert third["updated_rows"] == 0

        # Verify REVIEW_REQUIRED, no-decision, and disagreeing row remained untouched.
        assert db.execute(
            """SELECT canonical_fixture_id FROM football.product_provider_resource_observations
                    WHERE provider_code='soccervital' AND provider_match_id='8003'"""
        ).fetchone() == (None,)
        assert db.execute(
            """SELECT canonical_fixture_id FROM football.product_provider_resource_observations
                    WHERE provider_code='soccervital' AND provider_match_id='8004'"""
        ).fetchone() == (None,)
        assert db.execute(
            """SELECT canonical_fixture_id FROM football.product_provider_resource_observations
                    WHERE provider_code='soccervital' AND provider_match_id='8005'"""
        ).fetchone() == (f1,)
        # Verify helper preserves non-NULL when only_unlinked=True.
        assert (
            relink_provider_resource_observations(
                db, "soccervital", "8005", f_disagree, NOW, only_unlinked=True
            )
            == 0
        )


def test_penalty_repair_batch_fixes_normalized_events_and_merges_duplicates(
    test_database_url: str,
) -> None:
    with psycopg.connect(test_database_url) as db:
        snap = _seed_snapshot(db, "soccervital", "events-penalty-repair")
        checksum = "c" * 64
        bad_payload = {
            "events": [
                {
                    "id": "soccervital:p1",
                    "type": "GOAL",
                    "player_name": "Mattia Zaccagni (Penalty)",
                    "penalty": False,
                    "own_goal": False,
                },
                {
                    "id": "soccervital:p2",
                    "type": "GOAL",
                    "player_name": "J. Spencer",
                    "penalty": False,
                    "own_goal": False,
                },
            ]
        }
        good_payload = {
            "events": [
                {
                    "id": "soccervital:p1",
                    "type": "GOAL",
                    "player_name": "Mattia Zaccagni (Penalty)",
                    "penalty": True,
                    "own_goal": False,
                },
                {
                    "id": "soccervital:p2",
                    "type": "GOAL",
                    "player_name": "J. Spencer",
                    "penalty": False,
                    "own_goal": False,
                },
            ]
        }
        _insert_resource(
            db,
            provider_match_id="9101",
            resource_type="EVENTS",
            payload=[{"player": "Mattia Zaccagni (Penalty)", "penalty": False}],
            snapshot_id=snap,
            source_checksum=checksum,
        )
        _insert_resource(
            db,
            provider_match_id="9101",
            resource_type="NORMALIZED_EVENTS",
            payload=bad_payload,
            snapshot_id=snap,
            source_checksum=checksum,
        )
        # Pre-insert already-corrected row for 9102 to test duplicate-merge path.
        _insert_resource(
            db,
            provider_match_id="9102",
            resource_type="NORMALIZED_EVENTS",
            payload=bad_payload,
            snapshot_id=snap,
            source_checksum=checksum,
        )
        _insert_resource(
            db,
            provider_match_id="9102",
            resource_type="NORMALIZED_EVENTS",
            payload=good_payload,
            snapshot_id=snap,
            source_checksum=checksum,
        )

        preview = preview_penalty_repair(db)
        assert preview["affected_rows"] == 2
        assert preview["affected_matches"] == 2
        assert preview["event_instances_to_fix"] == 2

        applied = apply_penalty_repair_batch(db, batch_size=10)
        assert applied["updated_rows"] == 1
        assert applied["merged_duplicate_rows"] == 1
        assert applied["events_fixed"] == 2
        assert applied["remaining_rows"] == 0

        # Verify digest matches canonical formula and raw EVENTS row is untouched.
        row_9101 = db.execute(
            """SELECT semantic_sha256, payload FROM football.product_provider_resource_observations
                WHERE provider_code='soccervital' AND provider_match_id='9101'
                  AND resource_type='NORMALIZED_EVENTS'"""
        ).fetchone()
        assert row_9101 is not None
        assert row_9101[0] == _semantic_sha256("9101", good_payload, checksum)
        assert row_9101[1]["events"][0]["penalty"] is True
        assert row_9101[1]["events"][1]["penalty"] is False

        raw_9101 = db.execute(
            """SELECT payload FROM football.product_provider_resource_observations
                WHERE provider_code='soccervital' AND provider_match_id='9101'
                  AND resource_type='EVENTS'"""
        ).fetchone()
        assert raw_9101 is not None
        assert raw_9101[0][0]["penalty"] is False

        # Second pass is a no-op.
        again = apply_penalty_repair_batch(db, batch_size=10)
        assert again["processed_rows"] == 0


def _seed_sync_run(
    db: psycopg.Connection,
    *,
    sync_type: str = "SOCCERVITAL_LIVE",
    finished_at: datetime,
    summary: dict[str, object] | None,
) -> UUID:
    run_id = uuid4()
    started_at = finished_at - timedelta(seconds=10)
    worker_id = str(run_id)
    # Keep requested_at <= clock_timestamp() so claim_work sees the work item immediately.
    db.execute(
        """INSERT INTO football.product_sync_runs (
               run_id, sync_type, status, requested_at, worker_id, heartbeat_at, log_path
           ) VALUES (%s, %s, 'QUEUED', LEAST(%s, clock_timestamp() - interval '1 minute'),
                     %s, clock_timestamp(), 'test.log')""",
        (run_id, sync_type, started_at, worker_id),
    )
    db.execute(
        """UPDATE football.product_sync_runs
              SET status = 'RUNNING'
            WHERE run_id = %s""",
        (run_id,),
    )
    db.execute(
        """UPDATE football.product_sync_runs
              SET status = 'SUCCEEDED', finished_at = GREATEST(%s, started_at), summary = %s
            WHERE run_id = %s""",
        (finished_at, json.dumps(summary) if summary is not None else None, run_id),
    )
    return run_id


def _make_fake_agent_and_worker(
    tmp_path: Path,
    test_database_url: str,
    *,
    serving_sha: str,
    now_dt: datetime,
) -> tuple[release_agent.Agent, worker_mod.Worker, dict[str, object]]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    releases_root = tmp_path / "releases"
    release_dir = releases_root / serving_sha
    release_dir.mkdir(parents=True, exist_ok=True)
    current_link = releases_root / "current"
    if current_link.is_symlink() or current_link.exists():
        current_link.unlink()
    current_link.symlink_to(release_dir)

    repo_root = Path(__file__).resolve().parents[2]
    adopted_raw = (repo_root / operations.ADOPTED_PATH).read_text(encoding="utf-8")

    migration_listing = "\n".join(
        f"infrastructure/migrations/{p.name}"
        for p in sorted((repo_root / "infrastructure" / "migrations").glob("*.sql"))
    )

    class _FakeGit:
        def show(self, _sha: str, path: str) -> str | None:
            if path == operations.ADOPTED_PATH:
                return adopted_raw
            return None

        def run(self, *args: str) -> str:
            if args[:2] == ("ls-tree", "-r"):
                return migration_listing
            if args[:2] == ("merge-base", "--is-ancestor"):
                return ""
            return ""

    config = SimpleNamespace(
        state_dir=state_dir,
        releases_root=releases_root,
        runtime_env=tmp_path / "nonexistent.env",
        repository=None,
    )
    state: dict[str, object] = {
        "running": {
            "sha": serving_sha,
            "verified": True,
            "deployed_at": now_dt.isoformat().replace("+00:00", "Z"),
            "migrations": ["202610090300"],
        },
        "releases": [
            {
                "sha": "06bc9c14f9aff8ce5eca0107476b34ca7d263df6",
                "pull_request": {"number": 1588},
                "events": [],
            }
        ],
        "operations": {},
        "operation_activation": {},
        "operation_progress": {},
    }

    agent = release_agent.Agent.__new__(release_agent.Agent)
    agent.config = config
    agent.state = state
    agent.git = _FakeGit()
    agent.clock = lambda: now_dt
    agent.events = []
    agent.save = lambda: None  # type: ignore[assignment]
    agent.event = lambda _rec, kind, msg: agent.events.append((kind, msg))  # type: ignore[assignment]
    agent.probe_running = lambda _running: {"ok": True}  # type: ignore[assignment]

    def _connect(*_args: object, **_kwargs: object) -> contextlib.AbstractContextManager:
        return psycopg.connect(test_database_url)

    worker = worker_mod.Worker(agent, {})
    worker.connect = _connect  # type: ignore[assignment]
    worker.check_migrations = lambda _running, _op: None  # type: ignore[assignment]
    worker.check_release = lambda _op, _act, _prog, _running: None  # type: ignore[assignment]
    worker.scheduler = OperationScheduler(state_dir, db_connect=lambda: None, clock=lambda: now_dt)
    return agent, worker, state


def test_automated_post_deploy_repair_lifecycle_and_recovery(
    test_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now_dt = datetime(2026, 12, 19, 1, 0, tzinfo=UTC)
    serving_sha = "a" * 40
    # Force multiple bounded steps across both repair phases.
    monkeypatch.setitem(
        operations.HANDLERS,
        operations.REPAIR_SOCCERVITAL_EVENTS_HANDLER,
        replace(
            operations.HANDLERS[operations.REPAIR_SOCCERVITAL_EVENTS_HANDLER],
            batch_limit=2,
        ),
    )

    with psycopg.connect(test_database_url) as db:
        snap = _seed_snapshot(db, "soccervital", "events-auto-lifecycle")
        f1, f2, f3 = _seed_fixture(db, "al1"), _seed_fixture(db, "al2"), _seed_fixture(db, "al3")
        f_rev = _seed_fixture(db, "al-rev")
        f_conf_a, f_conf_b = _seed_fixture(db, "al-ca"), _seed_fixture(db, "al-cb")

        # 3 eligible AUTO_ACCEPTED matches (exceeds batch_limit=2).
        for mid, fix in (("7101", f1), ("7102", f2), ("7103", f3)):
            _insert_resource(
                db, provider_match_id=mid, resource_type="EVENTS", payload=[], snapshot_id=snap
            )
            _insert_resource(
                db,
                provider_match_id=mid,
                resource_type="NORMALIZED_EVENTS",
                payload={"events": []},
                snapshot_id=snap,
            )
            _seed_mapping_and_decision(
                db,
                provider_match_id=mid,
                fixture_id=fix,
                snapshot_id=snap,
                disposition="AUTO_ACCEPTED",
            )

        # Unsafe records that must remain preserved & unlinked:
        # 1) REVIEW_REQUIRED
        _insert_resource(
            db,
            provider_match_id="7201",
            resource_type="NORMALIZED_EVENTS",
            payload={"events": []},
            snapshot_id=snap,
        )
        _seed_mapping_and_decision(
            db,
            provider_match_id="7201",
            fixture_id=f_rev,
            snapshot_id=snap,
            disposition="REVIEW_REQUIRED",
        )
        # 2) NO_DECISION
        _insert_resource(
            db,
            provider_match_id="7202",
            resource_type="NORMALIZED_EVENTS",
            payload={"events": []},
            snapshot_id=snap,
        )
        # 3) Existing non-NULL association disagreeing with active mapping (must be preserved)
        _insert_resource(
            db,
            provider_match_id="7203",
            resource_type="NORMALIZED_EVENTS",
            payload={"events": []},
            snapshot_id=snap,
            fixture_id=f_conf_b,
        )
        _seed_mapping_and_decision(
            db,
            provider_match_id="7203",
            fixture_id=f_conf_a,
            snapshot_id=snap,
            disposition="AUTO_ACCEPTED",
        )

        # 3 misclassified scored penalties (exceeds batch_limit=2).
        for idx, mid in enumerate(("7301", "7302", "7303")):
            _insert_resource(
                db,
                provider_match_id=mid,
                resource_type="NORMALIZED_EVENTS",
                payload={
                    "events": [
                        {
                            "id": f"soccervital:pen-{idx}",
                            "type": "GOAL",
                            "player_name": "Player One (Penalty)",
                            "penalty": False,
                            "own_goal": False,
                        }
                    ]
                },
                snapshot_id=snap,
                source_checksum=f"{idx:064d}",
            )
        db.commit()

    # 1) Post-deployment adoption triggers automatically without CLI or approval.
    agent, worker, state = _make_fake_agent_and_worker(
        tmp_path, test_database_url, serving_sha=serving_sha, now_dt=now_dt
    )
    agent.adopt_declared()
    op_id = "repair-soccervital-events-historical"
    assert op_id in state["operations"]  # type: ignore[operator]
    assert op_id in state["operation_activation"]  # type: ignore[operator]
    assert state["operations"][op_id]["classification"] == "AUTOMATIC"  # type: ignore[index]
    assert (tmp_path / "state" / "operation-wake").is_file()
    # Mark unrelated previously-adopted historical operations COMPLETED so the scheduler runs ours.
    for other_id in list(state["operations"]):  # type: ignore[attr-defined]
        if other_id != op_id:
            state["operation_progress"][other_id] = {"status": "COMPLETED"}  # type: ignore[index]

    # 2) First bounded step processes 2 of 3 matches and saves checkpoint.
    worker.run_next(state)
    prog1 = operations.read_status(tmp_path / "state", op_id)
    assert prog1["status"] == "RUNNING"
    assert prog1["completed_associations"] == 2
    assert prog1["associations_remaining"] == 1

    # 3) Concurrent execution prevention: external lease on fixture_observations blocks worker.
    blocker_op = {
        "id": "other-writer",
        "handler": operations.REPAIR_SOCCERVITAL_EVENTS_HANDLER,
        "resources": {"read": [], "write": ["fixture_observations"]},
    }
    ext_acq = worker.scheduler.evaluate_and_acquire(blocker_op)
    assert ext_acq.acquired and ext_acq.execution_token is not None
    worker.run_next(state)
    blocked_prog = operations.read_status(tmp_path / "state", op_id)
    assert blocked_prog["status"] == "WAITING_FOR_RESOURCES"
    worker.scheduler.release_and_wake(blocker_op, ext_acq.execution_token)

    # 4) Worker restart/resume with a brand-new Worker instance finishes repairs.
    _, worker2, _ = _make_fake_agent_and_worker(
        tmp_path, test_database_url, serving_sha=serving_sha, now_dt=now_dt
    )
    # Step 2: finishes remaining 1 association match and fixes 2 of 3 penalty rows.
    worker2.run_next(state)
    prog2 = operations.read_status(tmp_path / "state", op_id)
    assert prog2["status"] == "RUNNING"
    assert prog2["completed_associations"] == 3
    assert prog2["associations_remaining"] == 0
    assert prog2["completed_penalties"] == 2
    assert prog2["penalties_remaining"] == 1

    # Step 3: fixes final penalty row, hits PENDING_TELEMETRY (must NOT mark COMPLETED).
    worker2.run_next(state)
    prog_pending = operations.read_status(tmp_path / "state", op_id)
    assert prog_pending["status"] == "WAITING_FOR_PREREQUISITES"
    assert prog_pending["verification_report"]["verification"]["status"] == "PENDING_TELEMETRY"

    # 5) Insert post-deployment SOCCERVITAL_LIVE run with valid event_telemetry -> COMPLETES.
    with psycopg.connect(test_database_url) as db:
        _seed_sync_run(
            db,
            finished_at=now_dt + timedelta(seconds=30),
            summary={
                "event_telemetry": {
                    "matches_requested": 3,
                    "events_returned": 6,
                    "resources_inserted": 3,
                    "resources_updated": 0,
                }
            },
        )
        db.commit()

    # Clear backoff window so the verification recheck runs immediately.
    prog_pending["next_attempt_at"] = None
    worker2.save(op_id, prog_pending)
    worker2.run_next(state)

    final_prog = operations.read_status(tmp_path / "state", op_id)
    assert final_prog["status"] == "COMPLETED"
    assert final_prog["verification_report"]["verification"]["status"] == "PASS"
    assert (tmp_path / "state" / "operation-evidence" / op_id / "report.json").is_file()

    # 6) Verify unsafe records remain preserved in the database.
    with psycopg.connect(test_database_url) as db:
        unsafe = dict(
            db.execute(
                """SELECT provider_match_id, canonical_fixture_id
                     FROM football.product_provider_resource_observations
                    WHERE provider_code = 'soccervital'
                      AND provider_match_id IN ('7201', '7202', '7203')"""
            ).fetchall()
        )
        assert unsafe == {"7201": None, "7202": None, "7203": f_conf_b}
        # Verify eligible matches are linked and penalties are fixed.
        assert preview_association_repair(db)["eligible_unique_auto_accepted_matches"] == 0
        assert preview_penalty_repair(db)["affected_rows"] == 0

    # 7) Subsequent deployment & repeated worker run never repeat the completed repair.
    state["operation_progress"][op_id] = final_prog  # type: ignore[index]
    state["running"]["sha"] = "b" * 40  # type: ignore[index]
    agent.adopt_declared()
    worker2.run_next(state)
    still_done = operations.read_status(tmp_path / "state", op_id)
    assert still_done["status"] == "COMPLETED"
    assert still_done["completed_at"] == final_prog["completed_at"]


def test_verification_failure_never_reports_completed(
    test_database_url: str, tmp_path: Path
) -> None:
    now_dt = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
    with psycopg.connect(test_database_url) as db:
        # Insert a post-deployment run missing event_telemetry.
        _seed_sync_run(db, finished_at=now_dt + timedelta(seconds=10), summary={})
        db.commit()

    agent, worker, state = _make_fake_agent_and_worker(
        tmp_path, test_database_url, serving_sha="c" * 40, now_dt=now_dt
    )
    agent.adopt_declared()
    op_id = "repair-soccervital-events-historical"
    for other_id in list(state["operations"]):  # type: ignore[attr-defined]
        if other_id != op_id:
            state["operation_progress"][other_id] = {"status": "COMPLETED"}  # type: ignore[index]
    worker.run_next(state)
    prog = operations.read_status(tmp_path / "state", op_id)
    assert prog["status"] != "COMPLETED"
    assert "verification_report" in prog, f"missing verification_report in {prog}"
    assert prog["verification_report"]["verification"]["status"] == "FAIL"
    assert (
        prog["verification_report"]["verification"]["checks"]["event_telemetry_populated"]["status"]
        == "FAIL"
    )
    assert (tmp_path / "state" / "operation-evidence" / op_id / "report.json").is_file()
