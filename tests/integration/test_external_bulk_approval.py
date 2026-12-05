"""Bulk approval of external associations over a real database.

Mixed selections, invalid and stale proposals, duplicate submissions, partial success,
audit records, listing counts and parity with a single-case approval.
"""

import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.domain import sha256_json
from football.product.external_predictions import import_predictions
from football.product.resolution_center import execute
from psycopg.rows import dict_row

from tests.integration.test_external_contextual_matching import (
    KICKOFF,
    REVIEWER,
    decisions,
    pick,
    protected,
    settle,
)
from tests.integration.test_live_context import FIXTURE, _seed_fixture
from tests.integration.test_team_identity_correction import isolated_database

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def database():
    with isolated_database() as url:
        with psycopg.connect(url) as c:
            _seed_fixture(c)
            c.execute(
                "UPDATE football.product_fixtures SET identity_status='VERIFIED' "
                "WHERE fixture_id=%s",
                (FIXTURE,),
            )
        yield url


def imported(url: str, page: str) -> UUID:
    with psycopg.connect(url) as c:
        import_predictions(
            c,
            (pick(source_page=f"https://example.test/{page}"),),
            collected_at=KICKOFF - timedelta(hours=5),
        )
        return c.execute(
            "SELECT prediction_id FROM football.external_predictions WHERE source_page=%s",
            (f"https://example.test/{page}",),
        ).fetchone()[0]


def reclassify(
    url: str,
    prediction: UUID,
    classification: str,
    reason: str,
    *,
    keep_fixture: bool = False,
    refreshed: bool = True,
) -> None:
    """Append a policy decision with the same candidates, as a policy rerun would.

    Every new decision queues a settlement refresh; ``refreshed`` marks it done, as
    the worker would. Until then the suggestion is stale for bulk approval.
    """
    with psycopg.connect(url, row_factory=dict_row) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        current = c.execute(
            "SELECT * FROM football.external_prediction_context_current WHERE prediction_id=%s",
            (prediction,),
        ).fetchone()
        evidence = {**current["evidence"], "classification": classification, "reason": reason}
        if not keep_fixture:
            evidence.update(fixture_id=None, date_relation=None)
        c.execute(
            """INSERT INTO football.external_prediction_context_matches
            (prediction_id,previous_context_match_id,policy_version,basis,classification,reason,
             fixture_id,candidate_fixture_ids,evidence,evidence_sha256)
            VALUES(%s,%s,%s,'POLICY',%s,%s,%s,%s,%s::jsonb,%s)""",
            (
                prediction,
                current["context_match_id"],
                current["policy_version"],
                classification,
                reason,
                evidence["fixture_id"],
                current["candidate_fixture_ids"],
                json.dumps(evidence, sort_keys=True),
                sha256_json(evidence),
            ),
        )
        if refreshed:
            c.execute(
                "UPDATE football.external_prediction_refresh_work "
                "SET completed_generation=generation WHERE prediction_id=%s",
                (prediction,),
            )


def run(url: str, tmp_path: Path, request: dict) -> dict:
    with psycopg.connect(url) as c:
        result = execute(c, REPO, tmp_path, request)
        c.commit()
        return result


def listed(url: str, tmp_path: Path, status: str) -> dict:
    return run(
        url, tmp_path, {"operation": "read", "view": "external", "query": {"status": status}}
    )


def decision(key: str, fixture: str) -> dict:
    return {
        "case_key": key,
        "action": "APPROVE",
        "reason": "confirmed in bulk",
        "candidate": {"fixture_id": fixture},
    }


def approved(previews: dict, requests: list[dict]) -> list[dict]:
    versions = {
        item["case_key"]: item["preview"]["evidence_version"]
        for item in previews["items"]
        if item["status"] == "PREVIEWED"
    }
    return [
        {
            **r,
            "approved": True,
            "request_id": str(uuid4()),
            "evidence_version": versions.get(r["case_key"], "0" * 64),
        }
        for r in requests
    ]


def comparable(row: dict) -> dict:
    evidence = {**row["evidence"]}
    evidence["review"] = {
        k: v for k, v in evidence["review"].items() if k != "previous_context_match_id"
    }
    return {
        "classification": row["classification"],
        "reason": row["reason"],
        "fixture_id": row["fixture_id"],
        "evidence": evidence,
    }


