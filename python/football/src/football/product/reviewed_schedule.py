"""Retained proof for reviewed scheduled fixture duplicates."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.domain import stable_id
from football.product.fixture_schedule import (
    ApiFootballSchedule,
    retained_api_football_schedule,
    retained_fotmob_schedule,
    schedule_context,
)
from football.product.identity_admission import RetainedIdentityVerifier
from football.product.operational_support import FixtureObservation


@dataclass(frozen=True, slots=True)
class ReviewedScheduleMove:
    member: UUID
    old_kickoff: datetime
    evidence: dict[str, Any]


def reviewed_schedule_move(
    connection: Connection[Any],
    verifier: RetainedIdentityVerifier,
    row: FixtureObservation,
    snapshot: UUID,
    target: UUID,
) -> ReviewedScheduleMove | None:
    """Prove a FotMob native revision against a separate API-Football binding.

    A played revision qualifies too: the stale member is still the untouched scheduled copy,
    and FotMob's own retained final for the same native ID reports the representative's
    exact kickoff and final score.
    """
    original = _scheduled_member(connection, row, target)
    if original is None:
        return None
    member, competition, season, old_kickoff, origin = original
    previous = retained_fotmob_schedule(
        connection, verifier.root, origin, row.provider_match_id, verifier=verifier
    )
    incoming = retained_fotmob_schedule(
        connection, verifier.root, snapshot, row.provider_match_id, verifier=verifier
    )
    if previous is None or incoming is None:
        raise ValueError("schedule move requires retained FotMob fixture bytes")
    if (
        schedule_context(previous.row) != schedule_context(row)
        or schedule_context(incoming.row) != schedule_context(row)
        or previous.row.kickoff_at != old_kickoff
        or incoming.row.kickoff_at != row.kickoff_at
        or previous.row.observed_at >= incoming.row.observed_at
        or previous.round_name != incoming.round_name
        or (None not in {previous.season, incoming.season} and previous.season != incoming.season)
        or previous.row.status != "SCHEDULED"
        or _revision_outcome(incoming.row) != _revision_outcome(row)
        or _revision_outcome(row) is None
    ):
        raise ValueError("retained FotMob occurrence or schedule history contradicts the move")

    bindings = trusted_api_football_fixture_schedules(connection, verifier, target)
    if len(bindings) != 1:
        raise ValueError("schedule move requires one trusted API-Football fixture binding")
    target_snapshot, corroboration = bindings[0]
    fotmob_season = previous.season or incoming.season
    if (
        corroboration.kickoff != row.kickoff_at
        or round_key(corroboration.round_name) != round_key(incoming.round_name)
        or (fotmob_season is not None and fotmob_season not in season_labels(corroboration.season))
        or stable_id("season", competition, corroboration.season) != season
    ):
        raise ValueError("retained API-Football occurrence does not corroborate the schedule move")
    played = row.status == "FINISHED"
    return ReviewedScheduleMove(
        member,
        old_kickoff,
        {
            "member_fixture_id": str(member),
            "representative_fixture_id": str(target),
            "season_id": str(season),
            "round_name": incoming.round_name,
            "previous_kickoff_at": old_kickoff.isoformat(),
            "revised_kickoff_at": row.kickoff_at.isoformat(),
            "fotmob_origin": {"snapshot_id": str(origin), "sha256": previous.sha256},
            "fotmob_revision": {"snapshot_id": str(snapshot), "sha256": incoming.sha256},
            "api_football": {
                "snapshot_id": str(target_snapshot),
                "sha256": corroboration.sha256,
                "provider_match_id": corroboration.native_context[0],
            },
            **({"revision_final_score": [row.home_score, row.away_score]} if played else {}),
        },
    )


def _revision_outcome(row: FixtureObservation) -> tuple[str, int | None, int | None] | None:
    """A revision is either still scheduled or FotMob's own final with a full score."""
    if row.status == "SCHEDULED":
        return ("SCHEDULED", None, None)
    if row.status == "FINISHED" and row.home_score is not None and row.away_score is not None:
        return ("FINISHED", row.home_score, row.away_score)
    return None


