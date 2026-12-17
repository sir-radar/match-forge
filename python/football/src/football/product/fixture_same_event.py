"""Same-event reconciliation: one served fixture for each real match, whatever the provider.

Providers name teams differently (Newcastle / Newcastle United FC, Parma / AS Roma /
Roma), so a provider whose team has no admitted mapping creates its own team and
therefore its own fixture. A provider-scoped fixture can also repeat both canonical
teams of an existing one. The exact-identity matchers compare both team IDs and never
pair these fixtures.

One team cannot play two matches at once, so fixtures of the same canonical
competition at the same exact kickoff describe one event when each side holds the same
team. A side matches in one of three ways:

* ``IDENTICAL``: the same effective team ID;
* ``CORROBORATED``: the two team IDs have fixtures at ``MIN_CORROBORATING_KICKOFFS``
  other kickoffs of one competition, on the same side, with the same final score and an
  opponent not proven different, and never at a kickoff where they disagree on side,
  score or opponent. Names play no part: two clubs cannot share a schedule;
* ``SLOT_ONLY``: different IDs, linked only because the other side is identical here.

Every pair of members must match on both sides, either both ``IDENTICAL`` or
``CORROBORATED``, or one ``IDENTICAL`` with the other ``SLOT_ONLY``. Links are never
chained. A ``SLOT_ONLY`` side is the ProductFixtureSameEventV1 rule and keeps its
guards: the shared team trusted for every provider, exactly one VERIFIED member.

A cluster is resolved automatically only when nothing contradicts it:

* every member has an exact kickoff and the cluster has at most ``MAX_MEMBERS``;
* differing teams have never met, do not play elsewhere at that kickoff and are not
  listed by one provider under two IDs (a provider that lists the shared team twice at
  this kickoff contradicts itself and is no evidence; name-keyed archives never are);
* women's and youth markers agree on each side, the competition's markers included;
* final scores agree, a non-final score never exceeds the final one, and round evidence does
  not conflict.

Names never admit a cluster; their markers can only block one. Resolving writes
DUPLICATE_RESOLVED rows for the other members under ``ProductFixtureSameEventV3``,
superseding a member's active UNIQUE row. Source rows, provider mappings, forecasts and
history stay as they are; ``reverse`` deactivates the rows and restores what they
superseded.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import batched, combinations, groupby
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.errors import DeadlockDetected
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.identity.names import fold
from football.product.competition_identity import competition_markers
from football.product.competition_structure import RoundStructure, normalize_round
from football.product.domain import sha256_json
from football.product.external_match_context import match_name, name_form
from football.product.fixture_lineage import (
    canonical_survivor_core_rank,
    canonical_survivor_rank,
)
from football.product.fixture_same_day import WITHDRAWN
from football.product.live_resources import independent_providers
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

RESOLUTION_VERSION = "ProductFixtureSameEventV3"
# Versions this module writes; reversal and the reversed check cover all of them.
POLICY_VERSIONS = ("ProductFixtureSameEventV1", "ProductFixtureSameEventV2", RESOLUTION_VERSION)
RESOLUTION_REASON = "Same competition and exact kickoff, both teams matched"
MAX_MEMBERS = 8
MIN_CORROBORATING_KICKOFFS = 3
# A resolution row fires history and forecast-refresh triggers that lock rows the
# forecast publisher also locks, so either side can be chosen as a deadlock victim.
DEADLOCK_ATTEMPTS = 5
# Their team IDs are names, so two IDs from them never prove two clubs.
NAME_KEYED_PROVIDERS = frozenset({"football_data_uk", "openfootball"})
# The sync's own pass looks at recent and upcoming fixtures; the backfill covers history.
SYNC_WINDOW_BEFORE = timedelta(days=21)
SYNC_WINDOW_AFTER = timedelta(days=60)
FINAL_STATUSES = frozenset({"FINISHED", "AWARDED"})
UNSETTLED_STATUSES = frozenset({"POSTPONED", "CANCELLED", "ABANDONED"})
QUARANTINES = frozenset({"AMBIGUOUS_QUARANTINED", "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED"})

AUTO_ELIGIBLE = "AUTO_ELIGIBLE"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
CONFLICT = "CONFLICT"
RESOLVED = "RESOLVED"
UNTRUSTED_SHARED_TEAM = "SHARED_TEAM_NOT_TRUSTED_FOR_EVERY_PROVIDER"

IDENTICAL = "IDENTICAL"
CORROBORATED = "CORROBORATED"
SLOT_ONLY = "SLOT_ONLY"

# Fixtures in competition kickoff slots holding more than one fixture. Members already
# resolved as duplicates of a fixture outside their slot are not candidates.
_EDGES = """
WITH scope AS MATERIALIZED (
    SELECT DISTINCT f.competition_id,f.kickoff_at FROM football.product_fixtures f
    WHERE (%(fixtures)s::uuid[] IS NULL OR f.fixture_id=ANY(%(fixtures)s::uuid[]))
      AND (%(start)s::timestamptz IS NULL OR f.kickoff_at>=%(start)s)
      AND (%(end)s::timestamptz IS NULL OR f.kickoff_at<%(end)s)
), slots AS MATERIALIZED (
    SELECT f.competition_id,f.kickoff_at FROM scope s
    JOIN football.product_fixtures f USING (competition_id,kickoff_at)
    GROUP BY 1,2 HAVING count(*)>1
), adjusted AS MATERIALIZED (
    -- Only these teams can have an effective identity other than the stored one.
    SELECT tm.team_id FROM football.product_identity_admissions a
    JOIN football.team_provider_mappings tm ON tm.id=a.mapping_id
    WHERE a.entity_type='team' AND a.canonical_id<>tm.team_id
    UNION SELECT absorbed_team_id FROM football.product_team_merge_decisions
), members AS MATERIALIZED (
    SELECT f.fixture_id,f.competition_id,f.kickoff_at,
           CASE WHEN f.home_team_id IN (SELECT team_id FROM adjusted)
                THEN football.product_fixture_team_at(f.fixture_id,f.home_team_id,
                                                      statement_timestamp())
                ELSE f.home_team_id END AS home_team_id,
           CASE WHEN f.away_team_id IN (SELECT team_id FROM adjusted)
                THEN football.product_fixture_team_at(f.fixture_id,f.away_team_id,
                                                      statement_timestamp())
                ELSE f.away_team_id END AS away_team_id
    FROM slots s JOIN football.product_fixtures f USING (competition_id,kickoff_at)
    WHERE NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        JOIN football.product_fixtures rep ON rep.fixture_id=r.representative_fixture_id
        WHERE r.member_fixture_id=f.fixture_id AND r.active
          AND r.resolution_status='DUPLICATE_RESOLVED'
          AND r.representative_fixture_id<>f.fixture_id
          AND (rep.competition_id,rep.kickoff_at)<>(f.competition_id,f.kickoff_at))
)
SELECT m.competition_id,m.kickoff_at,m.fixture_id,m.home_team_id,m.away_team_id,
       coalesce((SELECT array_agg(DISTINCT mm.provider_id) FROM football.match_provider_mappings mm
                 WHERE mm.match_id=m.fixture_id AND mm.valid_to IS NULL),'{}') AS providers,
       CASE WHEN f.status IN ('FINISHED','AWARDED') THEN f.home_score END,
       CASE WHEN f.status IN ('FINISHED','AWARDED') THEN f.away_score END
