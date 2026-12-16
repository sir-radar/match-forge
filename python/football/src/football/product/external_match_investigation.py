"""Deep investigation, alias repair, live provider retrieval, and single-candidate revalidation."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol, cast
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row

from football.identity.names import normalize_team_name, similar_names
from football.product import competition_redirects
from football.product.api_football import (
    ApiFootballClient,
    ApiFootballError,
    PostgresApiFootballBudget,
)
from football.product.competition_identity import competition_name_variants
from football.product.competition_identity_aliases import (
    Root,
    register_competition_alias,
)
from football.product.external_match_context import (
    competition_context,
    competition_relation,
    name_form,
)
from football.product.external_prediction_association import (
    CURRENT_CONTEXT,
    accepted_fixture_agrees,
    contextual_refresh_hold,
)
from football.product.external_prediction_matching import POLICY_VERSION, SourcePrediction
from football.product.provider_admission import provider_permission
from football.product.resolution_external_bulk import (
    candidate_ids,
    disputed_fixtures,
    proposal,
)
from football.product.sync import FIXTURE_COMMIT_CHUNK, ProductSync
from football.product.team_identity_aliases import register_canonical_team_alias

RECOVERY_ACTOR = "external-match-recovery-v2"
CONTRADICTORY_TAGS = frozenset(
    {
        "COMPETITION_CONFLICT",
        "SEASON_CONFLICT",
        "CATEGORY_UNCONFIRMED",
        "KICKOFF_MISMATCH",
        "ORIENTATION_REVERSED",
        "QUARANTINED_OR_UNRESOLVED_FIXTURE",
    }
)


@dataclass(slots=True)
class LiveRetrievalResult:
    """Outcome of querying live providers for missing fixtures."""

    providers_consulted: list[dict[str, Any]] = field(default_factory=list)
    fixtures_admitted: int = 0
    missing_fixtures_recovered: int = 0
    provider_lookup_failures: int = 0


class LiveFixtureRetriever(Protocol):
    """Pluggable provider retriever for missing external fixtures."""

    def retrieve_missing(
        self,
        connection: Connection[Any],
        data_root: Path,
        requests: Sequence[SourcePrediction],
    ) -> LiveRetrievalResult: ...


def _api_football_league_seasons(
    connection: Connection[Any],
    requests: Sequence[SourcePrediction],
) -> tuple[dict[tuple[int, int], list[date]], list[date]]:
    """Map missing predictions to API-Football (league_id, season) date ranges or fallback dates."""
    if not requests:
        return {}, []
    rows = connection.execute(
        """SELECT c.name, c.country, m.provider_competition_id, s.start_date
           FROM football.competition_provider_mappings m
           JOIN football.providers p ON p.id = m.provider_id
           JOIN football.product_competitions c ON c.competition_id = m.competition_id
           LEFT JOIN football.seasons s ON s.competition_id = c.competition_id
           WHERE p.code = 'api_football'
             AND m.valid_to IS NULL
             AND m.mapping_confidence = 1""",
    ).fetchall()
    by_league: dict[tuple[int, int], list[date]] = defaultdict(list)
    unmapped_days: set[date] = set()
    for req in requests:
        matched_league = _match_api_football_league(req, rows)
        if matched_league is None:
            unmapped_days.add(req.prediction_date)
            continue
        league_id, season_year = matched_league
        by_league[(league_id, season_year)].append(req.prediction_date)
    return by_league, sorted(unmapped_days)


def _match_api_football_league(
    req: SourcePrediction, rows: Sequence[tuple[Any, ...]]
) -> tuple[int, int] | None:
    req_variants = competition_name_variants(req.competition)
    for comp_name, _country, provider_comp_id, start_date in rows:
        if not provider_comp_id or not str(provider_comp_id).isdigit():
            continue
        if competition_name_variants(str(comp_name)) & req_variants:
            season_year = start_date.year if start_date else _infer_season_year(req.prediction_date)
            return int(provider_comp_id), season_year
    return None


def _infer_season_year(day: date) -> int:
    return day.year if day.month >= 7 else day.year - 1


class DefaultLiveFixtureRetriever:
    """Budget- and permission-aware live fixture retriever using API-Football range queries."""

    def __init__(self, client: ApiFootballClient | None = None) -> None:
        self._client = client

    def retrieve_missing(
        self,
        connection: Connection[Any],
        data_root: Path,
        requests: Sequence[SourcePrediction],
    ) -> LiveRetrievalResult:
        result = LiveRetrievalResult()
        if not requests:
            return result
        if not self._provider_permitted(connection, "api_football"):
            result.providers_consulted.append(
                {"provider": "api_football", "status": "SKIPPED_NOT_PERMITTED"}
            )
            return result
        client = self._resolve_client(connection)
        if client is None:
            result.providers_consulted.append(
                {"provider": "api_football", "status": "UNCONFIGURED"}
            )
            return result
        sync = ProductSync(connection, client, data_root, data_root / "model-artifact.json")
        by_league, unmapped_days = _api_football_league_seasons(connection, requests)
        for (league_id, season_year), days in sorted(by_league.items()):
            self._fetch_range(connection, sync, client, league_id, season_year, days, result)
        for day in unmapped_days:
            self._fetch_date(connection, sync, client, day, result)
        return result

    def _provider_permitted(self, connection: Connection[Any], provider: str) -> bool:
        fetch_perm = provider_permission(connection, provider, "FETCH")
        canon_perm = provider_permission(connection, provider, "CANONICAL")
        return fetch_perm.allows("STAGING_ONLY") and canon_perm.allows("FULL")

    def _resolve_client(self, connection: Connection[Any]) -> ApiFootballClient | None:
        if self._client is not None:
            return self._client
        api_key = os.environ.get("MATCHFORGE_API_FOOTBALL_KEY", "").strip()
        if not api_key:
            return None
        dsn = connection.info.dsn
        budget = PostgresApiFootballBudget(dsn)
        return ApiFootballClient(api_key, request_budget=budget)

    def _fetch_range(
        self,
        connection: Connection[Any],
        sync: ProductSync,
        client: ApiFootballClient,
        league_id: int,
        season_year: int,
        days: Sequence[date],
        result: LiveRetrievalResult,
    ) -> None:
        min_day = min(days) - timedelta(days=1)
        max_day = max(days) + timedelta(days=1)
        try:
            response = client.fixtures_for_range(
                league_id, season_year, min_day, max_day, paginate=True
            )
        except (ApiFootballError, RuntimeError) as error:
            result.provider_lookup_failures += 1
            result.providers_consulted.append(
                {
                    "provider": "api_football",
                    "mode": "RANGE",
                    "league_id": league_id,
                    "season": season_year,
                    "from": min_day.isoformat(),
                    "to": max_day.isoformat(),
                    "status": "FAILED",
                    "error": str(error),
                }
            )
            return
        admitted = self._admit_response(
            connection, sync, f"recovery-range-{league_id}-{season_year}-{min_day}", response
        )
        result.fixtures_admitted += admitted
        if admitted > 0:
            result.missing_fixtures_recovered += 1
        result.providers_consulted.append(
            {
                "provider": "api_football",
                "mode": "RANGE",
                "league_id": league_id,
                "season": season_year,
                "from": min_day.isoformat(),
                "to": max_day.isoformat(),
                "status": "OK",
                "rows": len(response.rows),
                "admitted": admitted,
            }
        )

    def _fetch_date(
        self,
        connection: Connection[Any],
        sync: ProductSync,
        client: ApiFootballClient,
        day: date,
        result: LiveRetrievalResult,
    ) -> None:
        try:
            response = client.fixtures_for_date(day, paginate=True)
        except (ApiFootballError, RuntimeError) as error:
            result.provider_lookup_failures += 1
            result.providers_consulted.append(
                {
                    "provider": "api_football",
                    "mode": "DATE",
                    "date": day.isoformat(),
                    "status": "FAILED",
                    "error": str(error),
                }
            )
            return
        admitted = self._admit_response(connection, sync, f"recovery-date-{day}", response)
        result.fixtures_admitted += admitted
        if admitted > 0:
            result.missing_fixtures_recovered += 1
        result.providers_consulted.append(
            {
                "provider": "api_football",
                "mode": "DATE",
                "date": day.isoformat(),
                "status": "OK",
                "rows": len(response.rows),
                "admitted": admitted,
            }
        )

    def _admit_response(
        self,
        connection: Connection[Any],
        sync: ProductSync,
        label: str,
        response: Any,
    ) -> int:
        if not response.rows:
            return 0
        with connection.transaction():
            snapshot = sync._record_response(label, response)
        admitted = 0
        for start in range(0, len(response.rows), FIXTURE_COMMIT_CHUNK):
            chunk = response.rows[start : start + FIXTURE_COMMIT_CHUNK]
            with connection.transaction():
                stored = sync._store_fixtures(
                    chunk,
                    snapshot,
                    response.fetched_at,
                    persist_new_fixtures=True,
                )
                admitted += len(stored)
        return admitted


def reconcile_aliases_for_prediction(
    connection: Connection[Any],
    source: SourcePrediction,
    evidence: Mapping[str, Any] | None,
    *,
    known_teams: Mapping[str, tuple[UUID, ...]] | None = None,
    roots: Mapping[UUID, Root] | None = None,
    countries: frozenset[str] | None = None,
) -> dict[str, int]:
    """Safely establish corroborated team or competition aliases from candidate evidence."""
    repaired = {"team_aliases_repaired": 0, "competition_aliases_repaired": 0}
    candidates = (evidence or {}).get("candidates") or []
    if not candidates:
        return repaired
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("SELECT football.authorize_worker_publication()")
        for candidate in candidates:
            repaired["team_aliases_repaired"] += _repair_candidate_team_alias(
                cursor, source, candidate, known_teams
            )
    if roots is not None and countries is not None:
        repaired["competition_aliases_repaired"] += _repair_candidate_competition_alias(
            connection, source, candidates, roots, countries
        )
    return repaired


def _repair_candidate_team_alias(
    cursor: Any,
    source: SourcePrediction,
    candidate: Mapping[str, Any],
    known_teams: Mapping[str, tuple[UUID, ...]] | None,
) -> int:
    if (
        candidate.get("orientation") == "REVERSED"
        or candidate.get("competition_relation") == "CONFLICT"
        or candidate.get("season_relation") in {"CONFLICT", "UNKNOWN"}
        or candidate.get("date_relation") not in {"EXACT_KICKOFF", "SAME_DAY"}
        or candidate.get("identity_status") != "VERIFIED"
    ):
        return 0
    home_rule = candidate.get("home_rule")
    away_rule = candidate.get("away_rule")
    if (home_rule == "EXACT") == (away_rule == "EXACT"):
        return 0
    unmatched_side = "away" if home_rule == "EXACT" else "home"
    if candidate.get(f"{unmatched_side}_rule") is not None:
        return 0
    printed = source.away_team if unmatched_side == "away" else source.home_team
    catalogue_name = str(candidate.get(f"{unmatched_side}_team") or "")
    team_id_raw = candidate.get(f"{unmatched_side}_team_id")
    comp_id_raw = candidate.get("competition_id")
    if not team_id_raw or not comp_id_raw or not catalogue_name:
        return 0
    team_id = UUID(str(team_id_raw))
    comp_id = UUID(str(comp_id_raw))
    # Strictly protect women's, youth, and reserve team categories.
    if name_form(printed).markers != name_form(catalogue_name).markers:
        return 0
    normalized_printed = normalize_team_name(printed)
    normalized_cat = normalize_team_name(catalogue_name)
    if not normalized_printed or not normalized_cat:
        return 0
    if known_teams and any(owner != team_id for owner in known_teams.get(normalized_printed, ())):
        return 0
    if not similar_names({normalized_printed}, {normalized_cat}):
        return 0
    register_canonical_team_alias(
        cursor,
        team_id=team_id,
        alias_name=printed,
        alias_kind="PROVIDER_LABEL",
        confidence="CORROBORATED",
        provenance=f"Corroborated by exact opponent on {source.prediction_date.isoformat()}",
        recorded_by=RECOVERY_ACTOR,
        provider_code=source.source_code,
        competition_id=comp_id,
        country=candidate.get("competition_country"),
        evidence={"source_code": source.source_code, "fixture_id": candidate.get("fixture_id")},
    )
    return 1


def _repair_candidate_competition_alias(
    connection: Connection[Any],
    source: SourcePrediction,
    candidates: Sequence[Mapping[str, Any]],
    roots: Mapping[UUID, Root],
    countries: frozenset[str],
) -> int:
    if not source.competition.strip():
        return 0
    context = competition_context(source.competition, countries)
    if not context.known:
        return 0
    repaired = 0
    with connection.transaction():
        for candidate in candidates:
            if (
                candidate.get("home_rule") != "EXACT"
                or candidate.get("away_rule") != "EXACT"
                or candidate.get("orientation") == "REVERSED"
                or candidate.get("date_relation") not in {"EXACT_KICKOFF", "SAME_DAY"}
                or candidate.get("competition_relation") == "CONFLICT"
            ):
                continue
            comp_id_raw = candidate.get("competition_id")
            if not comp_id_raw:
                continue
            root = roots.get(UUID(str(comp_id_raw)))
            if root is None:
                continue
            relation = competition_relation(
                context,
                name=root.name,
                country=root.country,
                competition_type=root.competition_type,
                division=root.division,
            )
            if relation == "CONFLICT":
                continue
            alias_label = (
                " ".join(context.name) if context.country and context.name else source.competition
            )
            outcome = register_competition_alias(
                connection,
                root,
                roots.values(),
                alias_label,
                kind="PROVIDER_LABEL",
                confidence="CORROBORATED",
                provenance=(
                    f"Corroborated by exact teams on {source.prediction_date.isoformat()}"
                ),
                evidence={
                    "source_code": source.source_code,
                    "fixture_id": candidate.get("fixture_id"),
                },
                provider_code=source.source_code,
            )
            if outcome == "REGISTERED":
                repaired += 1
    return repaired


def auto_associate_single_recommendation(
    connection: Connection[Any],
    prediction_id: UUID,
    *,
    disputed: set[str] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Revalidate and auto-associate a prediction with exactly one eligible recommendation."""
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        effective = cursor.execute(
            """SELECT ep.effective_match_status, identity.conflicting,
                      result.settlement_state IN ('WON', 'LOST', 'VOID') AS finalized,
                      coalesce(work.generation > work.completed_generation, false)
                          AS refresh_pending
               FROM football.external_prediction_effective ep
               JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
               LEFT JOIN football.external_prediction_current_results result USING (prediction_id)
               LEFT JOIN football.external_prediction_refresh_work work USING (prediction_id)
               WHERE ep.prediction_id = %s""",
            (prediction_id,),
        ).fetchone()
        if effective is None:
            return False, "NOT_FOUND", {}
        current = cursor.execute(CURRENT_CONTEXT, (prediction_id,)).fetchone()
        terminal = cursor.execute(
            "SELECT disposition FROM football.resolution_terminal_cases WHERE case_key = %s",
            (f"external_prediction:{prediction_id}",),
        ).fetchone()
        if terminal is not None:
            return False, "TERMINAL_CASE", {"disposition": terminal["disposition"]}
        hold = contextual_refresh_hold(effective, current)
        if hold is not None:
            return False, hold, {}
        if current is None or current["classification"] != "NEEDS_REVIEW":
            return False, "NOT_AWAITING_REVIEW", {}

        evidence = current["evidence"] or {}
        if disputed is None:
            disputed = disputed_fixtures(connection, candidate_ids(evidence))
        evaluated = proposal(
            {
                "classification": current["classification"],
                "basis": current["basis"],
                "policy_version": current["policy_version"],
                "evidence": evidence,
                "verified": effective["effective_match_status"] == "MATCHED",
                "refresh_pending": effective["refresh_pending"],
                "disputed": disputed,
            }
        )
        chosen_id = evaluated.get("fixture_id")
        chosen_candidate = _chosen_candidate(evidence, chosen_id)
        contradictions = _candidate_contradictions(chosen_candidate)
        if (
            not evaluated["eligible"]
            or evaluated["candidate_count"] != 1
            or not chosen_id
            or contradictions
        ):
            return (
                False,
                evaluated.get("blocker") or "CONTRADICTORY_EVIDENCE",
                {"proposal": evaluated, "contradictions": contradictions},
            )
        target_uuid = UUID(str(chosen_id))
        if effective["finalized"] and not accepted_fixture_agrees(
            cursor, prediction_id, target_uuid
        ):
            return (
                False,
                "FINALIZED_SETTLEMENT_CONFLICT",
                {"proposal": evaluated, "contradictions": ["ACCEPTED_SETTLEMENT_MISMATCH"]},
            )
        updated_evidence = {
            **evidence,
            "classification": "CONTEXTUAL_MATCH",
            "reason": "AUTO_MATCHED_SINGLE_RECOMMENDATION",
            "fixture_id": str(target_uuid),
            "policy_version": POLICY_VERSION,
            "auto_revalidation": {
                "previous_context_match_id": str(current["context_match_id"]),
                "previous_reason": evidence.get("reason"),
                "revalidated_by": RECOVERY_ACTOR,
                "candidate_count": 1,
            },
        }
        if chosen_candidate and chosen_candidate.get("date_relation"):
            updated_evidence["date_relation"] = chosen_candidate["date_relation"]
        _append_auto_match(cursor, prediction_id, current, updated_evidence)
        return True, "AUTO_MATCHED_SINGLE_RECOMMENDATION", {"fixture_id": str(target_uuid)}


