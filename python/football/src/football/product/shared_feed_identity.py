"""Bind a republished feed's matches through the feed's own native match ID.

SoccerVital republishes API-Football: its numeric match IDs are API-Football fixture IDs
(1,043 of 1,043 shared IDs named the same teams on 13 December 2026, after the apostrophes
SoccerVital drops). Its competition and team values are names, which never prove identity,
so a SoccerVital match is bound only to the fixture API-Football's accepted mapping already
serves, after checking both team names and the kickoff. It never creates a fixture.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.operational_support import FixtureObservation

FEED_ORIGIN = {"soccervital": "api_football"}
_DROPPED = str.maketrans("", "", "'’‘`´")


def same_published_name(first: str | None, second: str | None) -> bool:
    """Equal names once the punctuation a republisher drops is ignored."""

    def published(name: str | None) -> str:
        return " ".join((name or "").translate(_DROPPED).casefold().split())

    return bool(published(first)) and published(first) == published(second)


def origin_fixture(
    connection: Connection[Any], origin: str, row: FixtureObservation, tolerance: timedelta
) -> tuple[UUID | None, str]:
    """The verified fixture the origin provider maps this native ID to, or why not."""
    found = connection.execute(
        """SELECT m.match_id, f.kickoff_at, o.provider_home_team_name, o.provider_away_team_name,
                  o.kickoff_at
             FROM football.match_provider_mappings m
             JOIN football.providers p ON p.id = m.provider_id AND p.code = %(origin)s
             JOIN football.product_fixtures f ON f.fixture_id = m.match_id
              AND f.identity_status = 'VERIFIED'
             JOIN LATERAL (
                 SELECT provider_home_team_name, provider_away_team_name, kickoff_at
                   FROM football.product_provider_fixture_observations
                  WHERE provider_code = %(origin)s AND provider_match_id = m.provider_match_id
                  ORDER BY observed_at DESC, observation_id DESC LIMIT 1) o ON true
            WHERE m.provider_match_id = %(native)s AND m.valid_to IS NULL
              AND m.mapping_confidence = 1
              AND m.mapping_method IN ('explicit_crosswalk', 'manual', 'deterministic',
                                       'provider_native')""",
        {"origin": origin, "native": row.provider_match_id},
    ).fetchall()
    if len(found) != 1:
        return None, f"{origin} has no verified mapping for this match ID"
    fixture_id, kickoff, home, away, origin_kickoff = found[0]
    if not (
        same_published_name(row.home_team_name, home)
        and same_published_name(row.away_team_name, away)
    ):
        return None, f"team names differ from {origin}'s for this match ID"
    if min(abs(row.kickoff_at - kickoff), abs(row.kickoff_at - origin_kickoff)) > tolerance:
        return None, f"kickoff differs from {origin}'s for this match ID"
    return fixture_id, f"{origin} match ID, both team names and kickoff agree"


def known_kickoffs(
    connection: Connection[Any], provider: str, native_ids: Sequence[str]
) -> dict[str, datetime]:
    """Kickoffs for started matches: the provider's own pre-match listing, else the
    origin provider's latest schedule for the same native ID."""
    return dict(
        connection.execute(
            """SELECT DISTINCT ON (provider_match_id) provider_match_id, kickoff_at
                 FROM football.product_provider_fixture_observations
                WHERE provider_match_id = ANY(%s)
                  AND (provider_code = %s
                       OR (provider_code = %s AND canonical_status = 'SCHEDULED'
                           AND provider_status ~ '^[0-9]{1,2}:[0-9]{2}$'))
                ORDER BY provider_match_id, (provider_code = %s) DESC, observed_at DESC,
                         observation_id DESC""",
            (list(native_ids), FEED_ORIGIN[provider], provider, provider),
        ).fetchall()
    )