FROM members m JOIN football.product_fixtures f USING (fixture_id)
ORDER BY m.competition_id,m.kickoff_at,m.fixture_id
"""

_MEMBERS = """
SELECT e.fixture_id,e.competition_id,c.name AS competition,e.kickoff_at,
       e.home_team_id,home.name AS home,e.away_team_id,away.name AS away,
       e.status,e.home_score,e.away_score,e.result_score_basis,e.identity_status,
       r.resolution_status,r.resolution_version,r.representative_fixture_id,
       h.fixture_id IS NOT NULL AS has_history,
       EXISTS (SELECT 1 FROM football.fixture_identity_resolutions old
               WHERE old.member_fixture_id=e.fixture_id AND NOT old.active
                 AND old.resolution_version=ANY(%s)
                 AND {withdrawn}) AS reversed,
       coalesce(h.source_kickoff_precision,'EXACT') AS kickoff_precision,
       coalesce((SELECT array_agg(DISTINCT p.code ORDER BY p.code)
                 FROM football.match_provider_mappings mm
                 JOIN football.providers p ON p.id=mm.provider_id
                 WHERE mm.match_id=e.fixture_id AND mm.valid_to IS NULL),'{}') AS providers,
       e.round_name,football.product_season_root(m.season_id) AS season_id,
       m.competition_id AS anchor_competition_id,
       EXISTS (SELECT 1 FROM football.product_forecasts pf
               WHERE pf.fixture_id=e.fixture_id) AS has_forecasts,
       season.start_date AS season_start,season.end_date AS season_end,
       -- A governed rehoming moves the served row to the root competition and leaves
       -- the permanent anchor on the redirected copy and its season.
       EXISTS (SELECT 1 FROM football.competition_fixture_moves mv
               WHERE mv.relation='product_fixtures' AND mv.fixture_id=e.fixture_id
                 AND mv.reversed_at IS NULL AND mv.from_competition_id=m.competition_id
                 AND mv.to_competition_id=e.competition_id) AS anchor_rehomed,
       ARRAY(
           SELECT linked.prediction_id FROM (
               SELECT ep.prediction_id FROM football.external_predictions ep
               WHERE ep.fixture_id=e.fixture_id AND ep.match_status='MATCHED'
                 AND NOT EXISTS (SELECT 1 FROM football.external_prediction_bindings b
                                 WHERE b.prediction_id=ep.prediction_id)
               UNION
               SELECT b.prediction_id FROM football.external_prediction_bindings b
               WHERE b.fixture_id=e.fixture_id AND b.match_status='MATCHED'
                 AND NOT EXISTS (SELECT 1 FROM football.external_prediction_bindings next
                                 WHERE next.previous_binding_id=b.binding_id)
               UNION
               SELECT context.prediction_id
               FROM football.external_prediction_context_matches context
               JOIN football.external_predictions ep USING (prediction_id)
               WHERE context.fixture_id=e.fixture_id AND context.classification='CONTEXTUAL_MATCH'
                 AND NOT EXISTS (
                     SELECT 1 FROM football.external_prediction_context_matches next
                     WHERE next.previous_context_match_id=context.context_match_id
                 )
                 AND NOT EXISTS (
                     SELECT 1 FROM football.external_prediction_bindings binding
                     WHERE binding.prediction_id=context.prediction_id
                       AND binding.match_status='MATCHED'
                       AND NOT EXISTS (SELECT 1 FROM football.external_prediction_bindings next
                                       WHERE next.previous_binding_id=binding.binding_id)
                 )
                 AND (ep.fixture_id IS NULL OR EXISTS (
                     SELECT 1 FROM football.external_prediction_bindings binding
                     WHERE binding.prediction_id=ep.prediction_id
                 ))
           ) linked
           JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
           LEFT JOIN football.native_identity_states native
             ON native.provider_code=identity.provider_code
             AND native.provider_match_id=identity.provider_fixture_id
           WHERE NOT identity.conflicting AND native.state IS DISTINCT FROM 'CONTRADICTED'
           ORDER BY linked.prediction_id
       ) AS external_prediction_ids
FROM football.product_effective_fixtures e
JOIN football.matches m ON m.id=e.fixture_id
JOIN football.seasons season ON season.id=m.season_id
JOIN football.product_competitions c ON c.competition_id=e.competition_id
JOIN football.product_teams home ON home.team_id=e.home_team_id
JOIN football.product_teams away ON away.team_id=e.away_team_id
LEFT JOIN football.fixture_identity_resolutions r ON r.member_fixture_id=e.fixture_id AND r.active
LEFT JOIN football.product_team_match_history h ON h.fixture_id=e.fixture_id
WHERE e.fixture_id=ANY(%s::uuid[])
""".replace("{withdrawn}", WITHDRAWN.format(d="old"))

# The newest exact observation for each active native binding. An unbound final
# must carry the same native identity tuple already observed on this member.
_OCCURRENCE_FINALS = """
SELECT m.match_id AS fixture_id,m.id AS mapping_id,p.code AS provider,
       football.product_season_root(match.season_id) AS season_id,
       o.provider_match_id,o.observation_id,o.source_snapshot_id,o.semantic_sha256,
       o.canonical_status,o.result_score_basis,o.home_score,o.away_score,
       o.provider_home_team_name,o.provider_away_team_name,
       s.status='validated' AND s.provider_id=p.id AND s.acquired_at<=statement_timestamp() AND (
           o.canonical_fixture_id=m.match_id OR (
               o.canonical_fixture_id IS NULL AND EXISTS (
                   SELECT 1 FROM football.product_provider_fixture_observations prior
                   WHERE prior.canonical_fixture_id=m.match_id
                     AND (prior.provider_code,prior.provider_match_id,prior.kickoff_at,
                          prior.provider_competition_id,prior.provider_home_team_id,
                          prior.provider_away_team_id) =
                         (o.provider_code,o.provider_match_id,o.kickoff_at,
                          o.provider_competition_id,o.provider_home_team_id,o.provider_away_team_id)
                     AND prior.observed_at<=o.observed_at
               )
           )
       ) AS qualified
FROM football.match_provider_mappings m
JOIN football.providers p ON p.id=m.provider_id
JOIN football.product_fixtures f ON f.fixture_id=m.match_id
JOIN football.matches match ON match.id=m.match_id
JOIN LATERAL (
    SELECT observation.*
    FROM football.product_provider_fixture_observations observation
    WHERE observation.provider_code=p.code
      AND observation.provider_match_id=m.provider_match_id
      AND observation.kickoff_at=f.kickoff_at
      AND observation.observed_at<=statement_timestamp()
    ORDER BY observation.observed_at DESC,observation.observation_id DESC LIMIT 1
) o ON true
JOIN football.source_snapshots s ON s.id=o.source_snapshot_id
WHERE m.match_id=ANY(%s::uuid[]) AND m.valid_to IS NULL AND m.mapping_confidence=1
  AND m.mapping_method IN ('deterministic','explicit_crosswalk','manual')
  AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                  WHERE q.fixture_id=f.fixture_id AND q.released_at IS NULL)
  AND NOT EXISTS (SELECT 1 FROM football.product_source_result_conflicts q
                  WHERE q.canonical_match_id=f.fixture_id)
ORDER BY m.match_id,p.code,m.provider_match_id
"""

_OCCURRENCE_HISTORY = """
SELECT h.fixture_id,h.source_provider_code,h.source_snapshot_id
FROM football.product_eligible_fixture_history_at(statement_timestamp(),%s::uuid[]) h
JOIN football.source_snapshots s ON s.id=h.source_snapshot_id AND s.status='validated'
JOIN football.providers p ON p.id=s.provider_id AND p.code=h.source_provider_code
JOIN football.product_effective_fixtures f ON f.fixture_id=h.fixture_id
WHERE h.source_kickoff_precision='EXACT'
  AND EXISTS (SELECT 1 FROM football.product_serving_fixtures visible
              WHERE visible.fixture_id=f.fixture_id)
  AND (h.competition_id,h.home_team_id,h.away_team_id,h.kickoff_at,h.home_goals,h.away_goals) =
      (f.competition_id,f.home_team_id,f.away_team_id,f.kickoff_at,f.home_score,f.away_score)
"""


# Which providers map each team, and through which a mapping is trusted.
_TEAM_PROVIDERS = """
SELECT m.effective_team_id,p.code,
       bool_or(m.mapping_confidence=1 AND
               football.product_mapping_trusted('team',m.id,m.effective_team_id))
FROM football.product_effective_team_mappings m JOIN football.providers p ON p.id=m.provider_id
WHERE m.effective_team_id=ANY(%(teams)s::uuid[]) AND m.valid_to IS NULL
  -- Read only mappings that can stand for these teams (see _INVOLVED_KEYS).
  AND (m.team_id=ANY(%(teams)s::uuid[])
       OR m.id IN (SELECT a.mapping_id FROM football.product_identity_admissions a
                   JOIN football.team_provider_mappings tm ON tm.id=a.mapping_id
                   WHERE a.entity_type='team' AND a.canonical_id<>tm.team_id)
       OR m.team_id IN (SELECT absorbed_team_id FROM football.product_team_merge_decisions))
GROUP BY 1,2
"""

# Other fixtures a team plays at a given kickoff, outside the cluster being checked.
_ELSEWHERE = """
SELECT k.team_id,k.kickoff_at,f.fixture_id
FROM unnest(%s::uuid[],%s::timestamptz[]) k(team_id,kickoff_at)
JOIN football.product_fixtures f ON f.kickoff_at=k.kickoff_at
 AND k.team_id IN (f.home_team_id,f.away_team_id)
 AND f.status NOT IN ('POSTPONED','CANCELLED','ABANDONED')
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id=f.fixture_id AND r.active
      AND r.resolution_status='DUPLICATE_RESOLVED' AND r.representative_fixture_id<>f.fixture_id)
