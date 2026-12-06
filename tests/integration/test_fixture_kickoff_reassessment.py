"""Kickoff reassessment (#910) on a disposable database.

The Premier League weekend of 5-6 December 2026: a provider's season schedule listed
every match at the Saturday 15:00 placeholder and was never refreshed, while another
provider reported the matches played on their real slots. Level one against one, the
kickoff authority found the evidence conflicting and the served fixture stayed on
Saturday; a final then froze provider kickoff writes. The stale schedule now loses to
the report of the match being played, and the sweep every sync runs corrects served
fixtures and unresolved survivors, idempotently, without letting a re-sync restore the
rejected kickoff.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_kickoff_authority as authority
from football.product.fixture_schedule import conflicts_with_official_kickoff
from psycopg import Connection
from psycopg.types.json import Jsonb

from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SNAPSHOTS,
    SPURS_A,
    _fixture,
    _seed,
)
from tests.integration.test_team_identity_correction import isolated_database

SUNDAY = SATURDAY + timedelta(days=1, hours=-1)  # the real slot, a day later


@pytest.fixture
def c() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as connection:
        _seed(connection)
        yield connection


def _native(c: Connection[Any], fixture: UUID, provider: UUID, native: str) -> None:
    c.execute(
        """INSERT INTO football.match_provider_mappings (match_id,provider_id,provider_match_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
        (fixture, provider, native, SATURDAY, SATURDAY, SNAPSHOTS[provider]),
    )


def _observe(
    c: Connection[Any], fixture: UUID, provider: UUID, native: str, kickoff: datetime,
    observed: datetime, status: str = "SCHEDULED", score: tuple[int, int] | None = None,
) -> None:  # fmt: skip
    code = "same_event_a" if provider == PROVIDER_A else "same_event_b"
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (semantic_sha256,
               provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
               source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,
               result_score_basis,observed_at,stale_after,last_fetched_at)
           VALUES (md5(%s::text)||md5(%s::text),%s,%s,'league',%s,%s,%s,%s,%s,%s,%s,
                   %s,%s,%s)""",
        (
            uuid4(), uuid4(), code, native, fixture, SNAPSHOTS[provider], kickoff, status,
            *(score or (None, None)), "REGULATION_90" if score else "UNKNOWN",
            observed, observed, observed,
        ),
    )  # fmt: skip


def _placeholder_final(c: Connection[Any], witness_score: tuple[int, int]) -> UUID:
    """A served final on the stale Saturday slot; the witness saw it played on Sunday."""
    fixture = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 1), verified=True,
                       provider=PROVIDER_A)  # fmt: skip
    _observe(c, fixture, PROVIDER_A, "1", SATURDAY, SATURDAY - timedelta(days=50))
    _native(c, fixture, PROVIDER_B, "sunday")
    _observe(c, fixture, PROVIDER_B, "sunday", SUNDAY, SUNDAY - timedelta(days=2))
    _observe(c, fixture, PROVIDER_B, "sunday", SUNDAY, SUNDAY + timedelta(hours=2),
             status="FINISHED", score=witness_score)  # fmt: skip
    c.commit()
    return fixture


def _kickoff(c: Connection[Any], fixture: UUID) -> datetime:
    row = c.execute(
        "SELECT kickoff_at FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


def _ledger(c: Connection[Any], fixture: UUID) -> list[tuple[Any, ...]]:
    return c.execute(
        """SELECT status,prior_kickoff_at,kickoff_at,rejected_kickoffs,resolution_version
           FROM football.fixture_kickoff_corrections WHERE fixture_id=%s
           ORDER BY created_at""",
        (fixture,),
    ).fetchall()


def test_a_stale_schedule_loses_to_the_match_being_played(c: Connection[Any]) -> None:
    fixture = _placeholder_final(c, (1, 1))
    members = authority.members(c, [fixture])
    ruling = authority.decide(c, members, members[0])
    assert (ruling["status"], ruling["authority"]) == ("ACCEPTED", "UNCONTESTED")
    assert ruling["recommended_kickoff_at"] == SUNDAY.isoformat()
    assessed = {item["provider"]: item["assessment"] for item in ruling["evidence"]}
    assert assessed == {"same_event_a": "OUTDATED_SCHEDULE", "same_event_b": "SUPPORTS"}

    # A schedule refreshed after the witness, or two witnesses disagreeing, settles
    # nothing on its own.
    _observe(c, fixture, PROVIDER_A, "1", SATURDAY, SUNDAY + timedelta(hours=3))
    ruling = authority.decide(c, members, members[0])
    assert ruling["status"] == "INCONCLUSIVE"


def test_the_sweep_corrects_a_served_final_once_and_holds(c: Connection[Any]) -> None:
    fixture = _placeholder_final(c, (1, 1))
    preview = authority.reassess_kickoffs(c, apply_changes=False)
    assert [(o["fixture_id"], o["status"], o["applied"]) for o in preview] == [
        (str(fixture), "ACCEPTED", False)
    ]
    assert _kickoff(c, fixture) == SATURDAY

    window = (SATURDAY - timedelta(days=3), SATURDAY + timedelta(days=2))
    assert authority.settle_doubtful_kickoffs(c, SATURDAY) == 1
    c.commit()
    assert _kickoff(c, fixture) == SUNDAY
    assert _ledger(c, fixture) == [
        ("APPLIED", SATURDAY, SUNDAY, [SATURDAY], authority.REASSESSMENT_VERSION)
    ]
    # The served day follows the kickoff; the stale provider cannot move it back, and
    # repeated sweeps record nothing new.
    assert conflicts_with_official_kickoff(c, fixture, SATURDAY)
    assert authority.reassess_kickoffs(c, start=window[0], end=window[1]) == []
    assert len(_ledger(c, fixture)) == 1


def test_an_unresolved_survivor_is_settled_when_the_evidence_decides(
    c: Connection[Any],
) -> None:
    fixture = _placeholder_final(c, (1, 1))
    # Recorded before #910: the stale schedule stood level with the witness.
    c.execute(
        """INSERT INTO football.fixture_kickoff_corrections (fixture_id,request_id,
               resolution_version,status,prior_kickoff_at,authority,evidence,actor)
           VALUES (%s,%s,'FixtureCrossKickoffV1:test','UNRESOLVED',%s,
                   'CONFLICTING_EVIDENCE',%s,'system:test')""",
        (fixture, uuid4(), SATURDAY, Jsonb({})),
    )
    c.commit()
    outcomes = authority.reassess_kickoffs(c, fixture_ids=[fixture])
    c.commit()
    assert [o["applied"] for o in outcomes] == [True]
    assert _kickoff(c, fixture) == SUNDAY
    assert [row[0] for row in _ledger(c, fixture)] == ["UNRESOLVED", "APPLIED"]
    assert authority.reassess_kickoffs(c, fixture_ids=[fixture]) == []


def test_a_witness_with_another_final_moves_nothing(c: Connection[Any]) -> None:
    fixture = _placeholder_final(c, (3, 0))
    outcomes = authority.reassess_kickoffs(c)
    c.commit()
    assert [(o["refusal"], o["applied"]) for o in outcomes] == [
        ("WITNESS_FINAL_SCORE_DISAGREES", False)
    ]
    assert _kickoff(c, fixture) == SATURDAY
    assert _ledger(c, fixture) == []
