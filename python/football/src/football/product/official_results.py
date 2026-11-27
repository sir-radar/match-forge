"""Official result precedence: recover missing results and correct outdated ones (G2).

An admitted official scope's retained snapshot is re-parsed and each final result
is reconciled with MatchForge's canonical fixture:

* Identity: names and dates locate candidates. Writes require one verified canonical
  fixture, the organizer-native ID and an exact kickoff independently corroborated
  by a retained observation or a verified archived provider schedule.
* Outcome: RECOVER (no canonical final yet), CORRECT (a different final, or the
  same score with an unknown basis), CONFIRMED, STALE (a later official revision
  is already in force), HELD (a review case holds it), BASIS_MISMATCH (extra time
  or penalties on either side) or NOT_APPLICABLE (the fixture is not a played
  match in MatchForge, such as postponed or awarded).
* Holds: explicit review decisions and unresolved evidence hold the fixture.
  A checked organizer final can resolve a registered score disagreement when
  the claims agree and cite the retained snapshot. Secondary disagreement
  alone never holds an official correction.

Every reconciliation is an immutable decision; the same official revision against
the same canonical state is recorded once, so replays add nothing. RECOVER and
CORRECT apply through the governed path when ``canonical_writes()`` allows it:
the official observation joins the provider observations (its triggers queue
settlement, context, report and serving refresh), the fixture result and team
history change under ``matchforge.official_result_writer``, derived standings
are recalculated, and the application is recorded once. The database then keeps
that result against later non-official writes (``keep_official_*_result``).
Ambiguous, held and conflicting cases are registered as official evidence in the
Resolution Center without blocking anything else.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.contracts.observations_v2 import (
    FixtureObservationV2,
    ResultObservationV2,
    TeamObservationV2,
)
from football.product import result_review
from football.product.derived_standings import DERIVED, calculate_standings
from football.product.domain import sha256_json, stable_id
from football.product.fixture_same_event import resolve_official_scheduled_duplicate
from football.product.identity_admission import RetainedEvidenceChanged, RetainedIdentityVerifier
from football.product.official_source_discovery import normalize
from football.product.resolution_cases import append_event
from football.product.reviewed_schedule import trusted_api_football_fixture_schedules
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

WRITER = "agent:official-results"
APPLY = frozenset({"RECOVER", "CORRECT"})
# A kickoff this recent may still be in play; the official final waits.
SETTLE_AFTER = timedelta(hours=3)
_NOT_PLAYED = {"POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED", "INTERRUPTED", "AWARDED"}
_OPEN = {"SCHEDULED", "LIVE", "HALF_TIME"}


@dataclass(frozen=True)
class OfficialResult:
    key: str
    record_key: str
    day: date
    kickoff_at: datetime
    precision: str
    home: str
    away: str
    home_goals: int
    away_goals: int
    score_basis: str
    native_id: str | None


@dataclass(frozen=True)
class Decision:
    outcome: str
    fixture_id: UUID | None
    reason: str
    canonical: tuple[Any, ...] = (None, None, None, None)
    evidence: dict[str, Any] | None = None


def official_results(observations: Iterable[object]) -> list[OfficialResult]:
    """Final results with their fixture date and team names, from one extraction."""
    items = list(observations)
    names = {
        item.team.source_record_key: item.name
        for item in items
        if isinstance(item, TeamObservationV2)
    }
    finals = {
        item.fixture.source_record_key: item
        for item in items
        if isinstance(item, ResultObservationV2)
        and item.status == "FINISHED"
        and item.home_goals is not None
        and item.away_goals is not None
    }
    results = []
    for item in items:
        if not isinstance(item, FixtureObservationV2):
            continue
        record = item.fixture.source_record_key
        final = finals.get(record)
        home = names.get(item.home_team.source_record_key)
        away = names.get(item.away_team.source_record_key)
        if final is None or home is None or away is None or record is None:
            continue
        native = item.fixture.provider_native_id
        day = item.kickoff_at.date() if item.kickoff_precision == "DATE_ONLY" else None
        local = day or item.kickoff_at.date()
        key = f"native:{native}" if native else f"{local}|{normalize(home)}|{normalize(away)}"
        assert final.home_goals is not None and final.away_goals is not None
        results.append(
            OfficialResult(
                key=key,
                record_key=record,
                day=local,
                kickoff_at=item.kickoff_at,
                precision=item.kickoff_precision,
                home=home,
                away=away,
                home_goals=final.home_goals,
                away_goals=final.away_goals,
                score_basis=final.score_basis,
                native_id=native,
            )
        )
    return results


def team_names(
    connection: Connection[Any], competition_id: UUID, *, gender: str | None
) -> dict[str, set[UUID]]:
    """Names MatchForge or its providers use for the competition's teams."""
    rows = connection.execute(
        """WITH teams AS (
               SELECT home_team_id AS team_id FROM football.product_fixtures
                WHERE competition_id=%(c)s
               UNION SELECT away_team_id FROM football.product_fixtures
                WHERE competition_id=%(c)s)
           SELECT t.team_id, t.name FROM football.product_teams t JOIN teams USING (team_id)
           UNION
           SELECT f.home_team_id, o.provider_home_team_name
             FROM football.product_provider_fixture_observations o
             JOIN football.product_fixtures f ON f.fixture_id=o.canonical_fixture_id
            WHERE f.competition_id=%(c)s AND o.provider_home_team_name IS NOT NULL
           UNION
           SELECT f.away_team_id, o.provider_away_team_name
             FROM football.product_provider_fixture_observations o
             JOIN football.product_fixtures f ON f.fixture_id=o.canonical_fixture_id
            WHERE f.competition_id=%(c)s AND o.provider_away_team_name IS NOT NULL
           UNION
           SELECT a.team_id, a.normalized_name FROM football.product_team_aliases a
             JOIN teams USING (team_id)""",
        {"c": competition_id},
    ).fetchall()
    names: dict[str, set[UUID]] = defaultdict(set)
    for team_id, name in rows:
        if key := normalize(name):
            names[key].add(team_id)
            # Some secondary feeds append W inside a women-only competition,
            # while its organizer uses the unsuffixed club name.
            if gender == "WOMEN" and key.endswith(" w"):
                names[key.removesuffix(" w")].add(team_id)
    return names


