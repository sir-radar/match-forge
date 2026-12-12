"""Wrong provider kickoff times are corrected or withdrawn, and duplicates still merge."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import fixture_kickoff_authority as authority
from football.product import provider_kickoff_corrections as corrections
from football.product.fixture_same_day import resolve_same_day
from psycopg import Connection

from tests.integration.test_fixture_kickoff_reassessment import _native, _observe
from tests.integration.test_fixture_same_day import DATE_ONLY
from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    OPPONENTS_A,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SNAPSHOTS,
    SPURS_A,
    _fixture,
    _seed,
)
from tests.integration.test_team_identity_correction import isolated_database

HOUR = timedelta(hours=1)
EARLY = SATURDAY - HOUR


@pytest.fixture
def c() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _final(c: Connection[Any], number: int, home: UUID, away: UUID, kickoff: datetime) -> UUID:
    """A verified final whose history the provider under correction supplied."""
    fixture = _fixture(c, number, home, away, kickoff, score=(3, 2), verified=True,
                       provider=PROVIDER_A)  # fmt: skip
    c.execute(
        """INSERT INTO football.product_team_match_history (fixture_id,competition_id,
               home_team_id,away_team_id,kickoff_at,home_goals,away_goals,source_provider_code,
               source_snapshot_id)
           SELECT fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,3,2,
                  'same_event_a',%s
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (SNAPSHOTS[PROVIDER_A], fixture),
    )
    return fixture


def _manifest(tmp_path: Path, *rows: tuple[UUID, datetime | None]) -> dict[str, Any]:
    path = tmp_path / "kickoffs.json"
    path.write_text(
        json.dumps(
            {
                "name": "test-kickoffs-v1",
                "provider": "same_event_a",
                "root_cause_key": "TEST",
                "owner_directive": "TEST",
                "offset_minutes": 60,
                "columns": corrections.COLUMNS,
                "corrections": [
                    [str(fixture), "x#1", EARLY.isoformat(),
                     kickoff.isoformat() if kickoff else None, "test" if kickoff else None]
                    for fixture, kickoff in rows
                ],
            }
        )
    )  # fmt: skip
    return corrections.load_manifest(path)


def _stored(c: Connection[Any], fixture: UUID) -> tuple[Any, ...]:
    row = c.execute(
        """SELECT f.kickoff_at,h.kickoff_at,h.source_kickoff_precision
           FROM football.product_fixtures f
           JOIN football.product_team_match_history h USING (fixture_id)
           WHERE f.fixture_id=%s""",
        (fixture,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def test_confirmed_times_move_the_rest_keep_their_date_and_reruns_change_nothing(
    c: Connection[Any], tmp_path: Path
) -> None:
    proven = _final(c, 1, SPURS_A, IPSWICH_A, EARLY)
    unproven = _final(c, 2, OPPONENTS_A[0], OPPONENTS_A[1], EARLY)
    # Corrected since the review: no longer shows the wrong kickoff.
    moved = _final(c, 3, OPPONENTS_A[2], OPPONENTS_A[3], SATURDAY)
    c.commit()
    manifest = _manifest(tmp_path, (proven, SATURDAY), (unproven, None), (moved, None))
    assert corrections.preview(c, manifest)["pending"] == 2
    c.commit()

    assert corrections.apply(c, manifest, "test").opened == 2
    assert _stored(c, proven) == (SATURDAY, SATURDAY, "EXACT")
    assert _stored(c, unproven) == (DATE_ONLY, DATE_ONLY, "DATE_ONLY")
    assert _stored(c, moved) == (SATURDAY, SATURDAY, "EXACT")
    done = {"fixtures": 3, "pending": 0, "corrected": 1, "withdrawn": 1}
    assert corrections.preview(c, manifest) == done
    c.commit()
    assert corrections.apply(c, manifest, "test").opened == 0
    assert corrections.preview(c, manifest) == done
    # No provider can write the wrong kickoff back.
    assert authority.rejects_kickoff(c, proven, EARLY)
    assert authority.rejects_kickoff(c, unproven, EARLY)


def test_a_withdrawn_time_yields_to_later_evidence(c: Connection[Any], tmp_path: Path) -> None:
    fixture = _final(c, 1, SPURS_A, IPSWICH_A, EARLY)
    c.commit()
    corrections.apply(c, _manifest(tmp_path, (fixture, None)), "test")
    _native(c, fixture, PROVIDER_B, "witness")
    _observe(c, fixture, PROVIDER_B, "witness", SATURDAY, SATURDAY + 2 * HOUR,
             status="FINISHED", score=(3, 2))  # fmt: skip
    c.commit()
    [outcome] = authority.reassess_kickoffs(c, fixture_ids=[fixture])
    assert outcome["applied"], outcome
    assert _stored(c, fixture)[0] == SATURDAY


def test_a_duplicate_an_hour_apart_still_resolves_to_the_real_kickoff(
    c: Connection[Any], tmp_path: Path
) -> None:
    """Kayserispor v Kasimpasa, 2 November 2025: the wrong copy sat one hour early."""
    wrong = _final(c, 1, SPURS_A, IPSWICH_A, EARLY)
    real = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=(3, 2), verified=True,
                    provider=PROVIDER_B)  # fmt: skip
    c.commit()
    corrections.apply(c, _manifest(tmp_path, (wrong, None)), "test")
    [record] = resolve_same_day(c)
    assert record["refusal"] is None
    assert record["representative_id"] == str(real)
    assert c.execute(
        "SELECT kickoff_at FROM football.product_fixtures WHERE fixture_id=%s", (real,)
    ).fetchone() == (SATURDAY,)
