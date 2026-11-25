"""Soccerway discovery metadata leaves previous live writes compatible."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from tests.integration.test_soccerway_recovery import _seed
from tests.integration.test_team_identity_correction import isolated_database


def test_soccerway_fixture_discovery_migration_compatibility(tmp_path: Path) -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        now = datetime.now(UTC)
        fixture = _seed(connection, tmp_path, now)[-1]
        connection.execute(
            "UPDATE football.product_fixtures SET status='LIVE',home_score=0,away_score=0 "
            "WHERE fixture_id=%s",
            (fixture,),
        )
        assert connection.execute(
            "SELECT count(*) FROM football.product_soccerway_fixture_discovery"
        ).fetchone() == (0,)
        connection.commit()

        checkpoint = """
            INSERT INTO football.product_soccerway_fixture_discovery
                (fixture_id,kickoff_at,last_attempt_at,next_attempt_at,reason,candidate_provider_match_ids)
            VALUES (%s,%s,%s,%s,'LISTING_UNAVAILABLE','{}')
        """
        with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
            connection.execute(checkpoint, (fixture, now, now, now))
        with connection.transaction():
            connection.execute(checkpoint, (fixture, now, now, now + timedelta(minutes=4)))
            assert connection.execute(
                "SELECT reason FROM football.product_soccerway_fixture_discovery "
                "WHERE fixture_id=%s",
                (fixture,),
            ).fetchone() == ("LISTING_UNAVAILABLE",)
