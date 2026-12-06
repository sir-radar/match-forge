"""Retained schedule evidence and candidate discovery for verified product fixtures."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

from football.product.domain import sha256_json
from football.product.fixture_kickoff_authority import (
    OFFICIAL_SCHEDULE_CORRECTION,
    REJECTED_KICKOFF,
)
from football.product.identity_admission import RetainedIdentityVerifier
from football.product.operational_support import FixtureObservation, _fotmob_season_rows
from football.providers.fotmob import FotmobLiveScore, FotmobResponse, normalize_daily_matches

SCHEDULE_REVISION = "trusted native fixture schedule revised"


def conflicts_with_official_kickoff(
    connection: Connection[Any], fixture: UUID, kickoff: datetime
) -> bool:
    """Require a new reviewed decision before a provider can move an official kickoff,
    or move a consolidated survivor back to a kickoff its correction rejected."""
    return (
        connection.execute(
            f"""SELECT 1 FROM football.product_fixtures f
           WHERE f.fixture_id=%(fixture)s AND f.kickoff_at<>%(kickoff)s AND (EXISTS (
               SELECT 1 FROM football.product_provider_mapping_decisions d
               WHERE d.candidate_fixture_id=f.fixture_id
                 AND d.disposition='MANUAL_ACCEPTED' AND d.reason=%(reason)s
           ) OR {REJECTED_KICKOFF.format(fixture="f.fixture_id", kickoff="%(kickoff)s")})
           LIMIT 1""",
            {"fixture": fixture, "kickoff": kickoff, "reason": OFFICIAL_SCHEDULE_CORRECTION},
        ).fetchone()
        is not None
    )


@dataclass(frozen=True, slots=True)
class FotmobSchedule:
    row: FotmobLiveScore
    round_name: str
    season: str | None
    sha256: str


def retained_fotmob_schedule(
    connection: Connection[Any],
    root: Path,
    snapshot: UUID,
    native: str,
    *,
    verifier: RetainedIdentityVerifier | None = None,
) -> FotmobSchedule | None:
    retained = _retained_schedule_resource(
        connection, verifier or RetainedIdentityVerifier(root), "fotmob", snapshot
    )
    if retained is None:
        return None
    record, raw = retained
    try:
        response = FotmobResponse(record[6], record[9], record[7], raw, json.loads(raw))
        return _fotmob_schedule(response, record[2], native)
    except (ValueError, TypeError, KeyError):
        return None


def _retained_schedule_resource(
    connection: Connection[Any], verifier: RetainedIdentityVerifier, provider: str, snapshot: UUID
) -> tuple[tuple[Any, ...], bytes] | None:
    records = connection.execute(
        """SELECT s.manifest_path,s.manifest_sha256,s.source_identity,s.source_revision,
                  s.git_sha,r.id,r.provider_path,r.sha256,r.size_bytes,r.acquired_at
           FROM football.source_snapshots s
           JOIN football.providers p ON p.id=s.provider_id AND p.code=%s
           JOIN football.source_resources r ON r.source_snapshot_id=s.id
           WHERE s.id=%s AND s.status='validated' AND r.parse_status='parsed'
             AND r.validation_status IN ('valid','warnings')
             AND r.acquired_at <= statement_timestamp() LIMIT 2""",
        (provider, snapshot),
    ).fetchall()
    if len(records) != 1:
        return None
    record = records[0]
    try:
        raw = verifier.payload(provider, record)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return (record, raw) if raw is not None else None


@dataclass(frozen=True, slots=True)
class ApiFootballSchedule:
    native_context: tuple[str, str, str, str]
    kickoff: datetime
    season: str
    round_name: str
    sha256: str


def retained_api_football_schedule(
    connection: Connection[Any], verifier: RetainedIdentityVerifier, snapshot: UUID, native: str
) -> ApiFootballSchedule | None:
    retained = _retained_schedule_resource(connection, verifier, "api_football", snapshot)
    if retained is None:
        return None
    record, raw = retained
    try:
        rows = [row for row in json.loads(raw)["response"] if str(row["fixture"]["id"]) == native]
        if len(rows) != 1:
            return None
        row = rows[0]
        fixture, league, teams = row["fixture"], row["league"], row["teams"]
        kickoff = datetime.fromisoformat(fixture["date"])
        if fixture["status"]["short"] != "NS" or kickoff.utcoffset() is None:
            return None
        return ApiFootballSchedule(
            (native, str(league["id"]), str(teams["home"]["id"]), str(teams["away"]["id"])),
            kickoff.astimezone(UTC),
            str(league["season"]),
            str(league["round"]).removeprefix("Regular Season - "),
            record[7],
        )
    except (ValueError, TypeError, KeyError):
        return None


def _fotmob_schedule(response: FotmobResponse, resource: str, native: str) -> FotmobSchedule | None:
    payload = response.data
    if not isinstance(payload, Mapping):
        return None
    season = None
    if resource.startswith("league-"):
        details = payload["details"]
        season = str(details["selectedSeason"])
        league = str(details["id"])
        if resource != f"league-{league}-{season}":
            return None
        rows = _fotmob_season_rows(response, league, season)
    else:
        rows = normalize_daily_matches(response)
    row = next((row for row in rows if row.provider_match_id == native), None)
    if row is None or not row.round_name:
        return None
    return FotmobSchedule(row, row.round_name, season, response.sha256)


def schedule_context(row: FixtureObservation) -> tuple[str, str, str, str]:
    return (
        row.provider_match_id,
        row.provider_competition_id,
        row.provider_home_team_id,
        row.provider_away_team_id,
    )


def regular_round(value: str | None) -> str | None:
    number = (value or "").removeprefix("Regular Season - ")
    return number if number.isascii() and number.isdecimal() else None


def fixture_schedule_candidates(
    connection: Connection[Any],
    occurrence: tuple[UUID, UUID, UUID, UUID],
    kickoff: datetime,
    round_name: str | None = None,
    *,
    native: tuple[str, str] | None = None,
) -> list[tuple[UUID, datetime, str | None]]:
    """Find nearby or same-round occurrences while holding the identity admission lock.

    ``native`` is the incoming (provider code, native match ID) for an unmapped row.
    """
    competition, season, home, away = occurrence
    number = regular_round(round_name)
    round_labels = [number, f"Regular Season - {number}"] if number else []
    rows = cast(
        list[tuple[UUID, datetime, str | None]],
        connection.execute(
            """WITH candidates AS MATERIALIZED (
                   SELECT f.fixture_id,f.kickoff_at,f.round_name,f.home_team_id,f.away_team_id
                   FROM football.product_fixtures f
                   JOIN football.matches m ON m.id=f.fixture_id
                   WHERE f.competition_id=%s AND m.season_id=%s AND f.identity_status='VERIFIED'
                     AND (f.kickoff_at BETWEEN %s AND %s
                          OR (f.home_team_id=%s AND f.round_name=ANY(%s)))
               )
               SELECT f.fixture_id,f.kickoff_at,f.round_name FROM candidates f
               WHERE football.product_fixture_team_at(
                       f.fixture_id,f.home_team_id,statement_timestamp())=%s
                 AND football.product_fixture_team_at(
                       f.fixture_id,f.away_team_id,statement_timestamp())=%s
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                     WHERE r.member_fixture_id=f.fixture_id AND r.active
                       AND r.resolution_status='DUPLICATE_RESOLVED'
                       AND r.member_fixture_id<>r.representative_fixture_id)
               ORDER BY f.fixture_id""",
            (
                competition,
                season,
                kickoff - timedelta(days=1),
                kickoff + timedelta(days=1),
                home,
                round_labels,
                home,
                away,
            ),
        ).fetchall(),
    )
    candidates = [
        row
        for row in rows
        if row[1] == kickoff or number is None or regular_round(row[2]) in {None, number}
    ]
    if native is None or not candidates:
        return candidates
    return _without_distinct_provider_occurrences(connection, candidates, native, kickoff, number)


def _without_distinct_provider_occurrences(
    connection: Connection[Any],
    candidates: list[tuple[UUID, datetime, str | None]],
    native: tuple[str, str],
    kickoff: datetime,
    number: str | None,
) -> list[tuple[UUID, datetime, str | None]]:
    """Drop fixtures the same provider already identifies under another native ID.

    One provider does not publish two native IDs for one occurrence at different
    kickoffs, so such a fixture is a separate meeting. A same-round match keeps the
    candidate, because a reissued native ID in one league round is the same occurrence.
    """
    provider, match = native
    bound = {
        row[0]
        for row in connection.execute(
            """SELECT DISTINCT mp.match_id FROM football.match_provider_mappings mp
               JOIN football.providers p ON p.id=mp.provider_id AND p.code=%s
               WHERE mp.match_id=ANY(%s) AND mp.valid_to IS NULL
                 AND mp.provider_match_id<>%s""",
            (provider, [candidate[0] for candidate in candidates], match),
        ).fetchall()
    }
    return [
        candidate
        for candidate in candidates
        if candidate[0] not in bound
        or candidate[1] == kickoff
        or (number is not None and regular_round(candidate[2]) == number)
    ]


def record_fixture_mapping_decision(
    connection: Connection[Any],
    provider: str,
    native: str,
    observed_at: datetime,
    snapshot_id: UUID,
    fixture_id: UUID | None,
    disposition: str,
    reason: str,
    evidence: Mapping[str, Any],
) -> UUID:
    semantic = sha256_json(
        {
            "provider": provider,
            "match": native,
            "fixture": str(fixture_id) if fixture_id else None,
            "disposition": disposition,
            "reason": reason,
            "evidence": evidence,
            "snapshot": str(snapshot_id),
        }
    )
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO football.product_provider_mapping_decisions (
                   semantic_sha256, provider_code, provider_match_id,
                   candidate_fixture_id, disposition, reason, evidence,
                   source_snapshot_id, observed_at
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (semantic_sha256) DO NOTHING RETURNING decision_id""",
            (
                semantic,
                provider,
                native,
                fixture_id,
                disposition,
                reason,
                json.dumps(dict(evidence), sort_keys=True),
                snapshot_id,
                observed_at,
            ),
        )
        inserted = cursor.fetchone()
        if inserted is None:
            inserted = cursor.execute(
                """SELECT decision_id FROM football.product_provider_mapping_decisions
                   WHERE semantic_sha256 = %s""",
                (semantic,),
            ).fetchone()
        assert inserted is not None
        return cast(UUID, inserted[0])