def _candidates(
    connection: Connection[Any],
    competition_id: UUID,
    result: OfficialResult,
    home: set[UUID],
    away: set[UUID],
) -> list[UUID]:
    rows = connection.execute(
        """SELECT DISTINCT coalesce(r.representative_fixture_id,f.fixture_id) AS fixture_id
             FROM football.product_fixtures f
             LEFT JOIN football.fixture_identity_resolutions r
               ON r.member_fixture_id=f.fixture_id AND r.active
                 AND r.resolution_status='DUPLICATE_RESOLVED'
            WHERE f.competition_id=%s AND f.home_team_id=ANY(%s) AND f.away_team_id=ANY(%s)
              AND f.kickoff_at >= %s AND f.kickoff_at < %s
            ORDER BY fixture_id""",
        (
            competition_id,
            list(home),
            list(away),
            datetime.combine(result.day - timedelta(days=1), time.min, tzinfo=UTC),
            datetime.combine(result.day + timedelta(days=2), time.min, tzinfo=UTC),
        ),
    ).fetchall()
    return [row[0] for row in rows]


def identify(
    connection: Connection[Any],
    competition_id: UUID,
    result: OfficialResult,
    names: dict[str, set[UUID]],
) -> Decision | UUID:
    """The one canonical fixture this official result is, or why there is none."""
    home, away = names.get(normalize(result.home), set()), names.get(normalize(result.away), set())
    teams = {"home": result.home, "away": result.away}
    if not home or not away:
        missing = [side for side, found in (("home", home), ("away", away)) if not found]
        return Decision(
            "UNMATCHED",
            None,
            f"No MatchForge team is named {' or '.join(teams[side] for side in missing)}",
            evidence=teams,
        )
    # A name can belong to several teams, usually a verified club and the
    # provisional duplicates other providers created. The fixture decides: a team
    # plays once on a date, so exactly one fixture of the competition between the
    # named sides on that date is the match, whichever of the name's teams it uses.
    # Two such fixtures (a split, duplicated match) stay ambiguous.
    found = _candidates(connection, competition_id, result, home, away)
    reversed_ = _candidates(connection, competition_id, result, away, home)
    if len(found) == 1 and not reversed_:
        return found[0]
    if found or reversed_:
        candidates = sorted(set(found + reversed_))
        return Decision(
            "AMBIGUOUS",
            None,
            "Multiple candidate fixtures or a reversed home and away pairing",
            evidence=teams | {"candidates": [str(item) for item in candidates]},
        )
    return Decision("UNMATCHED", None, f"No MatchForge fixture on {result.day}", evidence=teams)


def _native_key(scope: dict[str, Any], result: OfficialResult) -> str:
    # Some organizers reuse native fixture IDs across competition resources.
    return f"{scope['scope_code']}:{result.native_id}"


def identity_evidence(
    connection: Connection[Any],
    scope: dict[str, Any],
    fixture_id: UUID,
    result: OfficialResult,
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any] | None:
    """Require independently mapped schedule evidence before binding an official ID."""
    if not result.native_id or result.precision != "EXACT":
        return None
    timezone = scope.get("kickoff_timezone")
    kickoff_day = result.kickoff_at.astimezone(ZoneInfo(timezone) if timezone else UTC).date()
    category = {"LEAGUE": "LEAGUE", "CLUB_CUP": "CUP"}.get(scope.get("competition_type") or "")
    row = connection.execute(
        """SELECT f.competition_id, match.season_id, admitted.*
             FROM football.product_fixtures f
             JOIN football.matches match ON match.id=f.fixture_id
             JOIN football.seasons season ON season.id=match.season_id
                                         AND season.competition_id=f.competition_id
             JOIN football.product_competitions competition
                  ON competition.competition_id=f.competition_id
             LEFT JOIN LATERAL (
                 SELECT m.id, o.observation_id, o.source_snapshot_id, p.code
                   FROM football.match_provider_mappings m
                   JOIN football.providers p ON p.id=m.provider_id
                   JOIN football.product_provider_fixture_observations o
                     ON (o.canonical_fixture_id,o.provider_code,o.provider_match_id)
                       =(m.match_id,p.code,m.provider_match_id)
                   JOIN football.source_snapshots source ON source.id=o.source_snapshot_id
                  WHERE m.match_id=f.fixture_id AND m.valid_to IS NULL AND m.mapping_confidence=1
                    AND (m.valid_from IS NULL OR m.valid_from<=statement_timestamp())
                    AND m.mapping_method IN ('explicit_crosswalk','manual')
                    AND left(p.code,9)<>'official_'
                    AND o.kickoff_at=f.kickoff_at AND o.observed_at<=statement_timestamp()
                    AND o.provider_home_team_id IS NOT NULL AND o.provider_away_team_id IS NOT NULL
                    AND source.provider_id=p.id AND source.status='validated'
                  ORDER BY p.code,o.observed_at DESC,o.observation_id LIMIT 1
             ) admitted ON true
            WHERE f.fixture_id=%(fixture)s AND f.competition_id=%(competition)s
              AND f.identity_status='VERIFIED' AND f.kickoff_at=%(kickoff)s
              AND match.competition_id=f.competition_id
              AND (season.start_date IS NULL OR season.start_date <= %(kickoff_day)s)
              AND (season.end_date IS NULL OR season.end_date >= %(kickoff_day)s)
              AND (%(category)s::text IS NULL OR competition.competition_type=%(category)s)
              AND NOT EXISTS (
                  SELECT 1 FROM football.match_provider_mappings other
                  JOIN football.providers op ON op.id=other.provider_id
                  WHERE op.code=%(publisher)s AND other.provider_match_id=%(native)s
                    AND (other.valid_to IS NOT NULL OR other.match_id<>f.fixture_id))""",
        {
            "fixture": fixture_id,
            "competition": scope["competition_id"],
            "kickoff": result.kickoff_at,
            "kickoff_day": kickoff_day,
            "category": category,
            "publisher": f"official_{scope['publisher_code']}"[:63],
            "native": _native_key(scope, result),
        },
    ).fetchone()
    if row is None:
        return None
    competition, season, mapping, observation, snapshot, provider = row
    evidence = {
        "competition_id": str(competition),
        "season_id": str(season),
        "native_id": result.native_id,
        "kickoff_at": result.kickoff_at.isoformat(),
    }
    if mapping is not None:
        return evidence | {
            "corroborating_provider": provider,
            "corroborating_mapping_id": str(mapping),
            "corroborating_observation_id": str(observation),
            "corroborating_snapshot_id": str(snapshot),
        }
    if verifier is None:
        return None
    archived = _archived_schedule(connection, verifier, fixture_id, competition, season, result)
    return evidence | archived if archived else None