"""

# Any fixture between two teams proves they are different teams.
_MET = """
SELECT k.left_id,k.right_id FROM unnest(%s::uuid[],%s::uuid[]) k(left_id,right_id)
WHERE EXISTS (SELECT 1 FROM football.product_fixtures f
              WHERE (f.home_team_id,f.away_team_id) IN ((k.left_id,k.right_id),
                                                       (k.right_id,k.left_id)))
"""

# Provider team IDs of each team; name-keyed archives are left out.
_KEYS = """keys AS MATERIALIZED (
    SELECT m.effective_team_id AS team,array_agg(DISTINCT m.provider_id) AS providers,
           array_agg(DISTINCT m.provider_id::text||':'||m.provider_team_id) AS ids
    FROM football.product_effective_team_mappings m
    JOIN football.providers p ON p.id=m.provider_id
    WHERE m.valid_to IS NULL AND p.code<>ALL(%(name_keyed)s::text[]) /*TEAMS*/
    GROUP BY 1
)"""
# Only the mappings of the compared teams and their opponents, plus every mapping an
# admitted correction or a team merge moves to another team.
_INVOLVED_KEYS = _KEYS.replace(
    "/*TEAMS*/",
    """AND (m.team_id IN (SELECT team FROM played UNION SELECT opponent FROM played)
         OR m.id IN (SELECT a.mapping_id FROM football.product_identity_admissions a
                     JOIN football.team_provider_mappings tm ON tm.id=a.mapping_id
                     WHERE a.entity_type='team' AND a.canonical_id<>tm.team_id)
         OR m.team_id IN (SELECT absorbed_team_id FROM football.product_team_merge_decisions))""",
)

# Each kickoff two teams both play in one competition, compared on side, final score
# and opponent: an opponent listed by one provider under another ID is another team.
# ``played`` holds (fixture, competition, kickoff, side, team, opponent, final score).
_COMPARE = """compared AS MATERIALIZED (
    SELECT least(a.team,b.team) AS x,greatest(a.team,b.team) AS y,a.kickoff_at,
           a.side=b.side AND a.home IS NOT NULL AND b.home IS NOT NULL
               AND (a.home,a.away)=(b.home,b.away) AS agree,
           -- AUTONOMOUS_DUPLICATE_PREREQUISITES_V1: provider errors on one match are
           -- not two clubs. A side swap against the same opponent with the mirrored
           -- score, and an awarded result against the score on the field, are neutral.
           (a.side<>b.side AND NOT (a.opponent=b.opponent AND a.home IS NOT NULL
               AND b.home IS NOT NULL AND (a.home,a.away)=(b.away,b.home)))
           OR (a.home IS NOT NULL AND b.home IS NOT NULL
               AND (a.home,a.away)<>(b.home,b.away) AND NOT (a.awarded OR b.awarded))
           OR (a.opponent<>b.opponent AND coalesce(
               ox.providers && oy.providers AND NOT ox.ids && oy.ids, false)) AS disagree
    FROM played a
    JOIN played b ON b.competition_id=a.competition_id AND b.kickoff_at=a.kickoff_at
     AND b.fixture_id<>a.fixture_id AND a.team<b.team AND b.team<>a.opponent
    LEFT JOIN keys ox ON ox.team=a.opponent
    LEFT JOIN keys oy ON oy.team=b.opponent
    /*PAIRS*/
)
SELECT c.x,c.y,
       coalesce(array_agg(DISTINCT c.kickoff_at) FILTER (WHERE c.agree AND NOT c.disagree),
                '{}'),
       count(DISTINCT c.kickoff_at) FILTER (WHERE c.disagree),
       coalesce(kx.providers && ky.providers AND NOT kx.ids && ky.ids, false)
FROM compared c LEFT JOIN keys kx ON kx.team=c.x LEFT JOIN keys ky ON ky.team=c.y
GROUP BY c.x,c.y,kx.providers,kx.ids,ky.providers,ky.ids
"""

_SCORES = """CASE WHEN f.status IN ('FINISHED','AWARDED') THEN f.home_score END AS home,
           CASE WHEN f.status IN ('FINISHED','AWARDED') THEN f.away_score END AS away,
           f.status='AWARDED' AS awarded"""

_NAMED_PAIRS = "WHERE (least(a.team,b.team),greatest(a.team,b.team)) IN (SELECT x,y FROM pairs)"

# Team evidence for named pairs, from every fixture either team ever played.
_PAIR_EVIDENCE = f"""
WITH pairs AS MATERIALIZED (
    SELECT DISTINCT least(x,y) AS x,greatest(x,y) AS y
    FROM unnest(%(left)s::uuid[],%(right)s::uuid[]) p(x,y) WHERE x<>y
), teams AS MATERIALIZED (SELECT x AS team FROM pairs UNION SELECT y FROM pairs),
played AS MATERIALIZED (
    SELECT f.fixture_id,f.competition_id,f.kickoff_at,'HOME' AS side,f.home_team_id AS team,
           f.away_team_id AS opponent,{_SCORES}
    FROM teams t JOIN football.product_fixtures f ON f.home_team_id=t.team
    UNION ALL
    SELECT f.fixture_id,f.competition_id,f.kickoff_at,'AWAY',f.away_team_id,f.home_team_id,
           {_SCORES}
    FROM teams t JOIN football.product_fixtures f ON f.away_team_id=t.team
), {_INVOLVED_KEYS}, {_COMPARE.replace("/*PAIRS*/", _NAMED_PAIRS)}"""

# Team pairs sharing any competition kickoff slot, over all history (the census).
_CANDIDATE_PAIRS = f"""
WITH slots AS MATERIALIZED (
    SELECT competition_id,kickoff_at FROM football.product_fixtures GROUP BY 1,2
    HAVING count(*)>1
), {_KEYS}, played AS MATERIALIZED (
    SELECT f.fixture_id,f.competition_id,f.kickoff_at,s.side,s.team,s.opponent,{_SCORES}
    FROM slots JOIN football.product_fixtures f USING (competition_id,kickoff_at)
    CROSS JOIN LATERAL (VALUES ('HOME',f.home_team_id,f.away_team_id),
                               ('AWAY',f.away_team_id,f.home_team_id)) s(side,team,opponent)
), {_COMPARE.replace("/*PAIRS*/", "")}"""


@dataclass(frozen=True, slots=True)
class Member:
    fixture_id: UUID
    competition_id: UUID
    competition: str
    kickoff_at: datetime
    home_team_id: UUID
    home: str
    away_team_id: UUID
    away: str
    status: str
    home_score: int | None
    away_score: int | None
    result_score_basis: str
    identity_status: str
    resolution_status: str | None
    resolution_version: str | None
    representative_fixture_id: UUID | None
    has_history: bool
    reversed: bool
    kickoff_precision: str
    providers: tuple[str, ...]
    round_name: str | None = None
    season_id: UUID | None = None
    anchor_competition_id: UUID | None = None
    anchor_rehomed: bool = False
    season_start: date | None = None
    season_end: date | None = None
    external_prediction_ids: tuple[UUID, ...] = ()
    has_forecasts: bool = False

    @property
    def holds_predictions(self) -> bool:
        """Published forecasts or qualified external predictions are bound to this copy."""
        return self.has_forecasts or bool(self.external_prediction_ids)


@dataclass(frozen=True, slots=True)
class TeamEvidence:
    """How two team IDs' schedules compare across every kickoff they both play."""

    agreeing: frozenset[datetime]
    contradictions: int
    different: bool


@dataclass(frozen=True, slots=True)
class Facts:
    """Database facts about the teams of the clusters being classified."""

    providers: dict[UUID, dict[str, bool]]
    elsewhere: dict[tuple[UUID, datetime], set[UUID]]
    met: set[frozenset[UUID]]
    teams: dict[frozenset[UUID], TeamEvidence] = field(default_factory=dict)


def corroborated(facts: Facts, left: UUID, right: UUID, kickoff: datetime) -> bool:
    """The two IDs share a schedule at enough other kickoffs and never contradict it."""
    pair = frozenset((left, right))
    evidence = facts.teams.get(pair)
    return (
        evidence is not None
        and not evidence.different
        and evidence.contradictions == 0
        and pair not in facts.met
        and len(evidence.agreeing - {kickoff}) >= MIN_CORROBORATING_KICKOFFS
    )


def side_link(facts: Facts, left: Member, right: Member, side: str) -> str:
    left_team, right_team = getattr(left, side + "_team_id"), getattr(right, side + "_team_id")
    if left_team == right_team:
        return IDENTICAL
    if corroborated(facts, left_team, right_team, left.kickoff_at):
        return CORROBORATED
    return SLOT_ONLY


def links(facts: Facts, left: Member, right: Member) -> tuple[str, str]:
    return side_link(facts, left, right, "home"), side_link(facts, left, right, "away")


