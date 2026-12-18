"""Unit tests for provider integrity downstream impact assessment."""

from __future__ import annotations

from football.product.provider_integrity.impact import ImpactAssessmentResult


def test_impact_result_as_dict() -> None:
    res = ImpactAssessmentResult(
        assessment_id="a1",
        provider_code="openfootball",
        incident_id="i1",
        status_counts={"EXPOSED": 2, "NOT_AFFECTED": 1},
        subject_counts={"FORECAST": 3},
    )
    assert res.as_dict() == {
        "assessment_id": "a1",
        "provider_code": "openfootball",
        "incident_id": "i1",
        "status_counts": {"EXPOSED": 2, "NOT_AFFECTED": 1},
        "subject_counts": {"FORECAST": 3},
    }