def round_key(label: str) -> str:
    """Compare provider round labels that differ only in an explicit "Round" word.

    API-Football's "Regular Season - 21" or "Clausura - 21" and FotMob's "21" or
    "Clausura - Round 21" name the same round; every other difference still disagrees.
    """
    value = " ".join(label.removeprefix("Regular Season - ").split())
    return re.sub(r"\bRound (?=\d+$)", "", value)


def season_labels(season: str) -> set[str]:
    """FotMob labels a split season 2026/2027 and a calendar season 2026."""
    return {season, f"{season}/{int(season) + 1}"}


def _scheduled_member(
    connection: Connection[Any], row: FixtureObservation, target: UUID
) -> tuple[UUID, UUID, UUID, datetime, UUID] | None:
    found = connection.execute(
        """SELECT old.fixture_id,m.competition_id,m.season_id,old.kickoff_at,o.source_snapshot_id
           FROM football.match_provider_mappings binding
           JOIN football.providers p ON p.id=binding.provider_id AND p.code='fotmob'
           JOIN football.product_effective_fixtures old ON old.fixture_id=binding.match_id
           JOIN football.matches m ON m.id=old.fixture_id
           JOIN football.matches survivor ON survivor.id=%s
           JOIN football.product_effective_fixtures current ON current.fixture_id=survivor.id
           LEFT JOIN LATERAL (
             SELECT o.source_snapshot_id FROM football.product_provider_fixture_observations o
             WHERE o.provider_code=p.code AND o.provider_match_id=binding.provider_match_id
               AND o.canonical_fixture_id=old.fixture_id AND o.kickoff_at=old.kickoff_at
               AND o.canonical_status='SCHEDULED' AND o.provider_competition_id=%s
               AND o.provider_home_team_id=%s AND o.provider_away_team_id=%s
             ORDER BY o.observed_at,o.observation_id LIMIT 1
           ) o ON true
           WHERE binding.provider_match_id=%s AND binding.valid_to IS NULL
             AND binding.mapping_confidence=1
             AND binding.mapping_method IN ('deterministic','manual','explicit_crosswalk')
             AND old.fixture_id<>current.fixture_id AND old.kickoff_at<>current.kickoff_at
             AND old.identity_status='VERIFIED'
             AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                 WHERE r.active AND r.member_fixture_id IN (old.fixture_id,current.fixture_id)
                   AND r.resolution_status<>'UNIQUE')
           """,
        (
            target,
            row.provider_competition_id,
            row.provider_home_team_id,
            row.provider_away_team_id,
            row.provider_match_id,
        ),
    ).fetchone()
    if found is None:
        return None
    member, competition, season, old_kickoff, origin = found
    # The member must be the untouched scheduled copy. The representative is either
    # scheduled too, or (for FotMob's own final) finished with exactly that score.
    played = row.status == "FINISHED"
    compatible = connection.execute(
        """SELECT 1 FROM football.matches m
           JOIN football.matches n ON n.id=%(target)s AND n.competition_id=m.competition_id
                                   AND football.product_season_root(n.season_id)
                                       =football.product_season_root(m.season_id)
           JOIN football.product_effective_fixtures a ON a.fixture_id=m.id
           JOIN football.product_effective_fixtures b ON b.fixture_id=n.id
           WHERE m.id=%(member)s AND a.competition_id=b.competition_id
             AND a.home_team_id=b.home_team_id AND a.away_team_id=b.away_team_id
             AND b.kickoff_at=%(kickoff)s
             AND a.status='SCHEDULED' AND a.home_score IS NULL AND a.away_score IS NULL
             AND NOT EXISTS (SELECT 1 FROM football.product_team_match_history h
                 WHERE h.fixture_id=a.fixture_id)
             AND NOT EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                 WHERE o.canonical_fixture_id=a.fixture_id
                   AND o.canonical_status IN ('LIVE','HALF_TIME','FINISHED','AWARDED','ABANDONED'))
             AND CASE WHEN %(played)s THEN
                   b.status='FINISHED'
                   AND (b.home_score,b.away_score)=(%(home)s::int,%(away)s::int)
                   AND NOT EXISTS (SELECT 1 FROM football.product_team_match_history h
                       WHERE h.fixture_id=b.fixture_id
                         AND (h.home_goals,h.away_goals)<>(%(home)s::int,%(away)s::int))
                 ELSE
                   b.status='SCHEDULED' AND b.home_score IS NULL
                   AND NOT EXISTS (SELECT 1 FROM football.product_team_match_history h
                       WHERE h.fixture_id=b.fixture_id)
                   AND NOT EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                       WHERE o.canonical_fixture_id=b.fixture_id
                         AND o.canonical_status IN
                             ('LIVE','HALF_TIME','FINISHED','AWARDED','ABANDONED'))
                 END
        """,
        {
            "target": target,
            "member": member,
            "kickoff": row.kickoff_at,
            "played": played,
            "home": row.home_score if played else None,
            "away": row.away_score if played else None,
        },
    ).fetchone()
    if compatible is None or origin is None:
        raise ValueError("retained member fixture contradicts scheduled teams, season or results")
    return member, competition, season, old_kickoff, origin


