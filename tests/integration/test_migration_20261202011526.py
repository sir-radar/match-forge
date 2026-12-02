"""Terminal dispositions: registered rules, one chain per case, and closed open lists."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import psycopg
import pytest
from football.product.resolution_cases import case_page
from football.product.resolution_dispositions import (
    fixture_reconstruction,
    record_disposition,
    terminal_counts,
)
from psycopg import Connection
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import isolated_database, seed

RECEIPT = {"subjects": [{"kind": "product_fixture", "fixture_id": "x"}]}
INVALID = {"contradicting_source": "official", "checked_alternatives": []}
EXHAUSTED = {"reassessments": 3, "recovery_paths_tried": ["soccerway"], "missing_evidence": "x"}
DELETION = {
    "manifest_sha256": "a" * 64,
    "backup_id": "b",
    "rehearsal_receipt_sha256": "c" * 64,
    "owner_confirmation": "chat",
}


def _record(connection: Connection[Any], rule: str, evidence: dict[str, Any], **extra: Any) -> Any:
    return record_disposition(
        connection,
        case_key=extra.pop("case_key", "fixture_record:test"),
        rule=rule,
        actor="test",
        reason="test",
        evidence=evidence,
        **extra,
    )


def _terminal(connection: Connection[Any], key: str = "fixture_record:test") -> Any:
    return connection.execute(
        "SELECT disposition FROM football.resolution_terminal_cases WHERE case_key=%s", (key,)
    ).fetchone()


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def test_chain_moves_only_through_registered_transitions(connection: Connection[Any]) -> None:
    with connection.transaction():
        first = _record(connection, "REASSESSMENT_EXHAUSTED_V1", EXHAUSTED, reconstruction=RECEIPT)
    assert _terminal(connection) == ("TERMINAL_IRRECOVERABLE",)

    deleted = _record(connection, "APPROVED_DELETION_MANIFEST_V1", DELETION)
    receipts = connection.execute(
        "SELECT supersedes,reconstruction FROM football.resolution_case_dispositions"
        " WHERE disposition_id=%s",
        (deleted,),
    ).fetchone()
    # A deletion links to the irrecoverable row and keeps its receipt.
    assert receipts == (first, RECEIPT)
    assert _terminal(connection) == ("DELETED",)

    _record(connection, "NEW_EVIDENCE_REOPEN_V1", {"new_evidence": "provider republished"})
    assert _terminal(connection) is None
    _record(connection, "REVIEWED_INVALID_RECORD_V1", INVALID, reconstruction=RECEIPT)
    assert _terminal(connection) == ("TERMINAL_REJECTED",)


@pytest.mark.parametrize(
    ("rule", "evidence", "reconstruction", "message"),
    [
        ("REVIEWED_INVALID_RECORD_V1", {"checked_alternatives": []}, RECEIPT, "requires evidence"),
        ("REVIEWED_INVALID_RECORD_V1", INVALID, None, "check constraint"),
        ("REVIEWED_INVALID_RECORD_V1", INVALID, {"subjects": []}, "check constraint"),
        ("APPROVED_DELETION_MANIFEST_V1", DELETION, RECEIPT, "must be terminal"),
        ("NEW_EVIDENCE_REOPEN_V1", {"new_evidence": "x"}, None, "must be terminal"),
    ],
)
def test_first_disposition_needs_terminal_rule_evidence_and_receipt(
    connection: Connection[Any],
    rule: str,
    evidence: dict[str, Any],
    reconstruction: dict[str, Any] | None,
    message: str,
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match=message):
        _record(connection, rule, evidence, reconstruction=reconstruction)


def test_invalid_moves_forks_and_rewrites_are_refused(connection: Connection[Any]) -> None:
    rejected = _record(connection, "REVIEWED_INVALID_RECORD_V1", INVALID, reconstruction=RECEIPT)
    # A rejected record is not deleted: only irrecoverable cases enter a manifest.
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="cannot move"),
        connection.transaction(),
    ):
        _record(connection, "APPROVED_DELETION_MANIFEST_V1", DELETION, reconstruction=RECEIPT)
    # The rule fixes the disposition.
    with pytest.raises(psycopg.errors.CheckViolation, match="records"), connection.transaction():
        connection.execute(
            """INSERT INTO football.resolution_case_dispositions (case_key,disposition,rule,
                   actor,reason,evidence,evidence_sha256,supersedes)
               VALUES ('fixture_record:test','REOPENED','REVIEWED_INVALID_RECORD_V1','t','t',
                       '{"new_evidence":1}',repeat('0',64),%s)""",
            (rejected,),
        )
    # A second root, or a second successor of the same row, forks the chain.
    with pytest.raises(psycopg.errors.UniqueViolation), connection.transaction():
        connection.execute(
            """INSERT INTO football.resolution_case_dispositions (case_key,disposition,rule,
                   actor,reason,evidence,evidence_sha256,reconstruction)
               VALUES ('fixture_record:test','TERMINAL_REJECTED','REVIEWED_INVALID_RECORD_V1',
                       't','t',%s,repeat('0',64),%s)""",
            (Jsonb(INVALID), Jsonb(RECEIPT)),
        )
    reopen = """INSERT INTO football.resolution_case_dispositions (case_key,disposition,rule,
                    actor,reason,evidence,evidence_sha256,supersedes)
                VALUES (%s,'REOPENED','NEW_EVIDENCE_REOPEN_V1','t','t','{"new_evidence":1}',
                        repeat('0',64),%s)"""
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="another case"),
        connection.transaction(),
    ):
        connection.execute(reopen, ("fixture_record:other", rejected))
    connection.execute(reopen, ("fixture_record:test", rejected))
    with pytest.raises(psycopg.errors.UniqueViolation), connection.transaction():
        connection.execute(reopen, ("fixture_record:test", rejected))
    for statement in (
        "UPDATE football.resolution_case_dispositions SET reason='x'",
        "DELETE FROM football.resolution_case_dispositions",
        "UPDATE football.resolution_disposition_rules SET description='x'",
    ):
        with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
            connection.execute(statement)


def test_terminal_case_leaves_open_lists_and_reopens(tmp_path: Path) -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        seed(connection, tmp_path)
        connection.execute("UPDATE football.product_fixtures SET identity_status='PROVISIONAL'")
        connection.commit()
        page = case_page(connection, "fixtures", {})
        assert page["total"] == 2
        key = next(
            i["case_key"] for i in page["items"] if i["case_key"].startswith("fixture_record:")
        )
        fixture = key.split(":", 1)[1]
        receipt = fixture_reconstruction(connection, fixture)
        assert receipt["subjects"][0]["fixture_id"] == fixture

        record_disposition(
            connection,
            case_key=key,
            rule="REASSESSMENT_EXHAUSTED_V1",
            actor="test",
            reason="no provider publishes this fixture",
            evidence=EXHAUSTED,
            reconstruction=receipt,
        )
        connection.commit()
        assert case_page(connection, "fixtures", {})["total"] == 1
        # A status filter does not bring it back under its last status.
        assert key not in {
            i["case_key"]
            for i in case_page(connection, "fixtures", {"status": "NEEDS_REVIEW"})["items"]
        }
        assert terminal_counts(connection) == {"TERMINAL_IRRECOVERABLE": 1}
        history = case_page(connection, "history", {"case_key": key})
        assert [i["action"] for i in history["items"]][:1] == ["TERMINAL_IRRECOVERABLE"]
        assert history["items"][0]["detail"]["rule"] == "REASSESSMENT_EXHAUSTED_V1"

        record_disposition(
            connection,
            case_key=key,
            rule="NEW_EVIDENCE_REOPEN_V1",
            actor="test",
            reason="provider republished",
            evidence={"new_evidence": "snapshot"},
        )
        connection.commit()
        assert case_page(connection, "fixtures", {})["total"] == 2
        assert terminal_counts(connection) == {}
