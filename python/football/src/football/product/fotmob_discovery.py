"""Bidirectional source-first and fixture-first discovery for FotMob."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.history_requests import record_history_check
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.provider_history_scopes import RetainedLeaguePages
from football.providers.base import ProviderFetchError
from football.providers.fotmob import (
    WEB_LEAGUE_PAGES,
    FotmobClient,
    FotmobLiveScore,
    FotmobPayloadError,
    FotmobResponse,
    normalize_daily_matches,
)


def _league_response_as_daily(page: FotmobResponse, league_id: str) -> FotmobResponse:
    """Wrap a FotMob league page response in the daily-listing shape for normalization."""
    data = page.data if isinstance(page.data, Mapping) else {}
    raw_details = data.get("details")
    details: Mapping[str, Any] = raw_details if isinstance(raw_details, Mapping) else {}
    raw_fixtures = data.get("fixtures")
    fixtures: Mapping[str, Any] = raw_fixtures if isinstance(raw_fixtures, Mapping) else {}
    raw_matches = fixtures.get("allMatches")
    matches = raw_matches if isinstance(raw_matches, list) else []
    entry: dict[str, Any] = {
        "id": str(details.get("id") or league_id),
        "primaryId": str(details.get("id") or league_id),
        "name": details.get("name"),
        "matches": matches,
    }
    selected = details.get("selectedSeason")
    if isinstance(selected, str) and selected.strip():
        entry["season"] = selected.strip()
    country = details.get("country")
    if isinstance(country, str) and country.strip():
        entry["ccode"] = country.strip()
    payload = {"acquisition": WEB_LEAGUE_PAGES, "leagues": [entry]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return FotmobResponse(
        resource_url=page.resource_url,
        fetched_at=page.fetched_at,
        sha256=hashlib.sha256(raw).hexdigest(),
        raw=raw,
        data=payload,
        cache_max_age_seconds=page.cache_max_age_seconds,
        acquisition_method=page.acquisition_method,
    )


def discover_source_first(
    sync: OperationalProviderSync,
    client: FotmobClient,
    league_ids: Sequence[str],
    *,
    season: str | None = None,
    max_leagues: int = 20,
) -> dict[str, int]:
    """Discover and admit eligible FotMob fixtures directly from league pages."""
    pages = RetainedLeaguePages(sync)
    client.attach_page_cache(pages)
    counts = {"leagues_checked": 0, "observations": 0, "admitted_or_mapped": 0, "errors": 0}
    try:
        for lid in league_ids[:max_leagues]:
            counts["leagues_checked"] += 1
            try:
                page = client.league(lid, season=season)
                rows = normalize_daily_matches(_league_response_as_daily(page, lid))
            except (ProviderFetchError, FotmobPayloadError):
                counts["errors"] += 1
                continue
            counts["observations"] += len(rows)
            if not rows:
                continue
            snapshot_id = sync._record_response(f"league-discovery-{lid}", page)
            sync.connection.commit()
            ingest_counts = SyncCounts()
            sync._ingest_observations(rows, snapshot_id, ingest_counts)
            counts["admitted_or_mapped"] += (
                ingest_counts.matched + ingest_counts.canonical_fixtures_created
            )
    finally:
        client.attach_page_cache(None)
    return counts


def _record_unavailable_fixture_scope(
    connection: Connection[Any], fixture_id: UUID, competition_id: str, reason: str
) -> None:
    connection.execute(
        """INSERT INTO football.product_provider_history_discovery
           (provider_code, provider_competition_id, resource_name, last_attempt_at,
            next_attempt_at, last_error)
           VALUES ('fotmob', %s, %s, clock_timestamp(),
                   clock_timestamp() + interval '7 days', %s)
           ON CONFLICT (provider_code, resource_name) DO UPDATE
           SET last_attempt_at = EXCLUDED.last_attempt_at,
               next_attempt_at = EXCLUDED.next_attempt_at,
               last_error = EXCLUDED.last_error""",
        (competition_id, f"fixture-discovery-{fixture_id}", reason[:200]),
    )
    connection.commit()


def _candidates_for_fixture_first(connection: Connection[Any], limit: int) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT f.fixture_id, f.kickoff_at, cpm.provider_competition_id, c.season_label
           FROM football.product_effective_fixtures f
           JOIN football.product_competitions c ON c.competition_id = f.competition_id
           JOIN football.competition_provider_mappings cpm
             ON cpm.competition_id = f.competition_id AND cpm.valid_to IS NULL
           JOIN football.providers p ON p.id = cpm.provider_id AND p.code = 'fotmob'
           WHERE NOT EXISTS (
               SELECT 1 FROM football.match_provider_mappings mpm
               WHERE mpm.match_id = f.fixture_id AND mpm.provider_id = p.id AND mpm.valid_to IS NULL
           )
             AND NOT EXISTS (
               SELECT 1 FROM football.product_provider_history_discovery d
               WHERE d.provider_code = 'fotmob'
                 AND d.resource_name = 'fixture-discovery-' || f.fixture_id::text
                 AND d.next_attempt_at > clock_timestamp()
           )
           ORDER BY
             EXISTS (
                 SELECT 1 FROM football.external_prediction_current ep
                 WHERE ep.fixture_id = f.fixture_id
             ) DESC,
             (f.kickoff_at >= now() - interval '2 days') DESC,
             f.kickoff_at DESC
           LIMIT %s""",
        (limit,),
    ).fetchall()


