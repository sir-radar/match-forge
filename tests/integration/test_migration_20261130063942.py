"""V3 lifecycle census LC-01/LC-02: FotMob PP/Ab codes and placeholder scores.

FotMob's PP (postponed) and Ab (abandoned) codes were read as CANCELLED, which
was terminal, and unplayed matches kept placeholder 0-0 scores. The migration
repairs the stored rows from retained observations and refuses unplayed scores;
the corrected adapter and canonical writer no longer produce either state.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.operational_provider_sync import OperationalProviderSync
from football.providers.fotmob import FotmobLiveScore, FotmobResponse, normalize_daily_matches
from psycopg import Connection

from tests.integration.test_operational_provider_sync import (
    DOBRUDZHA,
    ETAR,
    connection,
    seed_stale_provisional_link,
)

__all__ = ["connection"]

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "infrastructure/migrations/20261130063942_fotmob_status_scores.sql"
)
UP, DOWN = MIGRATION.read_text().split("-- +goose Down")
NATIVE = 5874272


def _fotmob(
    fotmob: OperationalProviderSync,
    kickoff: datetime,
    observed: datetime,
    flags: tuple[bool, bool, bool],
    reason: str | None,
    score: tuple[int, int],
) -> tuple[FotmobLiveScore, UUID]:
    """One daily FotMob row; FotMob sends team scores even for unplayed matches."""
    status: dict[str, Any] = {
        "utcTime": kickoff.isoformat(),
        "started": flags[0],
        "finished": flags[1],
        "cancelled": flags[2],
    }
    if reason is not None:
        status["reason"] = {"short": reason}
    match = {
        "id": NATIVE,
        "tournamentStage": "14",
        "home": {"id": DOBRUDZHA[1], "name": DOBRUDZHA[2], "score": score[0]},
        "away": {"id": ETAR[1], "name": ETAR[2], "score": score[1]},
        "status": status,
    }
    payload = {"leagues": [{"id": 9096, "name": "Second League", "matches": [match]}]}
    raw = json.dumps(payload).encode()
    response = FotmobResponse("/matches", observed, hashlib.sha256(raw).hexdigest(), raw, payload)
    snapshot = fotmob._record_response(f"fixtures-{observed:%Y%m%d%H%M%S}", response)
    (row,) = normalize_daily_matches(response)
    return row, snapshot


def _apply(fotmob: OperationalProviderSync, fixture: UUID, item: tuple[Any, UUID]) -> None:
    """The runtime's per-row path once the native is resolved to the fixture."""
    row, snapshot = item
    fotmob._store_observation(row, snapshot, fixture)
    fotmob._update_canonical_fixture(row, fixture, snapshot)
    fotmob._insert_qualified_history(row, fixture, snapshot)


def _state(connection: Connection[Any], fixture: UUID) -> tuple[Any, ...]:
    return connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture,),
    ).fetchone()


def _effects(connection: Connection[Any], fixture: UUID) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT old_status,new_status,new_home_score,new_away_score
             FROM football.product_fixture_effects WHERE fixture_id=%s ORDER BY effect_id""",
        (fixture,),
    ).fetchall()


def test_corrected_adapter_and_writer_keep_lifecycle_and_scores(
    connection: Connection[Any], tmp_path: Path
) -> None:
    fotmob, provisional, survivor, *_rest = seed_stale_provisional_link(connection, tmp_path)
    kickoff = datetime.fromisoformat("2026-11-14T16:00:00+00:00")
    at = kickoff - timedelta(days=3)
    steps = [
        # A scheduled listing with FotMob's placeholder 0-0.
        ((False, False, False), None, (0, 0), ("SCHEDULED", None, None)),
        ((False, False, True), "PP", (0, 0), ("POSTPONED", None, None)),
        ((False, False, True), "Can", (0, 0), ("CANCELLED", None, None)),
        # The same FotMob match revises its own cancellation.
        ((False, False, False), None, (0, 0), ("SCHEDULED", None, None)),
        ((True, True, False), "FT", (2, 1), ("FINISHED", 2, 1)),
        # A finished result never regresses.
        ((False, False, True), "Can", (0, 0), ("FINISHED", 2, 1)),
        ((False, False, False), None, (0, 0), ("FINISHED", 2, 1)),
    ]
    for index, (flags, reason, score, expected) in enumerate(steps):
        observed = at + timedelta(hours=index)
        _apply(fotmob, provisional, _fotmob(fotmob, kickoff, observed, flags, reason, score))
        assert _state(connection, provisional) == expected, (index, reason)
    # Abandoned in play keeps the score reached.
    row, snapshot = _fotmob(fotmob, kickoff, at, (True, False, True), "Ab", (1, 0))
    assert (row.status, row.home_score, row.away_score) == ("ABANDONED", 1, 0)
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_fixture_observations
           WHERE canonical_fixture_id=%s AND home_score IS NOT NULL
             AND canonical_status IN ('SCHEDULED','POSTPONED','CANCELLED')""",
        (provisional,),
    ).fetchone() == (0,)
    # A cancellation another provider also reports stays terminal.
    cancelled = at + timedelta(hours=10)
    cancel = _fotmob(fotmob, kickoff, cancelled, (False, False, True), "Can", (0, 0))
    _apply(fotmob, survivor, cancel)
    assert _state(connection, survivor) == ("CANCELLED", None, None)
    connection.execute(
        """INSERT INTO football.product_provider_fixture_observations
             (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
              canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,
              observed_at,stale_after,last_fetched_at)
           VALUES (%s,'pitchapi','m_Other01','l_Other01',%s,%s,%s,'CANCELLED',%s,%s,%s)""",
        ("c" * 64, survivor, cancel[1], kickoff, cancelled, cancelled, cancelled),
    )
    later = cancelled + timedelta(hours=1)
    _apply(fotmob, survivor, _fotmob(fotmob, kickoff, later, (False, False, False), None, (0, 0)))
    assert _state(connection, survivor) == ("CANCELLED", None, None)


