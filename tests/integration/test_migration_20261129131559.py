"""Migration 20261129131559: continuity merges beside ProductTeamMergeV1.

The previous build's ProductTeamMergeV1 decisions still pass the guard; a
continuity decision needs evidence of its own contract with a passed gate.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_v3_team_identity_reconciliation import EARLY, LATE, _seeded

GATE = {"passed": True, "failures": []}


def _decide(c: psycopg.Connection[Any], contract: str, evidence: dict[str, Any]) -> None:
    c.execute(
        """INSERT INTO football.product_team_merge_decisions (contract,disposition,
               survivor_team_id,absorbed_team_id,evidence,evidence_sha256,approval_reference)
           VALUES (%s,'MERGED',%s,%s,%s,%s,'test')""",
        (contract, LATE, EARLY, Jsonb(evidence), "e" * 64),
    )


def test_previous_build_merge_decisions_still_pass() -> None:
    with isolated_database() as url, _seeded(url) as c:
        _decide(
            c,
            "ProductTeamMergeV1",
            {"contract": "ProductTeamMergeV1", "gate": GATE, "thresholds": {"x": 1}},
        )


@pytest.mark.parametrize(
    "evidence",
    [
        {"contract": "ProductTeamMergeV1", "gate": GATE, "thresholds": {"x": 1}},
        {"contract": "ProductTeamContinuityMergeV1", "gate": {"passed": False}, "thresholds": {}},
        {"contract": "ProductTeamContinuityMergeV1", "gate": GATE},
    ],
)
def test_continuity_decisions_need_their_own_passed_evidence(evidence: dict[str, Any]) -> None:
    with (
        isolated_database() as url,
        _seeded(url) as c,
        pytest.raises(psycopg.errors.RaiseException),
    ):
        _decide(c, "ProductTeamContinuityMergeV1", evidence)


def test_unknown_contracts_are_refused() -> None:
    with (
        isolated_database() as url,
        _seeded(url) as c,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        _decide(
            c,
            "ProductTeamMergeV9",
            {"contract": "ProductTeamMergeV9", "gate": GATE, "thresholds": {}},
        )
