"""Read the fixture catalogue for the external contextual matching policy.

Only team, competition, kickoff and identity-resolution facts are read. Status and
scores are never selected, so the association cannot depend on the outcome.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID

from psycopg import Cursor
from psycopg.rows import tuple_row

from football.identity.names import normalize_team_name
from football.identity.resolver import IdentityResolver
from football.product.domain import sha256_json
from football.product.external_match_context import country_key
from football.product.external_prediction_matching import (
    POLICY_VERSION,
    CandidateFixture,
    CompetitionAliasEntry,
    Decision,
    ScheduleChange,
    SourcePrediction,
    TeamAliasEntry,
    TeamIndex,
    decide,
    search_window,
)

# One reviewed alias with its scope, read at the surviving competition and team records.
TEAM_ALIAS_ENTRY = """jsonb_build_object(
    'name', a.alias_name, 'provider_code', a.provider_code, 'alias_kind', a.alias_kind,
    'provenance', a.provenance, 'confidence', a.confidence,
    'valid_from', a.valid_from, 'valid_to', a.valid_to,
    'scope', a.scope, 'country', a.country, 'team_category', a.team_category,
    'competition_id', football.product_competition_root(a.competition_id),
    'club', (SELECT jsonb_agg(DISTINCT football.product_team_merge_at(
                 club.team_id, statement_timestamp()))
             FROM unnest(a.same_club_team_ids || a.team_id) club(team_id))
)"""

# Governed decisions that two records are one match: their member stands for its
# representative. The other kinds (a reschedule, a reassigned provider mapping, a season
# calendar) can move the match weeks away, so they never vouch for the source's date.
_SAME_MATCH = """(r.resolution_version LIKE 'OwnerFixtureDuplicateV1:%%'
           OR r.resolution_version LIKE 'FixtureCrossKickoffV1:%%'
           OR r.resolution_version LIKE 'reviewed-fixture:%%'
           OR r.resolution_version LIKE 'operator-review%%'
           OR r.resolution_version LIKE 'team-merge:%%'
           OR r.resolution_version IN ('ProductFixtureSameDayV1',
                                       'ProductFixtureSameEventV1',
                                       'ProductFixtureSameEventV2',
                                       'ProductFixtureSameEventV3'))"""

CANDIDATE_FIXTURES = """
WITH selected AS (
    SELECT fixture_id FROM football.product_fixtures
    WHERE kickoff_at>=%(start)s AND kickoff_at<%(end)s
    UNION SELECT canonical_fixture_id FROM football.product_provider_fixture_observations
    WHERE canonical_fixture_id IS NOT NULL AND kickoff_at>=%(start)s AND kickoff_at<%(end)s
), candidates AS (
    SELECT fixture_id FROM selected
    UNION
    SELECT representative.fixture_id FROM selected
    CROSS JOIN LATERAL (
        SELECT football.external_fixture_representative(selected.fixture_id) AS fixture_id
    ) representative
    WHERE representative.fixture_id IS NOT NULL
    UNION
    SELECT r.representative_fixture_id AS fixture_id
    FROM selected
    JOIN football.fixture_identity_resolutions r
      ON r.member_fixture_id=selected.fixture_id AND r.active
    WHERE r.resolution_status='DUPLICATE_RESOLVED'
      AND r.representative_fixture_id<>selected.fixture_id
      AND {SAME_MATCH}
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions other
          WHERE other.member_fixture_id=r.representative_fixture_id AND other.active
            AND (other.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                 OR other.representative_fixture_id<>other.member_fixture_id)
      )
), fixtures AS MATERIALIZED (
    SELECT f.*,football.product_competition_root(f.competition_id) AS competition_root,
           coalesce(
               football.external_fixture_representative(f.fixture_id),
               (SELECT r.representative_fixture_id
                FROM football.fixture_identity_resolutions r
                WHERE r.member_fixture_id=f.fixture_id AND r.active
                  AND r.resolution_status='DUPLICATE_RESOLVED'
                  AND r.representative_fixture_id<>f.fixture_id
                  AND {SAME_MATCH}
                  AND NOT EXISTS (
                      SELECT 1 FROM football.fixture_identity_resolutions other
                      WHERE other.member_fixture_id=r.representative_fixture_id AND other.active
                        AND (other.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                             OR other.representative_fixture_id<>other.member_fixture_id)
                  )
                LIMIT 1)
           ) AS representative_id
    FROM candidates JOIN football.product_effective_fixtures f USING (fixture_id)
), superseded AS (
    -- A closed binding can leave its provisional schedule row behind. Require
    -- every retained observation to agree with a later, currently accepted native.
    SELECT f.fixture_id
    FROM fixtures f
    JOIN football.matches member ON member.id=f.fixture_id
    WHERE f.identity_status='PROVISIONAL' AND f.status='SCHEDULED'
      AND f.representative_id IS NULL
      AND NOT EXISTS (
          SELECT 1 FROM football.match_provider_mappings active
          WHERE active.match_id=f.fixture_id AND active.valid_to IS NULL
      )
      AND (
          SELECT bool_and(EXISTS (
              SELECT 1
              FROM football.providers p
              JOIN football.source_snapshots prior ON prior.id=old.source_snapshot_id
                AND prior.provider_id=p.id AND prior.status='validated'
                AND prior.acquired_at<=statement_timestamp()
              JOIN football.match_provider_mappings closed ON closed.match_id=f.fixture_id
                AND closed.provider_id=p.id AND closed.provider_match_id=old.provider_match_id
                AND closed.mapping_confidence=1 AND closed.valid_to<=statement_timestamp()
              JOIN football.native_identity_states native ON native.provider_code=p.code
                AND native.provider_match_id=old.provider_match_id AND native.state='ACCEPTED'
                AND native.observed_at<=statement_timestamp()
              JOIN fixtures target ON target.fixture_id=native.candidate_fixture_id
                AND target.identity_status='VERIFIED' AND target.representative_id IS NULL
                AND target.fixture_id<>f.fixture_id AND target.kickoff_at<>f.kickoff_at
                AND target.competition_root=f.competition_root
              JOIN football.matches surviving ON surviving.id=target.fixture_id
                AND football.product_season_root(surviving.season_id)
                    =football.product_season_root(member.season_id)
              JOIN football.match_provider_mappings active ON active.match_id=target.fixture_id
                AND active.provider_id=p.id AND active.provider_match_id=old.provider_match_id
                AND active.mapping_confidence=1 AND active.valid_to IS NULL
              JOIN football.product_provider_fixture_observations obs
                ON obs.canonical_fixture_id=target.fixture_id
                AND obs.provider_code=old.provider_code
                AND obs.provider_match_id=old.provider_match_id
                AND obs.kickoff_at=target.kickoff_at AND obs.observed_at>old.observed_at
                AND obs.observed_at<=statement_timestamp()
                AND obs.provider_competition_id=old.provider_competition_id
                AND obs.provider_home_team_id=old.provider_home_team_id
                AND obs.provider_away_team_id=old.provider_away_team_id
              JOIN football.source_snapshots snapshot ON snapshot.id=obs.source_snapshot_id
                AND snapshot.provider_id=p.id AND snapshot.status='validated'
                AND snapshot.acquired_at<=statement_timestamp() AND snapshot.id<>prior.id
              WHERE p.code=old.provider_code AND old.kickoff_at=f.kickoff_at
                AND NOT EXISTS (
                    SELECT 1 FROM football.fixture_identity_resolutions r
                    WHERE r.member_fixture_id=target.fixture_id AND r.active
                      AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                           OR r.representative_fixture_id<>r.member_fixture_id)
                )
          ))
          FROM football.product_provider_fixture_observations old
          WHERE old.canonical_fixture_id=f.fixture_id
      ) IS TRUE
), competition_aliases AS (
    SELECT football.product_competition_root(a.competition_id) AS competition_root,
           jsonb_agg(jsonb_build_object(
               'name', a.normalized_name, 'provider_code', a.provider_code,
               'provenance', a.alias_kind || ':' || a.provenance
           ) ORDER BY a.normalized_name, coalesce(a.provider_code, '')) AS entries
    FROM football.canonical_competition_aliases a
    WHERE a.active
    GROUP BY 1
), earlier AS (
    SELECT o.canonical_fixture_id AS fixture_id,
        array_agg(DISTINCT o.kickoff_at ORDER BY o.kickoff_at) AS kickoffs
    FROM football.product_provider_fixture_observations o
    JOIN fixtures f ON f.fixture_id=o.canonical_fixture_id
    WHERE o.kickoff_at<>f.kickoff_at GROUP BY o.canonical_fixture_id
), schedule_changes AS (
    SELECT old.canonical_fixture_id AS fixture_id, jsonb_agg(
        jsonb_build_array(old.kickoff_at,old.provider_code,old.provider_match_id,
                          old.source_snapshot_id,current.source_snapshot_id,
                          native.effective_decision_id)
        ORDER BY old.kickoff_at,old.provider_code,old.provider_match_id,
                 old.source_snapshot_id,current.source_snapshot_id
    ) AS proofs
    FROM earlier
    JOIN fixtures f USING (fixture_id)
    JOIN football.product_provider_fixture_observations old ON old.canonical_fixture_id=f.fixture_id
      AND old.kickoff_at<>f.kickoff_at AND old.observed_at<=statement_timestamp()
    JOIN football.native_identity_states native ON native.provider_code=old.provider_code
      AND native.provider_match_id=old.provider_match_id AND native.state='ACCEPTED'
      AND native.candidate_fixture_id=f.fixture_id
      AND native.observed_at<=statement_timestamp()
    JOIN football.providers p ON p.code=old.provider_code
    JOIN football.source_snapshots old_snapshot ON old_snapshot.id=old.source_snapshot_id
      AND old_snapshot.provider_id=p.id AND old_snapshot.status='validated'
      AND old_snapshot.acquired_at<=statement_timestamp()
    JOIN LATERAL (
        SELECT obs.source_snapshot_id
        FROM football.product_provider_fixture_observations obs
        JOIN football.source_snapshots snapshot ON snapshot.id=obs.source_snapshot_id
          AND snapshot.provider_id=p.id AND snapshot.status='validated'
          AND snapshot.acquired_at<=statement_timestamp()
        WHERE obs.canonical_fixture_id=f.fixture_id AND obs.provider_code=old.provider_code
          AND obs.provider_match_id=old.provider_match_id AND obs.kickoff_at=f.kickoff_at
          AND obs.provider_competition_id=old.provider_competition_id
          AND obs.provider_home_team_id=old.provider_home_team_id
          AND obs.provider_away_team_id=old.provider_away_team_id
          AND obs.source_snapshot_id<>old.source_snapshot_id
          AND obs.observed_at>old.observed_at AND obs.observed_at<=statement_timestamp()
        ORDER BY obs.observed_at,obs.source_snapshot_id LIMIT 1
    ) current ON true
    WHERE f.identity_status='VERIFIED'
    GROUP BY old.canonical_fixture_id
)
SELECT f.fixture_id,f.kickoff_at,f.identity_status,f.competition_root AS competition_id,m.season_id,
    f.home_team_id,f.away_team_id,
    s.start_date AS season_start,s.end_date AS season_end,
    -- Each side's other names come from IdentityResolver.team_names (load_candidates).
    ARRAY[home.name] AS home_names,
    ARRAY[away.name] AS away_names,
    c.name AS competition_name,
    -- A competition admitted from one provider keeps its country only as its scope.
    CASE WHEN c.country='Unknown' THEN coalesce(c.geographic_scope,c.country)
         ELSE c.country END AS country,
    c.competition_type,c.division,
    CASE WHEN r.resolution_status='DUPLICATE_RESOLVED'
              AND r.representative_fixture_id<>f.fixture_id AND f.representative_id IS NULL
         THEN 'AMBIGUOUS_QUARANTINED' ELSE r.resolution_status END AS resolution_status,
    coalesce(f.representative_id,f.fixture_id) AS effective_fixture_id,
    coalesce(earlier.kickoffs,'{}') AS earlier_kickoffs,
    coalesce(schedule_changes.proofs,'[]') AS schedule_changes,
    -- Reviewed aliases across merge members come from canonical_alias_entries.
    coalesce(competition_aliases.entries,'[]') AS competition_aliases
