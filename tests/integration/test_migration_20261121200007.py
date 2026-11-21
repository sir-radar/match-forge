"""Disputed official results as durable, independently decided Admin cases (#392)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.history_corrections import correct_stale_history
from football.product.resolution_actions import apply_one, preview
from football.product.resolution_cases import case_detail, case_page
from football.product.resolution_results import results_page
from football.product.result_review import reconcile, register, register_file
from psycopg import Connection
from psycopg.types.json import Jsonb

from tests.integration.test_operational_provider_sync import _finished_with_history
from tests.integration.test_team_identity_correction import isolated_database

OWNER = "owner:0123456789abcdef"
SECOND_OWNER = "owner:fedcba9876543210"
SEEDS = Path(__file__).resolve().parents[2] / "config/result-review-seeds.json"


@pytest.fixture(scope="module")
def template() -> Iterator[str]:
    with isolated_database() as url:
        # Record ownership with the isolation guard before creating clones.
        with psycopg.connect(url):
            pass
        yield url


@pytest.fixture
def connection(template: str) -> Iterator[Connection[Any]]:
    """A migrated clone per test, so decisions commit in their own transactions."""
    with isolated_database(template_url=template) as url, psycopg.connect(url) as database:
        yield database


def _observe(connection: Connection[Any], fixture_id: UUID, **changes: Any) -> None:
    """Copy the fixture's latest observation with changed facts, one minute later."""
    connection.execute(
        """INSERT INTO football.product_provider_fixture_observations
           SELECT (jsonb_populate_record(NULL::football.product_provider_fixture_observations,
               to_jsonb(o) || %s::jsonb || jsonb_build_object(
                   'observation_id',uuidv7(),'semantic_sha256',%s::text,
                   'observed_at',o.observed_at+interval '1 minute',
                   'last_fetched_at',o.last_fetched_at+interval '1 minute'))).*
           FROM football.product_provider_fixture_observations o
           WHERE o.canonical_fixture_id=%s
           ORDER BY o.last_fetched_at DESC,o.observed_at DESC LIMIT 1""",
        (Jsonb(changes), uuid4().hex * 2, fixture_id),
    )
    connection.commit()


def _status(connection: Connection[Any], fixture_id: UUID) -> dict[str, Any]:
    row = connection.execute(
        "SELECT to_jsonb(s) FROM football.product_result_review_status s WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone()
    assert row is not None
    return dict(row[0])


def _revisions(connection: Connection[Any], fixture_id: UUID) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            """SELECT r.origin FROM football.product_result_review_revisions r
               JOIN football.product_result_review_cases c USING (case_id)
               WHERE c.fixture_id=%s ORDER BY r.recorded_at,r.revision_id""",
            (fixture_id,),
        )
    ]


def _listed(connection: Connection[Any], fixture_id: UUID, status: str = "") -> list[Any]:
    key = f"result_review:{fixture_id}"
    page = results_page(connection, {"status": status, "page_size": 100})
    return [item for item in page["items"] if item["case_key"] == key]


def _evidence(*, home: int = 0, away: int = 3, checksum: bool = False, finality: str = "FINAL"):
    citation: dict[str, Any] = {"url": "https://organizer.example/ruling/1", "title": "Ruling"}
    if checksum:
        citation["sha256"] = "a" * 64
    return {
        "summary": "The organizer awarded the match after play was suspended.",
        "conflict": "SCORE_BASIS_CONFLICT",
        "claims": [
            {
                "claim_id": "organizer-award",
                "source": "Organizer disciplinary committee",
                "authority": "OFFICIAL",
                "home": home,
                "away": away,
                "score_basis": "AWARDED",
                "finality": finality,
                "citations": [citation],
            }
        ],
        "missing_evidence": ["Referee record"],
    }


def _decide(
    connection: Connection[Any],
    root: Path,
    fixture_id: UUID,
    action: str,
    actor: str = OWNER,
    claim: str | None = None,
) -> dict[str, Any]:
    # Setup commits first: a decision runs in its own transaction and lock order.
    connection.commit()
    request: dict[str, Any] = {
        "case_key": f"result_review:{fixture_id}",
        "action": action,
        "reason": "Reviewed the retained official evidence",
        "candidate": {"claim_id": claim} if claim else {},
    }
    prepared = preview(connection, root, request)
    return apply_one(
        connection,
        root,
        {
            **request,
            "evidence_version": prepared["evidence_version"],
            "approved": True,
            "request_id": str(uuid4()),
        },
        actor,
    )