def test_bulk_approval_confirms_only_exact_proposals_and_reports_each_record(database, tmp_path):
    contextual, confirmable, ambiguous, resolved, single = (
        imported(database, page) for page in ("cm", "nr-ok", "nr-ambiguous", "done", "single")
    )
    settle(database)
    reclassify(database, confirmable, "NEEDS_REVIEW", "COMPETITION_UNCONFIRMED")
    reclassify(database, ambiguous, "NEEDS_REVIEW", "MULTIPLE_CANDIDATES")
    fixture = str(decisions(database, contextual)[-1]["fixture_id"])
    key = {
        p: f"external_prediction:{p}"
        for p in (contextual, confirmable, ambiguous, resolved, single)
    }

    # The listing explains each record's proposal before anything is selected.
    pending = listed(database, tmp_path, "CONTEXTUAL_MATCH")
    bulk = {item["case_key"]: item["bulk"] for item in pending["items"]}
    assert bulk[key[contextual]]["eligible"] and bulk[key[contextual]]["fixture_id"] == fixture
    review = {
        item["case_key"]: item["bulk"]
        for item in listed(database, tmp_path, "NEEDS_REVIEW")["items"]
    }
    assert review[key[confirmable]]["eligible"]
    assert (review[key[ambiguous]]["eligible"], review[key[ambiguous]]["blocker"]) == (
        False,
        "MULTIPLE_CANDIDATES",
    )

    # One record is approved individually first; the single-case path is unchanged.
    one = decision(key[single], fixture)
    preview = run(database, tmp_path, {"operation": "preview", "request": one})
    run(
        database,
        tmp_path,
        {
            "operation": "apply",
            "actor": REVIEWER,
            "request": {
                **one,
                "approved": True,
                "request_id": str(uuid4()),
                "evidence_version": preview["evidence_version"],
            },
        },
    )
    already = decision(key[resolved], fixture)
    preview = run(database, tmp_path, {"operation": "preview", "request": already})
    run(
        database,
        tmp_path,
        {
            "operation": "apply",
            "actor": REVIEWER,
            "request": {
                **already,
                "approved": True,
                "request_id": str(uuid4()),
                "evidence_version": preview["evidence_version"],
            },
        },
    )
    before = protected(database)
    events_before = run(
        database,
        tmp_path,
        {"operation": "read", "view": "history", "query": {"kind": "external_prediction"}},
    )["total"]

    requests = [
        decision(key[contextual], fixture),
        decision(key[confirmable], fixture),
        decision(key[ambiguous], fixture),
        decision(key[resolved], fixture),
    ]
    previews = run(database, tmp_path, {"operation": "batch_preview", "requests": requests})
    outcomes = {item["case_key"]: item["outcome"] for item in previews["items"]}
    assert outcomes == {
        key[contextual]: "READY",
        key[confirmable]: "READY",
        key[ambiguous]: "NEEDS_INDIVIDUAL_REVIEW",
        key[resolved]: "ALREADY_RESOLVED",
    }
    batch = approved(previews, requests)
    result = run(
        database, tmp_path, {"operation": "batch_apply", "actor": REVIEWER, "requests": batch}
    )
    assert (result["succeeded"], result["blocked"]) == (2, 2)
    assert {item["case_key"]: item["outcome"] for item in result["items"]} == {
        key[contextual]: "APPROVED",
        key[confirmable]: "APPROVED",
        key[ambiguous]: "NEEDS_INDIVIDUAL_REVIEW",
        key[resolved]: "ALREADY_RESOLVED",
    }

    # Audit: one review event and one REVIEW decision per approved association.
    for prediction in (contextual, confirmable):
        latest = decisions(database, prediction)[-1]
        assert (
            latest["basis"],
            str(latest["fixture_id"]),
            latest["reviewer"],
            latest["review_reason"],
        ) == ("REVIEW", fixture, REVIEWER, "confirmed in bulk")
    assert decisions(database, ambiguous)[-1]["basis"] == "POLICY"
    with psycopg.connect(database) as c:
        events = c.execute(
            "SELECT case_key,actor FROM football.resolution_review_events "
            "WHERE request_id=ANY(%s::uuid[])",
            ([r["request_id"] for r in batch],),
        ).fetchall()
    assert sorted(events) == sorted([(key[contextual], REVIEWER), (key[confirmable], REVIEWER)])

    # A duplicate submission replays: no new decisions, events or outcomes.
    chains = {p: len(decisions(database, p)) for p in key}
    assert (
        run(database, tmp_path, {"operation": "batch_apply", "actor": REVIEWER, "requests": batch})
        == result
    )
    assert {p: len(decisions(database, p)) for p in key} == chains

    # Bulk and single-case approval record the same validated association.
    assert comparable(decisions(database, contextual)[-1]) == comparable(
        decisions(database, single)[-1]
    )
    # Canonical fixtures, mappings, forecasts and history are untouched.
    assert protected(database) == before
    # Approved records leave their pending categories; the ambiguous one stays open.
    assert key[contextual] not in {
        i["case_key"] for i in listed(database, tmp_path, "CONTEXTUAL_MATCH")["items"]
    }
    open_review = {i["case_key"] for i in listed(database, tmp_path, "NEEDS_REVIEW")["items"]}
    assert key[ambiguous] in open_review and key[confirmable] not in open_review
    assert key[contextual] in {
        i["case_key"] for i in listed(database, tmp_path, "REVIEWED_MATCH")["items"]
    }
    history = run(
        database,
        tmp_path,
        {"operation": "read", "view": "history", "query": {"kind": "external_prediction"}},
    )
    assert history["total"] == events_before + 2