def linked(pair: tuple[str, str]) -> bool:
    """Both sides matched, or one identical side carrying the other."""
    return SLOT_ONLY not in pair or IDENTICAL in pair


def markers(member: Member, side: str) -> frozenset[str]:
    """Women's, youth and reserve markers of a side's team, competition included."""
    return name_form(getattr(member, side)).markers | competition_markers(member.competition)


_DEVELOPMENT_MARKERS = frozenset({"RESERVE", "U21", "U23"})


def development_markers_compatible(
    left_markers: frozenset[str],
    right_markers: frozenset[str],
    comp_markers: frozenset[str] = frozenset(),
) -> bool:
    """In senior competitions, RESERVE (II/B/Jong) and U21/U23 labels name the same
    club's development squad across providers (e.g. 'PSV II' vs 'Jong PSV U21',
    'Atalanta II' vs 'Atalanta U23'). Never waive WOMEN, U15-U19, or senior vs reserve."""
    if left_markers == right_markers:
        return True
    if comp_markers:
        return False
    return (
        bool(left_markers)
        and bool(right_markers)
        and left_markers <= _DEVELOPMENT_MARKERS
        and right_markers <= _DEVELOPMENT_MARKERS
    )


def markers_disagree(members: Sequence[Member], facts: Facts, side: str) -> bool:
    """Women's, youth or reserve markers differ on ``side``, so the copies name
    different teams.

    RESERVE_ALIAS_V1: a reserve side is also listed under its own name with no marker
    (Celta Fortuna and Celta de Vigo II in Segunda Division, 6 December 2026). Only a
    reserve-marker difference is waived, and only when every two differing IDs on the
    side are the same team or share a corroborated schedule (``corroborated``: the same
    opponents at other kickoffs, never met, no contradiction), which a senior side and
    its reserve side, playing different matches, never do.
    """
    if len({markers(member, side) for member in members}) <= 1:
        return False
    differing = [
        (left, right)
        for left, right in combinations(members, 2)
        if markers(left, side) != markers(right, side)
    ]
    non_dev = [
        (left, right)
        for left, right in differing
        if not development_markers_compatible(
            markers(left, side),
            markers(right, side),
            competition_markers(left.competition) | competition_markers(right.competition),
        )
    ]
    if not non_dev:
        return False
    if any(markers(left, side) ^ markers(right, side) != {"RESERVE"} for left, right in non_dev):
        return True
    return not all(
        side_link(facts, left, right, side) in (IDENTICAL, CORROBORATED) for left, right in non_dev
    )


def round_number(value: str | None) -> str | None:
    """The trailing number of a round name: "Regular Season - 12" and "12" agree."""
    match = re.search(r"(\d+)\s*$", value or "")
    return match[1].lstrip("0") or "0" if match else None


def _round_conflict(members: Sequence[Member]) -> bool:
    labels = {member.round_name for member in members}
    # Keep the historical trailing-number veto for all labels.
    # A recognized structure adds vetoes and never provides a new path to eligibility.
    if len({round_number(label) for label in labels} - {None}) > 1:
        return True
    rounds = [normalize_round(label) for label in labels]
    return any(
        len({getattr(round_, field) for round_ in rounds} - {None}) > 1
        for field in ("stage", "knockout_stage", "round_number", "group", "zone", "leg")
    )


def scores_agree(left: Member, right: Member) -> bool:
    """A final score must match; a non-final score cannot exceed the final one."""
    scored = [m for m in (left, right) if m.home_score is not None and m.away_score is not None]
    finals = [m for m in scored if m.status in FINAL_STATUSES]
    if len({(m.home_score, m.away_score) for m in finals}) > 1:
        return False
    if len({m.result_score_basis for m in finals} - {"UNKNOWN"}) > 1:
        return False
    if not finals:
        return True
    final = finals[0]
    return all(
        m.home_score <= final.home_score and m.away_score <= final.away_score  # type: ignore[operator]
        for m in scored
    )


def classify(members: Sequence[Member], facts: Facts) -> dict[str, Any]:
    """Classify one cluster; the representative is chosen only when auto-eligible."""
    ordered = sorted(members, key=lambda member: str(member.fixture_id))
    result: dict[str, Any] = {
        "policy_version": RESOLUTION_VERSION,
        "fixtures": [str(member.fixture_id) for member in ordered],
        "representative_fixture_id": None,
        "reasons": [],
    }
    ids = {member.fixture_id for member in ordered}
    resolved = [
        member
        for member in ordered
        if member.resolution_status == "DUPLICATE_RESOLVED"
        and member.representative_fixture_id in ids
        and member.representative_fixture_id != member.fixture_id
    ]
    chosen = representative(ordered)
    if (
        resolved
        and len(resolved) == len(ordered) - 1
        and all(member.representative_fixture_id == chosen.fixture_id for member in resolved)
    ):
        result["classification"] = RESOLVED
        result["representative_fixture_id"] = str(chosen.fixture_id)
        return result
    result["round_structure_rule_version"] = RoundStructure.rule_version
    conflicts, reviews = _conflicts(ordered, facts), _reviews(ordered, facts)
    if conflicts:
        result["classification"], result["reasons"] = CONFLICT, conflicts + reviews
        return result
    if reviews:
        result["classification"], result["reasons"] = REVIEW_REQUIRED, reviews
        return result
    result["classification"] = AUTO_ELIGIBLE
    result["representative_fixture_id"] = str(chosen.fixture_id)
    return result


PRIMARY_AUTHORITY_PROVIDER = "soccerway"


def survivor_core_rank(member: Member, single_owned: bool) -> tuple[bool, bool, bool, bool]:
    """Core evidence rank that an earlier provisional decision must never downgrade."""
    return canonical_survivor_core_rank(
        final=member.status in FINAL_STATUSES,
        has_history=member.has_history,
        verified=member.identity_status == "VERIFIED",
        holds_predictions=member.holds_predictions,
        single_owned_predictions=single_owned,
    )


def survivor_rank(
    member: Member, single_owned: bool
) -> tuple[bool, bool, bool, bool, bool, bool, int, bool, str]:
    """Deterministic evidence-driven survivor ranking with Soccerway as primary authority."""
    return canonical_survivor_rank(
        final=member.status in FINAL_STATUSES,
        has_history=member.has_history,
        verified=member.identity_status == "VERIFIED",
        holds_predictions=member.holds_predictions,
        single_owned_predictions=single_owned,
        primary_authority=PRIMARY_AUTHORITY_PROVIDER in member.providers,
        provider_count=len(member.providers),
        has_round_name=bool(member.round_name),
        fixture_id=member.fixture_id,
    )


def recommendation_reasons(chosen: Member, members: Sequence[Member]) -> list[str]:
    """Explain why ``chosen`` is recommended over the other members of the cluster."""
    others = [member for member in members if member.fixture_id != chosen.fixture_id]
    if not others:
        return ["CANONICAL_STABILITY"]
    reasons: list[str] = []
    if chosen.status in FINAL_STATUSES and any(m.status not in FINAL_STATUSES for m in others):
        reasons.append("FINAL_RESULT")
    if chosen.has_history and any(not m.has_history for m in others):
        reasons.append("EXISTING_HISTORY")
    if chosen.identity_status == "VERIFIED" and any(
        m.identity_status != "VERIFIED" for m in others
    ):
        reasons.append("VERIFIED_IDENTITY")
    if chosen.holds_predictions and any(not m.holds_predictions for m in others):
        reasons.append("HOLDS_PREDICTIONS")
    if PRIMARY_AUTHORITY_PROVIDER in chosen.providers and any(
        PRIMARY_AUTHORITY_PROVIDER not in m.providers for m in others
    ):
        reasons.append("SOCCERWAY_AUTHORITY")
    if len(chosen.providers) > min(len(m.providers) for m in others):
        reasons.append("MORE_PROVIDER_MAPPINGS")
    if chosen.round_name and any(not m.round_name for m in others):
        reasons.append("COMPLETE_ROUND")
    if any(
        m.resolution_status == "DUPLICATE_RESOLVED"
        and m.representative_fixture_id == chosen.fixture_id
        for m in others
    ):
        reasons.append("EXISTING_CANONICAL_SURVIVOR")
    return reasons or ["CANONICAL_STABILITY"]


def representative(members: Sequence[Member]) -> Member:
    """Keep an accepted representative when still eligible and un-downgraded,
    otherwise choose by verified evidence, prediction ownership and Soccerway authority.

    Final results and available history take precedence so changing which copy
    serves cannot remove those facts. Prediction counts do not confer authority.
    """
    verified = [member for member in members if member.identity_status == "VERIFIED"] or list(
        members
    )
    single_owned = sum(1 for member in verified if member.holds_predictions) == 1
    best = min(verified, key=lambda member: survivor_rank(member, single_owned))
    eligible_by_id = {member.fixture_id: member for member in verified}
    for member in members:
        rep_id = member.representative_fixture_id
        if (
            member.resolution_status == "DUPLICATE_RESOLVED"
            and rep_id is not None
            and rep_id != member.fixture_id
            and rep_id in eligible_by_id
        ):
            existing = eligible_by_id[rep_id]
            if survivor_core_rank(existing, single_owned) <= survivor_core_rank(best, single_owned):
                return existing
    return best


