"""V3 R08_ID: the Resolution Center reads each native's effective identity state.

A later "provider season label unavailable" review must not hide an open
contradiction; reconciliation closing it shows the case resolved; the latest
decision is still kept for display.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
from football.product import resolution_cases, resolution_overview
from football.product.domain import sha256_json
from football.product.fixture_schedule import record_fixture_mapping_decision
from psycopg import Connection
from psycopg.types.json import Jsonb

from tests.integration.test_migration_20261129013937 import OBSERVED, PROVIDER, database

__all__ = ["database"]

SEASON_REVIEW = "provider season label unavailable"
CONTRADICTION = "verified team_provider_mappings contradicts exact-name candidate"


def _decide(
    c: Connection[Any], snapshot: UUID, native: str, disposition: str, reason: str, minutes: int
) -> UUID:
    return record_fixture_mapping_decision(
        c,
        PROVIDER,
        native,
        OBSERVED + timedelta(minutes=minutes),
        snapshot,
        None,
        disposition,
        reason,
        {"minutes": minutes},
    )


def _status(c: Connection[Any], native: str) -> str:
    rows = c.execute(
        resolution_cases.fixture_cases(c) + "SELECT case_key,status FROM filtered",
        {
            **resolution_overview.EMPTY,
            "provider": PROVIDER,
            "closed": True,
            "recovery_providers": [],
        },
    ).fetchall()
    return dict(rows)[f"fixture:{PROVIDER}:{native}"]


def test_a_later_admission_review_never_hides_an_open_contradiction(
    database: tuple[str, UUID],
) -> None:
    url, snapshot = database
    with psycopg.connect(url) as c:
        contradiction = _decide(c, snapshot, "m1", "CONTRADICTORY", CONTRADICTION, 10)
        # The same pass then records the unreachable admission review (pre-#605).
        review = _decide(c, snapshot, "m1", "REVIEW_REQUIRED", SEASON_REVIEW, 10)
        _decide(c, snapshot, "m2", "REVIEW_REQUIRED", SEASON_REVIEW, 10)
        c.commit()
        latest = c.execute(
            """SELECT decision_id FROM football.native_latest_mapping_decisions
               WHERE provider_code=%s AND provider_match_id='m1'""",
            (PROVIDER,),
        ).fetchone()
        assert latest == (review,)
        assert _status(c, "m1") == "CONTRADICTORY"
        assert _status(c, "m2") == "REVIEW_REQUIRED"
        detail = resolution_cases.fixture_detail(c, f"fixture:{PROVIDER}:m1")
        assert detail["status"] == "CONTRADICTORY"
        assert detail["identity_state"] == "CONTRADICTED"
        assert detail["decision"]["decision_id"] == str(contradiction)
        assert detail["latest_decision"]["decision_id"] == str(review)

        # Reconciliation closes the contradiction: the case is resolved, not re-hidden.
        evidence = {"case": str(contradiction), "rule": "test"}
        c.execute(
            """INSERT INTO football.identity_reconciliation_outcomes (semantic_sha256,
                   provider_code,provider_match_id,contradiction_decision_id,outcome,rule,evidence)
               VALUES (%s,%s,'m1',%s,'CLOSED','test_rule_v1',%s)""",
            (sha256_json(evidence), PROVIDER, contradiction, Jsonb(evidence)),
        )
        c.commit()
        assert _status(c, "m1") == "REVIEW_REQUIRED"
        _decide(c, snapshot, "m3", "CONTRADICTORY", CONTRADICTION, 5)
        m3 = c.execute(
            """SELECT open_contradiction_id FROM football.native_identity_states
               WHERE provider_code=%s AND provider_match_id='m3'""",
            (PROVIDER,),
        ).fetchone()
        assert m3 is not None
        evidence = {"case": str(m3[0]), "rule": "test"}
        c.execute(
            """INSERT INTO football.identity_reconciliation_outcomes (semantic_sha256,
                   provider_code,provider_match_id,contradiction_decision_id,outcome,rule,evidence)
               VALUES (%s,%s,'m3',%s,'CLOSED','test_rule_v1',%s)""",
            (sha256_json(evidence), PROVIDER, m3[0], Jsonb(evidence)),
        )
        c.commit()
        assert _status(c, "m3") == "RESOLVED"
        assert resolution_cases.fixture_detail(c, f"fixture:{PROVIDER}:m3")["status"] == "RESOLVED"