def _chosen_candidate(
    evidence: Mapping[str, Any], chosen_id: str | None
) -> Mapping[str, Any] | None:
    if not chosen_id:
        return None
    for candidate in evidence.get("candidates") or []:
        if isinstance(candidate, Mapping) and str(candidate.get("effective_fixture_id")) == str(
            chosen_id
        ):
            return cast(Mapping[str, Any], candidate)
    return None


def _candidate_contradictions(candidate: Mapping[str, Any] | None) -> list[str]:
    if candidate is None:
        return []
    conflicts = [
        str(tag)
        for tag in candidate.get("conflicting_evidence") or []
        if str(tag) in CONTRADICTORY_TAGS
    ]
    if candidate.get("category_unconfirmed"):
        conflicts.append("CATEGORY_UNCONFIRMED")
    if candidate.get("orientation") == "REVERSED":
        conflicts.append("ORIENTATION_REVERSED")
    return sorted(set(conflicts))


def _append_auto_match(
    cursor: Any,
    prediction_id: UUID,
    current: Mapping[str, Any],
    evidence: dict[str, Any],
) -> None:
    from football.product.domain import sha256_json

    cursor.execute("SELECT football.authorize_worker_publication()")
    digest = sha256_json(evidence)
    candidates = sorted(
        {c["fixture_id"] for c in evidence.get("candidates") or []}
        | {c["effective_fixture_id"] for c in evidence.get("candidates") or []}
    )
    cursor.execute(
        """INSERT INTO football.external_prediction_context_matches
           (prediction_id, previous_context_match_id, policy_version, basis, classification,
            reason, fixture_id, candidate_fixture_ids, evidence, evidence_sha256)
           VALUES (%s, %s, %s, 'POLICY', 'CONTEXTUAL_MATCH', %s, %s, %s::uuid[], %s::jsonb, %s)""",
        (
            prediction_id,
            current["context_match_id"],
            POLICY_VERSION,
            "AUTO_MATCHED_SINGLE_RECOMMENDATION",
            evidence["fixture_id"],
            candidates,
            json.dumps(evidence, sort_keys=True),
            digest,
        ),
    )
    cursor.execute("SELECT football.enqueue_external_prediction_refresh(%s)", (prediction_id,))