def _side_teams(members: Sequence[Member], side: str) -> dict[UUID, list[Member]]:
    teams: dict[UUID, list[Member]] = defaultdict(list)
    for member in members:
        teams[getattr(member, side + "_team_id")].append(member)
    return teams


def _self_contradicting(
    providers: set[str], side: str, left: list[Member], right: list[Member]
) -> set[str]:
    """Providers listing the other side's same team in both fixtures at this kickoff."""
    other = "away" if side == "home" else "home"
    return {
        provider
        for provider in providers
        for a in left
        for b in right
        if provider in a.providers
        and provider in b.providers
        and getattr(a, other + "_team_id") == getattr(b, other + "_team_id")
    }


def _conflicts(members: Sequence[Member], facts: Facts) -> list[str]:
    reasons = _season_conflicts(members)
    for side in ("home", "away"):
        if markers_disagree(members, facts, side):
            reasons.append("TEAM_CATEGORY_MARKERS_DISAGREE")
        teams = _side_teams(members, side)
        for left, right in combinations(sorted(teams, key=str), 2):
            reasons.extend(
                _team_pair_conflicts(facts, side, (left, teams[left]), (right, teams[right]))
            )
    if any(not scores_agree(left, right) for left, right in combinations(members, 2)):
        reasons.append("SCORE_CONFLICT")
    if _round_conflict(members):
        reasons.append("ROUND_CONFLICT")
    cluster = {member.fixture_id for member in members}
    kickoff = members[0].kickoff_at
    teams_in_cluster = {m.home_team_id for m in members} | {m.away_team_id for m in members}
    if any(facts.elsewhere.get((team, kickoff), set()) - cluster for team in teams_in_cluster):
        reasons.append("DIFFERING_TEAM_PLAYS_ELSEWHERE_AT_KICKOFF")
    return sorted(set(reasons))


def _season_conflicts(members: Sequence[Member]) -> list[str]:
    """Seasons compare only within one anchor competition.

    A rehomed member's anchor keeps the redirected copy's season, which never equals a
    season of the root competition it is served in. Only an active rehoming move
    explains an anchor in another competition. Within one competition, providers keep
    separate season rows, so differing rows conflict only when one is dated and
    excludes the shared kickoff.
    """
    reasons = []
    if any(
        member.anchor_competition_id not in (None, member.competition_id)
        and not member.anchor_rehomed
        for member in members
    ):
        reasons.append("ANCHOR_COMPETITION_UNRESOLVED")
    seasons: dict[UUID, list[Member]] = defaultdict(list)
    for member in members:
        seasons[member.anchor_competition_id or member.competition_id].append(member)
    if any(
        len({member.season_id for member in group}) > 1
        and len({member.kickoff_at for member in group}) > 1
        and any(not _season_contains_kickoff(member) for member in group)
        for group in seasons.values()
    ):
        reasons.append("SEASON_CONFLICT")
    return reasons


def _season_contains_kickoff(member: Member) -> bool:
    """Each provider records its own season row; only a dated row can exclude a kickoff."""
    day = member.kickoff_at.astimezone(UTC).date()
    return (member.season_start is None or member.season_start <= day) and (
        member.season_end is None or day <= member.season_end
    )


def _team_pair_conflicts(
    facts: Facts, side: str, left: tuple[UUID, list[Member]], right: tuple[UUID, list[Member]]
) -> list[str]:
    reasons = []
    pair = frozenset((left[0], right[0]))
    if pair in facts.met:
        reasons.append("DIFFERING_TEAMS_HAVE_MET")
    evidence = facts.teams.get(pair)
    if evidence is not None and evidence.contradictions:
        reasons.append("DIFFERING_TEAMS_PLAY_APART")
    shared = {
        provider
        for provider in set(facts.providers.get(left[0], {}))
        & set(facts.providers.get(right[0], {}))
        if provider not in NAME_KEYED_PROVIDERS
    }
    if shared - _self_contradicting(shared, side, left[1], right[1]):
        reasons.append("ONE_PROVIDER_LISTS_BOTH_TEAMS")
    return reasons


def _reviews(members: Sequence[Member], facts: Facts) -> list[str]:
    return sorted(
        set(
            _state_reviews(members)
            + _link_reviews(members, facts)
            + _member_reviews(members, facts)
        )
    )


def _state_reviews(members: Sequence[Member]) -> list[str]:
    ids = {member.fixture_id for member in members}
    checks = {
        "TOO_MANY_MEMBERS": len(members) > MAX_MEMBERS,
        "DATE_ONLY_KICKOFF": any(m.kickoff_precision != "EXACT" for m in members),
        "PREVIOUSLY_REVERSED": any(m.reversed for m in members),
        "UNSETTLED_FIXTURE_STATUS": any(m.status in UNSETTLED_STATUSES for m in members),
        "EXISTING_QUARANTINE": any(m.resolution_status in QUARANTINES for m in members),
        "EXISTING_RESOLUTION": any(
            m.resolution_status == "DUPLICATE_RESOLVED" and m.representative_fixture_id not in ids
            for m in members
        ),
    }
    return [reason for reason, failed in checks.items() if failed]


def _link_reviews(members: Sequence[Member], facts: Facts) -> list[str]:
    """Pairwise links; a SLOT_ONLY side needs a trusted shared team and one VERIFIED end."""
    reasons = []
    for left, right in combinations(members, 2):
        pair = links(facts, left, right)
        if not linked(pair):
            reasons.append("MEMBERS_NOT_PAIRWISE_LINKED")
            continue
        if SLOT_ONLY not in pair:
            continue
        shared = "home" if pair[0] == IDENTICAL else "away"
        trusted = facts.providers.get(getattr(left, shared + "_team_id"), {})
        registered = set(left.providers) | set(right.providers)
        if not registered or any(not trusted.get(provider) for provider in registered):
            reasons.append(UNTRUSTED_SHARED_TEAM)
        if left.identity_status == right.identity_status == "VERIFIED":
            reasons.append("TEAM_MERGE_REQUIRED")
    return reasons


def _identical_copies(members: Sequence[Member], facts: Facts) -> bool:
    """Every pair holds the same effective team IDs on both sides."""
    return all(
        links(facts, left, right) == (IDENTICAL, IDENTICAL)
        for left, right in combinations(members, 2)
    )


def _member_reviews(members: Sequence[Member], facts: Facts) -> list[str]:
    # Identical copies of one provisional fixture need no verified member: nothing
    # about the teams is inferred, and the representative keeps its own status.
    verified = [member for member in members if member.identity_status == "VERIFIED"]
    if not verified and not _identical_copies(members, facts):
        return ["NO_VERIFIED_MEMBER"]
    chosen = representative(members)
    reasons = []
    others = [member for member in members if member is not chosen]
    # Earlier decisions that serve another member are never chained or overridden.
    if any(
        member.resolution_status not in {None, "UNIQUE", "DUPLICATE_RESOLVED"}
        or (
            member.resolution_status == "DUPLICATE_RESOLVED"
            and member.representative_fixture_id != chosen.fixture_id
        )
        for member in others
    ):
        reasons.append("MEMBER_HAS_ACTIVE_RESOLUTION")
    # Serving the representative must not hide the only final result.
    if chosen.status not in FINAL_STATUSES and any(
        member.status in FINAL_STATUSES for member in others
    ):
        reasons.append("REPRESENTATIVE_RESULT_NOT_FINAL")
    return reasons


def clusters(edges: Iterable[tuple[UUID, UUID]]) -> list[list[UUID]]:
    parent: dict[UUID, UUID] = {}

    def find(item: UUID) -> UUID:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for left, right in edges:
        parent[find(left)] = find(right)
    groups: dict[UUID, list[UUID]] = defaultdict(list)
    for item in list(parent):
        groups[find(item)].append(item)
    return sorted((sorted(group, key=str) for group in groups.values()), key=lambda g: str(g[0]))


def same_event_edges(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    candidates: set[frozenset[UUID]] | None = None,
) -> list[tuple[UUID, UUID]]:
    """Fixture pairs of one slot holding a same team, or two schedule-matched teams.

    ``candidates`` are the team pairs whose schedules agree; without them they are
    looked up for the teams in scope.
    """
    rows = connection.execute(
        _EDGES,
        {
            "fixtures": list(fixture_ids) if fixture_ids is not None else None,
            "start": start,
            "end": end,
        },
    ).fetchall()
    if candidates is None:
        candidates = schedule_matches(team_evidence(connection, _same_side_pairs(rows)))
    return slot_edges(rows, candidates)


