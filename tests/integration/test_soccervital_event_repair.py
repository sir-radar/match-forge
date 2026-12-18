"""Integration tests for SoccerVital event linkage and historical repair."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from football.product.domain import canonical_json, stable_id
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

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _seed_snapshot(db: psycopg.Connection, provider_code: str, identity: str) -> UUID:
    provider_id = stable_id("provider", provider_code)
    db.execute(
        """INSERT INTO football.providers (id, code, name, source_type)
           VALUES (%s, %s, %s, 'http_api')
           ON CONFLICT (code) DO NOTHING""",
        (provider_id, provider_code, provider_code.title()),
    )
    actual_provider_id = db.execute(
        "SELECT id FROM football.providers WHERE code = %s",
        (provider_code,),
    ).fetchone()[0]
    snapshot_id = uuid4()
    db.execute(
        """INSERT INTO football.source_snapshots (
               id, provider_id, source_identity, source_revision, manifest_path,
               manifest_sha256, status, source_kind
           ) VALUES (%s, %s, %s, 'v1', %s, %s, 'validated', 'operational')""",
        (snapshot_id, actual_provider_id, identity, f"test/{identity}.html", "a" * 64),
    )
    return snapshot_id


def _seed_fixture(db: psycopg.Connection, suffix: str) -> UUID:
    comp_id = uuid4()
    home_id = uuid4()
    away_id = uuid4()
    fixture_id = uuid4()
    db.execute(
        """INSERT INTO football.product_competitions (
               competition_id, name, season_label, country_name, competition_tier,
               gender, age_group
           ) VALUES (%s, %s, '2026/27', 'Testland', 1, 'MEN', 'SENIOR')""",
        (comp_id, f"Test League {suffix}"),
    )
    db.execute(
        """INSERT INTO football.product_teams (team_id, name, country_name)
           VALUES (%s, %s, 'Testland'), (%s, %s, 'Testland')""",
        (home_id, f"Home {suffix}", away_id, f"Away {suffix}"),
    )
    db.execute(
        """INSERT INTO football.product_fixtures (
               fixture_id, competition_id, home_team_id, away_team_id,
               kickoff_at, status, home_score, away_score
           ) VALUES (%s, %s, %s, %s, %s, 'FINISHED', 2, 1)""",
        (fixture_id, comp_id, home_id, away_id, NOW),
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
    db.execute(
        """INSERT INTO football.product_provider_mapping_decisions (
               provider_code, provider_match_id, source_snapshot_id,
               candidate_fixture_id, disposition, reason, evidence, observed_at
           ) VALUES ('soccervital', %s, %s, %s, %s, 'test', '{}'::jsonb, %s)""",
        (provider_match_id, snapshot_id, fixture_id, disposition, NOW),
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
