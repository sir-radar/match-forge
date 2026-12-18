"""Verify permanent retention, child immutability, and revision lineage migration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from football.product.fixture_attribution import fixture_attribution
from psycopg.errors import RaiseException

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import NOW, _code, _snapshot, _world
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261217203300"
VERSION = "20261218010818"


def test_recommendation_snapshot_retention_and_revisions_migration() -> None:
    with isolated_database(PREVIOUS) as dsn:
        with psycopg.connect(dsn) as conn:
            conn.execute("SELECT football.authorize_worker_publication()")
            code = _code()
            admit_provider(conn, code)
            snap = _snapshot(conn, code)
            world = _world(conn)
            fix_id = str(world["match"])
            comp_id = str(world["competition"])
            team_a = str(world["home"])
            team_b = str(world["away"])

            with fixture_attribution(conn, snapshot_id=snap):
                conn.execute(
                    """INSERT INTO football.product_fixtures (
                           fixture_id, competition_id, home_team_id, away_team_id,
                           kickoff_at, status, forecast_availability, identity_status, updated_at
                       ) VALUES (%s, %s, %s, %s, %s, 'SCHEDULED',
                                 'FORECAST_AVAILABLE', 'VERIFIED', %s)""",
                    (fix_id, comp_id, team_a, team_b, NOW + timedelta(hours=2), NOW),
                )
            conn.commit()

        _migrate(dsn, "up-to", VERSION)

        now = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
        with psycopg.connect(dsn) as conn:
            snap_id = str(uuid4())
            item_id = str(uuid4())
            forecast_id = str(uuid4())
            dec_snap_id = str(uuid4())

            conn.execute(
                """INSERT INTO football.daily_recommendation_snapshots (
                       snapshot_id, recommendation_date, timezone, scope, generation_status,
                       policy_version, generated_at, published_at, data_cutoff_at
                   ) VALUES (%s, '2026-12-17', 'Africa/Lagos', 'DEFAULT', 'PUBLISHED', 1, %s, %s, %s)""",
                (snap_id, now, now, now),
            )
            conn.execute(
                """INSERT INTO football.daily_recommendation_items (
                       item_id, snapshot_id, strategy_id, fixture_id, recommendation_date, timezone,
                       competition_id, competition_name, competition_snapshot_json,
                       home_team_id, home_team_name, away_team_id, away_team_name,
                       original_kickoff_at, fixture_snapshot_json,
                       market_id, market_name, market_category, selection_key, selection_label,
                       rank_position, model_probability, probability_pct, threshold_pct, threshold_source,
                       model_id, model_version, forecast_id, original_recommended_odds,
                       generated_at, published_at
                   ) VALUES (
                       %s, %s, 'STANDARD', %s, '2026-12-17', 'Africa/Lagos',
                       %s, 'Snapshot Test League', '{}'::jsonb,
                       %s, 'Team A', %s, 'Team B',
                       %s, '{}'::jsonb,
                       'BTTS', 'Both Teams to Score', 'GOALS', 'YES', 'Yes',
                       1, 0.85, 85.0, 80.0, 'GLOBAL_DEFAULT',
                       'MVP_FORECAST', 'v1', %s, 1.85, %s, %s
                   )""",
                (item_id, snap_id, fix_id, comp_id, team_a, team_b, now + timedelta(hours=2), forecast_id, now, now),
            )
            conn.execute(
                """INSERT INTO football.daily_recommendation_odds_state (
                       item_id, fixture_id, market_id, selection_key, odds_lifecycle_state,
                       original_recommended_odds, current_odds, current_odds_observed_at
                   ) VALUES (%s, %s, 'BTTS', 'YES', 'DYNAMIC', 1.85, 1.85, %s)""",
                (item_id, fix_id, now),
            )
            conn.execute(
                """INSERT INTO football.recommendation_decision_snapshots (
                       snapshot_id, strategy_id, policy_version, threshold_pct, fixture_id,
                       kickoff_at, matchday_date, matchday_timezone, decision_at,
                       forecast_id, model_id, model_version, provenance_key, feature_key,
                       market_id, selection_key, raw_probability, decision_status
                   ) VALUES (
                       %s, 'STANDARD', 1, 80.0, %s,
                       %s, '2026-12-17', 'Africa/Lagos', %s,
                       %s, 'MVP_FORECAST', 'v1', 'prov-1', 'btts',
                       'BTTS', 'YES', 0.85, 'SELECTED'
                   )""",
                (dec_snap_id, fix_id, now + timedelta(hours=2), now, forecast_id),
            )
            conn.commit()

            # Child DELETEs and legacy decision snapshot UPDATE/DELETE are blocked by triggers.
            with pytest.raises(RaiseException):
                conn.execute("DELETE FROM football.daily_recommendation_items WHERE item_id = %s", (item_id,))
            conn.rollback()
            with pytest.raises(RaiseException):
                conn.execute("DELETE FROM football.daily_recommendation_odds_state WHERE item_id = %s", (item_id,))
            conn.rollback()
            with pytest.raises(RaiseException):
                conn.execute(
                    "UPDATE football.recommendation_decision_snapshots SET decision_status = 'REJECTED' WHERE snapshot_id = %s",
                    (dec_snap_id,),
                )
            conn.rollback()
            with pytest.raises(RaiseException):
                conn.execute("DELETE FROM football.recommendation_decision_snapshots WHERE snapshot_id = %s", (dec_snap_id,))
            conn.rollback()

            # Deleting the product_fixtures row must NOT cascade-delete recommendation history.
            conn.execute("SELECT football.authorize_worker_publication()")
            conn.execute(
                """INSERT INTO football.deleted_fixtures (
                       fixture_id, successor_fixture_id, case_key, manifest_sha256, disposition_id
                   ) VALUES (%s, %s, 'test-duplicate-delete', repeat('a', 64), %s)""",
                (fix_id, str(uuid4()), str(uuid4())),
            )
            with fixture_attribution(conn, snapshot_id=snap):
                conn.execute("DELETE FROM football.product_fixtures WHERE fixture_id = %s", (fix_id,))
            conn.commit()

            assert conn.execute("SELECT count(*) FROM football.daily_recommendation_items WHERE item_id = %s", (item_id,)).fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM football.daily_recommendation_odds_state WHERE item_id = %s", (item_id,)).fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM football.recommendation_decision_snapshots WHERE snapshot_id = %s", (dec_snap_id,)).fetchone()[0] == 1

            # Arbitrary update on PUBLISHED snapshot fails, but audited supersession succeeds.
            with pytest.raises(RaiseException):
                conn.execute("UPDATE football.daily_recommendation_snapshots SET policy_version = 99 WHERE snapshot_id = %s", (snap_id,))
            conn.rollback()

            rev2_id = str(uuid4())
            conn.execute(
                """INSERT INTO football.daily_recommendation_snapshots (
                       snapshot_id, recommendation_date, timezone, scope, generation_status,
                       policy_version, generated_at, published_at, revision_number, is_active,
                       supersedes_snapshot_id, revision_reason, revision_authorized_by
                   ) VALUES (%s, '2026-12-17', 'Africa/Lagos', 'DEFAULT', 'PUBLISHED', 1, %s, %s, 2, false, %s, 'Audited test revision', 'test-admin')""",
                (rev2_id, now, now, snap_id),
            )
            conn.execute(
                """UPDATE football.daily_recommendation_snapshots
                   SET is_active = false,
                       superseded_by_snapshot_id = %s,
                       superseded_at = %s,
                       revision_reason = 'Audited test revision',
                       revision_authorized_by = 'test-admin'
                   WHERE snapshot_id = %s""",
                (rev2_id, now, snap_id),
            )
            conn.commit()
