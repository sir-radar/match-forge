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


def _native(
    c: Connection[Any],
    fixture: UUID,
    provider: UUID,
    native: str,
    *,
    valid_from: datetime | None = None,
) -> None:
    if valid_from is None:
        c.execute(
            """INSERT INTO football.match_provider_mappings (match_id,provider_id,provider_match_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (fixture, provider, native, SATURDAY, SATURDAY, SNAPSHOTS[provider]),
        )
    else:
        c.execute(
            """INSERT INTO football.match_provider_mappings (match_id,provider_id,provider_match_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id,
                   valid_from)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s,%s)""",
            (fixture, provider, native, SATURDAY, SATURDAY, SNAPSHOTS[provider], valid_from),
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


def test_matchday_date_correction_relocates_recovers_protects_and_is_idempotent(
    c: Connection[Any],
) -> None:
    from football.product import fixture_date_correction as date_correction

    from tests.integration.test_fixture_same_event import IPSWICH_B, SPURS_B

    # Seed Soccerway as primary authority provider with a snapshot.
    soccerway_id = uuid4()
    soccerway_snapshot = uuid4()
    c.execute(
        """INSERT INTO football.providers (id, code, name, source_type)
           VALUES (%s, 'soccerway', 'Soccerway', 'http_api')""",
        (soccerway_id,),
    )
    c.execute(
        """INSERT INTO football.source_snapshots (id, provider_id, source_identity,
               source_revision, manifest_path, manifest_sha256, status, acquired_at)
           VALUES (%s, %s, 'soccerway-test', '1', 'test/sw.json', repeat('c', 64),
                   'validated', %s)""",
        (soccerway_snapshot, soccerway_id, SATURDAY),
    )

    # 1. Wrong-day SCHEDULED fixture: Soccerway says played on SUNDAY with final 2-1.
    wrong_day = _fixture(
        c, 10, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True, provider=PROVIDER_A
    )
    _observe(c, wrong_day, PROVIDER_A, "10", SATURDAY, SATURDAY - timedelta(days=20))
    c.execute(
        """INSERT INTO football.match_provider_mappings (match_id,provider_id,provider_match_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,'sw-10',%s,%s,'deterministic',1,%s)""",
        (wrong_day, soccerway_id, SATURDAY, SATURDAY, soccerway_snapshot),
    )
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (semantic_sha256,
               provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
               source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,
               result_score_basis,observed_at,stale_after,last_fetched_at)
           VALUES (md5(%s::text)||md5(%s::text),'soccerway','sw-10','league',%s,%s,%s,
                   'FINISHED',2,1,'REGULATION_90',%s,%s,%s)""",
        (
            uuid4(),
            uuid4(),
            wrong_day,
            soccerway_snapshot,
            SUNDAY,
            SUNDAY + timedelta(hours=2),
            SUNDAY + timedelta(hours=2),
            SUNDAY + timedelta(hours=2),
        ),
    )

    # 2. Stale SCHEDULED fixture with NO alternate-date evidence (missing result alone).
    missing_only = _fixture(
        c, 11, SPURS_B, IPSWICH_B, SATURDAY, score=None, verified=True, provider=PROVIDER_A
    )
    _observe(c, missing_only, PROVIDER_A, "11", SATURDAY, SATURDAY - timedelta(days=5))
    c.commit()

    result = date_correction.correct_matchday_dates(
        c, SATURDAY.date(), "UTC", apply=True, query_providers=False
    )
    assert result["status"] == "COMPLETED"
    assert result["fixtures_examined"] == 2
    assert result["incorrectly_dated_identified"] == 1
    assert result["relocated"] == 1
    assert result["missing_results_recovered"] == 1
    assert result["statuses_corrected"] == 1
    assert result["confirmed_correct"] == 1
    assert len(result["relocations"]) == 1
    assert result["relocations"][0]["old_matchday"] == SATURDAY.date().isoformat()
    assert result["relocations"][0]["new_matchday"] == SUNDAY.date().isoformat()
    assert result["relocations"][0]["authority"] == "SOCCERWAY"

    # Canonical fixture relocated and result recovered; missing-result fixture untouched.
    assert _kickoff(c, wrong_day) == SUNDAY
    assert _kickoff(c, missing_only) == SATURDAY
    row = c.execute(
        "SELECT status, home_score, away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (wrong_day,),
    ).fetchone()
    assert row == ("FINISHED", 2, 1)

    # Stale provider backfill is blocked from moving the fixture back to SATURDAY.
    assert conflicts_with_official_kickoff(c, wrong_day, SATURDAY)

    # Committed product events were staged for BOTH source and destination matchdays.
    scopes = {
        r[0]
        for r in c.execute(
            "SELECT DISTINCT scope FROM football.product_events WHERE entity_id=%s",
            (wrong_day,),
        ).fetchall()
    }
    assert any(SATURDAY.date().isoformat() in s for s in scopes)
    assert any(SUNDAY.date().isoformat() in s for s in scopes)

    # Repeated execution on SATURDAY and SUNDAY produces zero unintended changes.
    repeat_sat = date_correction.correct_matchday_dates(
        c, SATURDAY.date(), "UTC", apply=True, query_providers=False
    )
    assert repeat_sat["relocated"] == 0
    assert repeat_sat["duplicates_consolidated"] == 0
    repeat_sun = date_correction.correct_matchday_dates(
        c, SUNDAY.date(), "UTC", apply=True, query_providers=False
    )
    assert repeat_sun["relocated"] == 0
    assert repeat_sun["confirmed_correct"] == 1