FROM fixtures f
JOIN football.product_teams home ON home.team_id=f.home_team_id
JOIN football.product_teams away ON away.team_id=f.away_team_id
JOIN football.product_competitions c ON c.competition_id=f.competition_root
JOIN football.matches m ON m.id=f.fixture_id
JOIN football.seasons s ON s.id=m.season_id
LEFT JOIN competition_aliases ON competition_aliases.competition_root=f.competition_root
LEFT JOIN earlier ON earlier.fixture_id=f.fixture_id
LEFT JOIN schedule_changes ON schedule_changes.fixture_id=f.fixture_id
LEFT JOIN football.fixture_identity_resolutions r ON r.member_fixture_id=f.fixture_id AND r.active
WHERE NOT EXISTS (SELECT 1 FROM superseded WHERE fixture_id=f.fixture_id)
ORDER BY f.kickoff_at,f.fixture_id
""".replace("{TEAM_ALIAS_ENTRY}", TEAM_ALIAS_ENTRY).replace("{SAME_MATCH}", _SAME_MATCH)

SOURCE_FACTS = """
SELECT ep.prediction_id,ep.source_code,ep.prediction_date,ep.competition_text,
    ep.home_team_text,ep.away_team_text,
    COALESCE(ep.source_kickoff_at, identity.kickoff_at) AS source_kickoff_at,
    identity.conflicting AS conflicting_evidence,
    coalesce(native.state='CONTRADICTED',false) AS native_contradicted
