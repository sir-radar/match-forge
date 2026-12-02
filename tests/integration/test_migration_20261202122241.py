"""Provider admission: a suspended provider cannot admit rows by any write path."""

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

NOW = datetime(2026, 12, 2, tzinfo=UTC)


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def _provider(connection: Connection[Any]) -> str:
    code = f"provider_{uuid4().hex}"
    connection.execute(
        "INSERT INTO football.providers(code,name,source_type) VALUES (%s,%s,'git_repository')",
        (code, code),
    )
    return code


def _decide(connection: Connection[Any], code: str, state: str) -> None:
    connection.execute(
        "INSERT INTO football.provider_admission_decisions"
        "(provider_code,state,actor,reason,evidence) VALUES (%s,%s,'test','test',%s)",
        (code, state, Jsonb({"test": True})),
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

    _decide(connection, code, "CONDITIONAL")
    _snapshot(connection, code)
    require_provider_admitted(connection, code)
    state = connection.execute(
        "SELECT state FROM football.provider_admission_current WHERE provider_code=%s", (code,)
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
        connection.execute(
            "INSERT INTO football.provider_admission_decisions"
            "(provider_code,state,actor,reason,evidence) VALUES (%s,'TRUSTED','t','t','{}')",
            (code,),
        )