def test_system_wide_reassessment_relocates_scheduled_soccerway_disagreement(
    c: Connection[Any],
) -> None:
    soccerway_id = uuid4()
    soccerway_snapshot = uuid4()
    c.execute(
        """INSERT INTO football.providers (id, code, name, source_type)
           VALUES (%s, 'soccerway', 'Soccerway', 'http_api')""",
        (soccerway_id,),
    )
    c.execute(
        """INSERT INTO football.source_snapshots (id, provider_id, source_identity,
               source_revision, manifest_path, manifest_sha256, status, acquired_at)
           VALUES (%s, %s, 'soccerway-sched', '1', 'test/sws.json', repeat('d', 64),
                   'validated', %s)""",
        (soccerway_snapshot, soccerway_id, SATURDAY),
    )
    fixture = _fixture(
        c, 20, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True, provider=PROVIDER_A
    )
    _observe(c, fixture, PROVIDER_A, "20", SATURDAY, SATURDAY - timedelta(days=10))
    c.execute(
        """INSERT INTO football.match_provider_mappings (match_id,provider_id,provider_match_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,'sw-20',%s,%s,'deterministic',1,%s)""",
        (fixture, soccerway_id, SATURDAY, SATURDAY, soccerway_snapshot),
    )
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (semantic_sha256,
               provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
               source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,
               result_score_basis,observed_at,stale_after,last_fetched_at)
           VALUES (md5(%s::text)||md5(%s::text),'soccerway','sw-20','league',%s,%s,%s,
                   'SCHEDULED',NULL,NULL,'UNKNOWN',%s,%s,%s)""",
        (
            uuid4(),
            uuid4(),
            fixture,
            soccerway_snapshot,
            SUNDAY,
            SATURDAY - timedelta(days=1),
            SATURDAY - timedelta(days=1),
            SATURDAY - timedelta(days=1),
        ),
    )
    c.commit()

    assert authority.settle_doubtful_kickoffs(c, SATURDAY) == 1
    c.commit()
    assert _kickoff(c, fixture) == SUNDAY
    assert authority.reassess_kickoffs(c, fixture_ids=[fixture]) == []


def test_matchday_date_correction_consolidates_destination_twin_and_holds_conflicts(
    c: Connection[Any],
) -> None:
    from football.product import fixture_date_correction as date_correction

    from tests.integration.test_fixture_same_event import BODO, LUDOGORETS

    # 1. Stale SCHEDULED copy on SATURDAY whose played twin already sits on SUNDAY.
    stale_copy = _fixture(
        c, 30, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True, provider=PROVIDER_A
    )
    _observe(c, stale_copy, PROVIDER_A, "30", SATURDAY, SATURDAY - timedelta(days=10))
    played_twin = _fixture(
        c, 31, SPURS_A, IPSWICH_A, SUNDAY, score=(2, 0), verified=True, provider=PROVIDER_B
    )
    _observe(
        c,
        played_twin,
        PROVIDER_B,
        "31",
        SUNDAY,
        SUNDAY + timedelta(hours=2),
        status="FINISHED",
        score=(2, 0),
    )

    # 2. Conflicting authoritative observations (refreshed after witness) stay unresolved.
    conflicted = _fixture(
        c, 32, BODO, LUDOGORETS, SATURDAY, score=None, verified=True, provider=PROVIDER_A
    )
    _observe(c, conflicted, PROVIDER_A, "32", SATURDAY, SUNDAY + timedelta(hours=4))
    _native(c, conflicted, PROVIDER_B, "32-b")
    _observe(c, conflicted, PROVIDER_B, "32-b", SUNDAY, SUNDAY + timedelta(hours=3))
    c.commit()

    result = date_correction.correct_matchday_dates(
        c, SATURDAY.date(), "UTC", apply=True, query_providers=False
    )
    assert result["duplicates_consolidated"] == 1
    assert result["relocated"] == 0
    assert result["awaiting_evidence"] == 1
    assert result["owner_intervention_required"] == 0

    # Stale copy consolidated into played_twin (no longer served on SATURDAY).
    resolved = c.execute(
        """SELECT representative_fixture_id FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND active AND resolution_status='DUPLICATE_RESOLVED'""",
        (stale_copy,),
    ).fetchone()
    assert resolved == (played_twin,)

    # Conflicted fixture was NOT moved and was recorded UNRESOLVED idempotently.
    assert _kickoff(c, conflicted) == SATURDAY
    assert [row[0] for row in _ledger(c, conflicted)] == ["UNRESOLVED"]
    date_correction.correct_matchday_dates(
        c, SATURDAY.date(), "UTC", apply=True, query_providers=False
    )
    assert [row[0] for row in _ledger(c, conflicted)] == ["UNRESOLVED"]


def test_reassigned_mapping_orphan_consolidated_and_inconclusive_never_confirmed(
    c: Connection[Any],
) -> None:
    from football.product import fixture_date_correction as date_correction
    from football.product import score_refresh

    from tests.integration.test_fixture_same_event import BODO, LUDOGORETS

    # 1. Reassigned-mapping orphan (exact Bayern/Paderborn & Polonia Bytom pattern):
    # PROVISIONAL SCHEDULED fixture on SATURDAY whose ONLY mapping was closed (valid_to set)
    # and reassigned to a VERIFIED FINISHED twin on SUNDAY (even with split team identity).
    orphan = _fixture(
        c, 40, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=False, provider=PROVIDER_A
    )
    real_twin = _fixture(
        c, 41, BODO, LUDOGORETS, SUNDAY, score=(1, 0), verified=True, provider=PROVIDER_B
    )
    c.execute(
        """UPDATE football.match_provider_mappings
           SET valid_from = %s, valid_to = %s
           WHERE match_id = %s AND provider_id = %s AND provider_match_id = '40'""",
        (SATURDAY - timedelta(days=2), SATURDAY - timedelta(days=1), orphan, PROVIDER_A),
    )
    _native(c, real_twin, PROVIDER_A, "40", valid_from=SATURDAY - timedelta(days=1))

    # 2. Fixture with no active mappings and no reassigned mapping -> INCONCLUSIVE, never confirmed.
    unmapped = _fixture(
        c, 42, SPURS_A, BODO, SATURDAY, score=(0, 0), verified=True, provider=PROVIDER_A
    )
    c.execute(
        """UPDATE football.match_provider_mappings
           SET valid_from = %s, valid_to = %s
           WHERE match_id = %s""",
        (SATURDAY - timedelta(days=3), SATURDAY - timedelta(days=2), unmapped),
    )
    c.commit()

    result = date_correction.correct_matchday_dates(
        c, SATURDAY.date(), "UTC", apply=True, query_providers=False
    )
    assert result["awaiting_results_examined"] == 1
    assert result["awaiting_results_resolved"] == 1
    assert result["duplicates_consolidated"] == 1
    assert result["confirmed_correct"] == 0
    assert result["inconclusive_unverified"] == 1

    resolved = c.execute(
        """SELECT representative_fixture_id, resolution_version
           FROM football.fixture_identity_resolutions
           WHERE member_fixture_id = %s AND active AND resolution_status = 'DUPLICATE_RESOLVED'""",
        (orphan,),
    ).fetchone()
    assert resolved == (real_twin, "ReassignedMappingOrphanV1")

    # Score refresh's evidence pass is score-only and finds nothing left to apply.
    window = score_refresh.matchday_window(SATURDAY.date(), "UTC")
    prep = score_refresh.recover_from_retained_evidence(
        c, score_refresh.matchday_fixtures(c, window)
    )
    assert prep["db_recovered"] == 0 and prep["statuses_corrected"] == 0
