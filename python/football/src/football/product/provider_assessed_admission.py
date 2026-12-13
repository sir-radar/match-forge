"""Admit a new provider on the owner's decision and a clean FULL assessment.

The reviewed manifest carries the owner's decision. ``football.new_provider_assessed()``
is the authority on what counts as clean; this module only starts the assessment and
records the decision that cites it. It raises a provider from its NEW_PROVIDER
registration and nothing else: a provider anyone has decided on since stays as decided.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from psycopg import Connection

from football.product.provider_admission import ProviderDecision, record_provider_decision
from football.product.provider_integrity import soccervital
from football.product.provider_integrity.policies import Policy

ASSESSMENTS: dict[str, Callable[..., dict[str, Any]]] = {soccervital.PROVIDER: soccervital.assess}
FIELDS = {
    "version",
    "provider",
    "owner_decision",
    "reason",
    "canonical_level",
    "model_input_level",
}


def load_manifest(path: Path) -> dict[str, Any]:
    manifest = dict(json.loads(path.read_text()))
    if manifest.keys() != FIELDS or manifest["version"] != 1:
        raise ValueError("unexpected provider admission manifest fields")
    if manifest["provider"] not in ASSESSMENTS:
        raise ValueError(f"no FULL assessment exists for {manifest['provider']}")
    if not all(str(manifest[field]).strip() for field in ("owner_decision", "reason")):
        raise ValueError("a provider admission needs the owner's decision and a reason")
    return manifest


def state(connection: Connection[Any], provider: str, operation_id: str) -> str:
    """``ADMITTED`` by this operation, ``NEW``, or ``DECIDED`` by someone else."""
    row = connection.execute(
        """SELECT cause, evidence->>'operation' FROM football.provider_admission_current
            WHERE provider_code = %s AND kind = 'TRUST' AND channel = 'ALL'
              AND scope_kind = 'PROVIDER'""",
        (provider,),
    ).fetchone()
    if row is not None and row[1] == operation_id:
        return "ADMITTED"
    return "NEW" if row is not None and row[0] == "NEW_PROVIDER" else "DECIDED"


def admit(
    connection: Connection[Any], manifest: dict[str, Any], policy: Policy, operation_id: str
) -> dict[str, Any]:
    """Assess the provider; record the decision only when the assessment found nothing."""
    provider = manifest["provider"]
    sequence = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code = %s", (provider,)
    ).fetchone()
    connection.commit()
    if sequence is None:
        raise ValueError(f"unknown provider {provider}")
    actor = f"operation:{operation_id}"
    assessment = ASSESSMENTS[provider](connection, policy=policy, actor=actor)
    connection.commit()
    identifier = str(assessment["assessment_id"])
    findings = connection.execute(
        """SELECT count(*), (array_agg(DISTINCT subject_id ORDER BY subject_id))[1:5]
             FROM football.provider_integrity_findings
            WHERE assessment_id = %s AND status IN ('CONFIRMED', 'SUSPECTED', 'DISPUTED')""",
        (identifier,),
    ).fetchone()
    connection.commit()
    assert findings is not None
    result = {
        "assessment_id": identifier,
        "findings": findings[0],
        "records": findings[1] or [],
        "decision_id": None,
    }
    if findings[0]:
        return result
    recorded = record_provider_decision(
        connection,
        ProviderDecision(
            provider_code=provider,
            kind="TRUST",
            state="CONDITIONAL",
            cause="OPERATIONAL",
            actor=actor,
            reason=manifest["reason"],
            evidence={"owner_decision": manifest["owner_decision"], "operation": operation_id},
            expected_control_seq=sequence[0],
            canonical_level=manifest["canonical_level"],
            model_input_level=manifest["model_input_level"],
            assessment_id=identifier,
        ),
    )
    connection.commit()
    return result | {"decision_id": recorded.decision_id}
