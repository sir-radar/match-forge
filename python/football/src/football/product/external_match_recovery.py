"""Self-healing recovery of external predictions that match several fixtures or none (#1207).

The matcher (``external_prediction_association``) decides; this module repairs what kept
it from deciding, then lets it decide again. ``recover`` runs after queued settlement,
after a provider sync and nightly. ``football.external_match_recovery`` holds one row per
open prediction, and is the only state:

- ``AMBIGUOUS`` (several fixtures): the Duplicate Resolver runs for the candidate fixtures
  only (``fixture_matchday_duplicates.resolve_fixtures``), under its own evidence rules.
- ``MISSING`` (no fixture, or one team only): a provider observation that is retained but
  not admitted, and that the matcher itself pairs with the prediction, is replayed through
  governed admission. Otherwise the case is diagnosed, never guessed.
- ``MISMATCH`` (one fixture, unconfirmed competition, category or date): matched again.

Nothing here creates an alias, changes an accepted mapping or picks between candidates.
A case is due when its facts change (reason, candidates, provider permissions) or its
backoff elapses; catalogue, alias, competition and resolution changes already queue the
prediction for matching through database triggers, which refreshes those facts.
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from psycopg import Connection, Error
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from football.identity.names import normalize_team_name
from football.identity.resolver import IdentityResolver
from football.product import pair_failures
from football.product.competition_geography import infer_competition_geography
from football.product.competition_identity import (
    competition_name_key,
    competition_scope,
    country_slug,
)
from football.product.competition_identity_aliases import Root, load_roots
from football.product.external_match_investigation import (
    DefaultLiveFixtureRetriever,
    LiveFixtureRetriever,
    auto_associate_single_recommendation,
    build_investigation_detail,
    reconcile_aliases_for_prediction,
    run_alias_and_redirect_refresh,
)
from football.product.external_prediction_association import (
    CURRENT_CONTEXT,
    ContextualCatalogueCache,
    canonical_alias_entries,
    contextual_refresh_hold,
    load_countries,
    load_known_team_index,
    source_facts,
    team_alias_entries,
)
from football.product.external_prediction_matching import (
    ACCEPTED_DATES,
    CandidateFixture,
    SourcePrediction,
    decide,
    search_window,
)
from football.product.external_prediction_recovery import reconcile_pending_prediction
from football.product.fixture_lineage import served_fixture_sql
from football.product.provider_admission import provider_permission

LOGGER = logging.getLogger(__name__)

# Providers whose retained observations may be admitted, strongest first.
PROVIDERS = ("soccerway", "fotmob", "pitchapi", "api_football", "espn")
CASE_LIMIT = 25
BUDGET = timedelta(seconds=45)
# How far the source's date may be wrong before the same pairing is another match.
DATE_SEARCH = timedelta(days=7)
# Two providers listing one match this far apart do not agree on it.
KICKOFF_AGREEMENT = timedelta(hours=2)
AMBIGUOUS_REASONS = ("MULTIPLE_CANDIDATES", "CANONICAL_IDENTITY_UNRESOLVED")
MISSING_REASONS = (
    "NO_CORRESPONDING_FIXTURE",
    "NO_FIXTURES_FOR_DATE",
    "ONE_TEAM_ONLY",
    "OPPONENT_UNCONFIRMED",
)
_LOCK = "external-match-recovery"

# Open decisions the automatic policy made. An owner review and a verified association
# are settled; a terminal case was closed by a recorded disposition.
_OPEN = """
SELECT c.prediction_id,
       CASE WHEN c.reason=ANY(%(ambiguous)s) THEN 'AMBIGUOUS'
            WHEN c.reason=ANY(%(missing)s) THEN 'MISSING'
            WHEN cardinality(c.candidate_fixture_ids)>1 THEN 'AMBIGUOUS'
            ELSE 'MISMATCH' END AS category,
       md5(concat_ws('|',c.reason,c.candidate_fixture_ids::text,%(access)s::text)) AS signature
FROM football.external_prediction_context_current c
JOIN football.external_prediction_effective e USING (prediction_id)
WHERE c.classification<>'CONTEXTUAL_MATCH' AND c.basis='POLICY'
  AND e.effective_match_status<>'MATCHED'
  AND NOT EXISTS (SELECT 1 FROM football.resolution_terminal_cases t
                  WHERE t.case_key='external_prediction:'||c.prediction_id)
"""

# A changed case is due at once, but never more than once in five minutes.
_TRACK = f"""
INSERT INTO football.external_match_recovery AS r (prediction_id,category,signature)
SELECT prediction_id,category,signature FROM ({_OPEN}) open
ON CONFLICT (prediction_id) DO UPDATE SET
    category=EXCLUDED.category,signature=EXCLUDED.signature,state='PENDING',cause=NULL,
    detail='{{}}',attempts=0,updated_at=clock_timestamp(),
    next_attempt_at=greatest(clock_timestamp(),r.last_attempt_at+interval '5 minutes')
WHERE r.signature<>EXCLUDED.signature OR r.state='RESOLVED'
"""  # noqa: S608 - fixed fragment above

_CLOSE = f"""
UPDATE football.external_match_recovery r
SET state='RESOLVED',updated_at=clock_timestamp()
WHERE r.state<>'RESOLVED'
  AND NOT EXISTS (SELECT 1 FROM ({_OPEN}) open WHERE open.prediction_id=r.prediction_id)