FROM football.external_prediction_effective ep
JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
LEFT JOIN football.native_identity_states native ON native.provider_code=identity.provider_code
    AND native.provider_match_id=identity.provider_fixture_id
"""


def load_countries(cursor: Cursor[dict[str, Any]]) -> frozenset[str]:
    rows = cursor.execute("SELECT DISTINCT country FROM football.product_competitions").fetchall()
    return frozenset(country_key(row["country"]) for row in rows)


def load_known_team_index(cursor: Cursor[dict[str, Any]]) -> TeamIndex:
    """Names, countries and reviewed alias claims of every surviving team."""
    rows = cursor.execute(
        """SELECT football.product_team_merge_at(team_id, statement_timestamp()) AS team_id,
                  name, country, true AS catalogued
           FROM football.product_teams
           UNION
           SELECT football.product_team_merge_at(team_id, statement_timestamp()) AS team_id,
                  alias_name AS name, NULL AS country, false AS catalogued
           FROM football.canonical_team_aliases
           WHERE active"""
    ).fetchall()
    names: dict[str, set[UUID]] = defaultdict(set)
    catalogued: dict[str, set[UUID]] = defaultdict(set)
    countries: dict[UUID, set[str]] = defaultdict(set)
    for row in rows:
        team = UUID(str(row["team_id"]))
        if normalized := normalize_team_name(row["name"]):
            names[normalized].add(team)
            if row["catalogued"]:
                catalogued[normalized].add(team)
        if row["country"]:
            countries[team].add(country_key(row["country"]))
    claims: dict[str, list[TeamAliasEntry]] = defaultdict(list)
    for row in cursor.execute(
        f"""SELECT {TEAM_ALIAS_ENTRY} AS entry FROM football.canonical_team_aliases a
            WHERE a.active ORDER BY a.alias_id"""  # noqa: S608 - fixed fragment above
    ).fetchall():
        for entry in team_alias_entries([row["entry"]]):
            claims[normalize_team_name(entry.name)].append(entry)
    return TeamIndex(
        {name: tuple(sorted(teams, key=str)) for name, teams in names.items()},
        catalogued={name: tuple(sorted(teams, key=str)) for name, teams in catalogued.items()},
        countries={team: frozenset(found) for team, found in countries.items()},
        claims={name: tuple(entries) for name, entries in claims.items()},
    )


def load_candidates(
    cursor: Cursor[dict[str, Any]], start: date, end: date
) -> list[CandidateFixture]:
    """Fixtures whose current or earlier observed kickoff falls in [start, end)."""
    bounds = {
        "start": datetime.combine(start, time.min, UTC),
        "end": datetime.combine(end, time.min, UTC),
    }
    rows = cursor.execute(CANDIDATE_FIXTURES, bounds).fetchall()
    # Every name of every identity of each (merged) team, after identity corrections.
    names = IdentityResolver(cursor.connection).team_names(
        {UUID(str(row[side])) for row in rows for side in ("home_team_id", "away_team_id")}
    )
    aliases = canonical_alias_entries(cursor, names)
    for row in rows:
        for side in ("home", "away"):
            team = UUID(str(row[f"{side}_team_id"]))
            row[f"{side}_names"] = [*row[f"{side}_names"], *sorted(names[team])]
            row[f"{side}_canonical_aliases"] = aliases.get(team, [])
    return [_candidate(row) for row in rows]


_CANONICAL_ALIASES = f"""SELECT target.team_id,
       jsonb_agg({TEAM_ALIAS_ENTRY}
                 ORDER BY a.alias_name, coalesce(a.provider_code, ''), a.alias_id) AS entries
