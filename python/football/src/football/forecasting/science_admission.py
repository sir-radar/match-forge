"""Protected scientific admission: immutable manifests and one-time reservations (V3 M10_PRE).

Before any protected evaluation, its protocol is frozen in a manifest (target,
preregistration, metrics, data window and configuration hashes; the SHA-256 binds
it) and reserved exactly once through football.reserve_science_evaluation(). The
routine accepts the reservation only against a recorded science access boundary and
only for a data window that ends at or before it; a second reservation of the same
target and preregistration is impossible. No boundary exists until the separate
scientific authorization records one, so today every reservation is refused.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from football.contracts.source import canonical_json_bytes

CONTRACT = "science-protocol-manifest-v1"


class AdmissionError(RuntimeError):
    """A protected evaluation cannot be admitted."""


@dataclass(frozen=True, slots=True)
class ProtocolManifest:
    target: str
    preregistration_id: str
    metrics: tuple[str, ...]
    data_from: datetime
    data_until: datetime
    configuration_sha256: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if self.data_from.tzinfo is None or self.data_until.tzinfo is None:
            raise AdmissionError("the data window needs timezone-aware bounds")
        if self.data_from >= self.data_until:
            raise AdmissionError("the data window is empty")
        if not self.metrics:
            raise AdmissionError("a protocol names its metrics before access")

    def record(self) -> dict[str, Any]:
        return {
            "contract": CONTRACT,
            "target": self.target,
            "preregistration_id": self.preregistration_id,
            "metrics": list(self.metrics),
            "data_from": self.data_from.isoformat(),
            "data_until": self.data_until.isoformat(),
            "configuration_sha256": [list(item) for item in sorted(self.configuration_sha256)],
        }

    @property
    def sha256(self) -> str:
        return hashlib.sha256(canonical_json_bytes(self.record())).hexdigest()


def reserve(connection: psycopg.Connection[Any], manifest: ProtocolManifest) -> int:
    """Reserve the protected evaluation once; returns the reservation id."""
    try:
        row = connection.execute(
            "SELECT football.reserve_science_evaluation(%s, %s, %s, %s, %s)",
            (
                manifest.target,
                manifest.preregistration_id,
                manifest.sha256,
                Jsonb(manifest.record()),
                manifest.data_until,
            ),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        connection.rollback()
        raise AdmissionError("this target and preregistration were already reserved") from error
    except psycopg.errors.InsufficientPrivilege as error:
        connection.rollback()
        raise AdmissionError(str(error).splitlines()[0]) from error
    connection.commit()
    assert row is not None
    return int(row[0])