"""  # noqa: S608 - fixed fragment above

# Fewest attempts first, then nearest matchday: new and current cases never wait behind
# old ones, and an old case never starves because its attempts stay low.
_DUE = """
SELECT r.prediction_id,r.category,p.source_code,p.prediction_date,p.competition_text,
       p.home_team_text,p.away_team_text,c.evidence,c.candidate_fixture_ids
FROM football.external_match_recovery r
JOIN football.external_predictions p USING (prediction_id)
JOIN football.external_prediction_context_current c USING (prediction_id)
WHERE r.state IN ('PENDING','WAITING','NEEDS_REVIEW')
  AND (%(force_due)s OR r.next_attempt_at<=clock_timestamp())
  AND r.category=ANY(%(categories)s)
  AND (%(from_date)s::date IS NULL OR p.prediction_date>=%(from_date)s::date)
  AND (%(to_date)s::date IS NULL OR p.prediction_date<=%(to_date)s::date)
  AND (%(source)s::text IS NULL OR p.source_code=%(source)s::text)
ORDER BY r.attempts,abs(p.prediction_date-current_date),p.prediction_date DESC,r.prediction_id
"""

# 30 minutes, doubling to a day; a match long past is looked at weekly.
_ATTEMPT = """
UPDATE football.external_match_recovery r
SET attempts=r.attempts+1,last_attempt_at=clock_timestamp(),updated_at=clock_timestamp(),
    next_attempt_at=clock_timestamp()+CASE
        WHEN r.attempts>=6 AND p.prediction_date<current_date-14 THEN interval '7 days'
        ELSE least(interval '1 day',interval '30 minutes'*power(2,least(r.attempts,6))) END
FROM football.external_predictions p
WHERE p.prediction_id=r.prediction_id AND r.prediction_id=ANY(%s::uuid[])
"""


@dataclass(frozen=True, slots=True)
class _Outcome:
    """Why a case is still open after its repair ran."""

    state: str
    cause: str
    detail: dict[str, Any] = field(default_factory=dict)
    # Candidates were joined or a fixture admitted.
    repaired: bool = False


def _empty_summary() -> dict[str, Any]:
    return {
        "status": "COMPLETED",
        "records_checked": 0,
        "cases": 0,
        "auto_matched_single_recommendation": 0,
        "duplicate_groups_resolved": 0,
        "team_aliases_repaired": 0,
        "competition_aliases_repaired": 0,
        "missing_fixtures_recovered": 0,
        "fixtures_admitted": 0,
        "matched_after_recovery": 0,
        "repaired": 0,
        "matched": 0,
        "awaiting_evidence": 0,
        "owner_decision_required": 0,
        "provider_lookup_failures": 0,
        "skipped_already_resolved": 0,
        "skipped_owner_protected": 0,
        "open": {},
        "unresolved_reasons": {},
        "failed": 0,
    }


def recover(
    connection: Connection[Any],
    data_root: Path,
    *,
    limit: int = CASE_LIMIT,
    budget: timedelta = BUDGET,
    categories: Sequence[str] = ("AMBIGUOUS", "MISSING", "MISMATCH"),
    force_due: bool = False,
    from_date: date | None = None,
    to_date: date | None = None,
    source: str | None = None,
    live_retriever: LiveFixtureRetriever | None = None,
    skip_alias_refresh: bool = False,
) -> dict[str, Any]:
    """Repair and rematch the due cases, each committed on its own.

    Predictions of one match share one repair. Bounded by ``limit`` cases and ``budget``;
    what is left stays due. One recovery runs at a time; a second call reports BUSY.
    """
    summary = _empty_summary()
    _idle(connection)
    if not _scalar(connection, "SELECT pg_try_advisory_lock(hashtext(%s))", (_LOCK,)):
        return summary | {"status": "BUSY"}
    try:
        deadline = time.monotonic() + budget.total_seconds()
        if not skip_alias_refresh:
            run_alias_and_redirect_refresh(connection)
        levels = {code: provider_permission(connection, code, "CANONICAL") for code in PROVIDERS}
        allowed = [code for code in PROVIDERS if levels[code].allows("FULL")]
        _idle(connection)  # every write below must be its own transaction
        refresh_cases(connection, allowed)
        with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
            due = cursor.execute(
                _DUE,
                {
                    "categories": list(categories),
                    "force_due": force_due,
                    "from_date": from_date,
                    "to_date": to_date,
                    "source": source,
                },
            ).fetchall()
        retriever = live_retriever or DefaultLiveFixtureRetriever()
        admission = _Admission(connection, data_root, allowed, live_retriever=retriever)
        grouped = _cases(due)
        for case in grouped[:limit]:
            if time.monotonic() >= deadline:
                break
            summary["cases"] += 1
            summary["records_checked"] += len(case)
            _recover_case(connection, case, admission, summary)
        refresh_cases(connection, allowed)
        summary["due"] = max(0, len(grouped) - summary["cases"])
    finally:
        if not connection.closed:
            if connection.info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            _scalar(connection, "SELECT pg_advisory_unlock(hashtext(%s))", (_LOCK,))
    return summary


def recover_awaiting_fixture_reviews(
    connection: Connection[Any],
    data_root: Path,
    *,
    from_date: date | None = None,
    to_date: date | None = None,
    source: str | None = None,
    limit: int = 500,
    budget: timedelta = timedelta(minutes=5),
    live_retriever: LiveFixtureRetriever | None = None,
    skip_alias_refresh: bool = False,
) -> dict[str, Any]:
    """Bulk-recover all eligible Awaiting fixture review and open records across the dataset."""
    return recover(
        connection,
        data_root,
        limit=limit,
        budget=budget,
        force_due=True,
        from_date=from_date,
        to_date=to_date,
        source=source,
        live_retriever=live_retriever,
        skip_alias_refresh=skip_alias_refresh,
    )


def refresh_cases(connection: Connection[Any], allowed: Sequence[str]) -> None:
    """Track every open decision and close the cases whose decision settled."""
    facts = {"ambiguous": list(AMBIGUOUS_REASONS), "missing": list(MISSING_REASONS),
             "access": ",".join(allowed)}  # fmt: skip
    with connection.transaction():
        connection.execute(_TRACK, facts)
        connection.execute(_CLOSE, facts)


def _cases(due: Iterable[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Due predictions by the match they share: the same candidates, or the same print."""
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in due:
        key = (
            ("AMBIGUOUS", *sorted(map(str, row["candidate_fixture_ids"])))
            if row["category"] == "AMBIGUOUS"
            else (row["category"], row["source_code"], row["prediction_date"],
                  row["competition_text"], row["home_team_text"], row["away_team_text"])
        )  # fmt: skip
        grouped.setdefault(key, []).append(row)
    return list(grouped.values())