def _legacy(row: FotmobLiveScore, status: str, score: tuple[int, int]) -> FotmobLiveScore:
    """The observation the previous adapter stored for the same payload."""
    return replace(row, status=status, home_score=score[0], away_score=score[1])


@pytest.mark.parametrize("played", [False, True], ids=["postponed", "played_later"])
def test_migration_repairs_stored_lifecycle_and_scores_and_refuses_new_ones(
    connection: Connection[Any], tmp_path: Path, played: bool
) -> None:
    fotmob, provisional, survivor, *_rest = seed_stale_provisional_link(connection, tmp_path)
    kickoff = datetime.fromisoformat("2026-11-14T16:00:00+00:00")
    at = kickoff - timedelta(days=3)
    connection.execute(DOWN)
    # The previous build stored PP as CANCELLED 0-0 and its terminal state refused
    # the later final, while the history writer still admitted that final.
    pp, pp_snapshot = _fotmob(fotmob, kickoff, at, (False, False, True), "PP", (0, 0))
    fotmob._store_observation(_legacy(pp, "CANCELLED", (0, 0)), pp_snapshot, provisional)
    connection.execute(
        """UPDATE football.product_fixtures SET status='CANCELLED',home_score=0,away_score=0
           WHERE fixture_id=%s""",
        (provisional,),
    )
    if played:
        final, final_snapshot = _fotmob(
            fotmob, kickoff, kickoff + timedelta(hours=2), (True, True, False), "FT", (2, 1)
        )
        fotmob._store_observation(final, final_snapshot, provisional)
        fotmob._insert_qualified_history(final, provisional, final_snapshot)
    assert _state(connection, provisional) == ("CANCELLED", 0, 0)
    connection.execute(
        "UPDATE football.product_fixtures SET home_score=0,away_score=0 WHERE fixture_id=%s",
        (survivor,),
    )
    assert _state(connection, survivor) == ("SCHEDULED", 0, 0)
    before = len(_effects(connection, provisional))

    connection.execute(UP)

    expected = ("FINISHED", 2, 1) if played else ("POSTPONED", None, None)
    assert _state(connection, provisional) == expected
    assert _effects(connection, provisional)[before:] == [("CANCELLED", *expected)]
    assert _state(connection, survivor) == ("SCHEDULED", None, None)
    assert connection.execute(
        """SELECT canonical_status,home_score FROM football.product_provider_fixture_observations
           WHERE canonical_fixture_id=%s AND provider_status='PP'""",
        (provisional,),
    ).fetchall() == [("POSTPONED", None)]
    # Idempotent: a second run finds nothing to repair.
    effects = len(_effects(connection, provisional))
    connection.execute(DOWN)
    connection.execute(UP)
    assert len(_effects(connection, provisional)) == effects
    # The previous build's placeholder scores are refused.
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        connection.execute(
            "UPDATE football.product_fixtures SET home_score=0,away_score=0 WHERE fixture_id=%s",
            (survivor,),
        )
