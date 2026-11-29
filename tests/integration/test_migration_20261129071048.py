"""M10_PRE: a protected evaluation is reserved once, only against an authorized boundary."""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
import pytest
from football.forecasting.science_admission import AdmissionError, ProtocolManifest, reserve

from tests.integration.test_v3_roles import URL, _connect, provisioned

__all__ = ["provisioned"]


def _manifest(until: datetime, prereg: str = "m10pre-test-1") -> ProtocolManifest:
    return ProtocolManifest(
        target="match_outcome/1X2",
        preregistration_id=prereg,
        metrics=("log_loss", "brier", "calibration"),
        data_from=datetime(2020, 1, 1, tzinfo=UTC),
        data_until=until,
        configuration_sha256=(("candidate", "a" * 64),),
    )


def test_reservations_follow_the_recorded_boundary_happen_once_and_cannot_be_bypassed(
    provisioned: dict[str, str],
) -> None:
    """Against the owner's recorded boundary (data up to 2025-06-30, migration 20261129072141)."""
    reservation = None
    try:
        with _connect("matchforge_evaluation", provisioned) as evaluation:
            evaluation.autocommit = False
            with pytest.raises(AdmissionError, match="must not follow"):
                reserve(evaluation, _manifest(datetime(2025, 7, 1, tzinfo=UTC), "m10pre-test-2"))
            reservation = reserve(evaluation, _manifest(datetime(2025, 6, 30, tzinfo=UTC)))
            assert reservation > 0
            with pytest.raises(AdmissionError, match="already reserved"):
                reserve(evaluation, _manifest(datetime(2025, 6, 30, tzinfo=UTC)))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                evaluation.execute(
                    """INSERT INTO football.science_evaluation_reservations
                       (target,preregistration_id,manifest_sha256,manifest,boundary_id)
                       VALUES ('x','y',repeat('a',64),'{}',1)"""
                )
        with psycopg.connect(URL, autocommit=True) as admin:
            stored = admin.execute(
                "SELECT manifest_sha256, manifest->>'contract' FROM "
                "football.science_evaluation_reservations WHERE reservation_id=%s",
                (reservation,),
            ).fetchone()
            assert stored == (
                _manifest(datetime(2025, 6, 30, tzinfo=UTC)).sha256,
                "science-protocol-manifest-v1",
            )
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute("UPDATE football.science_evaluation_reservations SET target='z'")
    finally:
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(
                "ALTER TABLE football.science_evaluation_reservations DISABLE TRIGGER USER"
            )
            admin.execute("DELETE FROM football.science_evaluation_reservations")
            admin.execute(
                "ALTER TABLE football.science_evaluation_reservations ENABLE TRIGGER USER"
            )