def test_stale_or_substituted_proposals_are_not_approved(database, tmp_path):
    first, second, third = (imported(database, page) for page in ("a", "b", "c"))
    settle(database)
    fixture = str(decisions(database, first)[-1]["fixture_id"])
    keys = [f"external_prediction:{p}" for p in (first, second, third)]
    # The third names a fixture other than its proposal; it is refused, never substituted.
    requests = [
        decision(keys[0], fixture),
        decision(keys[1], fixture),
        decision(keys[2], str(uuid4())),
    ]
    previews = run(database, tmp_path, {"operation": "batch_preview", "requests": requests})
    assert previews["items"][2]["outcome"] == "NEEDS_INDIVIDUAL_REVIEW"
    batch = approved(previews, requests)
    # The second record changes after preview: it fails with an actionable message.
    reclassify(database, second, "NEEDS_REVIEW", "MULTIPLE_CANDIDATES", refreshed=False)
    # That pick no longer contributes to the display count for the first pick's
    # fixture. The first pick keeps its approval evidence version.
    before = previews["items"][0]["preview"]
    refreshed = run(database, tmp_path, {"operation": "batch_preview", "requests": requests[:1]})
    after = refreshed["items"][0]["preview"]
    assert before["detail"]["candidates"][0]["external_prediction_count"] == (
        after["detail"]["candidates"][0]["external_prediction_count"] + 1
    )
    assert before["evidence_version"] == after["evidence_version"]
    stale = {i["case_key"]: i["bulk"] for i in listed(database, tmp_path, "NEEDS_REVIEW")["items"]}
    assert stale[keys[1]]["blocker"] == "STALE_SUGGESTION"
    result = run(
        database, tmp_path, {"operation": "batch_apply", "actor": REVIEWER, "requests": batch}
    )
    outcomes = {item["case_key"]: item for item in result["items"]}
    assert outcomes[keys[0]]["outcome"] == "APPROVED", outcomes[keys[0]]
    assert outcomes[keys[1]]["outcome"] == "NEEDS_INDIVIDUAL_REVIEW"
    assert outcomes[keys[2]]["outcome"] == "NEEDS_INDIVIDUAL_REVIEW"
    assert decisions(database, second)[-1]["basis"] == "POLICY"
    assert decisions(database, third)[-1]["basis"] == "POLICY"
    # Resubmitting the old preview under a new request ID is still refused.
    retry = run(
        database,
        tmp_path,
        {
            "operation": "batch_apply",
            "actor": REVIEWER,
            "requests": [{**batch[1], "request_id": str(uuid4())}],
        },
    )
    assert retry["items"][0]["outcome"] == "NEEDS_INDIVIDUAL_REVIEW"


def test_evidence_change_between_preview_and_apply_fails_that_record_only(database, tmp_path):
    first, second = (imported(database, page) for page in ("x", "y"))
    settle(database)
    fixture = str(decisions(database, first)[-1]["fixture_id"])
    requests = [decision(f"external_prediction:{p}", fixture) for p in (first, second)]
    previews = run(database, tmp_path, {"operation": "batch_preview", "requests": requests})
    batch = approved(previews, requests)
    # The same proposal under new evidence: still eligible, but not what was previewed.
    reclassify(database, second, "CONTEXTUAL_MATCH", "UNIQUE_EXACT_KICKOFF", keep_fixture=True)
    result = run(
        database, tmp_path, {"operation": "batch_apply", "actor": REVIEWER, "requests": batch}
    )
    outcomes = [item["outcome"] for item in result["items"]]
    assert outcomes[0] == "APPROVED"
    assert outcomes[1] == "FAILED"
    assert "preview again" in result["items"][1]["error"]
    assert decisions(database, second)[-1]["basis"] == "POLICY"