def _recover_case(
    connection: Connection[Any],
    case: list[dict[str, Any]],
    admission: _Admission,
    summary: dict[str, Any],
) -> None:
    ids = [row["prediction_id"] for row in case]
    _idle(connection)
    with connection.transaction():
        connection.execute(_ATTEMPT, (ids,))
    failures: list[dict[str, Any]] = []
    repairs: dict[str, Callable[[], _Outcome]] = {
        "AMBIGUOUS": lambda: _resolve_candidates(connection, case[0], summary),
        "MISSING": lambda: admission.recover(case[0], summary),
        "MISMATCH": lambda: _repair_mismatch(connection, case[0], admission, summary),
    }
    done, outcome = pair_failures.contain(
        connection, failures, "external_match_recovery", (), repairs[case[0]["category"]]
    )
    if not done or outcome is None:
        summary["failed"] += 1
        outcome = _Outcome("WAITING", f"RECOVERY_{failures[-1]['class']}", failures[-1])
    summary["repaired"] += outcome.repaired
    cache = ContextualCatalogueCache()
    for prediction_id in ids:
        _rematch(connection, prediction_id, outcome, cache, summary, admission=admission)


def _repair_mismatch(
    connection: Connection[Any],
    row: dict[str, Any],
    admission: _Admission,
    summary: dict[str, Any],
) -> _Outcome:
    """Repair team/competition aliases before re-evaluating a MISMATCH / NEEDS_REVIEW case."""
    source, roots, countries, known_teams = admission.context_for_alias_repair(row["prediction_id"])
    repaired = reconcile_aliases_for_prediction(
        connection,
        source,
        row["evidence"],
        known_teams=known_teams,
        roots=roots,
        countries=countries,
    )
    summary["team_aliases_repaired"] += repaired["team_aliases_repaired"]
    summary["competition_aliases_repaired"] += repaired["competition_aliases_repaired"]
    was_repaired = bool(
        repaired["team_aliases_repaired"] or repaired["competition_aliases_repaired"]
    )
    if len(row.get("candidate_fixture_ids") or ()) > 1:
        outcome = _resolve_candidates(connection, row, summary)
        if was_repaired and not outcome.repaired:
            return _Outcome(outcome.state, outcome.cause, outcome.detail, True)
        return outcome
    return _Outcome(
        "NEEDS_REVIEW",
        str(row["evidence"]["reason"]),
        {"alias_repairs": repaired},
        was_repaired,
    )


def _rematch(
    connection: Connection[Any],
    prediction_id: UUID,
    outcome: _Outcome,
    cache: ContextualCatalogueCache,
    summary: dict[str, Any],
    *,
    admission: _Admission | None = None,
) -> None:
    """Let the matcher decide again, auto-associate unique recommendations, and record status."""
    _idle(connection)
    for attempt in range(3):
        try:
            reconcile_pending_prediction(
                connection, prediction_id, datetime.now(UTC), catalogue_cache=cache
            )
            break
        except Error as error:
            if pair_failures.fatal(connection, error):
                raise
            if connection.info.transaction_status == TransactionStatus.INERROR:
                connection.rollback()
            if error.sqlstate == "55P03" and attempt < 2:
                time.sleep(0.1)
                continue
            LOGGER.warning("Rematch failed for %s (%s)", prediction_id, error.sqlstate)
            summary["failed"] += 1
            outcome = _Outcome("WAITING", "REMATCH_FAILED", {"sqlstate": error.sqlstate})
            break
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        effective = cursor.execute(
            """SELECT e.effective_match_status,identity.conflicting,
                      result.settlement_state IN ('WON','LOST','VOID') AS finalized
               FROM football.external_prediction_effective e
               JOIN football.external_prediction_fixture_identity identity USING (prediction_id)
               LEFT JOIN football.external_prediction_current_results result USING (prediction_id)
               WHERE e.prediction_id=%s""",
            (prediction_id,),
        ).fetchone()
        current = cursor.execute(CURRENT_CONTEXT, (prediction_id,)).fetchone()
        source = source_facts(cursor, prediction_id)
    assert effective is not None
    state, cause, detail = _resolve_rematch_state(
        connection, prediction_id, effective, current, source, outcome, summary, admission
    )
    with connection.transaction():
        connection.execute(
            """UPDATE football.external_match_recovery
               SET state=%s,cause=%s,detail=%s::jsonb,updated_at=clock_timestamp()
               WHERE prediction_id=%s""",
            (state, cause, json.dumps(detail, default=str, sort_keys=True), prediction_id),
        )
    if state != "RESOLVED":
        summary["open"][cause] = summary["open"].get(cause, 0) + 1
        summary["unresolved_reasons"][cause] = summary["unresolved_reasons"].get(cause, 0) + 1