def _same_side_pairs(rows: Iterable[Sequence[Any]]) -> list[tuple[UUID, UUID]]:
    """Team pairs of slot fixtures that might be one match with both teams split.

    Fixtures sharing a team are linked anyway. Two fixtures one provider lists, or
    with different final scores, are two matches and need no schedule lookup.
    """
    pairs = set()
    for _, slot in groupby(rows, key=lambda row: (row[0], row[1])):
        for left, right in combinations(list(slot), 2):
            if left[3] == right[3] or left[4] == right[4] or set(left[5]) & set(right[5]):
                continue
            if None not in (left[6], right[6]) and (left[6], left[7]) != (right[6], right[7]):
                continue
            pairs.add((left[3], right[3]))
            pairs.add((left[4], right[4]))
    return sorted(pairs, key=str)


def slot_edges(
    rows: Iterable[Sequence[Any]], candidates: Collection[frozenset[UUID]] = frozenset()
) -> list[tuple[UUID, UUID]]:
    """Pairs within one (competition, kickoff) slot holding a same team on a same side,
    or whose teams on both sides are schedule-matched ``candidates``.

    Rows start (competition, kickoff, fixture, home, away) and are ordered by slot.
    """
    edges = []
    for _, slot in groupby(rows, key=lambda row: (row[0], row[1])):
        for left, right in combinations(list(slot), 2):
            if (
                left[3] == right[3]
                or left[4] == right[4]
                or (
                    frozenset((left[3], right[3])) in candidates
                    and frozenset((left[4], right[4])) in candidates
                )
            ):
                edges.append((left[2], right[2]))
    return edges


def schedule_matches(teams: dict[frozenset[UUID], TeamEvidence]) -> set[frozenset[UUID]]:
    """Team pairs agreeing at more kickoffs than corroboration needs, never contradicted."""
    return {
        pair
        for pair, evidence in teams.items()
        if not evidence.different
        and not evidence.contradictions
        and len(evidence.agreeing) > MIN_CORROBORATING_KICKOFFS
    }


def team_evidence(
    connection: Connection[Any], pairs: Sequence[tuple[UUID, UUID]] | None
) -> dict[frozenset[UUID], TeamEvidence]:
    """Schedule comparison for the named team pairs, or with ``None`` for every pair
    that shares a competition kickoff slot (the full-history census)."""
    if pairs is not None and not pairs:
        return {}
    name_keyed = sorted(NAME_KEYED_PROVIDERS)
    if pairs is None:
        rows = connection.execute(_CANDIDATE_PAIRS, {"name_keyed": name_keyed})
    else:
        rows = connection.execute(
            _PAIR_EVIDENCE,
            {
                "left": [pair[0] for pair in pairs],
                "right": [pair[1] for pair in pairs],
                "name_keyed": name_keyed,
            },
        )
    return {
        frozenset((x, y)): TeamEvidence(frozenset(agreeing), int(contradictions), bool(different))
        for x, y, agreeing, contradictions, different in rows
    }


def _facts(connection: Connection[Any], groups: Sequence[Sequence[Member]]) -> Facts:
    teams = {member.home_team_id for group in groups for member in group} | {
        member.away_team_id for group in groups for member in group
    }
    providers: dict[UUID, dict[str, bool]] = defaultdict(dict)
    for team, provider, trusted in connection.execute(_TEAM_PROVIDERS, {"teams": list(teams)}):
        providers[team][provider] = bool(trusted)
    keys: set[tuple[UUID, datetime]] = set()
    pairs: set[tuple[UUID, UUID]] = set()
    for group in groups:
        for member in group:
            keys.update(
                ((member.home_team_id, member.kickoff_at), (member.away_team_id, member.kickoff_at))
            )
        for side in ("home", "away"):
            ids = sorted({getattr(member, side + "_team_id") for member in group}, key=str)
            pairs.update(combinations(ids, 2))
    elsewhere: dict[tuple[UUID, datetime], set[UUID]] = defaultdict(set)
    if keys:
        ordered = sorted(keys, key=str)
        for team, kickoff, fixture in connection.execute(
            _ELSEWHERE, ([key[0] for key in ordered], [key[1] for key in ordered])
        ):
            elsewhere[(team, kickoff)].add(fixture)
    ordered_pairs = sorted(pairs, key=str)
    met = (
        {
            frozenset(row)
            for row in connection.execute(
                _MET, ([pair[0] for pair in ordered_pairs], [pair[1] for pair in ordered_pairs])
            )
        }
        if pairs
        else set()
    )
    return Facts(dict(providers), dict(elsewhere), met, team_evidence(connection, ordered_pairs))


def classify_clusters(
    connection: Connection[Any], groups: Sequence[Sequence[UUID]]
) -> Iterator[tuple[dict[str, Any], list[Member]]]:
    fixtures = [fixture for group in groups for fixture in group]
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_MEMBERS, (list(POLICY_VERSIONS), fixtures)).fetchall()
    by_id = {
        row["fixture_id"]: Member(
            **{
                **row,
                "providers": tuple(row["providers"]),
                "external_prediction_ids": tuple(row["external_prediction_ids"]),
            }
        )
        for row in rows
    }
    members = [[by_id[fixture] for fixture in group if fixture in by_id] for group in groups]
    facts = _facts(connection, members)
    decisions = [
        (_with_links(classify(group, facts), group, facts), group)
        for group in members
        if len(group) > 1
    ]
    occurrences = _final_occurrences(connection, decisions, facts)
    for decision, group in decisions:
        if proof := occurrences.get(frozenset(member.fixture_id for member in group)):
            decision.update(
                classification=AUTO_ELIGIBLE,
                representative_fixture_id=proof["representative_fixture_id"],
                reasons=[],
                occurrence_evidence=proof,
            )
        yield decision, group


def _final_candidate(decision: dict[str, Any], group: list[Member]) -> tuple[Member, Member] | None:
    if (
        decision["classification"] != REVIEW_REQUIRED
        or decision["reasons"] != [UNTRUSTED_SHARED_TEAM]
        or len(group) != 2
    ):
        return None
    chosen = representative(group)
    member = next(item for item in group if item != chosen)
    if (
        member.identity_status != "PROVISIONAL"
        or member.resolution_status not in {None, "UNIQUE"}
        or chosen.status != "FINISHED"
        or chosen.result_score_basis != "REGULATION_90"
        or chosen.resolution_status not in {None, "UNIQUE"}
    ):
        return None
    return chosen, member


def _final_occurrences(
    connection: Connection[Any],
    decisions: Sequence[tuple[dict[str, Any], list[Member]]],
    facts: Facts,
) -> dict[frozenset[UUID], dict[str, Any]]:
    candidates = [
        pair for decision, group in decisions if (pair := _final_candidate(decision, group))
    ]
    if not candidates:
        return {}
    fixtures = sorted({item.fixture_id for pair in candidates for item in pair}, key=str)
    observations: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    with connection.cursor(row_factory=dict_row) as cursor:
        for row in cursor.execute(_OCCURRENCE_FINALS, (fixtures,)):
            observations[row["fixture_id"]].append(row)
    history = {
        fixture: (provider, snapshot)
        for fixture, provider, snapshot in connection.execute(
            _OCCURRENCE_HISTORY, ([chosen.fixture_id for chosen, _ in candidates],)
        )
    }
    confirmed = {}
    for chosen, member in candidates:
        fixture_pair = frozenset((chosen.fixture_id, member.fixture_id))
        rows = observations[chosen.fixture_id] + observations[member.fixture_id]
        if proof := _occurrence_proof(chosen, member, rows, history.get(chosen.fixture_id), facts):
            confirmed[fixture_pair] = proof
    return confirmed


