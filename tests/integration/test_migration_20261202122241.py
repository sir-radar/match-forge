"""Provider admission: a suspended provider cannot admit rows by any write path.

Since 20261203075145 decisions go through football.record_provider_decision() and its
transition rules; test_migration_20261203075145.py covers those rules.
"""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from football.product.provider_admission import (
    ProviderSuspendedError,
    require_provider_admitted,
)
from psycopg import Connection
from psycopg.types.json import Jsonb

from tests.integration.provider_control import admit_provider

NOW = datetime(2026, 12, 2, tzinfo=UTC)


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


LEVELS = {"SUSPENDED": ("NONE", "NONE"), "CONDITIONAL": ("FULL", "FULL")}


def _provider(connection: Connection[Any]) -> str:
    code = f"provider_{uuid4().hex}"
    admit_provider(connection, code, source_type="git_repository")
    return code


def _decide(
    connection: Connection[Any], code: str, state: str, evidence: dict[str, Any] | None = None
) -> None:
    canonical, model_input = LEVELS[state]
    seq = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code=%s", (code,)
    ).fetchone()
    assert seq is not None
    connection.execute(
        "SELECT * FROM football.record_provider_decision(%s)",
        (
            Jsonb(
                {
                    "provider_code": code,
                    "state": state,
                    "canonical_level": canonical,
                    "model_input_level": model_input,
                    "cause": "OPERATIONAL",
                    "origin": "OPERATION",
                    "actor": "agent:test",
                    "reason": "test",
                    "evidence": {"test": True} if evidence is None else evidence,
                    "expected_control_seq": seq[0],
                }
            ),
        ),
    )


def _snapshot(connection: Connection[Any], code: str) -> None:
    connection.execute(
        "INSERT INTO football.source_snapshots(provider_id,source_identity,source_revision,"
        "git_sha,acquired_at,manifest_path,manifest_sha256,status) "
        "SELECT id,'repo',%s,%s,%s,'manifest.json',%s,'acquired' FROM football.providers "
        "WHERE code=%s",
        ("c" * 40, "c" * 40, NOW, hashlib.sha256(uuid4().bytes).hexdigest(), code),
    )


def test_suspended_provider_is_refused_and_reinstatement_is_a_new_decision(
    connection: Connection[Any],
) -> None:
    code, other = _provider(connection), _provider(connection)
    _decide(connection, code, "SUSPENDED")

    with pytest.raises(psycopg.errors.CheckViolation, match="suspended"), connection.transaction():
        _snapshot(connection, code)
    with pytest.raises(ProviderSuspendedError):
        require_provider_admitted(connection, code)

    # Providers without a suspension keep writing as before.
    _snapshot(connection, other)
    require_provider_admitted(connection, other)

    # Lifting an operational suspension is a new decision (an integrity hold needs
    # reinstatement instead; see test_migration_20261203075145.py).
    _decide(connection, code, "CONDITIONAL")
    _snapshot(connection, code)
    require_provider_admitted(connection, code)
    state = connection.execute(
        "SELECT state FROM football.provider_admission_current "
        "WHERE provider_code=%s AND kind='TRUST'",
        (code,),
    ).fetchone()
    assert state == ("CONDITIONAL",)


def test_decisions_are_append_only_and_need_evidence(connection: Connection[Any]) -> None:
    code = _provider(connection)
    _decide(connection, code, "SUSPENDED")
    with pytest.raises(psycopg.Error), connection.transaction():
        connection.execute(
            "UPDATE football.provider_admission_decisions SET state='TRUSTED' "
            "WHERE provider_code=%s",
            (code,),
        )
    with pytest.raises(psycopg.Error), connection.transaction():
        connection.execute(
            "DELETE FROM football.provider_admission_decisions WHERE provider_code=%s", (code,)
        )
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        _decide(connection, code, "SUSPENDED", evidence={})