FROM unnest(%s::uuid[]) AS target(team_id)
CROSS JOIN LATERAL unnest(football.product_team_merge_members_at(
    football.product_team_merge_at(target.team_id, statement_timestamp()),
    statement_timestamp()
)) AS member(team_id)
JOIN football.canonical_team_aliases a ON a.team_id=member.team_id AND a.active
GROUP BY target.team_id"""  # noqa: S608 - fixed fragment above


def canonical_alias_entries(cursor: Cursor[Any], team_ids: Iterable[UUID]) -> dict[UUID, Any]:
    """Each team's reviewed alias entries across every team merged with it."""
    rows = cursor.connection.cursor(row_factory=tuple_row).execute(
        _CANONICAL_ALIASES, (sorted(set(team_ids), key=str),)
    )
    return {UUID(str(team)): entries for team, entries in rows}


def source_facts(cursor: Cursor[dict[str, Any]], prediction_id: UUID) -> SourcePrediction:
    row = cursor.execute(SOURCE_FACTS + " WHERE ep.prediction_id=%s", (prediction_id,)).fetchone()
    if row is None:
        raise ValueError("external prediction not found")
    return source_prediction(row)


def source_prediction(row: dict[str, Any]) -> SourcePrediction:
    return SourcePrediction(
        source_code=row["source_code"],
        prediction_date=row["prediction_date"],
        competition=row["competition_text"],
        home_team=row["home_team_text"],
        away_team=row["away_team_text"],
        source_kickoff_at=row["source_kickoff_at"],
        conflicting_evidence=bool(row["conflicting_evidence"]),
        native_contradicted=bool(row["native_contradicted"]),
    )


