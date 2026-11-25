"""Competition calendar evidence for cross-year season labels and history."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.history.fixture_identity import RESOLUTION_VERSION as LEGACY_IDENTITY_VERSION
from football.product.domain import sha256_json, stable_id

_RESOLUTION_VERSION = "ProductSeasonCalendarV1"
SEASON_CALENDAR_SUPERSESSION_VERSION = "ProductSeasonCalendarV2"


def _range_labels(start: int, end: int) -> tuple[str, ...]:
    return (
        f"{start}/{end}",
        f"{start}-{end}",
        f"{start}/{end % 100:02d}",
        f"{start}-{end % 100:02d}",
    )


def _covering_season(
    connection: Connection[Any], competition: UUID, kickoff: datetime
) -> tuple[UUID, date, date] | None:
    day = kickoff.astimezone(UTC).date()
    rows = connection.execute(
        """SELECT s.id,s.start_date,s.end_date
           FROM football.seasons s
           JOIN football.product_competitions c USING (competition_id)
           WHERE s.competition_id=%s AND c.metadata_status='VERIFIED'
             AND %s BETWEEN s.start_date AND s.end_date
           LIMIT 2""",
        (competition, day),
    ).fetchall()
    return rows[0] if len(rows) == 1 else None


def competition_season_label(
    connection: Connection[Any], competition: UUID, kickoff: datetime, label: str
) -> str:
    """Use the registered season key only when its unique dated period proves the alias."""
    if re.fullmatch(r"\d{4}[/-](?:\d{4}|\d{2})", label) is None:
        return label
    covering = _covering_season(connection, competition, kickoff)
    if covering is None:
        return label
    season, begins, ends = covering
    labels = _range_labels(begins.year, ends.year)
    if ends.year != begins.year + 1 or label not in labels:
        return label
    for candidate in (str(begins.year), *labels):
        if stable_id("season", competition, candidate) == season:
            return candidate
    return label


_HISTORY_COLLISIONS = """
SELECT h.fixture_id,f.competition_id,m.season_id,legacy.season_id,
       legacy_season.start_date,legacy_season.end_date,h.source_snapshot_id,
       f.home_team_id,f.away_team_id,
       CASE WHEN prior.member_fixture_id IS NOT NULL THEN jsonb_build_object(
         'canonical_real_fixture_id',prior.canonical_real_fixture_id,
         'resolution_version',prior.resolution_version,
         'evidence_sha256',prior.evidence_sha256) END AS previous,
       h.competition_id=f.competition_id AND legacy.competition_id=f.competition_id
           AND h.home_team_id=f.home_team_id
           AND h.away_team_id=f.away_team_id AND h.source_kickoff_precision='EXACT'
           AND (h.home_goals,h.away_goals)=(f.home_score,f.away_score)
           AND h.home_xg IS NULL AND h.away_xg IS NULL
           AND s.status='validated' AND op.code<>incoming.code
           AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                           WHERE q.fixture_id IN (f.fixture_id,h.fixture_id)
                             AND q.released_at IS NULL)
           AND NOT EXISTS (SELECT 1 FROM football.product_fixtures served
                           WHERE served.fixture_id=h.fixture_id)
           AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                           WHERE r.member_fixture_id=h.fixture_id
                             AND r.resolution_version=ANY(%(versions)s))
           AND (prior.member_fixture_id IS NULL OR
                (prior.representative_fixture_id=h.fixture_id
                 AND prior.resolution_status='UNIQUE'
                 AND prior.resolution_version=%(legacy_policy)s
                 AND prior.selected_competition_id=f.competition_id
                 AND prior.resolution_reason='ONE_CANONICAL_FIXTURE_ROW'
                 AND prior.evidence_json->'member_fixture_ids'=jsonb_build_array(h.fixture_id)
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                                 WHERE r.representative_fixture_id=h.fixture_id
                                   AND r.member_fixture_id<>h.fixture_id AND r.active)))
           AND NOT EXISTS (SELECT 1 FROM football.product_fixtures other
                           WHERE other.fixture_id<>f.fixture_id AND other.kickoff_at=f.kickoff_at
                             AND (other.home_team_id IN (f.home_team_id,f.away_team_id)
                               OR other.away_team_id IN (f.home_team_id,f.away_team_id))
                             AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                                 WHERE r.member_fixture_id=other.fixture_id AND r.active
                                   AND r.resolution_status='DUPLICATE_RESOLVED'
                                   AND r.representative_fixture_id=f.fixture_id)) AS compatible
FROM football.product_effective_fixtures f
JOIN football.matches m ON m.id=f.fixture_id
JOIN football.product_team_match_history h ON h.kickoff_at=f.kickoff_at
 AND h.fixture_id<>f.fixture_id
 AND (h.home_team_id IN (f.home_team_id,f.away_team_id)
   OR h.away_team_id IN (f.home_team_id,f.away_team_id))
JOIN football.matches legacy ON legacy.id=h.fixture_id
JOIN football.seasons legacy_season
  ON legacy_season.id=legacy.season_id AND legacy_season.competition_id=legacy.competition_id