def _archived_schedule(
    connection: Connection[Any],
    verifier: RetainedIdentityVerifier,
    fixture_id: UUID,
    competition: UUID,
    season: UUID,
    result: OfficialResult,
) -> dict[str, str] | None:
    try:
        schedules = trusted_api_football_fixture_schedules(connection, verifier, fixture_id)
    except RetainedEvidenceChanged:
        # Leave this fixture held. A later run prepares the newly registered resource.
        return None
    if len(schedules) != 1:
        return None
    snapshot, schedule = schedules[0]
    if (
        schedule.kickoff != result.kickoff_at
        or stable_id("season", competition, schedule.season) != season
    ):
        return None
    mapping = connection.execute(
        """SELECT m.id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='api_football'
           WHERE m.match_id=%s AND m.source_snapshot_id=%s AND m.provider_match_id=%s
             AND m.valid_to IS NULL AND m.mapping_confidence=1
             AND (m.valid_from IS NULL OR m.valid_from<=statement_timestamp())""",
        (fixture_id, snapshot, schedule.native_context[0]),
    ).fetchone()
    if mapping is None:
        return None
    return {
        "corroborating_provider": "api_football",
        "corroborating_mapping_id": str(mapping[0]),
        "corroborating_snapshot_id": str(snapshot),
        "corroborating_schedule_sha256": schedule.sha256,
    }


def _prepare_identity(
    connection: Connection[Any],
    scope: dict[str, Any],
    identified: Decision | UUID,
    result: OfficialResult,
    root: Path,
) -> RetainedIdentityVerifier | None:
    if isinstance(identified, Decision) or not result.native_id or result.precision != "EXACT":
        return None
    if identity_evidence(connection, scope, identified, result) is not None:
        return None
    verifier = RetainedIdentityVerifier(root)
    identity_evidence(connection, scope, identified, result, verifier)
    verifier.seal()
    return verifier


def _corroborating_claim(
    documents: list[tuple[Any, ...]], result: OfficialResult, snapshot: dict[str, Any]
) -> str | None:
    """Resolve a registered score disagreement only with matching retained evidence."""
    claim_id = None
    for (document,) in documents:
        if document["conflict"] != "OFFICIAL_RECORD_CONFLICT":
            return None
        official = [claim for claim in document["claims"] if claim["authority"] == "OFFICIAL"]
        if not official:
            return None
        for claim in official:
            if (claim["home"], claim["away"], claim["score_basis"], claim["finality"]) != (
                result.home_goals,
                result.away_goals,
                result.score_basis,
                "FINAL",
            ):
                return None
            if any(
                (citation["sha256"], citation["url"]) == (snapshot["sha256"], snapshot["url"])
                for citation in claim["citations"]
            ):
                claim_id = claim["claim_id"]
    return claim_id