@dataclass(slots=True)
class ContextualCatalogueCache:
    """Per-batch cache of countries, known teams, and candidate-fixture windows."""

    countries: frozenset[str] | None = None
    known_teams: TeamIndex | None = None
    windows: dict[tuple[date, date], list[CandidateFixture]] = field(default_factory=dict)


def contextual_decision(
    cursor: Cursor[dict[str, Any]],
    prediction_id: UUID,
    *,
    catalogue_cache: ContextualCatalogueCache | None = None,
) -> tuple[SourcePrediction, Decision]:
    """Evaluate one prediction against the catalogue visible to this transaction."""
    source = source_facts(cursor, prediction_id)
    start, end = search_window(source.prediction_date)
    if catalogue_cache is None:
        return source, decide(
            source,
            load_candidates(cursor, start, end),
            load_countries(cursor),
            known_teams=load_known_team_index(cursor),
        )
    if catalogue_cache.countries is None:
        catalogue_cache.countries = load_countries(cursor)
    if catalogue_cache.known_teams is None:
        catalogue_cache.known_teams = load_known_team_index(cursor)
    window = (start, end)
    candidates = catalogue_cache.windows.get(window)
    if candidates is None:
        candidates = load_candidates(cursor, start, end)
        catalogue_cache.windows[window] = candidates
    return source, decide(
        source,
        candidates,
        catalogue_cache.countries,
        known_teams=catalogue_cache.known_teams,
    )


def team_alias_entries(raw: list[dict[str, Any]] | None) -> tuple[TeamAliasEntry, ...]:
    if not raw:
        return ()
    return tuple(
        TeamAliasEntry(
            name=item["name"],
            provider_code=item.get("provider_code"),
            alias_kind=item.get("alias_kind"),
            provenance=item.get("provenance"),
            confidence=item.get("confidence"),
            valid_from=date.fromisoformat(item["valid_from"]) if item.get("valid_from") else None,
            valid_to=date.fromisoformat(item["valid_to"]) if item.get("valid_to") else None,
            scope=item["scope"],
            competition_id=UUID(item["competition_id"]) if item.get("competition_id") else None,
            country=item.get("country"),
            team_category=item.get("team_category"),
            club=frozenset(UUID(team) for team in item["club"]),
        )
        for item in raw
    )