JOIN football.source_snapshots s ON s.id=h.source_snapshot_id
JOIN football.providers op ON op.id=s.provider_id AND op.code=h.source_provider_code
JOIN football.source_snapshots source ON source.id=%(snapshot)s AND source.status='validated'
JOIN football.providers incoming ON incoming.id=source.provider_id AND incoming.code=%(provider)s
LEFT JOIN football.fixture_identity_resolutions prior
  ON prior.member_fixture_id=h.fixture_id AND prior.active
WHERE f.fixture_id=%(fixture)s AND f.identity_status='VERIFIED' AND f.kickoff_at=%(kickoff)s
  AND f.status='FINISHED' AND f.result_score_basis='REGULATION_90'
  AND (f.home_score,f.away_score)=(%(home)s,%(away)s)
  AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
      WHERE r.member_fixture_id=f.fixture_id AND r.active AND
          (r.representative_fixture_id<>f.fixture_id OR r.resolution_status<>'UNIQUE'))
  AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
      WHERE r.member_fixture_id=h.fixture_id AND r.active
        AND r.resolution_status='DUPLICATE_RESOLVED' AND r.representative_fixture_id=f.fixture_id)
LIMIT 2
"""


def reconcile_cross_year_history(
    connection: Connection[Any],
    fixture: UUID,
    snapshot: UUID,
    provider: str,
    kickoff: datetime,
    score: tuple[int, int],
) -> None:
    """Retain a unique archive row as an alias of the verified serving fixture.

    The caller holds the identity admission lock and writes the qualified result
    in the same transaction. Any unproven collision still goes to the history guard.
    """
    rows = connection.execute(
        _HISTORY_COLLISIONS,
        {
            "fixture": fixture,
            "snapshot": snapshot,
            "provider": provider,
            "kickoff": kickoff,
            "home": score[0],
            "away": score[1],
            "versions": [_RESOLUTION_VERSION, SEASON_CALENDAR_SUPERSESSION_VERSION],
            "legacy_policy": LEGACY_IDENTITY_VERSION,
        },
    ).fetchall()
    if len(rows) != 1:
        return
    (
        member,
        competition,
        season,
        legacy,
        legacy_start,
        legacy_end,
        archive,
        home,
        away,
        previous,
        compatible,
    ) = rows[0]
    if not compatible:
        return
    covering = _covering_season(connection, competition, kickoff)
    if covering is None or covering[0] != season:
        return
    _, begins, ends = covering
    labels = _range_labels(begins.year, ends.year)
    if ends.year != begins.year + 1 or season not in {
        stable_id("season", competition, label) for label in (str(begins.year), *labels)
    }:
        return
    if legacy == season:
        # Archive occurrence IDs keep their native label even when new imports
        # use the verified canonical season as their foreign key.
        alias = any(
            member
            == stable_id(
                "bulk-history-match",
                competition,
                label,
                kickoff.astimezone(UTC).isoformat(),
                home,
                away,
            )
            for label in labels
        )
    else:
        alias = (legacy_start, legacy_end) == (None, None) and legacy in {
            stable_id("season", competition, label) for label in labels
        }
    if not alias:
        return
    evidence = {
        "representative_fixture_id": str(fixture),
        "member_fixture_id": str(member),
        "competition_id": str(competition),
        "kickoff_at": kickoff.isoformat(),
        "score": list(score),
        "source_snapshot_id": str(snapshot),
        "archive_snapshot_id": str(archive),
        "representative_season_id": str(season),
        "member_season_id": str(legacy),
        "season_start": begins.isoformat(),
        "season_end": ends.isoformat(),
    }
    version = _RESOLUTION_VERSION
    if previous is not None:
        _supersede_legacy_unique(connection, member, previous)
        evidence["superseded_decision"] = previous
        version = SEASON_CALENDAR_SUPERSESSION_VERSION
    connection.execute(
        """INSERT INTO football.fixture_identity_resolutions (
               canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
               resolution_status,selected_competition_id,resolution_reason,
               evidence_json,evidence_sha256,resolution_version,active,created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,
                   'Verified cross-year calendar and independent exact final',
                   %s,%s,%s,true,clock_timestamp())""",
        (
            fixture,
            member,
            fixture,
            competition,
            Jsonb(evidence),
            sha256_json(evidence),
            version,
        ),
    )


def _supersede_legacy_unique(
    connection: Connection[Any], member: UUID, previous: dict[str, str]
) -> None:
    """Retire exactly the verified predecessor in the same result transaction."""
    updated = connection.execute(
        """UPDATE football.fixture_identity_resolutions SET active=false
           WHERE member_fixture_id=%s AND representative_fixture_id=%s
             AND canonical_real_fixture_id=%s AND resolution_version=%s AND evidence_sha256=%s
             AND resolution_status='UNIQUE' AND active""",
        (
            member,
            member,
            previous["canonical_real_fixture_id"],
            previous["resolution_version"],
            previous["evidence_sha256"],
        ),
    ).rowcount
    if updated != 1:
        raise ValueError("verified predecessor changed before supersession")