def _review_decision(
    connection: Connection[Any],
    decision: Decision,
    result: OfficialResult,
    snapshot: dict[str, Any],
) -> Decision:
    """Reassess registered evidence under the same lock as a human review."""
    fixture_id = decision.fixture_id
    assert fixture_id is not None
    result_review.lock_case(connection, fixture_id)
    operator_hold = connection.execute(
        """SELECT 1 FROM football.product_result_quarantines
            WHERE fixture_id=%s AND reason='OPERATOR_HOLD' AND released_at IS NULL""",
        (fixture_id,),
    ).fetchone()
    if operator_hold is not None:
        return replace(decision, outcome="HELD", reason="An operator quarantine holds the fixture")
    row = connection.execute(
        """SELECT case_id, decision_action, decision_actor, approved, decided_at
             FROM football.product_result_review_status WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    if row is None:
        return decision
    case_id, action, actor, approved, decided_at = row
    if action in {"BLOCK", "DEFER", "REQUEST_EVIDENCE"}:
        return replace(decision, outcome="HELD", reason=f"The review decision is {action}")
    if (
        action == "APPROVE"
        and actor != WRITER
        and (
            approved is None
            or (approved["home"], approved["away"], approved["score_basis"])
            != (result.home_goals, result.away_goals, result.score_basis)
        )
    ):
        return replace(decision, outcome="HELD", reason="An approved result or score basis differs")
    documents = connection.execute(
        """SELECT evidence FROM football.product_result_review_revisions
            WHERE case_id=%s AND origin='REGISTERED' AND submitted_by<>%s
              AND recorded_at>coalesce(%s, '-infinity'::timestamptz)
            ORDER BY recorded_at,revision_id""",
        (case_id, WRITER, decided_at),
    ).fetchall()
    if not documents:
        return decision
    claim_id = _corroborating_claim(documents, result, snapshot)
    if claim_id is None:
        return replace(decision, outcome="HELD", reason="Registered evidence remains unresolved")
    return replace(decision, evidence=(decision.evidence or {}) | {"review_claim_id": claim_id})


def _record_automatic_review(
    connection: Connection[Any], decision_id: UUID, decision: Decision, result: OfficialResult
) -> None:
    claim_id = (decision.evidence or {}).get("review_claim_id")
    if claim_id is None:
        return
    row = connection.execute(
        """SELECT case_key,case_sha256,revision_id FROM football.product_result_review_status
            WHERE fixture_id=%s""",
        (decision.fixture_id,),
    ).fetchone()
    assert row is not None
    case_key, case_sha, revision_id = row
    request = {
        "request_id": str(stable_id("official-result-review", str(decision_id))),
        "case_key": case_key,
        "action": "APPROVE",
        "reason": "Verified organizer final was matched and applied automatically",
        "evidence_version": case_sha,
    }
    append_event(
        connection,
        request,
        WRITER,
        sha256_json(request),
        {
            "result": {
                "case_sha256": case_sha,
                "revision_id": str(revision_id),
                "official_result_decision_id": str(decision_id),
                "approved": {
                    "claim_id": claim_id,
                    "home": result.home_goals,
                    "away": result.away_goals,
                    "score_basis": result.score_basis,
                },
            }
        },
    )


def decide(
    connection: Connection[Any],
    fixture_id: UUID,
    result: OfficialResult,
    now: datetime,
) -> Decision:
    status, home, away, basis, kickoff = connection.execute(
        """SELECT status, home_score, away_score, result_score_basis, kickoff_at
             FROM football.product_fixtures WHERE fixture_id=%s FOR UPDATE""",
        (fixture_id,),
    ).fetchone() or (None, None, None, None, None)
    canonical = (status, home, away, basis)
    goals = (result.home_goals, result.away_goals)
    if result.score_basis != "REGULATION_90" or basis in {"EXTRA_TIME", "PENALTY_SHOOTOUT"}:
        if (home, away, basis) == (*goals, result.score_basis):
            return Decision(
                "CONFIRMED", fixture_id, "Official and MatchForge results agree", canonical
            )
        return Decision(
            "BASIS_MISMATCH",
            fixture_id,
            f"Official {result.score_basis} and MatchForge {basis} results are different facts",
            canonical,
        )
    if status in _NOT_PLAYED:
        return Decision(
            "NOT_APPLICABLE", fixture_id, f"MatchForge records the fixture as {status}", canonical
        )
    if status == "FINISHED" and (home, away) == goals and basis == "REGULATION_90":
        return Decision("CONFIRMED", fixture_id, "Official and MatchForge results agree", canonical)
    if status in _OPEN or home is None:
        if kickoff is None or kickoff > now - SETTLE_AFTER:
            return Decision(
                "NOT_APPLICABLE", fixture_id, "The match may still be in play", canonical
            )
        return Decision("RECOVER", fixture_id, "MatchForge has no final result", canonical)
    reason = (
        "Same score; the official record establishes regulation time"
        if (home, away) == goals
        else f"Official {goals[0]}-{goals[1]} replaces {home}-{away}"
    )
    return Decision("CORRECT", fixture_id, reason, canonical)


def _record(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    extraction_id: str,
    result: OfficialResult,
    decision: Decision,
) -> tuple[UUID, bool]:
    status, home, away, basis = decision.canonical
    values = (
        scope["publisher_code"],
        scope["scope_code"],
        snapshot["snapshot_id"],
        extraction_id,
        result.key,
        decision.fixture_id,
        decision.outcome,
        result.home_goals,
        result.away_goals,
        result.score_basis,
        status,
        home,
        away,
        basis,
        decision.reason,
        Jsonb(
            (decision.evidence or {})
            | {"record_key": result.record_key, "home": result.home, "away": result.away}
        ),
    )
    row = connection.execute(
        """INSERT INTO football.official_result_decisions
           (publisher_code, scope_code, snapshot_id, extraction_id, official_match_key,
            fixture_id, outcome, official_home, official_away, score_basis, canonical_status,
            canonical_home, canonical_away, canonical_basis, reason, evidence)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING decision_id""",
        values,
    ).fetchone()
    if row is not None:
        return row[0], True
    existing = connection.execute(
        """SELECT decision_id FROM football.official_result_decisions
            WHERE snapshot_id=%s AND official_match_key=%s
              AND fixture_id IS NOT DISTINCT FROM %s AND outcome=%s
              AND official_home=%s AND official_away=%s
              AND canonical_status IS NOT DISTINCT FROM %s
              AND canonical_home IS NOT DISTINCT FROM %s
              AND canonical_away IS NOT DISTINCT FROM %s
              AND canonical_basis IS NOT DISTINCT FROM %s""",
        (
            snapshot["snapshot_id"],
            result.key,
            decision.fixture_id,
            decision.outcome,
            result.home_goals,
            result.away_goals,
            status,
            home,
            away,
            basis,
        ),
    ).fetchone()
    assert existing is not None
    return existing[0], False


def _source_snapshot(
    connection: Connection[Any], scope: dict[str, Any], snapshot: dict[str, Any]
) -> UUID:
    """Register the official snapshot as a provider source snapshot for provenance."""
    provider = f"official_{scope['publisher_code']}"[:63]
    provider_id = stable_id("provider", provider)
    snapshot_id = stable_id("source-snapshot", provider, scope["scope_code"], snapshot["sha256"])
    connection.execute(
        """INSERT INTO football.providers (id, code, name, source_type)
           VALUES (%s,%s,%s,'http_api') ON CONFLICT (code) DO NOTHING""",
        (provider_id, provider, scope["publisher_name"]),
    )
    connection.execute(
        """INSERT INTO football.source_snapshots (id, provider_id, source_identity, source_revision,
               acquired_at, manifest_path, manifest_sha256, status)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'validated')
           ON CONFLICT (provider_id, source_identity, source_revision) DO NOTHING""",
        (
            snapshot_id,
            provider_id,
            f"{scope['publisher_code']}/{scope['scope_code']}",
            snapshot["sha256"],
            snapshot["acquired_at"],
            snapshot["raw_path"],
            snapshot["sha256"],
        ),
    )
    return snapshot_id


def _history_conflicts(connection: Connection[Any], fixture_id: UUID) -> bool:
    row = connection.execute(
        """SELECT football.product_history_fixture_conflicts(
                   fixture_id,kickoff_at,home_team_id,away_team_id)
             FROM football.product_effective_fixtures WHERE fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    return row is not None and bool(row[0])