def _candidate(row: dict[str, Any]) -> CandidateFixture:
    return CandidateFixture(
        fixture_id=row["fixture_id"],
        kickoff_at=row["kickoff_at"],
        home_names=tuple(row["home_names"]),
        home_team_id=row["home_team_id"],
        away_team_id=row["away_team_id"],
        away_names=tuple(row["away_names"]),
        competition_name=row["competition_name"],
        competition_country=row["country"],
        competition_type=row["competition_type"],
        division=row["division"],
        identity_status=row["identity_status"],
        effective_fixture_id=row["effective_fixture_id"],
        resolution_status=row["resolution_status"],
        earlier_kickoffs=tuple(row["earlier_kickoffs"]),
        competition_id=row["competition_id"],
        season_id=row["season_id"],
        season_start=row["season_start"],
        season_end=row["season_end"],
        home_aliases=team_alias_entries(row.get("home_canonical_aliases")),
        away_aliases=team_alias_entries(row.get("away_canonical_aliases")),
        competition_aliases=tuple(
            CompetitionAliasEntry(item["name"], item["provider_code"], item["provenance"])
            for item in row["competition_aliases"]
        ),
        schedule_changes=tuple(
            ScheduleChange(
                datetime.fromisoformat(prior),
                provider,
                native_id,
                UUID(old),
                UUID(new),
                UUID(decision),
            )
            for prior, provider, native_id, old, new, decision in row["schedule_changes"]
        ),
    )


CURRENT_CONTEXT = """
SELECT * FROM football.external_prediction_context_current WHERE prediction_id=%s
"""


def refresh_contextual_association(
    cursor: Cursor[dict[str, Any]],
    prediction_id: UUID,
    *,
    retry: bool = False,
    historical_backfill: bool = False,
    catalogue_cache: ContextualCatalogueCache | None = None,
) -> bool:
    """Append a policy decision when it differs from the current one.

    Runs inside the caller's worker transaction, which holds the prediction's
    refresh lock. A verified association is never touched, and an owner review
    holds until the owner asks for a retry.
    """
    effective = cursor.execute(
        """SELECT ep.effective_match_status,identity.conflicting,
            result.settlement_state IN ('WON','LOST','VOID') AS finalized
            FROM football.external_prediction_effective ep
            JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
            LEFT JOIN football.external_prediction_current_results result USING (prediction_id)
            WHERE ep.prediction_id=%s""",
        (prediction_id,),
    ).fetchone()
    if effective is None:
        return False
    current = cursor.execute(CURRENT_CONTEXT, (prediction_id,)).fetchone()
    if not retry and contextual_refresh_hold(effective, current):
        return False
    if effective["effective_match_status"] == "MATCHED" and not effective["conflicting"]:
        return False
    if historical_backfill and (
        effective["finalized"] or (current and current["classification"] == "CONTEXTUAL_MATCH")
    ):
        return False
    source, decision = contextual_decision(cursor, prediction_id, catalogue_cache=catalogue_cache)
    if (
        effective["finalized"]
        and not retry
        and decision.fixture_id
        and not accepted_fixture_agrees(cursor, prediction_id, decision.fixture_id)
    ):
        decision = Decision(
            "NEEDS_REVIEW", "SETTLEMENT_ASSOCIATION_REVIEW", candidates=decision.candidates
        )
    evidence = decision.evidence(source)
    _retain_recovery_classification(evidence, decision, current, historical_backfill)
    return _append(cursor, prediction_id, current, "POLICY", decision.classification, evidence)


def contextual_refresh_hold(
    effective: dict[str, Any], current: dict[str, Any] | None
) -> str | None:
    """Protect verified bindings, reviewed decisions and finalized legacy policy matches."""
    if effective["effective_match_status"] == "MATCHED" and not effective["conflicting"]:
        return "ALREADY_ASSOCIATED"
    if current is None:
        return None
    if current["basis"] == "REVIEW":
        return "EXPLICIT_REVIEW"
    if (
        current.get("reason") == "AUTO_MATCHED_SINGLE_RECOMMENDATION"
        and current.get("policy_version") == POLICY_VERSION
    ):
        return "ALREADY_AUTO_MATCHED"
    if (
        effective["finalized"]
        and current["policy_version"] != POLICY_VERSION
        and (
            current["classification"] == "CONTEXTUAL_MATCH"
            or current["policy_version"] != "EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V4"
        )
    ):
        return "FINALIZED_LEGACY_POLICY"
    return None