def _resolve_rematch_state(
    connection: Connection[Any],
    prediction_id: UUID,
    effective: dict[str, Any],
    current: dict[str, Any] | None,
    source: SourcePrediction,
    outcome: _Outcome,
    summary: dict[str, Any],
    admission: _Admission | None,
) -> tuple[str, str, dict[str, Any]]:
    hold = contextual_refresh_hold(effective, current)
    if hold == "ALREADY_ASSOCIATED" or (
        current is not None and current["classification"] == "CONTEXTUAL_MATCH"
    ):
        summary["matched"] += 1
        if outcome.repaired:
            summary["matched_after_recovery"] += 1
        return "RESOLVED", "MATCHED", {"after": outcome.cause}
    auto_detail: dict[str, Any] = {}
    if hold is None and current is not None and current["classification"] == "NEEDS_REVIEW":
        auto_matched, _auto_reason, auto_detail = auto_associate_single_recommendation(
            connection, prediction_id
        )
        if auto_matched:
            summary["auto_matched_single_recommendation"] += 1
            summary["repaired"] += 1
            summary["matched"] += 1
            summary["matched_after_recovery"] += 1
            return (
                "RESOLVED",
                "AUTO_MATCHED_SINGLE_RECOMMENDATION",
                {
                    "after": outcome.cause,
                    **auto_detail,
                },
            )
    if hold is not None:
        if hold == "EXPLICIT_REVIEW":
            summary["skipped_owner_protected"] += 1
        return "HELD", hold, {"blocked_by": outcome.cause, **outcome.detail}
    detail = dict(outcome.detail)
    detail["investigation"] = build_investigation_detail(
        source=source,
        evidence=current["evidence"] if current else None,
        providers_consulted=admission.last_providers_consulted if admission else (),
        duplicate_detail={"clusters": detail["clusters"]} if detail.get("clusters") else None,
        contradictions=auto_detail.get("contradictions") or (),
        missing_evidence=outcome.cause,
    )
    if outcome.state == "NEEDS_REVIEW":
        summary["owner_decision_required"] += 1
    else:
        summary["awaiting_evidence"] += 1
    return outcome.state, outcome.cause, detail


def _resolve_candidates(
    connection: Connection[Any], row: dict[str, Any], summary: dict[str, Any] | None = None
) -> _Outcome:
    """Run the Duplicate Resolver for one prediction's candidates and keep its verdict."""
    from football.product.fixture_matchday_duplicates import resolve_fixtures

    candidates = [UUID(str(item)) for item in row["candidate_fixture_ids"]]
    result = resolve_fixtures(connection, candidates)
    remaining, dismissed = result["remaining"], result["dismissed"]
    repaired = bool(result["resolved"] or result["competition_redirects"])
    if summary is not None and repaired:
        summary["duplicate_groups_resolved"] += 1
    detail = {
        "resolved": result["resolved"],
        "competition_redirects": result["competition_redirects"],
        "served_candidates": result["served"],
        "clusters": [
            {key: item.get(key) for key in ("disposition", "fixture_ids", "refusal", "blockers")}
            for item in [*remaining, *({"disposition": "DISMISSED", **item} for item in dismissed)]
        ][:10],
        "failures": result["failures"][:5],
    }
    if result["failures"]:
        cause = f"DUPLICATE_RESOLUTION_{result['failures'][0]['class']}"
        return _Outcome("WAITING", cause, detail, repaired)
    if any(item.get("disposition") == "OWNER_DECISION" for item in remaining):
        return _Outcome("NEEDS_REVIEW", "DUPLICATE_NEEDS_OWNER", detail, repaired)
    if remaining:
        return _Outcome("WAITING", "DUPLICATE_AWAITING_EVIDENCE", detail, repaired)
    if dismissed:
        return _Outcome("NEEDS_REVIEW", "DISTINCT_FIXTURES", detail, repaired)
    return _Outcome("NEEDS_REVIEW", "CANDIDATES_NOT_DUPLICATES", detail, repaired)