def _admit_identity(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    result: OfficialResult,
    fixture_id: UUID,
    evidence: dict[str, Any],
) -> bool:
    """Record the prospective crosswalk in the existing mapping and evidence stores."""
    provider = f"official_{scope['publisher_code']}"[:63]
    native = _native_key(scope, result)
    source = _source_snapshot(connection, scope, snapshot)
    inserted = connection.execute(
        """INSERT INTO football.match_provider_mappings
               (match_id,provider_id,provider_match_id,valid_from,first_seen_at,last_seen_at,
                mapping_method,mapping_confidence,source_snapshot_id)
           SELECT %s,p.id,%s,statement_timestamp(),%s,%s,'explicit_crosswalk',1,%s
             FROM football.providers p WHERE p.code=%s
           ON CONFLICT DO NOTHING RETURNING id""",
        (fixture_id, native, snapshot["acquired_at"], snapshot["acquired_at"], source, provider),
    ).fetchone()
    if inserted is None:
        current = connection.execute(
            """SELECT m.match_id FROM football.match_provider_mappings m
                 JOIN football.providers p ON p.id=m.provider_id
                WHERE p.code=%s AND m.provider_match_id=%s AND m.valid_to IS NULL
                  AND m.valid_from<=statement_timestamp()""",
            (provider, native),
        ).fetchone()
        if current != (fixture_id,):
            raise ValueError("Official fixture crosswalk changed during admission")
        return False
    proof = evidence | {
        "official_snapshot_id": str(snapshot["snapshot_id"]),
        "official_snapshot_sha256": snapshot["sha256"],
    }
    connection.execute(
        """INSERT INTO football.product_provider_mapping_decisions
               (semantic_sha256,provider_code,provider_match_id,candidate_fixture_id,
                disposition,reason,evidence,source_snapshot_id,observed_at)
           VALUES (%s,%s,%s,%s,'AUTO_ACCEPTED',
                   'official native fixture corroborated by retained schedule',%s,%s,%s)""",
        (
            sha256_json([provider, native, str(fixture_id), proof]),
            provider,
            native,
            fixture_id,
            Jsonb(proof),
            source,
            snapshot["acquired_at"],
        ),
    )
    return True


def _observe(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    source_snapshot: UUID,
    fixture_id: UUID,
    result: OfficialResult,
) -> None:
    provider = f"official_{scope['publisher_code']}"[:63]
    semantic = sha256_json(
        {
            "provider": provider,
            "match": result.key,
            "fixture": str(fixture_id),
            "score": [result.home_goals, result.away_goals],
            "basis": result.score_basis,
            "snapshot": snapshot["sha256"],
        }
    )
    connection.execute(
        """INSERT INTO football.product_provider_fixture_observations (
               semantic_sha256, provider_code, provider_match_id, provider_competition_id,
               canonical_fixture_id, source_snapshot_id, kickoff_at, canonical_status,
               provider_status, home_score, away_score, observed_at, stale_after,
               provider_competition_name, provider_home_team_name, provider_away_team_name,
               last_fetched_at, result_score_basis)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'FINISHED','OFFICIAL_FINAL',%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (semantic_sha256) DO NOTHING""",
        (
            semantic,
            provider,
            _native_key(scope, result),
            scope["scope_code"],
            fixture_id,
            source_snapshot,
            result.kickoff_at,
            result.home_goals,
            result.away_goals,
            snapshot["acquired_at"],
            snapshot["acquired_at"] + timedelta(days=1),
            scope["name"],
            result.home,
            result.away,
            snapshot["acquired_at"],
            result.score_basis,
        ),
    )


def _apply_history(
    connection: Connection[Any],
    fixture_id: UUID,
    result: OfficialResult,
    provider: str,
    source: UUID,
) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            """UPDATE football.product_team_match_history
                  SET home_goals=%s, away_goals=%s, source_provider_code=%s, source_snapshot_id=%s
                WHERE fixture_id=%s AND (home_goals, away_goals, source_provider_code)
                      IS DISTINCT FROM (%s, %s, %s)""",
            (
                result.home_goals,
                result.away_goals,
                provider,
                source,
                fixture_id,
                result.home_goals,
                result.away_goals,
                provider,
            ),
        )
        if cursor.rowcount:
            return cursor.rowcount
        cursor.execute(
            """INSERT INTO football.product_team_match_history (
                   fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                   home_goals, away_goals, source_provider_code, source_snapshot_id,
                   source_kickoff_precision)
               SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                      %s, %s, %s, %s, 'EXACT'
                 FROM football.product_effective_fixtures WHERE fixture_id=%s
               ON CONFLICT (fixture_id) DO NOTHING""",
            (result.home_goals, result.away_goals, provider, source, fixture_id),
        )
        return cursor.rowcount


