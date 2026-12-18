"""Unit tests for provider integrity remediation tracking."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from football.product.provider_integrity.remediation import (
    _receipt_delta,
    record_remediation_plan,
    remediation_metrics,
)


def test_receipt_delta_and_metrics_ignore_planned_only() -> None:
    assert _receipt_delta({"before_counts": {"invalid": 10}, "after_counts": {"invalid": 3}}) == 7
    assert _receipt_delta({"details": {"affected_rows": 5}}) == 5

    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        ({"kind": "CORRECTION", "before_counts": {"bad": 12}, "after_counts": {"bad": 2}},),
        ({"kind": "PHYSICAL_DELETION", "details": {"affected_rows": 4}},),
    ]
    metrics = remediation_metrics(conn, provider_code="openfootball")
    assert metrics.receipt_count == 2
    assert metrics.corrected == 10
    assert metrics.physically_deleted == 4
    assert metrics.recovered == 0


def test_record_remediation_plan_requires_steps() -> None:
    conn = MagicMock()
    with pytest.raises(ValueError, match="at least one step"):
        record_remediation_plan(conn, incident_id="i1", steps=[], actor="owner")