def accepted_fixture_agrees(
    cursor: Cursor[dict[str, Any]], prediction_id: UUID, target: UUID
) -> bool:
    """A finalized pick can regain its association only for its accepted occurrence."""
    row = cursor.execute(
        """SELECT football.external_settlement_accepted_fixture(
                   accepted.prediction_id,accepted.evidence,accepted.settled_at,ep.fixture_id
               ) AS fixture
           FROM football.external_prediction_accepted_results accepted
           JOIN football.external_predictions ep USING (prediction_id)
           WHERE accepted.prediction_id=%s
           """,
        (prediction_id,),
    ).fetchone()
    if not row or not row["fixture"]:
        return False
    fixture = UUID(row["fixture"])
    if fixture == target:
        return True
    agreement = cursor.execute(
        "SELECT football.external_fixture_representative(%s)=%s AS agrees", (fixture, target)
    ).fetchone()
    return bool(agreement and agreement["agrees"])


def _retain_recovery_classification(
    evidence: dict[str, Any],
    decision: Decision,
    current: dict[str, Any] | None,
    historical_backfill: bool,
) -> None:
    if current and current["evidence"].get("historical_recovery"):
        evidence["historical_recovery"] = True
        return
    if decision.fixture_id is None:
        return
    was_open = current and current["classification"] != "CONTEXTUAL_MATCH"
    if (
        evidence["date_relation"] == "RESCHEDULED"
        or (historical_backfill or was_open)
        and any(
            item.fixture.effective_fixture_id == decision.fixture_id
            and item.fixture.kickoff_at <= datetime.now(UTC)
            for item in decision.candidates
        )
    ):
        evidence["historical_recovery"] = True


def review_contextual_association(
    cursor: Cursor[dict[str, Any]],
    prediction_id: UUID,
    fixture_id: UUID | None,
    *,
    reason: str,
    reviewer: str,
) -> bool:
    """Record an owner's association (a retained candidate) or rejection.

    The review is external-only: it changes no canonical identity, mapping or history.
    """
    if not reason.strip():
        raise ValueError("a review reason is required")
    current = cursor.execute(CURRENT_CONTEXT, (prediction_id,)).fetchone()
    if current is None:
        raise ValueError("no contextual decision to review; run matching first")
    candidates = {str(item) for item in current["candidate_fixture_ids"]}
    if fixture_id is not None and str(fixture_id) not in candidates:
        raise ValueError("choose one of the retained candidate fixtures")
    evidence = {
        **current["evidence"],
        "classification": "CONTEXTUAL_MATCH" if fixture_id else "UNMATCHED",
        "reason": "REVIEWED_ASSOCIATION" if fixture_id else "REVIEWED_REJECTION",
        "fixture_id": str(fixture_id) if fixture_id else None,
        "review": {
            "action": "ASSOCIATE" if fixture_id else "REJECT",
            "previous_context_match_id": str(current["context_match_id"]),
        },
    }
    if fixture_id:
        chosen = next(
            c for c in evidence["candidates"] if c["effective_fixture_id"] == str(fixture_id)
        )
        evidence["date_relation"] = chosen["date_relation"]
    else:
        evidence["date_relation"] = None
    return _append(
        cursor,
        prediction_id,
        current,
        "REVIEW",
        evidence["classification"],
        evidence,
        review=(reason.strip(), reviewer),
    )


def _append(
    cursor: Cursor[dict[str, Any]],
    prediction_id: UUID,
    current: dict[str, Any] | None,
    basis: str,
    classification: str,
    evidence: dict[str, Any],
    *,
    review: tuple[str, str] | None = None,
) -> bool:
    digest = sha256_json(evidence)
    if current is not None and current["evidence_sha256"] == digest and current["basis"] == basis:
        return False
    # Members and representatives both reopen this prediction when their resolution changes.
    candidates = sorted(
        {c["fixture_id"] for c in evidence["candidates"]}
        | {c["effective_fixture_id"] for c in evidence["candidates"]}
    )
    cursor.execute(
        """INSERT INTO football.external_prediction_context_matches
        (prediction_id,previous_context_match_id,policy_version,basis,classification,reason,
         fixture_id,candidate_fixture_ids,evidence,evidence_sha256,review_reason,reviewer)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s::uuid[],%s::jsonb,%s,%s,%s)""",
        (
            prediction_id,
            current["context_match_id"] if current else None,
            evidence["policy_version"],
            basis,
            classification,
            evidence["reason"],
            evidence["fixture_id"],
            candidates,
            json.dumps(evidence, sort_keys=True),
            digest,
            review[0] if review else None,
            review[1] if review else None,
        ),
    )
    return True