def _apply_standings(connection: Connection[Any], fixture_id: UUID) -> int:
    row = connection.execute(
        """SELECT f.competition_id,m.season_id,c.season_label FROM football.product_fixtures f
             JOIN football.matches m ON m.id=f.fixture_id
             JOIN football.product_competitions c ON c.competition_id=f.competition_id
            WHERE f.fixture_id=%s AND c.competition_type='LEAGUE'""",
        (fixture_id,),
    ).fetchone()
    if row is None:
        return 0
    competition, season, season_label = row
    # The serving table has one season per competition. An older result still
    # updates history but must never republish an older league table.
    if (
        not season_label.isdecimal()
        or stable_id("season", competition, int(season_label)) != season
    ):
        return 0
    sources = {
        source
        for (source,) in connection.execute(
            "SELECT DISTINCT source_provider_code FROM football.product_standings "
            "WHERE competition_id=%s",
            (competition,),
        )
    }
    if sources - {DERIVED}:
        return 0
    return calculate_standings(connection, competition, season, datetime.now(UTC))


def apply(
    connection: Connection[Any],
    decision_id: UUID,
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    result: OfficialResult,
    decision: Decision,
) -> bool:
    """Apply one RECOVER or CORRECT decision once; False when canonical state moved on."""
    assert decision.fixture_id is not None
    fixture_id = decision.fixture_id
    if connection.execute(
        "SELECT 1 FROM football.official_result_applications WHERE decision_id=%s", (decision_id,)
    ).fetchone():
        return False
    connection.execute("SELECT set_config('matchforge.official_result_writer','on',true)")
    provider = f"official_{scope['publisher_code']}"[:63]
    source = _source_snapshot(connection, scope, snapshot)
    status, home, away, basis = decision.canonical
    updated = connection.execute(
        """UPDATE football.product_fixtures
              SET status='FINISHED', home_score=%s, away_score=%s,
                  result_score_basis='REGULATION_90', updated_at=statement_timestamp()
            WHERE fixture_id=%s AND (status, home_score, away_score, result_score_basis)
                  IS NOT DISTINCT FROM (%s, %s, %s, %s)""",
        (result.home_goals, result.away_goals, fixture_id, status, home, away, basis),
    ).rowcount
    if not updated:
        connection.execute("SELECT set_config('matchforge.official_result_writer','',true)")
        return False
    _observe(connection, scope, snapshot, source, fixture_id, result)
    history = _apply_history(connection, fixture_id, result, provider, source)
    # Requalify the official history before rebuilding standings. The application
    # becomes effective in this transaction, so secondary disagreement is resolved.
    connection.execute(
        """UPDATE football.product_result_quarantines
              SET released_at=clock_timestamp(), release_reason='VERIFIED_OFFICIAL_RESULT'
            WHERE fixture_id=%s AND reason='PROVIDER_FINAL_DISAGREEMENT'
              AND released_at IS NULL""",
        (fixture_id,),
    )
    standings = _apply_standings(connection, fixture_id)
    connection.execute(
        """INSERT INTO football.official_result_applications
           (decision_id, fixture_id, home_score, away_score, source_snapshot_id,
            official_acquired_at, history_rows, standings_rows)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            decision_id,
            fixture_id,
            result.home_goals,
            result.away_goals,
            source,
            snapshot["acquired_at"],
            history,
            standings,
        ),
    )
    _record_automatic_review(connection, decision_id, decision, result)
    connection.execute("SELECT set_config('matchforge.official_result_writer','',true)")
    return True


_REVIEW_CONFLICT = {
    "AMBIGUOUS": "IDENTITY_UNVERIFIED",
    "HELD": "OFFICIAL_RECORD_CONFLICT",
    "BASIS_MISMATCH": "SCORE_BASIS_CONFLICT",
    "NOT_APPLICABLE": "OFFICIAL_RECORD_CONFLICT",
}


def _review(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    result: OfficialResult,
    decision: Decision,
) -> int:
    """Register the official result as evidence on each fixture a reviewer must decide."""
    proof = decision.evidence or {}
    unverified_identity = bool(proof.get("identity_unverified"))
    unverified_final = unverified_identity or bool(proof.get("revision_unverified"))
    conflict = (
        "IDENTITY_UNVERIFIED" if unverified_identity else _REVIEW_CONFLICT.get(decision.outcome)
    )
    if conflict is None or (
        decision.outcome == "NOT_APPLICABLE" and decision.canonical[0] in _OPEN
    ):
        return 0
    fixtures = (
        [UUID(item) for item in (decision.evidence or {}).get("candidates", [])]
        if decision.fixture_id is None
        else [decision.fixture_id]
    )
    evidence = {
        "summary": f"{scope['publisher_name']} reports {result.home} {result.home_goals}-"
        f"{result.away_goals} {result.away} on {result.day}. {decision.reason}.",
        "conflict": conflict,
        "claims": [
            {
                "claim_id": f"official-{scope['publisher_code']}"[:64].replace("_", "-"),
                "source": f"{scope['publisher_name']}: {scope['name']}"[:200],
                "authority": "OFFICIAL",
                "home": result.home_goals,
                "away": result.away_goals,
                "score_basis": result.score_basis,
                "finality": "UNKNOWN"
                if unverified_final or decision.outcome == "AMBIGUOUS"
                else "FINAL",
                "note": "As published by the organizer in its results; appeals are not checked.",
                "citations": [
                    {
                        "url": snapshot["url"],
                        "title": scope["name"][:300],
                        "sha256": snapshot["sha256"],
                        "retrieved_at": snapshot["acquired_at"].isoformat(),
                    }
                ],
            }
        ],
        "authority_scope": f"{scope['publisher_name']}, {scope['name']}"[:500],
        "native_crosswalk": (
            f"Official match {result.native_id}" if result.native_id else "No native match ID"
        ),
    }
    added = 0
    for fixture in fixtures:
        added += int(result_review.register(connection, fixture, evidence, WRITER) is not None)
    return added


def _snapshot(
    connection: Connection[Any], scope: dict[str, Any], snapshot_id: str | None
) -> dict[str, Any] | None:
    """The scope's given snapshot, or its latest one."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """SELECT snapshot_id, url, sha256, raw_path, acquired_at
                 FROM football.official_source_snapshots
                WHERE publisher_code=%s AND scope_code=%s
                  AND (%s::uuid IS NULL OR snapshot_id=%s::uuid)
                ORDER BY acquired_at DESC LIMIT 1""",
            (scope["publisher_code"], scope["scope_code"], snapshot_id, snapshot_id),
        ).fetchone()


_SCOPE_FIELDS = (
    "status",
    "competition_id",
    "score_basis",
    "url",
    "adapter",
    "kickoff_timezone",
    "extraction",
    "season_label",
    "gender",
    "competition_type",
)


def _require_current_scope(connection: Connection[Any], scope: dict[str, Any]) -> None:
    current = connection.execute(
        """SELECT status,competition_id,score_basis,url,adapter,kickoff_timezone,extraction,
                  season_label,gender,competition_type
             FROM football.official_source_scopes
            WHERE publisher_code=%s AND scope_code=%s FOR SHARE""",
        (scope["publisher_code"], scope["scope_code"]),
    ).fetchone()
    if scope["status"] != "ENABLED" or current != tuple(scope.get(key) for key in _SCOPE_FIELDS):
        raise ValueError("Official source scope is disabled or changed since extraction")


def _requested_result(results: list[OfficialResult], native_id: str) -> OfficialResult:
    matching = [result for result in results if result.native_id == native_id]
    if len(matching) != 1:
        raise ValueError("Expected exactly one official final for the requested native ID")
    return matching[0]


def _checked_target(identified: Decision | UUID, target: tuple[UUID, str] | None) -> None:
    if target is not None and identified != target[0]:
        raise ValueError("Official result does not uniquely identify the requested fixture")


def _record_scoped_admission(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    result: OfficialResult,
    names: dict[str, set[UUID]],
    target: tuple[UUID, str],
    root: Path,
) -> bool:
    identified = identify(connection, scope["competition_id"], result, names)
    verifier = _prepare_identity(connection, scope, identified, result, root)
    with connection.transaction():
        _require_current_scope(connection, scope)
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        _checked_target(identify(connection, scope["competition_id"], result, names), target)
        evidence = identity_evidence(connection, scope, target[0], result, verifier)
        if evidence is None:
            raise ValueError("An exact, verified native fixture crosswalk is required")
        if _history_conflicts(connection, target[0]):
            raise ValueError("Fixture shares a kickoff and team with unresolved retained history")
        return _admit_identity(connection, scope, snapshot, result, target[0], evidence)


def _record_scoped_duplicate(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    result: OfficialResult,
    names: dict[str, set[UUID]],
    target: tuple[UUID, str],
    root: Path,
) -> int:
    identified = identify(connection, scope["competition_id"], result, names)
    verifier = _prepare_identity(connection, scope, identified, result, root)
    with connection.transaction():
        _require_current_scope(connection, scope)
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        identified = identify(connection, scope["competition_id"], result, names)
        prior = connection.execute(
            """SELECT representative_fixture_id FROM football.fixture_identity_resolutions
               WHERE member_fixture_id=%s AND active AND resolution_status='DUPLICATE_RESOLVED'""",
            (target[0],),
        ).fetchone()
        if prior == (identified,):
            return 0
        _checked_target(identified, target)
        evidence = identity_evidence(connection, scope, target[0], result, verifier)
        if evidence is None or result.score_basis != "REGULATION_90":
            raise ValueError("Duplicate resolution requires an exact, verified regulation final")
        proof = evidence | {
            "official_publisher": scope["publisher_code"],
            "official_scope": scope["scope_code"],
            "official_snapshot_id": str(snapshot["snapshot_id"]),
            "official_snapshot_sha256": snapshot["sha256"],
        }
        connection.execute("SELECT football.authorize_worker_publication()")
        resolved = resolve_official_scheduled_duplicate(
            connection,
            target[0],
            kickoff=result.kickoff_at,
            names=(result.home, result.away),
            score=(result.home_goals, result.away_goals),
            authority=proof,
        )
        if not resolved:
            raise ValueError("Official occurrence does not qualify the scheduled duplicate")
        return resolved


def reconcile_scope(
    connection: Connection[Any],
    scope: dict[str, Any],
    data_root: Path,
    *,
    parse: Callable[[bytes, dict[str, Any]], tuple[list[object], str]],
    allowed: bool,
    now: datetime | None = None,
    snapshot_id: str | None = None,
    target: tuple[UUID, str] | None = None,
    admit_only: bool = False,
    duplicate_only: bool = False,
    newer_native_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Reconcile one official snapshot (the latest by default); apply RECOVER/CORRECT if allowed.

    ``parse`` returns the observations and the extraction ID for retained bytes.
    Each official result is decided and applied in its own transaction. For
    newest-first replays, a later fixture record takes precedence even if it
    carries no usable final.
    """
    summary: dict[str, Any] = {
        "applied": 0,
        "admitted": 0,
        "decisions": 0,
        "replayed": 0,
        "reviews": 0,
    }
    outcomes: dict[str, int] = defaultdict(int)
    if scope.get("competition_id") is None or scope.get("score_basis") is None:
        return summary | {"skipped": "The scope has no mapped competition and score basis"}
    snapshot = _snapshot(connection, scope, snapshot_id)
    if snapshot is None:
        return summary | {"skipped": "No retained snapshot"}
    raw = (data_root / snapshot["raw_path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != snapshot["sha256"]:
        raise ValueError(f"Snapshot {snapshot['snapshot_id']} bytes do not match their checksum")
    observations, extraction_id = parse(raw, snapshot)
    names = team_names(connection, scope["competition_id"], gender=scope.get("gender"))
    moment = now or datetime.now(UTC)
    results = official_results(observations)
    if newer_native_ids is not None:
        results = [result for result in results if result.native_id not in newer_native_ids]
        newer_native_ids.update(
            item.fixture.provider_native_id
            for item in observations
            if isinstance(item, FixtureObservationV2) and item.fixture.provider_native_id
        )
    if target is not None:
        result = _requested_result(results, target[1])
        if duplicate_only:
            return summary | {
                "duplicates_resolved": _record_scoped_duplicate(
                    connection, scope, snapshot, result, names, target, data_root
                )
            }
        if admit_only:
            summary["admitted"] = int(
                _record_scoped_admission(
                    connection, scope, snapshot, result, names, target, data_root
                )
            )
            return summary
        results = [result]
    for result in results:
        identified = identify(connection, scope["competition_id"], result, names)
        verifier = _prepare_identity(connection, scope, identified, result, data_root)
        with connection.transaction():
            if allowed:
                _require_current_scope(connection, scope)
                acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
                identified = identify(connection, scope["competition_id"], result, names)
            _checked_target(identified, target)
            decision = (
                identified
                if isinstance(identified, Decision)
                else _decide_with_identity(
                    connection, scope, snapshot, identified, result, moment, verifier
                )
            )
            outcomes[decision.outcome] += 1
            _reconcile_decision(
                connection, scope, snapshot, extraction_id, result, decision, allowed, summary
            )
    return summary | {
        "outcomes": dict(outcomes),
        "snapshot_id": str(snapshot["snapshot_id"]),
        "canonical_writes": "APPLIED" if allowed else "PLANNED",
    }


def _reconcile_decision(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    extraction_id: str,
    result: OfficialResult,
    decision: Decision,
    allowed: bool,
    summary: dict[str, Any],
) -> None:
    decision_id, new = _record(connection, scope, snapshot, extraction_id, result, decision)
    summary["decisions" if new else "replayed"] += 1
    if new:
        summary["reviews"] += _review(connection, scope, snapshot, result, decision)
    if allowed and decision.outcome in APPLY:
        assert decision.fixture_id is not None and decision.evidence is not None
        summary["admitted"] += int(
            _admit_identity(
                connection, scope, snapshot, result, decision.fixture_id, decision.evidence
            )
        )
        summary["applied"] += int(apply(connection, decision_id, scope, snapshot, result, decision))


def _approved_snapshot(
    connection: Connection[Any], fixture_id: UUID, result: OfficialResult, digest: str
) -> bool:
    row = connection.execute(
        """SELECT 1 FROM football.product_result_review_status s
            WHERE s.fixture_id=%s AND s.status='RESOLVED_VERIFIED' AND s.decision_actor<>%s
              AND (s.approved->>'home',s.approved->>'away',s.approved->>'score_basis')
                =(%s,%s,%s)
              AND EXISTS (
                  SELECT 1 FROM football.product_result_review_revisions r
                  CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'claims') claim
                  CROSS JOIN LATERAL jsonb_array_elements(claim->'citations') citation
                  WHERE r.case_id=s.case_id AND r.origin='REGISTERED'
                    AND r.recorded_at<=s.decided_at AND claim->>'claim_id'=s.approved->>'claim_id'
                    AND (claim->>'home',claim->>'away',claim->>'score_basis')
                       = (s.approved->>'home',s.approved->>'away',s.approved->>'score_basis')
                    AND claim->>'authority'='OFFICIAL' AND claim->>'finality'='FINAL'
                    AND citation->>'sha256'=%s)""",
        (
            fixture_id,
            WRITER,
            str(result.home_goals),
            str(result.away_goals),
            result.score_basis,
            digest,
        ),
    ).fetchone()
    return row is not None


def _revision_conflict(
    connection: Connection[Any],
    decision: Decision,
    snapshot: dict[str, Any],
    result: OfficialResult,
) -> Decision:
    """Acquisition time can order replays, but cannot establish organizer supersession."""
    prior = connection.execute(
        """SELECT home,away,acquired_at FROM (
             SELECT home_score AS home,away_score AS away,official_acquired_at AS acquired_at
               FROM football.official_result_applications WHERE fixture_id=%(fixture)s
             UNION ALL
             SELECT d.official_home,d.official_away,s.acquired_at
               FROM football.official_result_decisions d
               JOIN football.official_source_snapshots s USING(snapshot_id)
              WHERE d.fixture_id=%(fixture)s AND d.outcome='CONFIRMED'
                AND d.score_basis='REGULATION_90' AND d.evidence ? 'corroborating_mapping_id'
           ) verified ORDER BY acquired_at DESC,home,away LIMIT 1""",
        {"fixture": decision.fixture_id},
    ).fetchone()
    if prior is None or prior[:2] == (result.home_goals, result.away_goals):
        return decision
    if prior[2] >= snapshot["acquired_at"]:
        return replace(
            decision, outcome="STALE", reason="A newer verified official result is retained"
        )
    assert decision.fixture_id is not None
    if _approved_snapshot(connection, decision.fixture_id, result, snapshot["sha256"]):
        return decision
    return replace(
        decision,
        outcome="HELD",
        reason="The official score changed without evidence of supersession",
        evidence=(decision.evidence or {}) | {"revision_unverified": True},
    )


def _decide_with_identity(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    fixture_id: UUID,
    result: OfficialResult,
    now: datetime,
    verifier: RetainedIdentityVerifier | None,
) -> Decision:
    decision = decide(connection, fixture_id, result, now)
    evidence = identity_evidence(connection, scope, fixture_id, result, verifier)
    if evidence is None and decision.outcome in APPLY:
        return replace(
            decision,
            outcome="HELD",
            reason="An exact, verified native fixture crosswalk is required",
            evidence={"identity_unverified": True},
        )
    qualified = replace(decision, evidence=evidence)
    if decision.outcome in APPLY:
        if _history_conflicts(connection, fixture_id):
            return replace(
                qualified,
                outcome="HELD",
                reason="Fixture shares a kickoff and team with unresolved retained history",
                evidence=(qualified.evidence or {}) | {"identity_unverified": True},
            )
        reviewed = _review_decision(connection, qualified, result, snapshot)
        if reviewed.outcome in APPLY:
            return _revision_conflict(connection, reviewed, snapshot, result)
        return reviewed
    return qualified