def test_provider_conflict_opens_one_case_and_clears_without_a_decision(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    assert connection.execute(
        "SELECT count(*) FROM football.product_result_review_cases WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone() == (0,)
    _observe(connection, fixture_id, home_score=0, away_score=3)
    # A repeated scan and a repeated identical observation add nothing.
    _observe(connection, fixture_id, home_score=0, away_score=3)
    assert reconcile(connection)["OPENED"] == 0
    assert _revisions(connection, fixture_id) == ["DETECTED"]
    assert _status(connection, fixture_id)["status"] == "NEEDS_ADMIN_REVIEW"
    [row] = _listed(connection, fixture_id)
    assert (row["status"], row["recovery_reason"], row["providers"]) == (
        "NEEDS_ADMIN_REVIEW",
        "PROVIDER_FINAL_DISAGREEMENT",
        ["pitchapi"],
    )
    detail = case_detail(connection, tmp_path, row["case_key"])
    served, provider = detail["claims"]
    assert (served["home"], served["away"], provider["home"], provider["away"]) == (2, 1, 0, 3)
    assert detail["guidance"]["actions"][0]["eligible"] is False  # no official claim
    # The providers agree again: the case closes and leaves the active list.
    _observe(connection, fixture_id, home_score=2, away_score=1)
    assert _status(connection, fixture_id)["status"] == "NO_LONGER_CONFLICTING"
    assert _listed(connection, fixture_id) == []
    assert len(_listed(connection, fixture_id, "NO_LONGER_CONFLICTING")) == 1
    history = case_page(connection, "history", {"case_key": f"result_review:{fixture_id}"})
    assert [item["status"] for item in history["items"]] == ["EVIDENCE_DETECTED"] * 2


def test_status_conflict_is_detected_for_awarded_and_abandoned_records(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    _observe(
        connection,
        fixture_id,
        provider_code="officialsrc",
        canonical_status="AWARDED",
        home_score=0,
        away_score=3,
        result_score_basis="UNKNOWN",
    )
    [row] = _listed(connection, fixture_id)
    assert row["recovery_reason"] == "RESULT_STATUS_CONFLICT"
    assert row["providers"] == ["officialsrc"]


def test_registered_evidence_is_idempotent_and_never_changes_served_state(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    before = connection.execute(
        """SELECT f.home_score,f.away_score,
                  (SELECT count(*) FROM football.product_match_history_decisions d
                   WHERE d.fixture_id=f.fixture_id)
           FROM football.product_fixtures f WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    first = register(connection, fixture_id, _evidence(), "agent:g1-audit")
    assert first is not None
    assert register(connection, fixture_id, _evidence(), "agent:g1-audit") is None
    assert _revisions(connection, fixture_id) == ["REGISTERED"]
    assert _status(connection, fixture_id)["status"] == "NEEDS_ADMIN_REVIEW"
    assert _status(connection, fixture_id)["holds_automatic_correction"] is True
    after = connection.execute(
        """SELECT f.home_score,f.away_score,
                  (SELECT count(*) FROM football.product_match_history_decisions d
                   WHERE d.fixture_id=f.fixture_id)
           FROM football.product_fixtures f WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    assert before == after
    with pytest.raises(ValueError, match="conflict must be one of"):
        register(connection, fixture_id, {**_evidence(), "conflict": "GUESS"}, "agent:g1-audit")
    connection.commit()
    with pytest.raises(psycopg.Error, match="append-only"), connection.transaction():
        connection.execute("DELETE FROM football.product_result_review_revisions")


def test_independent_review_lifecycle_reopens_only_on_new_evidence(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    register(connection, fixture_id, _evidence(finality="APPEALABLE"), OWNER)
    # The submitter cannot decide its own evidence.
    with pytest.raises(ValueError, match="independent reviewer"):
        _decide(connection, tmp_path, fixture_id, "DEFER", OWNER)
    # An appealable claim cannot be approved.
    blocked = preview(
        connection,
        tmp_path,
        {
            "case_key": f"result_review:{fixture_id}",
            "action": "APPROVE",
            "reason": "x",
            "candidate": {"claim_id": "organizer-award"},
        },
    )
    assert blocked["allowed"] is False
    assert "appealable" in blocked["qualification"]["reason"]
    _decide(connection, tmp_path, fixture_id, "DEFER", SECOND_OWNER)
    deferred = _status(connection, fixture_id)
    assert (deferred["status"], deferred["open"], deferred["reopened"]) == ("DEFERRED", True, False)
    assert len(_listed(connection, fixture_id)) == 1
    # A final, checksummed official ruling arrives and reopens the case.
    register(connection, fixture_id, _evidence(checksum=True), "agent:g2-official")
    reopened = _status(connection, fixture_id)
    assert (reopened["status"], reopened["reopened"]) == ("NEEDS_ADMIN_REVIEW", True)
    event = _decide(connection, tmp_path, fixture_id, "APPROVE", SECOND_OWNER, "organizer-award")
    result = event["detail"]["result"]
    assert result["approved"] == {
        "claim_id": "organizer-award",
        "home": 0,
        "away": 3,
        "score_basis": "AWARDED",
    }
    assert result["downstream_status"].startswith("CORRECTION_REQUIRES_GOVERNED_RECOVERY")
    approved = _status(connection, fixture_id)
    assert (approved["status"], approved["open"]) == ("RESOLVED_VERIFIED", False)
    # Approved for a value other than the served 2-1: automatic correction stays paused.
    assert approved["holds_automatic_correction"] is True
    assert _listed(connection, fixture_id) == []
    # Re-registering the same documents is a no-op and cannot revive the case.
    register(connection, fixture_id, _evidence(checksum=True), "agent:g2-official")
    assert _status(connection, fixture_id)["status"] == "RESOLVED_VERIFIED"
    # A closed case accepts no further decision until new evidence arrives.
    with pytest.raises(ValueError, match="qualification blocked"):
        _decide(connection, tmp_path, fixture_id, "REJECT", SECOND_OWNER)


def test_stale_detected_evidence_returning_does_not_revive_a_decision(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    _observe(connection, fixture_id, home_score=0, away_score=3)
    _decide(connection, tmp_path, fixture_id, "REJECT", OWNER)
    assert _status(connection, fixture_id)["status"] == "EVIDENCE_REJECTED"
    assert _status(connection, fixture_id)["holds_automatic_correction"] is False
    # New provider facts reopen; returning to the decided facts restores the decision.
    _observe(connection, fixture_id, home_score=0, away_score=4)
    assert _status(connection, fixture_id)["status"] == "NEEDS_ADMIN_REVIEW"
    _observe(connection, fixture_id, home_score=0, away_score=3)
    assert _status(connection, fixture_id)["status"] == "EVIDENCE_REJECTED"
    decisions = connection.execute(
        "SELECT count(*) FROM football.resolution_review_events WHERE case_key=%s",
        (f"result_review:{fixture_id}",),
    ).fetchone()
    assert decisions == (1,)


def test_concurrent_reviewers_cannot_overwrite_each_other(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    register(connection, fixture_id, _evidence(), "agent:g1-audit")
    connection.commit()
    requests = []
    for action in ("DEFER", "BLOCK"):
        request = {
            "case_key": f"result_review:{fixture_id}",
            "action": action,
            "reason": "Reviewed",
            "candidate": {},
        }
        prepared = preview(connection, tmp_path, request)
        requests.append(
            {
                **request,
                "evidence_version": prepared["evidence_version"],
                "approved": True,
                "request_id": str(uuid4()),
            }
        )
    apply_one(connection, tmp_path, requests[0], OWNER)
    with pytest.raises(ValueError, match="preview again"):
        apply_one(connection, tmp_path, requests[1], SECOND_OWNER)
    assert _status(connection, fixture_id)["status"] == "DEFERRED"


def test_open_case_pauses_automatic_history_correction(
    connection: Connection[Any], tmp_path: Path
) -> None:
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    # History holds a stale value that its own provider has since corrected to 2-1.
    connection.execute(
        "UPDATE football.product_team_match_history SET home_goals=1 WHERE fixture_id=%s",
        (fixture_id,),
    )
    register(connection, fixture_id, _evidence(), "agent:g1-audit")
    assert correct_stale_history(connection, fixture_id) == 0
    _decide(connection, tmp_path, fixture_id, "REJECT", OWNER)
    assert correct_stale_history(connection, fixture_id) == 1


def test_seed_file_registers_the_three_g1_cases_once(
    connection: Connection[Any], tmp_path: Path
) -> None:
    cases = json.loads(SEEDS.read_text())["cases"]
    assert [case["fixture_id"] for case in cases] == [
        "2d810f18-06a5-59bb-90e8-e31d3b1fff0d",
        "2e925259-3d02-5ab1-ad25-8207c9f24d8d",
        "b02da0a3-e482-5275-b33e-2ec62f3116dd",
    ]
    _sync, fixture_id, _snapshot, _finished = _finished_with_history(connection, tmp_path)
    # Seeds name operating fixtures; bind each to the disposable fixture for this test.
    for index, case in enumerate(cases):
        local = tmp_path / f"seed-{index}.json"
        local.write_text(
            json.dumps({"version": 1, "cases": [{**case, "fixture_id": str(fixture_id)}]})
        )
        assert register_file(connection, local, "agent:g1-audit")["registered"] == [str(fixture_id)]
        assert register_file(connection, local, "agent:g1-audit")["registered"] == []
    detail = case_detail(connection, tmp_path, f"result_review:{fixture_id}")
    # Seeds carry no retained-evidence checksum, so none can be approved yet.
    assert detail["guidance"]["actions"][0]["eligible"] is False
    assert detail["status"] == "NEEDS_ADMIN_REVIEW"
    assert {claim["authority"] for claim in detail["claims"]} == {
        "SERVED",
        "OFFICIAL",
        "SECONDARY",
    }