# Held observations of the window with their mapped competition and teams. Names and
# aliases are read once per distinct team: per observation, the alias view scanned every
# team mapping (over 4 minutes for one day of 4,400 held observations, 13 December 2026).
_RETAINED = """
WITH held AS MATERIALIZED (
    SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
        o.provider_code, o.provider_match_id, o.provider_competition_id,
        o.provider_home_team_id, o.provider_away_team_id,
        o.provider_home_team_name, o.provider_away_team_name,
        o.kickoff_at, o.canonical_status, o.provider_status,
        o.home_score, o.away_score, o.match_minute, o.added_time, o.period,
        o.source_updated_at, o.observed_at, o.provider_competition_name,
        o.source_snapshot_id, o.result_score_basis, snapshot.provider_id
    FROM football.product_provider_fixture_observations o
    JOIN football.source_snapshots snapshot
      ON snapshot.id = o.source_snapshot_id AND snapshot.status = 'validated'
    WHERE o.provider_code = ANY(%(providers)s)
      AND o.canonical_fixture_id IS NULL
      AND o.kickoff_at >= %(start)s AND o.kickoff_at < %(end)s
      AND o.provider_home_team_name IS NOT NULL
      AND o.provider_away_team_name IS NOT NULL
    ORDER BY o.provider_code, o.provider_match_id, o.observed_at DESC, o.observation_id DESC
)
SELECT * FROM held
"""
# Provider teams and competitions resolve through IdentityResolver bindings
# (``_identify``), and each team's names through ``team_names``.
# The columns ``reconcile_retained_observation`` replays, in its order.
_REPLAY = (
    "provider_match_id", "provider_competition_id", "provider_home_team_id",
    "provider_away_team_id", "provider_home_team_name", "provider_away_team_name",
    "kickoff_at", "canonical_status", "provider_status", "home_score", "away_score",
    "match_minute", "added_time", "period", "source_updated_at", "observed_at",
    "provider_competition_name", "source_snapshot_id", "result_score_basis",
)  # fmt: skip


