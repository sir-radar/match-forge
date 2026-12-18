"""Tests for Stage 12 & 21 OpenFootball policy validation and verification wiring."""

from __future__ import annotations

from pathlib import Path

from football.product.provider_integrity import checks, impact, openfootball as of_assessment, policies, remediation

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_policy_v1_loads_with_dependent_relation() -> None:
    policy = policies.load_policy(REPO_ROOT / policies.POLICY_V1)
    assert policy.version == 1
    assert policy.relation("openfootball", "football_data_uk") == "INDEPENDENT"
    assert policy.relation("btfscores", "btfstats") == "DEPENDENT"


def test_openfootball_modes_and_remediation_modules_are_wired() -> None:
    assert callable(of_assessment.assess)
    assert callable(of_assessment.persisted)
    assert callable(of_assessment.trial)
    assert checks.FULL == "FULL"
    assert checks.VERIFICATION == "VERIFICATION"
    assert checks.TRIAL == "TRIAL"
    assert callable(impact.assess_impact)
    assert callable(remediation.record_remediation_plan)
    assert callable(remediation.start_remediation)
    assert callable(remediation.record_remediation_receipt)
