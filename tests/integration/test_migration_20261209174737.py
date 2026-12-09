"""Migration 20261209174737: provisional/fixtureless redirect rules and mapping-safe rehoming."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import competition_rehoming
from football.product.domain import sha256_json
from psycopg.errors import ExclusionViolation, UniqueViolation

from tests.integration.test_team_merge import (
    COMPETITION,
    HIST_PROVIDER,
    SNAPSHOT,
    _fixture_id,
)
from tests.integration.test_team_merge_apply import connection as connection  # noqa: F401

COPY = UUID("11111111-1111-4111-8111-111111111191")
OTHER_COPY = UUID("11111111-1111-4111-8111-111111111192")


def test_provisional_redirect_and_rehoming_repoints_open_mappings(
    connection: psycopg.Connection[Any],
) -> None:
    provider_id = HIST_PROVIDER
    snapshot_id = SNAPSHOT

    # Previous build's writes to product_competitions and competition_provider_mappings succeed.
    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COPY,))
    connection.execute(
        """INSERT INTO football.product_competitions (
               competition_id, name, country, continent, competition_type, season_label,
               availability_status, source_roles, updated_at, metadata_status, geographic_scope
           ) VALUES (%s, 'ENGLAND: Championship', 'Unknown', 'Unknown', 'UNKNOWN', '2026/2027',
               'SOURCE_DATA_INCOMPLETE', '{}'::jsonb, %s, 'PROVISIONAL', 'England')""",
        (COPY, datetime(2026, 12, 9, tzinfo=UTC)),
    )
    connection.execute(
        """INSERT INTO football.competition_provider_mappings (
               competition_id, provider_id, provider_competition_id,
               provider_competition_scope, first_seen_at, last_seen_at,
               mapping_method, mapping_confidence, source_snapshot_id
           ) VALUES (%s, %s, 'sw-copy-id', '', %s, %s, 'deterministic', 1.0, %s)""",
        (
            COPY,
            provider_id,
            datetime(2026, 12, 9, tzinfo=UTC),
            datetime(2026, 12, 9, tzinfo=UTC),
            snapshot_id,
        ),
    )

    # Unique index blocks a second active mapping for the same (provider, native, scope).
    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (OTHER_COPY,))
    with pytest.raises((UniqueViolation, ExclusionViolation)):
        connection.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id,
                   provider_competition_scope, first_seen_at, last_seen_at,
                   mapping_method, mapping_confidence, source_snapshot_id
               ) VALUES (%s, %s, 'sw-copy-id', '', %s, %s, 'deterministic', 1.0, %s)""",
            (
                OTHER_COPY,
                provider_id,
                datetime(2026, 12, 9, tzinfo=UTC),
                datetime(2026, 12, 9, tzinfo=UTC),
                snapshot_id,
            ),
        )
    connection.rollback()

    # Re-create copy and record provisional_canonical_match_v1 redirect after rollback.
    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COPY,))
    connection.execute(
        """INSERT INTO football.product_competitions (
               competition_id, name, country, continent, competition_type, season_label,
               availability_status, source_roles, updated_at, metadata_status, geographic_scope
           ) VALUES (%s, 'ENGLAND: Championship', 'Unknown', 'Unknown', 'UNKNOWN', '2026/2027',
               'SOURCE_DATA_INCOMPLETE', '{}'::jsonb, %s, 'PROVISIONAL', 'England')""",
        (COPY, datetime(2026, 12, 9, tzinfo=UTC)),
    )
    connection.execute(
        """INSERT INTO football.competition_provider_mappings (
               competition_id, provider_id, provider_competition_id,
               provider_competition_scope, first_seen_at, last_seen_at,
               mapping_method, mapping_confidence, source_snapshot_id
           ) VALUES (%s, %s, 'sw-copy-id', '', %s, %s, 'deterministic', 1.0, %s)""",
        (
            COPY,
            provider_id,
            datetime(2026, 12, 9, tzinfo=UTC),
            datetime(2026, 12, 9, tzinfo=UTC),
            snapshot_id,
        ),
    )

    evidence = {"rule": "provisional_canonical_match_v1", "test": True}
    connection.execute(
        "SELECT football.record_competition_redirect(%s, %s, %s, %s::jsonb, %s)",
        (
            COPY,
            COMPETITION,
            "provisional_canonical_match_v1",
            json.dumps(evidence),
            sha256_json(evidence),
        ),
    )
    connection.commit()

    totals = competition_rehoming.run(connection, timedelta(minutes=1))
    assert totals["retired"] == 1
    # Zero open mappings on retired copy; open mapping repointed to root.
    assert connection.execute(
        """SELECT count(*) FROM football.competition_provider_mappings
           WHERE competition_id = %s AND valid_to IS NULL""",
        (COPY,),
    ).fetchone() == (0,)
    assert connection.execute(
        """SELECT competition_id FROM football.competition_provider_mappings
           WHERE provider_competition_id = 'sw-copy-id' AND valid_to IS NULL"""
    ).fetchone() == (COMPETITION,)
    assert _fixture_id("operational", 0) is not None
