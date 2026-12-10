"""Canonical competition standardization, redirect consolidation, and maintenance."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.errors import DeadlockDetected

from football.product import competition_redirects, competition_rehoming
from football.product.competition_geography import db_geographic_scope
from football.product.competition_identity import normalize_canonical_competition
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

BATCH_SIZE = 200


def census(connection: Connection[Any]) -> dict[str, Any]:
    """Read-only competition integrity census for before/after verification."""
    totals_row = connection.execute(
        """SELECT count(*),
                  count(*) FILTER (WHERE NOT football.product_competition_retired(competition_id)),
                  count(*) FILTER (WHERE football.product_competition_retired(competition_id)),
                  count(*) FILTER (WHERE metadata_status = 'VERIFIED'),
                  count(*) FILTER (WHERE metadata_status = 'PROVISIONAL'),
                  count(*) FILTER (WHERE metadata_status = 'VERIFIED'
                                     AND NOT football.product_competition_retired(competition_id)),
                  count(*) FILTER (WHERE metadata_status = 'PROVISIONAL'
                                     AND NOT football.product_competition_retired(competition_id)),
                  count(*) FILTER (WHERE NOT football.product_competition_retired(competition_id)
                                     AND NOT EXISTS (SELECT 1 FROM football.product_fixtures f
                                                     WHERE f.competition_id = c.competition_id))
           FROM football.product_competitions c"""
    ).fetchone()
    assert totals_row is not None
    anomalies_row = connection.execute(
        """SELECT
               (SELECT count(*) FROM football.product_competitions
                WHERE NOT football.product_competition_retired(competition_id)
                  AND name ~ '^[A-Za-z &\\-\\.]+:\\s'),
               (SELECT count(*) FROM football.product_competitions
                WHERE NOT football.product_competition_retired(competition_id)
                  AND (country IS NULL OR lower(trim(country)) IN ('', 'unknown'))),
               (SELECT count(*) FROM football.product_competitions
                WHERE NOT football.product_competition_retired(competition_id)
                  AND (continent IS NULL OR lower(trim(continent)) IN ('', 'unknown'))),
               (SELECT count(*) FROM football.product_competitions
                WHERE NOT football.product_competition_retired(competition_id)
                  AND coalesce(geographic_scope, country, '') LIKE '%-%'),
               (SELECT count(*) FROM football.competition_identity_redirects r
                WHERE r.reversed_at IS NULL
                  AND NOT football.product_competition_retired(r.competition_id)),
               (SELECT count(*) FROM football.competition_provider_mappings m
                WHERE m.valid_to IS NULL
                  AND football.product_competition_retired(m.competition_id)),
               (SELECT count(*) FROM football.competition_identity_redirects r1
                JOIN football.competition_identity_redirects r2
                  ON r2.competition_id = r1.root_competition_id
                WHERE r1.reversed_at IS NULL AND r2.reversed_at IS NULL),
               (SELECT count(*) FROM football.competition_identity_redirects
                WHERE reversed_at IS NULL)"""
    ).fetchone()
    assert anomalies_row is not None
    keys_t = (
        "total",
        "active",
        "retired",
        "verified",
        "provisional",
        "active_verified",
        "active_provisional",
        "active_fixtureless",
    )
    keys_a = (
        "colon_prefixed_active",
        "country_unknown_active",
        "continent_unknown_active",
        "hyphenated_geo_active",
        "unretired_redirected",
        "open_mappings_on_retired",
        "redirect_chains",
        "active_redirects",
    )
    return {
        "totals": dict(zip(keys_t, [int(v) for v in totals_row], strict=True)),
        "anomalies": dict(zip(keys_a, [int(v) for v in anomalies_row], strict=True)),
    }


def _desired_fields(
    row: tuple[UUID, str, str | None, str | None, str | None, str],
) -> tuple[UUID, str, str, str, str | None] | None:
    cid, name, country, continent, geo_scope, status = row
    norm = normalize_canonical_competition("", name, geo_scope or country)
    new_name = name if status == "VERIFIED" and norm.name == name else norm.name
    new_country = norm.country if norm.country != "Unknown" else (country or "Unknown")
    new_continent = norm.continent if norm.continent != "Unknown" else (continent or "Unknown")
    new_geo = (
        db_geographic_scope(norm.geographic_scope)
        if norm.geographic_scope is not None
        else geo_scope
    )
    if (new_name, new_country, new_continent, new_geo) == (name, country, continent, geo_scope):
        return None
    return (cid, new_name, new_country, new_continent, new_geo)


def standardize_metadata(
    connection: Connection[Any],
    *,
    dry_run: bool = True,
    batch_size: int = BATCH_SIZE,
) -> dict[str, Any]:
    """Normalize name, country, continent, and geographic_scope on active competitions."""
    rows = connection.execute(
        """SELECT competition_id, name, country, continent, geographic_scope, metadata_status
           FROM football.product_competitions
           WHERE NOT football.product_competition_retired(competition_id)
           ORDER BY competition_id"""
    ).fetchall()
    connection.commit()
    updates = [u for row in rows if (u := _desired_fields(row)) is not None]
    if dry_run or not updates:
        return {"scanned": len(rows), "pending_updates": len(updates), "updated": 0}
    updated = 0
    for start in range(0, len(updates), batch_size):
        chunk = updates[start : start + batch_size]
        _apply_metadata_chunk(connection, chunk)
        updated += len(chunk)
    return {"scanned": len(rows), "pending_updates": len(updates), "updated": updated}


def _apply_metadata_chunk(
    connection: Connection[Any],
    chunk: list[tuple[UUID, str, str, str, str | None]],
) -> None:
    for attempt in range(3):
        try:
            with connection.transaction():
                acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
                with connection.cursor() as cursor:
                    cursor.executemany(
                        """UPDATE football.product_competitions
                           SET name = %s,
                               country = %s,
                               continent = %s,
                               geographic_scope = %s,
                               updated_at = GREATEST(updated_at, clock_timestamp())
                           WHERE competition_id = %s""",
                        [(name, ctry, cont, geo, cid) for cid, name, ctry, cont, geo in chunk],
                    )
            return
        except DeadlockDetected:
            connection.rollback()
            if attempt == 2:
                raise


def repoint_retired_open_mappings(connection: Connection[Any], *, dry_run: bool = True) -> int:
    """Close open provider mappings on retired competitions and repoint to canonical root."""
    open_rows = connection.execute(
        """SELECT m.id, m.competition_id, football.product_competition_root(m.competition_id),
                  m.provider_id, m.provider_competition_id, m.provider_competition_scope,
                  m.first_seen_at, m.last_seen_at, m.mapping_method, m.mapping_confidence,
                  m.source_snapshot_id
           FROM football.competition_provider_mappings m
           WHERE m.valid_to IS NULL
             AND football.product_competition_retired(m.competition_id)
           ORDER BY m.id"""
    ).fetchall()
    connection.commit()
    if dry_run or not open_rows:
        return len(open_rows)
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        now = datetime.now(UTC)
        for (
            mid,
            copy_id,
            root_id,
            provider_id,
            native_id,
            scope,
            first_seen,
            last_seen,
            method,
            confidence,
            snapshot_id,
        ) in open_rows:
            connection.execute(
                "UPDATE football.competition_provider_mappings SET valid_to = %s WHERE id = %s",
                (now, mid),
            )
            if root_id == copy_id:
                continue
            exists = connection.execute(
                """SELECT 1 FROM football.competition_provider_mappings
                   WHERE provider_id = %s AND provider_competition_id = %s
                     AND provider_competition_scope = %s AND valid_to IS NULL""",
                (provider_id, native_id, scope),
            ).fetchone()
            if exists is None:
                connection.execute(
                    """INSERT INTO football.competition_provider_mappings (
                           competition_id, provider_id, provider_competition_id,
                           provider_competition_scope, valid_from, first_seen_at, last_seen_at,
                           mapping_method, mapping_confidence, source_snapshot_id
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        root_id,
                        provider_id,
                        native_id,
                        scope,
                        now,
                        first_seen,
                        last_seen,
                        method,
                        confidence,
                        snapshot_id,
                    ),
                )
    return len(open_rows)


def run(
    connection: Connection[Any],
    *,
    apply: bool = False,
    budget: timedelta = timedelta(minutes=10),
    stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Execute one idempotent competition standardization and consolidation pass."""
    before = census(connection)
    metadata = standardize_metadata(connection, dry_run=not apply)
    planned = competition_redirects.plan(connection)
    connection.commit()
    if not apply:
        repointed = repoint_retired_open_mappings(connection, dry_run=True)
        return {
            "apply": False,
            "before": before,
            "metadata": metadata,
            "planned_redirects": len(planned),
            "sample_redirects": [r.record() for r in planned[:25]],
            "retired_open_mappings": repointed,
            "after": before,
        }
    recorded = competition_redirects.record(connection, planned)
    rehomed = competition_rehoming.run(connection, budget, stop=stop)
    repointed = repoint_retired_open_mappings(connection, dry_run=False)
    after = census(connection)
    return {
        "apply": True,
        "before": before,
        "metadata": metadata,
        "recorded_redirects": recorded,
        "rehoming": rehomed,
        "retired_open_mappings_repointed": repointed,
        "after": after,
    }