def _occurrence_proof(
    chosen: Member,
    member: Member,
    rows: list[dict[str, Any]],
    history: tuple[str, UUID] | None,
    facts: Facts,
) -> dict[str, Any] | None:
    if history is None or len(rows) != 2:
        return None
    # Exactly one retained final per member. Multiple observations at different
    # native IDs, different names or contradictory results keep the case open.
    by_fixture = {row["fixture_id"]: row for row in rows}
    primary, secondary = by_fixture.get(chosen.fixture_id), by_fixture.get(member.fixture_id)
    if primary is None or secondary is None:
        return None
    shared_team = (
        chosen.home_team_id
        if chosen.home_team_id == member.home_team_id
        else (chosen.away_team_id if chosen.away_team_id == member.away_team_id else None)
    )
    if (
        primary["provider"] != history[0]
        or primary["season_id"] is None
        or primary["season_id"] != secondary["season_id"]
        or not independent_providers(primary["provider"], secondary["provider"])
        or secondary["provider"] in NAME_KEYED_PROVIDERS
        or shared_team is None
        or not facts.providers.get(shared_team, {}).get(primary["provider"])
        or not all(_matches_occurrence_final(row, chosen) for row in rows)
        or (fold(member.home), fold(member.away)) != (fold(chosen.home), fold(chosen.away))
    ):
        return None
    fields = (
        "mapping_id",
        "provider",
        "provider_match_id",
        "observation_id",
        "source_snapshot_id",
        "semantic_sha256",
    )
    return {
        "representative_fixture_id": str(chosen.fixture_id),
        "qualified_history_snapshot_id": str(history[1]),
        "source_finals": [{key: str(row[key]) for key in fields} for row in (primary, secondary)],
    }


def _matches_occurrence_final(row: dict[str, Any], target: Member) -> bool:
    home, away = fold(target.home), fold(target.away)
    return (
        bool(home and away)
        and home != away
        and row["qualified"]
        and row["canonical_status"] == "FINISHED"
        and row["result_score_basis"] == "REGULATION_90"
        and (row["home_score"], row["away_score"]) == (target.home_score, target.away_score)
        and all(row[key] for key in ("provider_home_team_name", "provider_away_team_name"))
        and (fold(row["provider_home_team_name"]), fold(row["provider_away_team_name"]))
        == (home, away)
    )


def _with_links(
    decision: dict[str, Any], members: Sequence[Member], facts: Facts
) -> dict[str, Any]:
    """Record, for each member pair, how each side matched and the schedule evidence."""
    proof = []
    for left, right in combinations(sorted(members, key=lambda m: str(m.fixture_id)), 2):
        home, away = links(facts, left, right)
        entry: dict[str, Any] = {
            "fixtures": [str(left.fixture_id), str(right.fixture_id)],
            "home": home,
            "away": away,
        }
        for side, link in (("home", home), ("away", away)):
            if link != IDENTICAL:
                pair = frozenset(
                    (getattr(left, side + "_team_id"), getattr(right, side + "_team_id"))
                )
                evidence = facts.teams.get(pair)
                entry[side + "_evidence"] = (
                    None
                    if evidence is None
                    else {
                        "agreeing_kickoffs": len(evidence.agreeing - {left.kickoff_at}),
                        "contradictions": evidence.contradictions,
                        "different_provider_ids": evidence.different,
                    }
                )
        proof.append(entry)
    return {**decision, "links": proof}


def _evidence(decision: dict[str, Any], members: Sequence[Member]) -> dict[str, Any]:
    return {
        "policy_version": RESOLUTION_VERSION,
        "representative_fixture_id": decision["representative_fixture_id"],
        "competition_id": str(members[0].competition_id),
        "kickoff_at": members[0].kickoff_at.isoformat(),
        "links": decision["links"],
        "round_structure_rule_version": RoundStructure.rule_version,
        "members": member_records(members),
        **(
            {"occurrence_evidence": decision["occurrence_evidence"]}
            if "occurrence_evidence" in decision
            else {}
        ),
    }


def member_records(members: Sequence[Member]) -> list[dict[str, Any]]:
    return [
        {
            "fixture_id": str(member.fixture_id),
            "identity_status": member.identity_status,
            "providers": list(member.providers),
            "external_prediction_ids": [str(value) for value in member.external_prediction_ids],
            "season_id": str(member.season_id) if member.season_id else None,
            "anchor_competition_id": (
                str(member.anchor_competition_id) if member.anchor_competition_id else None
            ),
            "anchor_rehomed": member.anchor_rehomed,
            "home_team_id": str(member.home_team_id),
            "home": member.home,
            "away_team_id": str(member.away_team_id),
            "away": member.away,
            "status": member.status,
            "round": member.round_name,
            "score": (
                None if member.home_score is None else [member.home_score, member.away_score]
            ),
            "superseded": (
                {"status": member.resolution_status, "version": member.resolution_version}
                if member.resolution_status == "UNIQUE"
                else None
            ),
        }
        for member in members
    ]


