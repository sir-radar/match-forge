"""V3 R08_ID: effective native identity state and decision precedence.

A later admission review never hides an open contradiction; acceptances and
reconciliation outcomes close it; the state is recomputed from history, so
replays, out-of-order observations and concurrent writers agree.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from football.product.api_football import ApiResponse
from football.product.domain import sha256_json
from football.product.fixture_schedule import record_fixture_mapping_decision
from football.product.sync import ProductSync
from psycopg import Connection
from psycopg.errors import RaiseException
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import isolated_database

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "infrastructure/migrations/20261128212808_native_identity_state.sql"
)
PROVIDER = "fotmob"
OBSERVED = datetime(2026, 11, 1, 12, tzinfo=UTC)
SEASON_REVIEW = "provider season label unavailable"
CONTRADICTION = "verified team_provider_mappings contradicts exact-name candidate"


@pytest.fixture
def database(tmp_path: Path) -> Iterator[tuple[str, UUID]]:
    with isolated_database() as url, psycopg.connect(url) as setup:
        sync = ProductSync(setup, cast(Any, object()), tmp_path / "setup", tmp_path / "unused")
        response = ApiResponse("/leagues", OBSERVED, b'{"response":[]}', (), None)
        snapshot = sync._record_response("competitions", response)
        setup.commit()
        yield url, snapshot


def _decide(
    connection: Connection[Any],
    snapshot: UUID,
    native: str,
    disposition: str,
    reason: str,
    minutes: int,
    **evidence: Any,
) -> UUID:
    return record_fixture_mapping_decision(
        connection,
        PROVIDER,
        native,
        OBSERVED + timedelta(minutes=minutes),
        snapshot,
        None,
        disposition,
        reason,
        {"minutes": minutes, **evidence},
    )


def _state(connection: Connection[Any], native: str) -> tuple[Any, ...] | None:
    return connection.execute(
        """SELECT state,effective_decision_id,latest_decision_id,open_contradiction_id,reason
             FROM football.native_identity_states
            WHERE provider_code=%s AND provider_match_id=%s""",
        (PROVIDER, native),
    ).fetchone()


def _outcome(connection: Connection[Any], native: str, contradiction: UUID, outcome: str) -> None:
    evidence = {"case": str(contradiction), "outcome": outcome, "at": str(datetime.now(UTC))}
    connection.execute(
        """INSERT INTO football.identity_reconciliation_outcomes (
               semantic_sha256,provider_code,provider_match_id,contradiction_decision_id,
               outcome,rule,evidence)
           VALUES (%s,%s,%s,%s,%s,'test_rule_v1',%s)""",
        (sha256_json(evidence), PROVIDER, native, contradiction, outcome, Jsonb(evidence)),
    )


def test_a_later_admission_review_never_hides_an_open_contradiction(
    database: tuple[str, UUID],
) -> None:
    url, snapshot = database
    with psycopg.connect(url) as connection:
        review = _decide(
            connection, snapshot, "n1", "REVIEW_REQUIRED", "no exact canonical candidate", 0
        )
        assert _state(connection, "n1") == (
            "REVIEW_REQUIRED",
            review,
            review,
            None,
            "no exact canonical candidate",
        )
        contradiction = _decide(connection, snapshot, "n1", "CONTRADICTORY", CONTRADICTION, 5)
        masking = _decide(connection, snapshot, "n1", "REVIEW_REQUIRED", SEASON_REVIEW, 5)
        later = _decide(connection, snapshot, "n1", "REVIEW_REQUIRED", SEASON_REVIEW, 60)
        assert _state(connection, "n1") == (
            "CONTRADICTED",
            contradiction,
            later,
            contradiction,
            CONTRADICTION,
        )
        assert masking != later

        # A reconciliation outcome closes the contradiction; a reversal reopens it.
        _outcome(connection, "n1", contradiction, "CLOSED")
        assert _state(connection, "n1") == ("REVIEW_REQUIRED", later, later, None, SEASON_REVIEW)
        _outcome(connection, "n1", contradiction, "REOPENED")
        assert _state(connection, "n1")[0] == "CONTRADICTED"

        # An acceptance after the contradiction closes it.
        accepted = _decide(
            connection,
            snapshot,
            "n1",
            "AUTO_ACCEPTED",
            "verified provider IDs and kickoff matched",
            90,
        )
        assert _state(connection, "n1") == (
            "ACCEPTED",
            accepted,
            accepted,
            None,
            "verified provider IDs and kickoff matched",
        )
        # A newer contradiction takes effect again.
        newer = _decide(connection, snapshot, "n1", "CONTRADICTORY", CONTRADICTION, 120)
        assert _state(connection, "n1")[:4] == ("CONTRADICTED", newer, newer, newer)
        _outcome(connection, "n1", newer, "CLOSED")
        assert _state(connection, "n1")[:4] == ("RECONCILED", newer, newer, None)


def test_out_of_order_replays_agree_with_history(database: tuple[str, UUID]) -> None:
    url, snapshot = database
    with psycopg.connect(url) as connection:
        contradiction = _decide(connection, snapshot, "n2", "CONTRADICTORY", CONTRADICTION, 30)
        # An older acceptance replayed later does not close a newer contradiction.
        _decide(connection, snapshot, "n2", "AUTO_ACCEPTED", "older acceptance", 10)
        # An older review replayed later is not the latest decision either.
        _decide(connection, snapshot, "n2", "REVIEW_REQUIRED", SEASON_REVIEW, 20)
        assert _state(connection, "n2") == (
            "CONTRADICTED",
            contradiction,
            contradiction,
            contradiction,
            CONTRADICTION,
        )
        # Replaying an identical decision writes nothing new.
        assert (
            _decide(connection, snapshot, "n2", "CONTRADICTORY", CONTRADICTION, 30) == contradiction
        )
        assert connection.execute(
            "SELECT * FROM football.native_identity_state_of(%s,'n2')", (PROVIDER,)
        ).fetchone()[:4] == ("CONTRADICTED", contradiction, contradiction, contradiction)


def test_outcomes_are_append_only(database: tuple[str, UUID]) -> None:
    url, snapshot = database
    with psycopg.connect(url) as connection:
        contradiction = _decide(connection, snapshot, "n3", "CONTRADICTORY", CONTRADICTION, 0)
        _outcome(connection, "n3", contradiction, "CLOSED")
        connection.commit()
        with pytest.raises(RaiseException):
            connection.execute("UPDATE football.identity_reconciliation_outcomes SET rule='x'")
        connection.rollback()
        with pytest.raises(RaiseException):
            connection.execute("DELETE FROM football.identity_reconciliation_outcomes")


def test_concurrent_writers_for_one_native_converge(database: tuple[str, UUID]) -> None:
    url, snapshot = database
    writers = 6
    barrier = threading.Barrier(writers, timeout=30)

    def write(index: int) -> UUID:
        with psycopg.connect(url) as connection:
            connection.execute("SELECT 1")
            barrier.wait()
            disposition = "CONTRADICTORY" if index % 2 else "REVIEW_REQUIRED"
            decided = _decide(connection, snapshot, "n4", disposition, f"reason {index}", index)
            connection.commit()
            return decided

    with ThreadPoolExecutor(max_workers=writers) as pool:
        decided = list(pool.map(write, range(writers)))
    with psycopg.connect(url) as connection:
        assert _state(connection, "n4")[:4] == ("CONTRADICTED", decided[5], decided[5], decided[5])
        assert (
            connection.execute(
                "SELECT * FROM football.native_identity_state_of(%s,'n4')", (PROVIDER,)
            ).fetchone()[:4]
            == _state(connection, "n4")[:4]
        )


def test_backfill_matches_the_trigger_maintained_state(database: tuple[str, UUID]) -> None:
    url, snapshot = database
    with psycopg.connect(url) as connection:
        _decide(connection, snapshot, "b1", "CONTRADICTORY", CONTRADICTION, 0)
        _decide(connection, snapshot, "b1", "REVIEW_REQUIRED", SEASON_REVIEW, 0)
        _decide(connection, snapshot, "b2", "CONTRADICTORY", CONTRADICTION, 0)
        _decide(
            connection, snapshot, "b2", "MANUAL_ACCEPTED", "operator explicitly accepted mapping", 5
        )
        _decide(connection, snapshot, "b3", "REVIEW_REQUIRED", SEASON_REVIEW, 0)
        _decide(connection, snapshot, "b4", "AUTO_ACCEPTED", "accepted", 0)
        _decide(connection, snapshot, "b4", "CONTRADICTORY", CONTRADICTION, 5)
        maintained = connection.execute(
            "SELECT * FROM football.native_identity_states ORDER BY 1,2"
        ).fetchall()
        up = MIGRATION.read_text().split("-- +goose Up", 1)[1].split("-- +goose Down", 1)[0]
        backfill = up[up.index("WITH latest AS (") :]
        connection.execute("DELETE FROM football.native_identity_states")
        connection.execute(backfill)
        columns = (
            "provider_code,provider_match_id,state,effective_decision_id,latest_decision_id,"
            "open_contradiction_id,reason,candidate_fixture_id,observed_at"
        )
        assert [row[:9] for row in maintained] == connection.execute(
            f"SELECT {columns} FROM football.native_identity_states ORDER BY 1,2"
        ).fetchall()
        assert [row[2] for row in maintained] == [
            "CONTRADICTED",
            "ACCEPTED",
            "REVIEW_REQUIRED",
            "CONTRADICTED",
        ]
