"""Governed physical deletion of consolidated duplicates (#883), on a real database."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import fixture_deletion as deletion
from football.product.resolution_dispositions import record_disposition
from psycopg import Connection

from tests.integration.test_fixture_duplicate_reports import _cleanup, _round, _served, _submit
from tests.integration.test_fixture_same_event import (
    BODO,
    IPSWICH_A,
    LUDOGORETS,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SPURS_A,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _matches(c: Connection[Any], fixture: UUID) -> int:
    row = c.execute("SELECT count(*) FROM football.matches WHERE id=%s", (fixture,)).fetchone()
    return int(row[0]) if row else 0


def _confirm(c: Connection[Any], sha: str) -> UUID:
    row = c.execute(
        """SELECT confirmation_id FROM football.record_owner_confirmation(
               'DELETION_MANIFEST', jsonb_build_object('manifest_sha256',%s::text),
               '{"tables":{},"backup_id":"b","rehearsal":{}}'::jsonb,
               clock_timestamp() + interval '10 minutes')""",
        (sha,),
    ).fetchone()
    assert row is not None
    c.commit()
    return UUID(str(row[0]))


def _pair(c: Connection[Any], number: int, home: UUID, away: UUID) -> tuple[UUID, UUID]:
    final = _fixture(c, number, home, away, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, number + 1, home, away, SATURDAY + timedelta(hours=1), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _round(c, final, copy)
    return final, copy


def test_a_confirmed_manifest_deletes_a_consolidated_copy_and_keeps_evidence(
    connection: Connection[Any], tmp_path: Path
) -> None:
    c = connection
    final, copy = _pair(c, 1, SPURS_A, IPSWICH_A)
    kept_final, kept_copy = _pair(c, 11, BODO, LUDOGORETS)
    forecast(c, kept_copy, SATURDAY - timedelta(days=1))
    c.commit()
    for pair in ((final, copy), (kept_final, kept_copy)):
        assert _submit(c, list(pair))["result"]["status"] == "CONSOLIDATED"
        c.commit()

    manifest = deletion.build_manifest(c)
    assert [entry["fixture_id"] for entry in manifest["fixtures"]] == [str(copy)]
    assert manifest["fixtures"][0]["survivor_id"] == str(final)
    assert "PUBLISHED_FORECAST:product_forecasts.fixture_id" in manifest["retained"][str(kept_copy)]
    c.rollback()

    prepared = deletion.prepare(c, tmp_path)
    assert prepared["status"] == "AWAITING_OWNER", prepared
    assert prepared["rehearsal"]["counts_match_manifest"] and prepared["rehearsal"]["rolled_back"]
    assert Path(prepared["backup_id"]).parts[0] == "fixture-deletion"
    sha = prepared["manifest_sha256"]
    # The rehearsal left everything in place; nothing runs before the owner confirms.
    assert c.execute("SELECT count(*) FROM football.matches WHERE id=%s", (copy,)).fetchone() == (
        1,
    )
    assert deletion.execute(c, sha)["status"] == "AWAITING_OWNER"
    assert deletion.prepare(c, tmp_path)["status"] == "AWAITING_OWNER"  # same manifest, reused

    confirmation = _confirm(c, sha)
    result = deletion.execute(c, sha)
    assert result["status"] == "EXECUTED" and result["deleted"] == 1, result
    assert c.execute("SELECT count(*) FROM football.matches WHERE id=%s", (copy,)).fetchone() == (
        0,
    )
    assert c.execute(
        "SELECT match_id FROM football.match_provider_mappings WHERE provider_id=%s "
        "AND provider_match_id='2'",
        (PROVIDER_B,),
    ).fetchone() == (final,)
    assert _served(c, final, kept_final) == {final, kept_final}
    assert _cleanup(c, copy) == [
        ("TERMINAL_REJECTED", "CONSOLIDATED_DUPLICATE_V1"),
        ("DELETED", "PROVIDER_INTEGRITY_DELETION_V1"),
    ]
    evidence = c.execute(
        """SELECT evidence FROM football.resolution_case_dispositions
           WHERE case_key=%s AND disposition='DELETED'""",
        (f"fixture_record:{copy}",),
    ).fetchone()
    assert evidence is not None
    assert evidence[0]["owner_manifest_confirmation"] == str(confirmation)
    assert evidence[0]["deleted_rows"]["product_fixtures"][0]["fixture_id"] == str(copy)
    # The retained copy and its forecast are untouched.
    assert c.execute(
        "SELECT count(*) FROM football.matches WHERE id=%s", (kept_copy,)
    ).fetchone() == (1,)
    # Nothing can recreate the deleted copy; writers are sent to the survivor.
    assert deletion.deleted_fixture(c, copy) == final
    with pytest.raises(psycopg.Error, match="deleted as a duplicate"):
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) "
            "SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s",
            (copy, final),
        )
    c.rollback()
    with pytest.raises(ValueError, match="EXECUTED"):
        deletion.execute(c, sha)
    c.rollback()
    assert deletion.prepare(c, tmp_path)["status"] == "NOTHING_TO_DELETE"


def test_a_deletion_without_the_owner_confirmation_of_its_manifest_is_refused(
    connection: Connection[Any],
) -> None:
    c = connection
    final, copy = _pair(c, 21, SPURS_A, IPSWICH_A)
    c.commit()
    assert _submit(c, [final, copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()
    evidence = {
        key: "x"
        for key in ("backup_id", "rehearsal_receipt_sha256", "verification_assessment_id",
                    "dependency_check_sha256", "incident_id", "standing_authorization")
    }  # fmt: skip
    evidence |= {"manifest_sha256": "a" * 64, "owner_manifest_confirmation": str(UUID(int=7))}
    with pytest.raises(psycopg.Error, match="owner's confirmation of manifest"):
        record_disposition(
            c, case_key=f"fixture_record:{copy}", rule=deletion.POLICY,
            actor="test", reason="no confirmation", evidence=evidence,
        )  # fmt: skip
    c.rollback()
    # A first disposition may not be a deletion either.
    with pytest.raises(psycopg.errors.CheckViolation, match="first disposition"):
        record_disposition(
            c, case_key="fixture_record:new", rule=deletion.POLICY, actor="test",
            reason="x", evidence=evidence, reconstruction={"subjects": []},
        )  # fmt: skip
    c.rollback()
