"""Unit tests for provider integrity recurrence prevention."""

from __future__ import annotations

from football.product.provider_integrity.recurrence import (
    RECURRENCE_SQLSTATE,
    RecurrenceCheckResult,
)


def test_recurrence_result_as_dict() -> None:
    res = RecurrenceCheckResult(
        assessment_id="a1",
        provider_code="openfootball",
        matched_fingerprints=3,
        incidents_reopened_or_notified=1,
        suspensions_recorded=1,
    )
    assert RECURRENCE_SQLSTATE == "MFP12"
    assert res.as_dict() == {
        "assessment_id": "a1",
        "provider_code": "openfootball",
        "matched_fingerprints": 3,
        "incidents_reopened_or_notified": 1,
        "suspensions_recorded": 1,
    }
