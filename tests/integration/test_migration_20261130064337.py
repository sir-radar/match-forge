"""An unchanged read report is not stored again, whichever writer re-projects it.

Before this migration a re-projection under a new code commit stored a byte-identical
report with a new input hash and a new READ_MODEL_PROJECTION work item. Readers take
the newest report, so the copy was never served. Reports and their work stay immutable
outside the retirement routine.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.contracts.source import canonical_json_bytes, sha256_bytes
from football.product.public_analytics import POLICY_VERSION
from football.product.public_reports import _publish, _snapshot
from football.work.contracts import RetryPolicy, WorkRequest, WorkType

from tests.integration.test_live_context import COMPETITION, FIXTURE
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_public_reports import PREDICTION, build, seed_report_sources
from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261130063320"
AFTER = "20261130064337"
SCOPES = (("PERFORMANCE", COMPETITION), ("CONTEXT", FIXTURE), ("COMPARISON", PREDICTION))


def publish_copy(url: str, kind: str, scope: UUID, commit: str) -> str:
    """The previous writer: project the scope under a code commit without any precheck."""
    with psycopg.connect(url) as c:
        snapshot = _snapshot(c, kind, scope, "LATEST")
        inputs = {
            "report_kind": kind,
            "scope_id": str(scope),
            "horizon": "LATEST",
            "source_fingerprint": snapshot["source_fingerprint"],
            "source_manifest": snapshot["source_manifest"],
            "policy_version": POLICY_VERSION,
            "code_commit_sha": commit,
            "dependency_lock_sha256": "d" * 64,
        }
        digest = sha256_bytes(canonical_json_bytes(inputs))
        request = WorkRequest(
            work_type=WorkType.READ_MODEL_PROJECTION,
            semantic_key=f"public-report:{digest}",
            input_hash=digest,
            priority=0,
            available_at=snapshot["source_observed_at"],
            max_attempts=2**31 - 1,
            retry_policy=RetryPolicy(timedelta(), timedelta(), 1, lease_expiry_delay=timedelta()),
        )
        return _publish(c, request, snapshot, inputs, timedelta(minutes=5), "previous-writer")


def counts(c: psycopg.Connection[Any]) -> tuple[int, int]:
    row = c.execute(
        """SELECT (SELECT count(*) FROM football.product_read_reports),
                  (SELECT count(*) FROM football.work_items
                   WHERE work_type='READ_MODEL_PROJECTION')"""
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def seeded(url: str) -> None:
    with psycopg.connect(url) as c:
        seed_report_sources(c)


def test_unchanged_reports_are_not_stored_again_by_any_writer() -> None:
    with isolated_database(BEFORE) as url:
        seeded(url)
        for kind, scope in SCOPES:
            assert publish_copy(url, kind, scope, "1" * 40) == "published"
        # The defect: the same source under another commit stored an identical copy.
        assert publish_copy(url, "CONTEXT", FIXTURE, "2" * 40) == "published"
        with psycopg.connect(url) as c:
            assert counts(c) == (4, 4)

        _migrate(url, "up-to", AFTER)

        for kind, scope in SCOPES:
            result = build(url, kind, scope, code_commit_sha="3" * 40)
            assert (result["published"], result["busy_or_complete"]) == (0, 1)
        with psycopg.connect(url) as c:
            assert counts(c) == (4, 4)
        # A writer without the precheck is covered by the insert trigger; its publication
        # succeeds against the identical stored report.
        assert publish_copy(url, "PERFORMANCE", COMPETITION, "4" * 40) == "published"
        with psycopg.connect(url) as c:
            assert counts(c) == (4, 5)
            c.execute(
                "UPDATE football.product_fixtures SET home_score=0,away_score=3"
                " WHERE fixture_id=%s",
                (FIXTURE,),
            )
        # A changed source is still a new report.
        assert build(url, "PERFORMANCE", COMPETITION, code_commit_sha="3" * 40)["published"] == 1
        with psycopg.connect(url) as c:
            assert counts(c) == (5, 6)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM football.product_read_reports", "immutable"),
        ("UPDATE football.product_read_reports SET horizon='1H'", "immutable"),
        ("DELETE FROM football.work_items", "must be retained"),
    ],
)
def test_reports_and_their_work_stay_immutable_even_with_the_retirement_flag(
    statement: str, message: str
) -> None:
    with isolated_database(BEFORE) as url:
        seeded(url)
        assert publish_copy(url, "CONTEXT", FIXTURE, "1" * 40) == "published"
        assert publish_copy(url, "CONTEXT", FIXTURE, "2" * 40) == "published"
        _migrate(url, "up-to", AFTER)
        with psycopg.connect(url) as c:
            for flag in ("off", "on"):
                with pytest.raises(psycopg.Error, match=message), c.transaction():
                    c.execute(
                        "SELECT set_config('matchforge.read_report_retention',%s,true)", (flag,)
                    )
                    # Every statement reaches a served report or its live work item.
                    c.execute(statement)