def _write(connection: Connection[Any], decision: dict[str, Any], members: list[Member]) -> int:
    evidence = _evidence(decision, members)
    representative_id = UUID(decision["representative_fixture_id"])
    written = 0
    for member in members:
        if member.fixture_id == representative_id or (
            member.resolution_status == "DUPLICATE_RESOLVED"
            and member.representative_fixture_id == representative_id
        ):
            continue
        # A UNIQUE row said the member was its own real match; this decision replaces it.
        connection.execute(
            """UPDATE football.fixture_identity_resolutions SET active=false
               WHERE member_fixture_id=%s AND active AND resolution_status='UNIQUE'""",
            (member.fixture_id,),
        )
        row = connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,active,created_at)
               SELECT %s,%s,%s,'DUPLICATE_RESOLVED',%s,%s,%s,%s,%s,true,%s
               WHERE NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions
                                 WHERE member_fixture_id=%s AND active)
               ON CONFLICT DO NOTHING RETURNING 1""",
            (
                representative_id,
                member.fixture_id,
                representative_id,
                member.competition_id,
                "Independent regulation finals corroborate the same fixture"
                if "occurrence_evidence" in decision
                else RESOLUTION_REASON,
                Jsonb(evidence),
                sha256_json(evidence),
                RESOLUTION_VERSION,
                datetime.now(UTC),
                member.fixture_id,
            ),
        ).fetchone()
        written += row is not None
    return written


def resolve_official_scheduled_duplicate(
    connection: Connection[Any],
    member_id: UUID,
    *,
    kickoff: datetime,
    names: tuple[str, str],
    score: tuple[int, int],
    authority: dict[str, Any],
) -> int:
    """Resolve a scheduled member confirmed by an admitted organizer occurrence.

    The caller holds both identity locks and has verified the organizer record
    and the member's independent exact schedule binding. This writes only an
    occurrence resolution. Teams, native bindings and historical facts keep
    their original records.
    """
    groups = clusters(same_event_edges(connection, fixture_ids=[member_id]))
    for decision, group in classify_clusters(connection, groups):
        if decision["reasons"] != ["TEAM_MERGE_REQUIRED"] or len(group) != 2:
            continue
        chosen = representative(group)
        if chosen.fixture_id == member_id:
            continue
        member = next(item for item in group if item.fixture_id == member_id)
        proof = _official_scheduled_proof(
            connection, member, chosen, kickoff, names, score, authority
        )
        if proof is None:
            continue
        decision.update(representative_fixture_id=str(chosen.fixture_id), occurrence_evidence=proof)
        return _write(connection, decision, group)
    return 0


def _official_scheduled_proof(
    connection: Connection[Any],
    member: Member,
    chosen: Member,
    kickoff: datetime,
    names: tuple[str, str],
    score: tuple[int, int],
    authority: dict[str, Any],
) -> dict[str, Any] | None:
    if (
        member.status != "SCHEDULED"
        or member.has_history
        or (member.home_score, member.away_score) != (None, None)
        or chosen.status != "FINISHED"
        or chosen.result_score_basis != "REGULATION_90"
        or (chosen.home_score, chosen.away_score) != score
        or member.kickoff_at != kickoff
        or chosen.kickoff_at != kickoff
        or not all(
            match_name(name_form(observed), name_form(canonical)) == "EXACT"
            for row in (member, chosen)
            for observed, canonical in zip(names, (row.home, row.away), strict=True)
        )
    ):
        return None
    history = connection.execute(_OCCURRENCE_HISTORY, ([chosen.fixture_id],)).fetchone()
    if history is None or not independent_providers(
        history[1], authority["corroborating_provider"]
    ):
        return None
    compatible = connection.execute(
        """SELECT 1 FROM football.matches member
           JOIN football.matches representative USING (competition_id, season_id)
           WHERE member.id=%s AND representative.id=%s
             AND NOT EXISTS (
                SELECT 1 FROM football.product_result_quarantines q
                WHERE q.fixture_id=member.id AND q.released_at IS NULL)
             AND NOT EXISTS (
                SELECT 1 FROM football.product_result_review_status s
                WHERE s.fixture_id=member.id AND (s.decision_action IS NOT NULL OR EXISTS (
                    SELECT 1 FROM football.product_result_review_revisions r
                    WHERE r.case_id=s.case_id AND r.origin='REGISTERED'
                      AND (r.submitted_by<>'agent:official-results'
                           OR r.evidence->>'conflict'<>'IDENTITY_UNVERIFIED'))))
        """,
        (member.fixture_id, chosen.fixture_id),
    ).fetchone()
    if compatible is None:
        return None
    return {
        "representative_fixture_id": str(chosen.fixture_id),
        "qualified_history_snapshot_id": str(history[2]),
        "qualified_history_provider": history[1],
        "official_occurrence": authority,
    }


def resolve_same_event_fixtures(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> int:
    """Resolve the auto-eligible clusters in scope; the caller holds both identity locks.

    Returns the number of member rows written. Classification is repeated under the
    caller's locks, so concurrent mapping changes cannot slip between check and write.
    """
    groups = clusters(same_event_edges(connection, fixture_ids=fixture_ids, start=start, end=end))
    if fixture_ids is not None:
        scoped = set(fixture_ids)
        groups = [group for group in groups if scoped.intersection(group)]
    if not groups:
        return 0
    written = 0
    for decision, members in classify_clusters(connection, groups):
        if decision["classification"] == AUTO_ELIGIBLE:
            written += _write(connection, decision, members)
    return written


def resolve_new_fixtures(connection: Connection[Any], fixture_ids: Iterable[UUID]) -> int:
    """Resolve the slots of fixtures just stored, inside the storing transaction.

    A provider's fixture and the decision about the real match it duplicates commit
    together, so no other reader sees the duplicate served.
    """
    scoped = sorted(set(fixture_ids), key=str)
    if not scoped:
        return 0
    acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
    return retry_deadlocks(
        connection, lambda: resolve_same_event_fixtures(connection, fixture_ids=scoped)
    )


def retry_deadlocks[T](connection: Connection[Any], work: Callable[[], T]) -> T:
    """Run ``work`` in its own transaction or savepoint, again when it is a deadlock victim.

    Only the aborted attempt rolls back; locks taken before the call are kept. The last
    attempt's error is raised.
    """
    for attempt in range(1, DEADLOCK_ATTEMPTS + 1):
        try:
            with connection.transaction():
                return work()
        except DeadlockDetected:
            if attempt == DEADLOCK_ATTEMPTS:
                raise
            time.sleep(0.1 * 2**attempt)
    raise AssertionError("unreachable")


# How the Resolution Center names each classification of a fixture's same-match cluster.
REVIEW_STATUSES = {
    AUTO_ELIGIBLE: "AUTO_ELIGIBLE",
    REVIEW_REQUIRED: "NEEDS_EVIDENCE",
    CONFLICT: "CONFLICT",
}


def same_event_case(connection: Connection[Any], fixture_id: UUID) -> dict[str, Any] | None:
    """The same-match cluster holding a fixture, as the Resolution Center shows it."""
    groups = clusters(same_event_edges(connection, fixture_ids=[fixture_id]))
    for decision, members in classify_clusters(connection, groups):
        if str(fixture_id) not in decision["fixtures"]:
            continue
        status = REVIEW_STATUSES.get(decision["classification"])
        if status is None:
            automatic = any(member.resolution_version in POLICY_VERSIONS for member in members)
            status = "AUTO_RESOLVED" if automatic else "RESOLVED"
        return {
            "status": status,
            "policy_version": RESOLUTION_VERSION,
            "representative_fixture_id": decision["representative_fixture_id"],
            "reasons": decision["reasons"],
            **(
                {
                    "round_structure_rule_version": decision["round_structure_rule_version"],
                }
                if "round_structure_rule_version" in decision
                else {}
            ),
            "links": decision["links"],
            "members": member_records(members),
            "reversal": "python -m football.product.cli fixture-same-event --output <report>"
            " --reverse <file of member fixture IDs>",
        }
    return None


def sync_window(now: datetime) -> tuple[datetime, datetime]:
    return now - SYNC_WINDOW_BEFORE, now + SYNC_WINDOW_AFTER


# -- Backfill and census -------------------------------------------------------------------


def census(
    connection: Connection[Any],
    output: TextIO,
    *,
    start: datetime | None,
    end: datetime | None,
    apply: bool,
    batch_size: int,
) -> dict[str, Any]:
    """Classify every cluster in range; with ``apply``, resolve auto-eligible ones in batches.

    Each batch is its own transaction under the identity locks and is classified again
    there, so an interrupted run resumes by running again: resolved members leave the
    candidate pairs and are not written twice.
    """
    with connection.transaction():
        candidates = schedule_matches(team_evidence(connection, None))
        groups = clusters(same_event_edges(connection, start=start, end=end, candidates=candidates))
    counts: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    sizes: Counter[int] = Counter()
    written = 0
    for page in batched(groups, batch_size, strict=False):

        def classify_page(page: Sequence[Sequence[UUID]] = page) -> tuple[list[Any], int]:
            if apply:
                acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
            decided, rows = [], 0
            for decision, members in classify_clusters(connection, page):
                if apply and decision["classification"] == AUTO_ELIGIBLE:
                    rows += _write(connection, decision, members)
                    decision["applied"] = True
                decided.append((decision, members))
            return decided, rows

        # A deadlock victim batch rolls back whole and is classified again.
        decided, rows = retry_deadlocks(connection, classify_page)
        written += rows
        for decision, members in decided:
            counts[decision["classification"]] += 1
            reasons.update(decision["reasons"])
            sizes[len(members)] += 1
            providers["/".join(sorted({p for m in members for p in m.providers}))] += 1
            record = {**decision, "members": member_records(members)}
            print(json.dumps(record, default=str, sort_keys=True), file=output)
    summary = {
        "kind": "summary",
        "policy_version": RESOLUTION_VERSION,
        "round_structure_rule_version": RoundStructure.rule_version,
        "mode": "APPLY" if apply else "DRY_RUN",
        "clusters": len(groups),
        "classifications": dict(counts),
        "reasons": dict(reasons),
        "cluster_sizes": {str(size): count for size, count in sorted(sizes.items())},
        "providers": dict(providers.most_common(20)),
        "member_rows_written": written,
        "range": [start.isoformat() if start else None, end.isoformat() if end else None],
    }
    print(json.dumps(summary, sort_keys=True), file=output)
    return summary


def reverse(connection: Connection[Any], fixture_ids: Sequence[UUID]) -> int:
    """Deactivate this policy's rows for the named members (at most 500 per call).

    A UNIQUE row a V2 decision superseded becomes active again.
    """
    if not 1 <= len(fixture_ids) <= 500:
        raise ValueError("reversal names 1 to 500 member fixtures")
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        reversed_members = [
            row[0]
            for row in connection.execute(
                """UPDATE football.fixture_identity_resolutions SET active=false
                   WHERE active AND resolution_version=ANY(%s)
                     AND member_fixture_id=ANY(%s::uuid[])
                   RETURNING member_fixture_id""",
                (list(POLICY_VERSIONS), list(fixture_ids)),
            )
        ]
        connection.execute(
            """UPDATE football.fixture_identity_resolutions r SET active=true
               FROM (SELECT DISTINCT ON (member_fixture_id) member_fixture_id,
                            canonical_real_fixture_id,resolution_version
                     FROM football.fixture_identity_resolutions
                     WHERE member_fixture_id=ANY(%s::uuid[]) AND NOT active
                       AND resolution_status='UNIQUE'
                     ORDER BY member_fixture_id,created_at DESC) latest
               WHERE (r.member_fixture_id,r.canonical_real_fixture_id,r.resolution_version)=
                     (latest.member_fixture_id,latest.canonical_real_fixture_id,
                      latest.resolution_version)
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions a
                                 WHERE a.member_fixture_id=r.member_fixture_id AND a.active)""",
            (reversed_members,),
        )
        return len(reversed_members)


def add_same_event_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", type=Path, required=True, help="JSON lines report to write")
    parser.add_argument("--start", type=datetime.fromisoformat, help="first kickoff (inclusive)")
    parser.add_argument("--end", type=datetime.fromisoformat, help="last kickoff (exclusive)")
    parser.add_argument("--apply", action="store_true", help="resolve AUTO_ELIGIBLE clusters")
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument(
        "--reverse",
        type=Path,
        help="file of member fixture UUIDs whose same-event rows to deactivate",
    )


def run_same_event(args: argparse.Namespace) -> int:
    if not 1 <= args.batch_size <= 500:
        raise ValueError("--batch-size must be between 1 and 500")
    with psycopg.connect(args.database_url) as connection:
        if args.reverse:
            members = [UUID(item) for item in args.reverse.read_text().split()]
            print(json.dumps({"deactivated": reverse(connection, members)}))
            return 0
        if not args.apply:
            connection.read_only = True
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            summary = census(
                connection,
                output,
                start=args.start,
                end=args.end,
                apply=args.apply,
                batch_size=args.batch_size,
            )
    print(json.dumps(summary, sort_keys=True))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    add_same_event_arguments(parser)
    return run_same_event(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
