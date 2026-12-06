"""Governed deletion ledger (#883): existing disposition chains still validate,
transitions follow the previous rule, a deletion needs its rehearsed manifest and the
owner's standing authorization in force or confirmation of that manifest, deleted
fixtures cannot be recreated, and the migration rolls back."""

from __future__ import annotations

import json
from uuid import UUID

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120007"
VERSION = "20261206150000"
COMPETITION, SEASON, REAL, COPY = (UUID(int=n) for n in range(91400, 91404))
RECEIPT = json.dumps({"subjects": [{"kind": "test"}]})


def _record(c: psycopg.Connection[object], key: str, rule: str, evidence: dict[str, object],
            supersedes: object = None, receipt: str | None = RECEIPT) -> object:  # fmt: skip
    row = c.execute(
        """INSERT INTO football.resolution_case_dispositions (case_key,disposition,rule,actor,
               reason,evidence,evidence_sha256,reconstruction,supersedes)
           SELECT %s,r.disposition,r.rule,'test','test',%s::jsonb,repeat('b',64),%s::jsonb,%s
           FROM football.resolution_disposition_rules r WHERE r.rule=%s
           RETURNING disposition_id""",
        (key, json.dumps(evidence), receipt, supersedes, rule),
    ).fetchone()
    assert row is not None
    return row[0]


REVIEWED = {"contradicting_source": "x", "checked_alternatives": "x"}
EXHAUSTED = dict.fromkeys(("reassessments", "recovery_paths_tried", "missing_evidence"), "x")


def test_transitions_confirmation_tombstones_and_rollback() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        first = _record(c, "fixture_record:old", "REVIEWED_INVALID_RECORD_V1", REVIEWED)
        _migrate(url, "up-to", VERSION)
        # A chain recorded before the migration continues under the transition table.
        reopened = _record(c, "fixture_record:old", "NEW_EVIDENCE_REOPEN_V1",
                           {"new_evidence": "x"}, first, None)  # fmt: skip
        _record(c, "fixture_record:old", "REVIEWED_INVALID_RECORD_V1", REVIEWED, reopened)
        with pytest.raises(psycopg.errors.CheckViolation, match="cannot move"):
            _record(c, "fixture_record:old", "REASSESSMENT_EXHAUSTED_V1", EXHAUSTED, first)
        # A deletion cites the stored, rehearsed manifest in execution and an
        # authorization in force: the standing grant, or the owner's confirmation.
        case = _record(c, "fixture_record:new", "REVIEWED_INVALID_RECORD_V1", REVIEWED)
        evidence: dict[str, object] = dict.fromkeys(
            ("verification_assessment_id", "dependency_check_sha256", "incident_id"), "x"
        )
        evidence |= {"manifest_sha256": "a" * 64, "backup_id": "b",
                     "rehearsal_receipt_sha256": "c" * 64,
                     "authorization": {"kind": "OWNER_CONFIRMATION",
                                       "id": str(UUID(int=1))}}  # fmt: skip
        with pytest.raises(psycopg.Error, match="not a stored, rehearsed manifest"):
            _record(c, "fixture_record:new", "PROVIDER_INTEGRITY_DELETION_V1", evidence, case)
        c.execute(
            """INSERT INTO football.fixture_deletion_manifests (manifest_sha256,manifest,summary,
                   backup_id,backup_sha256,rehearsal,rehearsal_receipt_sha256,status)
               VALUES (repeat('a',64),'{}','{}','b',repeat('d',64),'{}',repeat('c',64),
                       'EXECUTING')"""
        )
        with pytest.raises(psycopg.Error, match="owner's authorization of manifest"):
            _record(c, "fixture_record:new", "PROVIDER_INTEGRITY_DELETION_V1", evidence, case)
        confirmation = c.execute(
            """SELECT confirmation_id FROM football.record_owner_confirmation('DELETION_MANIFEST',
                   jsonb_build_object('manifest_sha256',repeat('a',64)),
                   '{"tables":{},"backup_id":"b","rehearsal":{}}'::jsonb,
                   clock_timestamp()+interval '5 minutes')"""
        ).fetchone()
        assert confirmation is not None
        evidence["authorization"] = {"kind": "OWNER_CONFIRMATION", "id": str(confirmation[0])}
        _record(c, "fixture_record:new", "PROVIDER_INTEGRITY_DELETION_V1", evidence, case)
        # The migration records the owner's standing grant; a revoked one is refused.
        standing = c.execute("SELECT football.standing_deletion_authorization()").fetchone()
        assert standing is not None and standing[0] is not None
        other = _record(c, "fixture_record:other", "REVIEWED_INVALID_RECORD_V1", REVIEWED)
        evidence["authorization"] = {"kind": "STANDING", "id": str(standing[0])}
        c.execute("SELECT football.revoke_standing_deletion_authorization('test')")
        with pytest.raises(psycopg.Error, match="not in force"):
            _record(c, "fixture_record:other", "PROVIDER_INTEGRITY_DELETION_V1", evidence, other)
        granted = c.execute(
            "SELECT football.grant_standing_deletion_authorization('X','test')"
        ).fetchone()
        assert granted is not None
        evidence["authorization"] = {"kind": "STANDING", "id": str(granted[0])}
        _record(c, "fixture_record:other", "PROVIDER_INTEGRITY_DELETION_V1", evidence, other)
        with pytest.raises(psycopg.Error, match="append-only"):
            c.execute("DELETE FROM football.standing_deletion_authorizations")
        # A deleted fixture is never recreated; its identity lives on the survivor.
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        c.execute("INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
                  (SEASON, COMPETITION))  # fmt: skip
        c.execute(
            """INSERT INTO football.deleted_fixtures (fixture_id,successor_fixture_id,case_key,
                   manifest_sha256,disposition_id) VALUES (%s,%s,'fixture_record:x',%s,%s)""",
            (COPY, REAL, "a" * 64, UUID(int=2)),
        )
        assert c.execute("SELECT football.live_fixture_id(%s)", (COPY,)).fetchone() == (REAL,)
        with pytest.raises(psycopg.Error, match="deleted as a duplicate"):
            c.execute(
                "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
                (COPY, COMPETITION, SEASON),
            )
        with pytest.raises(psycopg.Error, match="append-only"):
            c.execute("DELETE FROM football.deleted_fixtures")

    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as c:
        _migrate(url, "up-to", VERSION)
        _migrate(url, "down-to", PREVIOUS)
        assert c.execute(
            "SELECT count(*) FROM football.resolution_disposition_rules "
            "WHERE rule='PROVIDER_INTEGRITY_DELETION_V1'"
        ).fetchone() == (0,)
        assert c.execute("SELECT to_regclass('football.deleted_fixtures')").fetchone() == (None,)
        assert c.execute(
            "SELECT to_regclass('football.standing_deletion_authorizations')"
        ).fetchone() == (None,)