def trusted_api_football_fixture_schedules(
    connection: Connection[Any], verifier: RetainedIdentityVerifier, fixture: UUID
) -> list[tuple[UUID, ApiFootballSchedule]]:
    bindings = connection.execute(
        """SELECT binding.provider_match_id,binding.source_snapshot_id,p.id,
                  f.competition_id,f.home_team_id,f.away_team_id
           FROM football.match_provider_mappings binding
           JOIN football.providers p ON p.id=binding.provider_id AND p.code='api_football'
           JOIN football.product_effective_fixtures f ON f.fixture_id=binding.match_id
           WHERE binding.match_id=%s AND binding.valid_to IS NULL
             AND binding.mapping_confidence=1
             AND binding.mapping_method IN ('deterministic','manual','explicit_crosswalk')
           LIMIT 2""",
        (fixture,),
    ).fetchall()
    if len(bindings) != 1:
        return []
    native, snapshot, provider, competition, home, away = bindings[0]
    proof = retained_api_football_schedule(connection, verifier, snapshot, native)
    if proof is None or not _api_football_context_trusted(
        connection, provider, proof.native_context[1:], competition, home, away
    ):
        return []
    return [(snapshot, proof)]


def _api_football_context_trusted(
    connection: Connection[Any],
    provider: UUID,
    native: tuple[str, ...],
    competition: UUID,
    home: UUID,
    away: UUID,
) -> bool:
    return (
        connection.execute(
            """SELECT 1 FROM football.competition_provider_mappings cm
           JOIN football.product_effective_team_mappings hm ON hm.provider_id=cm.provider_id
           JOIN football.product_effective_team_mappings am ON am.provider_id=cm.provider_id
           WHERE cm.provider_id=%s AND cm.provider_competition_id=%s
             AND hm.provider_team_id=%s AND am.provider_team_id=%s
             AND cm.valid_to IS NULL AND hm.valid_to IS NULL AND am.valid_to IS NULL
             AND cm.competition_id=%s AND hm.effective_team_id=%s AND am.effective_team_id=%s
             AND football.product_mapping_trusted('competition',cm.id,cm.competition_id)
             AND football.product_mapping_trusted('team',hm.id,hm.effective_team_id)
             AND football.product_mapping_trusted('team',am.id,am.effective_team_id)""",
            (provider, *native, competition, home, away),
        ).fetchone()
        is not None
    )