class _Admission:
    """Missing-fixture recovery from retained observations, aliases, and live providers."""

    def __init__(
        self,
        connection: Connection[Any],
        data_root: Path,
        allowed: list[str],
        *,
        live_retriever: LiveFixtureRetriever | None = None,
    ) -> None:
        self.connection = connection
        self.data_root = data_root
        self.allowed = allowed
        self._syncs: dict[str, Any] = {}
        self._held: dict[date, list[dict[str, Any]]] = {}
        self._catalogue = ContextualCatalogueCache()
        self._roots: dict[UUID, Root] | None = None
        self._live_retriever = live_retriever
        self.last_providers_consulted: list[dict[str, Any]] = []

    def context_for_alias_repair(
        self, prediction_id: UUID
    ) -> tuple[SourcePrediction, dict[UUID, Root], frozenset[str], Any]:
        with self.connection.transaction(), self.connection.cursor(row_factory=dict_row) as cursor:
            source = source_facts(cursor, prediction_id)
            if self._catalogue.countries is None:
                self._catalogue.countries = load_countries(cursor)
                self._catalogue.known_teams = load_known_team_index(cursor)
        if self._roots is None:
            with self.connection.transaction():
                self._roots = load_roots(self.connection)
        assert self._catalogue.countries is not None
        return source, self._roots, self._catalogue.countries, self._catalogue.known_teams

    def recover(self, row: dict[str, Any], summary: dict[str, Any] | None = None) -> _Outcome:
        source, roots, countries, known_teams = self.context_for_alias_repair(row["prediction_id"])
        near = _near_miss(row["evidence"])
        if near is not None:
            repaired_aliases = reconcile_aliases_for_prediction(
                self.connection,
                source,
                row["evidence"],
                known_teams=known_teams,
                roots=roots,
                countries=countries,
            )
            if summary is not None:
                summary["team_aliases_repaired"] += repaired_aliases["team_aliases_repaired"]
                summary["competition_aliases_repaired"] += repaired_aliases[
                    "competition_aliases_repaired"
                ]
            if (
                repaired_aliases["team_aliases_repaired"]
                or repaired_aliases["competition_aliases_repaired"]
            ):
                return _Outcome(
                    "WAITING", "ALIAS_REPAIRED", {"alias_repairs": repaired_aliases}, True
                )
        held = self._matching(source)
        if not held and self._live_retriever is not None:
            live = self._live_retriever.retrieve_missing(self.connection, self.data_root, [source])
            self.last_providers_consulted = live.providers_consulted
            if summary is not None:
                summary["fixtures_admitted"] += live.fixtures_admitted
                summary["missing_fixtures_recovered"] += live.missing_fixtures_recovered
                summary["provider_lookup_failures"] += live.provider_lookup_failures
            if live.fixtures_admitted > 0:
                self._held.clear()
                return _Outcome(
                    "WAITING",
                    "LIVE_FIXTURE_ADMITTED",
                    {"providers_consulted": live.providers_consulted},
                    True,
                )
            held = self._matching(source)
        if not held:
            return self._diagnose(source, near, prediction_id=row["prediction_id"])
        selected = _agreed(held, self.allowed)
        listed = [
            {key: item[key] for key in ("provider_code", "provider_match_id", "kickoff_at")}
            for item in held
        ]
        if selected is None:
            return _Outcome(
                "NEEDS_REVIEW", "PROVIDER_OBSERVATIONS_DISAGREE", {"observations": listed}
            )
        # One exact team already plays that day in the catalogue: the fixture probably
        # exists under another opponent name, so a new one would be its duplicate.
        fixture_id = self._admit(selected, create_missing=near is None)
        if fixture_id is not None:
            return _Outcome("WAITING", "ADMITTED_FIXTURE_NOT_MATCHED",
                            {"fixture_id": fixture_id, "observations": listed}, True)  # fmt: skip
        detail = {"observations": listed, **self._held_reason(selected), **(near or {})}
        return _Outcome(
            "WAITING", "TEAM_NAME_UNVERIFIED" if near else "HELD_IN_PROVIDER_VALIDATION", detail
        )

    def _matching(self, source: SourcePrediction) -> list[dict[str, Any]]:
        """Held observations the matcher pairs with the prediction, one per provider."""
        rows = self._observations(source.prediction_date)
        found = []
        for provider in self.allowed:
            candidates = {
                uuid5(NAMESPACE_URL, f"{provider}:{item['provider_match_id']}"): item
                for item in rows
                if item["provider_code"] == provider
            }
            if not candidates:
                continue
            decision = decide(
                source,
                [_held_candidate(key, item) for key, item in candidates.items()],
                self._catalogue.countries or frozenset(),
                known_teams=self._catalogue.known_teams,
            )
            if decision.fixture_id is not None:
                found.append(candidates[decision.fixture_id])
        return found

    def _observations(self, day: date) -> list[dict[str, Any]]:
        if day not in self._held:
            start, end = search_window(day)
            with (
                self.connection.transaction(),
                self.connection.cursor(row_factory=dict_row) as cursor,
            ):
                rows = cursor.execute(
                    _RETAINED, {"providers": self.allowed, "start": start, "end": end}
                ).fetchall()
                _identify(cursor, rows)
            for item in rows:
                item["country"] = item["country"] or self._provider_country(item)
            self._held[day] = rows
        return self._held[day]

    def _sync(self, provider: str) -> Any:
        from football.product.operational_provider_sync import OperationalProviderSync

        if provider not in self._syncs:
            self._syncs[provider] = OperationalProviderSync(
                self.connection, self.data_root, provider_code=provider,
                season_calendar_inference=True,
            )  # fmt: skip
        return self._syncs[provider]

    def _provider_country(self, item: dict[str, Any]) -> str | None:
        """The country the provider files an unmapped competition under, as admission reads it."""
        sync = self._sync(item["provider_code"])
        sync._load_geographic_scopes()
        return sync._geographic_scopes.get(
            item["provider_competition_id"]
        ) or infer_competition_geography(item["provider_code"], item["provider_competition_name"])

    def _admit(self, item: dict[str, Any], *, create_missing: bool) -> UUID | None:
        """Replay one observation through the provider's own admission rules."""
        sync = self._sync(item["provider_code"])
        _idle(self.connection)
        with self.connection.transaction():
            fixture_id: UUID | None = sync.reconcile_retained_observation(
                tuple(item[key] for key in _REPLAY), create_missing=create_missing
            )
        if fixture_id is not None:
            self._held.clear()
        return fixture_id

    def _held_reason(self, item: dict[str, Any]) -> dict[str, Any]:
        with self.connection.transaction():
            row = self.connection.execute(
                """SELECT disposition,reason FROM football.product_provider_mapping_decisions
                   WHERE provider_code=%s AND provider_match_id=%s
                   ORDER BY observed_at DESC,decision_id DESC LIMIT 1""",
                (item["provider_code"], item["provider_match_id"]),
            ).fetchone()
        return {
            "validation": {"disposition": row[0], "reason": row[1]}
            if row
            else {"disposition": "UNDECIDED", "reason": "the provider's admission rules refused it"}
        }

    def _diagnose(
        self,
        source: SourcePrediction,
        near: dict[str, Any] | None,
        *,
        prediction_id: UUID | None = None,
    ) -> _Outcome:
        """Why no provider observation can stand for the prediction."""
        if not self.allowed:
            return _Outcome("WAITING", "PROVIDER_ACCESS_UNAVAILABLE")
        known: Mapping[str, tuple[UUID, ...]] = self._catalogue.known_teams or {}
        teams = {
            side: list(known.get(normalize_team_name(name), ()))
            for side, name in (("home", source.home_team), ("away", source.away_team))
        }
        if all(teams.values()) and (elsewhere := self._other_dates(source, teams)):
            if prediction_id is not None:
                remapped = self._auto_remap_unambiguous_date_mismatch(
                    prediction_id, source, elsewhere
                )
                if remapped is not None:
                    return remapped
            return _Outcome("NEEDS_REVIEW", "SOURCE_DATE_MISMATCH", {"fixtures": elsewhere})
        if near is not None:
            return _Outcome("NEEDS_REVIEW", "TEAM_NAME_UNVERIFIED", near)
        unknown = {side: getattr(source, f"{side}_team") for side in teams if not teams[side]}
        coverage = self._coverage(source.prediction_date)
        if not coverage["observed"] or coverage["failed"]:
            return _Outcome("WAITING", "DATE_NOT_ACQUIRED", coverage | {"unknown_teams": unknown})
        if unknown:
            return _Outcome("NEEDS_REVIEW", "TEAM_NAME_UNKNOWN", {"unknown_teams": unknown})
        return _Outcome("WAITING", "NOT_LISTED_BY_PROVIDERS", coverage)

    @staticmethod
    def _eligible_date_mismatch_candidate(
        source: SourcePrediction, elsewhere: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], datetime, date] | None:
        if source.native_contradicted or source.conflicting_evidence or len(elsewhere) != 1:
            return None
        candidate = elsewhere[0]
        if (
            candidate["identity_status"] != "VERIFIED"
            or candidate["reversed"]
            or candidate.get("status") in {"POSTPONED", "CANCELLED", "ABANDONED"}
        ):
            return None
        source_comp_key = competition_name_key(source.competition)
        cand_comp_key = competition_name_key(candidate["competition"])
        if not source_comp_key.words or source_comp_key != cand_comp_key:
            return None
        source_slug = country_slug(
            infer_competition_geography(source.source_code, source.competition) or ""
        )
        cand_slug = country_slug(
            candidate.get("geographic_scope") or candidate.get("country") or ""
        )
        if source_slug and (not cand_slug or source_slug != cand_slug):
            return None
        kickoff: datetime = candidate["kickoff_at"]
        corrected_date = kickoff.astimezone(UTC).date()
        delta = abs((corrected_date - source.prediction_date).days)
        if delta == 0 or delta > 7:
            return None
        return candidate, kickoff, corrected_date

    def _auto_remap_unambiguous_date_mismatch(
        self, prediction_id: UUID, source: SourcePrediction, elsewhere: list[dict[str, Any]]
    ) -> _Outcome | None:
        """Auto-remap only when a single VERIFIED, served, non-contradicted ±7d fixture agrees."""
        eligible = self._eligible_date_mismatch_candidate(source, elsewhere)
        if eligible is None:
            return None
        candidate, kickoff, corrected_date = eligible
        with self.connection.transaction():
            if contextual_refresh_hold(self.connection, prediction_id):
                return None
            eff = self.connection.execute(
                """SELECT effective_match_status, effective_fixture_id
                   FROM football.external_prediction_effective
                   WHERE prediction_id = %s""",
                (prediction_id,),
            ).fetchone()
            if eff is not None and eff[0] == "MATCHED" and eff[1] is not None:
                return None
            prior = self.connection.execute(
                """SELECT corrected_prediction_date, corrected_by
                   FROM football.external_prediction_date_corrections
                   WHERE prediction_id = %s
                   ORDER BY corrected_at DESC, correction_id DESC
                   LIMIT 1""",
                (prediction_id,),
            ).fetchone()
            if prior is not None:
                prior_date, prior_by = prior
                if prior_by != "system:external-match-recovery" or prior_date != corrected_date:
                    return None
            else:
                self.connection.execute(
                    """INSERT INTO football.external_prediction_date_corrections (
                           prediction_id, corrected_prediction_date, corrected_kickoff_at,
                           corrected_timezone, reason, evidence, corrected_by
                       ) VALUES (
                           %s, %s, NULL, NULL, 'AUTO_DATE_MISMATCH_REMAPPED', %s::jsonb, %s
                       )""",
                    (
                        prediction_id,
                        corrected_date,
                        json.dumps(
                            {
                                "fixture_id": str(candidate["fixture_id"]),
                                "original_prediction_date": source.prediction_date.isoformat(),
                                "corrected_prediction_date": corrected_date.isoformat(),
                                "competition": candidate["competition"],
                            },
                            sort_keys=True,
                        ),
                        "system:external-match-recovery",
                    ),
                )
            self.connection.execute(
                "SELECT football.enqueue_external_prediction_refresh(%s)",
                (prediction_id,),
            )
        return _Outcome(
            "WAITING",
            "AUTO_DATE_MISMATCH_REMAPPED",
            {
                "fixture_id": str(candidate["fixture_id"]),
                "kickoff_at": kickoff.isoformat(),
                "corrected_prediction_date": corrected_date.isoformat(),
            },
            True,
        )

    def _other_dates(
        self, source: SourcePrediction, teams: dict[str, list[UUID]]
    ) -> list[dict[str, Any]]:
        """The same two teams in the catalogue on a day the source did not print."""
        day = datetime(*source.prediction_date.timetuple()[:3], tzinfo=UTC)
        served_sql = served_fixture_sql("f", offset_zero=True)
        with self.connection.transaction():
            rows = self.connection.execute(
                f"""WITH side AS (
                        SELECT array_agg(m) FILTER (WHERE s.home) AS home,
                               array_agg(m) FILTER (WHERE NOT s.home) AS away
                        FROM (SELECT t,true AS home FROM unnest(%(home)s::uuid[]) t
                              UNION ALL SELECT t,false FROM unnest(%(away)s::uuid[]) t) s
                        CROSS JOIN LATERAL unnest(football.product_team_merge_members_at(
                            s.t,statement_timestamp())) m)
                    SELECT f.fixture_id,f.kickoff_at,c.name,f.home_team_id=ANY(side.away),
                           f.identity_status,f.status,c.country,c.geographic_scope,
                           football.product_competition_root(f.competition_id) AS competition_root
                    FROM side
                    JOIN football.product_fixtures f
                      ON (f.home_team_id=ANY(side.home) AND f.away_team_id=ANY(side.away))
                      OR (f.home_team_id=ANY(side.away) AND f.away_team_id=ANY(side.home))
                    JOIN football.product_competitions c ON c.competition_id=f.competition_id
                    WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s
                      AND f.status NOT IN ('POSTPONED','CANCELLED','ABANDONED')
                      AND {served_sql}
                    ORDER BY f.kickoff_at,f.fixture_id LIMIT 5""",
                {
                    **teams,
                    "start": day - DATE_SEARCH,
                    "end": day + DATE_SEARCH + timedelta(days=1),
                },
            ).fetchall()
        return [
            {
                "fixture_id": row[0],
                "kickoff_at": row[1],
                "competition": row[2],
                "reversed": row[3],
                "identity_status": row[4],
                "status": row[5],
                "country": row[6],
                "geographic_scope": row[7],
                "competition_root": row[8],
            }
            for row in rows
        ]

    def _coverage(self, day: date) -> dict[str, list[str]]:
        """Which permitted providers delivered the day, and whose last attempt failed."""
        with self.connection.transaction():
            row = self.connection.execute(
                """SELECT ARRAY(SELECT p FROM unnest(%(providers)s::text[]) p WHERE EXISTS (
                              SELECT 1 FROM football.product_provider_fixture_observations o
                              WHERE o.provider_code=p AND o.kickoff_at>=%(day)s::date
                                AND o.kickoff_at<%(day)s::date+1)),
                          ARRAY(SELECT s.provider_code
                                FROM football.product_provider_refresh_state s
                                WHERE s.provider_code=ANY(%(providers)s) AND s.failed_requests>0
                                  AND s.resource_name='sync-date:'||%(day)s::date)""",
                {"providers": self.allowed, "day": day},
            ).fetchone()
        assert row is not None
        return {"observed": row[0], "failed": row[1]}


