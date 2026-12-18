"""Unit tests for Stage 22 provider reinstatement readiness."""

from __future__ import annotations

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from football.product.provider_integrity.trial import apply_reinstatement, check_reinstatement_readiness


def test_reinstatement_readiness_blocks_when_incidents_open_or_trial_missing() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = (4, 2, None)
    readiness = check_reinstatement_readiness(conn, "openfootball")
    assert not readiness.ready
    assert readiness.open_incidents == 2
    assert readiness.latest_clean_trial_id is None
    assert len(readiness.blockers) == 2

    with pytest.raises(ValueError, match="not ready for reinstatement"):
        apply_reinstatement(
            conn,
            provider_code="openfootball",
            actor="owner:test",
            reason="try early",
            owner_confirmation_id=uuid4(),
        )


def test_reinstatement_readiness_passes_when_incidents_resolved_and_trial_clean() -> None:
    trial_id = uuid4()
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = (5, 0, trial_id)
    readiness = check_reinstatement_readiness(conn, "openfootball")
    assert readiness.ready
    assert readiness.latest_clean_trial_id == trial_id
    assert readiness.blockers == ()
