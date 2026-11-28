"""M02: market scopes are immutable, resolve deterministically and never promote."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from football.forecasting.runtime_models import (
    ModelRegistration,
    ModelScope,
    PostgresModelRegistry,
    PostgresModelScopes,
)

CHAMPION_FILE = Path("config/models/current-champion.json")


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def _registrations(c: psycopg.Connection[Any]) -> tuple[ModelRegistration, ModelRegistration]:
    champion = ModelRegistration.from_bytes(CHAMPION_FILE.read_bytes())
    shadow = replace(
        champion,
        # Sorts after the Champion so both register in one ordered transaction.
        model_id=f"z-m02-shadow-{uuid4()}",
        lifecycle_state="RESEARCH",
        artifact_uri=f"registry-tests/{uuid4()}.json",
    )
    registry = PostgresModelRegistry(c)
    registry.register(champion)
    registry.register(shadow)
    return champion, shadow


def _now(c: psycopg.Connection[Any]) -> Any:
    row = c.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    return row[0]


def test_champion_bytes_and_serving_scope_are_unchanged(
    connection: psycopg.Connection[Any],
) -> None:
    champion, _ = _registrations(connection)
    assert champion.to_bytes() == CHAMPION_FILE.read_bytes()
    scopes = PostgresModelScopes(connection)
    served = ModelScope(
        registration_sha256=champion.sha256,
        market_family="goals",
        competition_id=None,
        scope_role="SERVED",
    )
    assert scopes.register(served) == "published"
    assert scopes.register(served) == "verified_existing"
    resolution = scopes.resolve("goals", uuid4(), knowledge_cutoff=_now(connection))
    assert resolution.served == served and resolution.shadows == ()


def test_shadow_scopes_resolve_deterministically_and_never_serve(
    connection: psycopg.Connection[Any],
) -> None:
    champion, shadow = _registrations(connection)
    scopes = PostgresModelScopes(connection)
    competition = uuid4()
    before = _now(connection)
    general = ModelScope(
        registration_sha256=shadow.sha256,
        market_family="corners",
        competition_id=None,
        scope_role="SHADOW",
    )
    specific = replace(general, competition_id=competition)
    scopes.register(general)
    scopes.register(specific)
    resolution = scopes.resolve("corners", competition, knowledge_cutoff=_now(connection))
    assert resolution.served is None
    assert resolution.shadows == (specific, general)
    assert scopes.resolve("corners", uuid4(), knowledge_cutoff=_now(connection)).shadows == (
        general,
    )
    assert (
        scopes.resolve(
            "corners", competition, knowledge_cutoff=before - timedelta(microseconds=1)
        ).shadows
        == ()
    )

    # A shadow cannot be served, even if a caller bypasses the Python checks.
    sneaky = ModelScope(
        registration_sha256=shadow.sha256,
        market_family="goals",
        competition_id=None,
        scope_role="SERVED",
    )
    with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
        scopes.register(sneaky)
    with pytest.raises(ValueError):
        ModelScope(
            registration_sha256=champion.sha256,
            market_family="corners",
            competition_id=None,
            scope_role="SERVED",
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE football.runtime_model_scopes SET scope_role='SERVED'",
        "DELETE FROM football.runtime_model_scopes",
        "TRUNCATE football.runtime_model_scopes",
    ],
)
def test_scopes_are_immutable(connection: psycopg.Connection[Any], statement: str) -> None:
    _, shadow = _registrations(connection)
    PostgresModelScopes(connection).register(
        ModelScope(
            registration_sha256=shadow.sha256,
            market_family="cards",
            competition_id=None,
            scope_role="SHADOW",
        )
    )
    with pytest.raises(psycopg.Error), connection.transaction():
        connection.execute(statement)