def _held_candidate(key: UUID, item: dict[str, Any]) -> CandidateFixture:
    """A held observation as the matcher sees a fixture. An unmapped competition has no
    proven country, so only the names and the date can agree."""
    kickoff = item["kickoff_at"]
    first = kickoff.year - (kickoff.month < 7)
    return CandidateFixture(
        fixture_id=key,
        effective_fixture_id=key,
        kickoff_at=kickoff,
        home_names=(item["provider_home_team_name"], *(item["home_names"] or ())),
        away_names=(item["provider_away_team_name"], *(item["away_names"] or ())),
        competition_name=item["competition_name"] or item["provider_competition_name"] or "",
        competition_country=item["country"] or "Unknown",
        competition_type=item["competition_type"] or "UNKNOWN",
        division=item["division"],
        identity_status="PROVISIONAL",
        competition_id=item["competition_id"],
        season_start=date(first, 7, 1),
        season_end=date(first + 1, 6, 30),
        home_team_id=item["home_team_id"],
        away_team_id=item["away_team_id"],
        home_aliases=team_alias_entries(item["home_aliases"]),
        away_aliases=team_alias_entries(item["away_aliases"]),
    )


def _agreed(held: list[dict[str, Any]], allowed: Sequence[str]) -> dict[str, Any] | None:
    """The strongest provider's observation, when every provider lists one kickoff."""
    kickoffs = [item["kickoff_at"] for item in held]
    if max(kickoffs) - min(kickoffs) > KICKOFF_AGREEMENT:
        return None
    return min(held, key=lambda item: allowed.index(item["provider_code"]))