def _matching_league_rows(
    rows: Sequence[FotmobLiveScore], kickoff_at: datetime, tolerance_hours: int = 36
) -> list[FotmobLiveScore]:
    window = timedelta(hours=tolerance_hours)
    return [row for row in rows if abs(row.kickoff_at - kickoff_at) <= window]


def discover_fixture_first(
    sync: OperationalProviderSync,
    client: FotmobClient,
    *,
    limit: int = 50,
) -> dict[str, int]:
    """Find FotMob mappings for canonical fixtures currently missing them."""
    candidates = _candidates_for_fixture_first(sync.connection, limit)
    pages = RetainedLeaguePages(sync)
    client.attach_page_cache(pages)
    counts = {"checked": 0, "matched": 0, "unavailable": 0, "errors": 0}
    try:
        for fixture_id, kickoff_at, comp_id, season_label in candidates:
            counts["checked"] += 1
            try:
                page = client.league(str(comp_id), season=season_label)
                rows = normalize_daily_matches(_league_response_as_daily(page, str(comp_id)))
            except (ProviderFetchError, FotmobPayloadError, ValueError) as error:
                counts["errors"] += 1
                _record_unavailable_fixture_scope(
                    sync.connection, fixture_id, str(comp_id), str(error)
                )
                continue
            nearby = _matching_league_rows(rows, kickoff_at.astimezone(UTC))
            if not nearby:
                counts["unavailable"] += 1
                _record_unavailable_fixture_scope(
                    sync.connection, fixture_id, str(comp_id), "UNAVAILABLE_IN_LEAGUE_SEASON"
                )
                continue
            snapshot_id = sync._record_response(f"fixture-discovery-{comp_id}", page)
            record_history_check(
                sync.connection,
                "fotmob",
                f"fixture-discovery-{comp_id}",
                snapshot_id,
                competition=str(comp_id),
            )
            sync.connection.commit()
            ingest_counts = SyncCounts()
            sync._ingest_observations(nearby, snapshot_id, ingest_counts)
            if ingest_counts.matched > 0:
                counts["matched"] += 1
            else:
                counts["unavailable"] += 1
                _record_unavailable_fixture_scope(
                    sync.connection, fixture_id, str(comp_id), "NO_CANONICAL_MATCH_AFTER_REPLAY"
                )
    finally:
        client.attach_page_cache(None)
    return counts
