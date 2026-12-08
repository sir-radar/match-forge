"""The previous alias writer can wake the original date of a verified postponement."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from football.product.external_fixture_reconciliation import inventory, verify_preservation
from football.product.fixture_schedule import record_fixture_mapping_decision

from tests.integration.test_external_contextual_matching import (
    decisions,
    imported,
    pick,
    settle,
)
from tests.integration.test_live_context import FIXTURE, HOME, PROVIDER, SNAPSHOT, _seed_fixture
from tests.integration.test_migration_20261130080741 import _merge
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261202122241"
VERSION = "20261202172513"
# This schema predates football.season_redirects (20261207183414); with no redirects
# every season is its own root, which the current fixture-identity code reads.
SEASON_ROOT = """CREATE FUNCTION football.product_season_root(season uuid)
RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT season $$"""
# Today's settlement code reads accepted fixtures through a function added after VERSION;
# the database gets that function alone so the old alias writer is what is under test.
SETTLEMENT = (
    Path(__file__).parents[2]
    / "infrastructure/migrations/20261202230949_external_settlement_accepted_fixture.sql"
)


def _settlement_functions(db: psycopg.Connection) -> None:
    up = SETTLEMENT.read_text().split("-- +goose Up", 1)[1].split("-- +goose Down", 1)[0]
    db.execute(up.replace("-- +goose StatementBegin", "").replace("-- +goose StatementEnd", ""))
    db.execute(SEASON_ROOT)


@pytest.mark.parametrize(
    ("change", "merged"), [("insert", False), ("update", False), ("insert", True)]
)
def test_alias_writer_resumes_postponed_picks_across_upgrade(change: str, merged: bool) -> None:
    observed = datetime.now(UTC) - timedelta(days=30)
    original = observed + timedelta(days=1)
    kickoff = original + timedelta(days=20)
    later_snapshot = UUID(int=8192)
    alias_team = UUID(int=8193) if merged else HOME
    before_alias = "different club label"
    alias = "town athletic"
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as db:
            _settlement_functions(db)
            _seed_fixture(db)
            db.execute(
                "UPDATE football.product_fixtures SET kickoff_at=%s,identity_status='VERIFIED' "
                "WHERE fixture_id=%s",
                (kickoff, FIXTURE),
            )
            _record_schedule(db, original, kickoff, observed, later_snapshot)
            if merged:
                db.execute("INSERT INTO football.teams (id) VALUES (%s)", (alias_team,))
                db.execute(
                    "INSERT INTO football.product_teams (team_id,name,updated_at) "
                    "VALUES (%s,'Town',now())",
                    (alias_team,),
                )
                _merge(db, alias_team, HOME)
            if change == "update":
                _write_alias(db, before_alias, team=alias_team)
        prediction = imported(
            url,
            pick(home_team=alias.title(), prediction_date=original.date()),
            observed,
        )
        settle(url)
        assert decisions(url, prediction)[-1]["classification"] != "CONTEXTUAL_MATCH"
        with psycopg.connect(url) as db:
            baseline = inventory(db, [prediction])
            _write_alias(db, before_alias, team=alias_team)
            assert _pending_days(db) == []

        _migrate(url, "up-to", VERSION)
        with psycopg.connect(url) as db:
            alias_key = "new-team-spelling" if change == "insert" else "existing-team-spelling"
            _write_alias(db, alias, alias_key, team=alias_team)
            assert _pending_days(db) == [(original.date(),)]

        settle(url)
        with psycopg.connect(url) as db:
            verify_preservation(db, baseline)
            _write_alias(db, alias, alias_key, team=alias_team)
            assert _pending_days(db) == []
        current = decisions(url, prediction)[-1]
        assert current["reason"] == "UNIQUE_RESCHEDULED"
        assert current["fixture_id"] == FIXTURE
        assert current["evidence"]["historical_recovery"] is True

        _migrate(url, "down-to", BEFORE)
        with psycopg.connect(url) as db:
            _write_alias(db, before_alias, alias_key, team=alias_team)
            assert _pending_days(db) == []
            verify_preservation(db, baseline)


def _write_alias(db, name: str, key: str = "existing-team-spelling", *, team: UUID) -> None:
    db.execute(
        """INSERT INTO football.product_team_aliases
           (provider_code,provider_team_id,normalized_name,team_id)
           VALUES ('live_context_test',%s,%s,%s)
           ON CONFLICT (provider_code,provider_team_id) DO UPDATE
           SET normalized_name=EXCLUDED.normalized_name,team_id=EXCLUDED.team_id""",
        (key, name, team),
    )


def _pending_days(db):
    return db.execute(
        "SELECT kickoff_day FROM football.external_context_pending_days ORDER BY kickoff_day"
    ).fetchall()


def _record_schedule(db, original, kickoff, observed, later_snapshot) -> None:
    db.execute(
        "UPDATE football.source_snapshots SET acquired_at=%s WHERE id=%s", (observed, SNAPSHOT)
    )
    db.execute(
        """INSERT INTO football.source_snapshots
           (id,provider_id,source_identity,source_revision,acquired_at,manifest_path,
            manifest_sha256,status)
           VALUES (%s,%s,'alias-reschedule','v2',%s,'tests/reschedule.json',%s,'validated')""",
        (later_snapshot, PROVIDER, kickoff, "a" * 64),
    )
    for snapshot, date, seen, checksum in (
        (SNAPSHOT, original, observed, "a" * 64),
        (later_snapshot, kickoff, kickoff, "b" * 64),
    ):
        db.execute(
            """INSERT INTO football.product_provider_fixture_observations
               (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
                canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,
                provider_home_team_id,provider_away_team_id,observed_at,stale_after,last_fetched_at)
               VALUES (%s,'live_context_test','moved','league',%s,%s,%s,
                       'SCHEDULED','home','away',%s,%s,%s)""",
            (checksum, FIXTURE, snapshot, date, seen, seen, seen),
        )
    record_fixture_mapping_decision(
        db,
        "live_context_test",
        "moved",
        kickoff,
        later_snapshot,
        FIXTURE,
        "AUTO_ACCEPTED",
        "VERIFIED_TEST_FIXTURE",
        {},
    )