def _near_miss(evidence: dict[str, Any]) -> dict[str, Any] | None:
    """The catalogue fixture one of the teams plays on the source's day, if any."""
    for item in evidence.get("candidates", []):
        rules = (item["home_rule"], item["away_rule"])
        if (
            "EXACT" in rules
            and None in rules
            and item["date_relation"] in ACCEPTED_DATES
            and item["competition_relation"] != "CONFLICT"
        ):
            return {
                "near_fixture_id": item["fixture_id"],
                "unmatched_side": "home" if item["home_rule"] is None else "away",
                "catalogue_teams": [item["home_team"], item["away_team"]],
            }
    return None


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def _scalar(connection: Connection[Any], query: str, values: tuple[Any, ...]) -> Any:
    with connection.transaction():
        row = connection.execute(query, values).fetchone()
    return row[0] if row else None


_COMPETITIONS = """SELECT competition_id, name AS competition_name,
       CASE WHEN country = 'Unknown' THEN geographic_scope ELSE country END AS country,
       competition_type, division
FROM football.product_competitions WHERE competition_id = ANY(%s)"""


def _competition_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        row["provider_code"],
        row["provider_competition_id"],
        competition_scope(row["provider_competition_name"]),
    )


def _identify(cursor: Any, rows: list[dict[str, Any]]) -> None:
    """Each held row's competition, teams, names and reviewed aliases, as the resolver
    gives them: the in-force mapping after corrections and merges. A competition with
    full-confidence mappings to more than one identity stays unresolved."""
    resolver = IdentityResolver(cursor.connection)
    teams: dict[tuple[str, str], UUID] = {}
    competitions: dict[tuple[str, str, str], UUID | None] = {}
    by_provider: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        by_provider[row["provider_code"]].update(
            native for native in (row["provider_home_team_id"], row["provider_away_team_id"])
            if native
        )  # fmt: skip
        key = _competition_key(row)
        if key not in competitions:
            # The mapping for the row's scope (its competition name), as ingestion reads it.
            found = {
                binding.canonical_id
                for binding in resolver.provider_competition_bindings(key[0], key[1], scope=key[2])
                if binding.confidence == 1
            }
            competitions[key] = next(iter(found)) if len(found) == 1 else None
    for provider, natives in by_provider.items():
        for native, binding in resolver.provider_team_bindings(provider, natives).items():
            teams[(provider, native)] = binding.canonical_id
    found_teams = set(teams.values())
    names = resolver.team_names(found_teams)
    aliases = canonical_alias_entries(cursor, found_teams)
    details = {
        row["competition_id"]: row
        for row in cursor.execute(
            _COMPETITIONS, ([c for c in competitions.values() if c is not None],)
        ).fetchall()
    }
    for row in rows:
        competition = competitions[_competition_key(row)]
        row.update(
            details.get(competition)
            or dict.fromkeys(
                ("competition_id", "competition_name", "country", "competition_type", "division")
            )
        )
        for side in ("home", "away"):
            team = teams.get((row["provider_code"], row[f"provider_{side}_team_id"]))
            row[f"{side}_team_id"] = team
            row[f"{side}_names"] = sorted(names[team]) if team else None
            row[f"{side}_aliases"] = aliases.get(team) if team else None
