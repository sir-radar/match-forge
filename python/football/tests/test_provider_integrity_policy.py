"""Unit tests for provider integrity policy evaluation helpers."""

from __future__ import annotations

import pytest
from football.product.provider_admission import ProviderDecision
from football.product.provider_integrity.policy import (
    _data_types_for_flags,
    _scope_for_group,
    _severity_for_group,
)


def test_scope_for_group_prefers_narrowest_competition() -> None:
    assert _scope_for_group({"competition:comp-1"}, "UPSTREAM") == ("COMPETITION", "comp-1")
    assert _scope_for_group({"competition:comp-1", "competition:comp-2"}, "UPSTREAM") == (
        "PROVIDER",
        "*",
    )
    assert _scope_for_group({"competition:comp-1"}, "PARSER") == ("PROVIDER", "*")
    assert _scope_for_group({"competition:comp-1"}, "IDENTITY") == ("PROVIDER", "*")


def test_data_types_for_flags() -> None:
    assert _data_types_for_flags({"SCORE"}) == ("RESULT",)
    assert _data_types_for_flags({"KICKOFF", "DATE_ONLY"}) == ("SCHEDULE",)
    assert _data_types_for_flags({"PROVIDER_ID_UNSTABLE"}) == ("IDENTITY",)
    assert _data_types_for_flags({"SCORE", "KICKOFF"}) == ("RESULT", "SCHEDULE")


def test_severity_for_group() -> None:
    assert _severity_for_group({"CONFIRMED"}, {"SCORE"}, 2) == "CRITICAL"
    assert _severity_for_group({"SUSPECTED"}, {"RECURRENCE"}, 1) == "CRITICAL"
    assert _severity_for_group({"CONFIRMED"}, {"SCORE"}, 1) == "HIGH"
    assert _severity_for_group({"SUSPECTED"}, {"SCORE"}, 3) == "MEDIUM"
    assert _severity_for_group({"SUSPECTED"}, {"SCORE"}, 1) == "LOW"


def test_automated_provider_decision_payload() -> None:
    decision = ProviderDecision(
        provider_code="openfootball",
        kind="TRUST",
        state="RESTRICTED",
        cause="INTEGRITY",
        origin="AUTOMATED",
        actor="policy:v1",
        reason="Automatic restriction",
        evidence={"root_cause_key": "UPSTREAM_2025_26_EN3_EN4_RESULT_BLOCK"},
        expected_control_seq=16,
        scope_kind="COMPETITION",
        scope_value="comp-1",
        canonical_level="CONFIRMED_ONLY",
        model_input_level="CONFIRMED_ONLY",
        policy_version="1",
        incident_id="00000000-0000-0000-0000-000000000001",
    )
    payload = decision.payload()
    assert payload["origin"] == "AUTOMATED"
    assert payload["policy_version"] == "1"
    assert payload["incident_id"] == "00000000-0000-0000-0000-000000000001"

    bad = ProviderDecision(
        provider_code="openfootball",
        kind="TRUST",
        state="RESTRICTED",
        cause="INTEGRITY",
        origin="INVALID",
        actor="policy:v1",
        reason="bad",
        evidence={"a": 1},
        expected_control_seq=1,
        canonical_level="CONFIRMED_ONLY",
        model_input_level="CONFIRMED_ONLY",
    )
    with pytest.raises(ValueError, match="origin"):
        bad.payload()