def build_investigation_detail(
    *,
    source: SourcePrediction,
    evidence: Mapping[str, Any] | None,
    providers_consulted: Sequence[Mapping[str, Any]] = (),
    duplicate_detail: Mapping[str, Any] | None = None,
    contradictions: Sequence[str] = (),
    missing_evidence: str | None = None,
) -> dict[str, Any]:
    """Structured diagnostic summary explaining everything checked before escalating."""
    candidates = (evidence or {}).get("candidates") or []
    return {
        "candidates_examined": [
            {
                "fixture_id": c.get("fixture_id"),
                "effective_fixture_id": c.get("effective_fixture_id"),
                "home_rule": c.get("home_rule"),
                "away_rule": c.get("away_rule"),
                "competition_relation": c.get("competition_relation"),
                "season_relation": c.get("season_relation"),
                "date_relation": c.get("date_relation"),
                "identity_status": c.get("identity_status"),
            }
            for c in candidates[:10]
        ],
        "providers_consulted": list(providers_consulted),
        "team_checks": {
            "home_team": source.home_team,
            "away_team": source.away_team,
            "home_markers": sorted(name_form(source.home_team).markers),
            "away_markers": sorted(name_form(source.away_team).markers),
        },
        "competition_checks": {
            "source_competition": source.competition,
            "prediction_date": source.prediction_date.isoformat(),
        },
        "duplicate_checks": dict(duplicate_detail) if duplicate_detail else None,
        "contradictions": list(contradictions),
        "missing_evidence": missing_evidence or (evidence or {}).get("reason"),
    }


def run_alias_and_redirect_refresh(connection: Connection[Any]) -> dict[str, Any]:
    """Idempotently refresh identity aliases and proven competition redirects once per pass."""
    from football.product.competition_identity_aliases import refresh_identity_aliases

    # record_proven_copies manages its own transactions and commits internally.
    redirects = competition_redirects.record_proven_copies(connection)
    aliases = refresh_identity_aliases(connection)
    return {"redirects": redirects, "aliases": aliases}
