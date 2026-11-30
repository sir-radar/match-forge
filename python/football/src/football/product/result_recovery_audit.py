"""Read-only audit of fixtures whose result is still missing after kickoff.

The population is ``football.product_result_recovery_candidates`` (every date, no
fixture list). Each fixture gets one recovery path, decided from evidence MatchForge
already holds:

* a finished twin fixture of the same match (a duplicate identity);
* retained final evidence through the fixture's own provider mapping;
* retained final evidence from another provider that is not yet linked to any fixture;
* the per-provider state written by ``RESULT_RECOVERY``.

Names only *discover* a twin or another provider's observation; they never decide an
identity. Every path that depends on identity ends in review, never in a merge. Nothing
here requests provider data or writes to the database.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg import Connection

from football.product.domain import normalize_team_name
from football.product.result_recovery import (
    _EXACT_MAPPING,
    EXHAUSTED_WINDOW_DETAIL,
    OUTSIDE_WINDOW,
    RECOVERY_PROVIDERS,
    RESULT_UNAVAILABLE,
    retained_replay_identity_refused,
)

AUDIT_VERSION = "result-recovery-audit-v1"
# The window in which a same-match twin or another provider's observation is sought.
# It matches the identity worklist (``identity_worklist.TWIN_WINDOW_HOURS``).
NEAR = timedelta(hours=2)
# The operational resolvers' kickoff tolerance: retained evidence further than this
# from the canonical kickoff is a kickoff revision that identity review must confirm.
KICKOFF_TOLERANCE = timedelta(minutes=30)
FINAL_BASES = frozenset({"REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT"})
# Outcomes that need new evidence, a mapping or a review before another check helps.
BLOCKING_OUTCOMES = frozenset({"IDENTITY_UNRESOLVED", "RESULT_CONFLICT", "QUALIFICATION_FAILED"})
CHECKING_OUTCOMES = frozenset(
    {"NOT_RETURNED", "NOT_YET_PUBLISHED", "PROVIDER_RATE_LIMITED", "PROVIDER_UNAVAILABLE"}
)

# Recovery path -> (category, next action). Categories are what an operator can do.
PATHS: dict[str, tuple[str, str]] = {
    "NOT_PLAYED_POSTPONED": ("NOT_PLAYED", "WAIT_FOR_RESCHEDULE"),
    "DUPLICATE_OF_FINISHED_FIXTURE": ("IDENTITY_BLOCKED", "REVIEW_IDENTITY"),
    "RETAINED_FINAL_REPLAYABLE": ("RECOVERABLE", "REPROCESS_RETAINED_EVIDENCE"),
    "RETAINED_FINAL_KICKOFF_MOVED": ("IDENTITY_BLOCKED", "REVIEW_IDENTITY"),
    "RETAINED_FINAL_IDENTITY_BLOCKED": ("IDENTITY_BLOCKED", "REVIEW_IDENTITY"),
    "RETAINED_FINAL_BASIS_UNKNOWN": ("SOURCE_UNAVAILABLE", "SUBMIT_VERIFIED_EVIDENCE"),
    "ALTERNATE_PROVIDER_EVIDENCE": ("IDENTITY_BLOCKED", "REVIEW_IDENTITY"),
    "RESULT_CONFLICT": ("CONFLICTING_EVIDENCE", "REVIEW_EVIDENCE"),
    "IDENTITY_NOT_VERIFIED": ("IDENTITY_BLOCKED", "REVIEW_IDENTITY"),
    "PROVIDER_WINDOW_EXPIRED": ("PROVIDER_RESTRICTED", "SUBMIT_VERIFIED_EVIDENCE"),
    "RECOVERY_HORIZON_REACHED": ("RESULT_UNAVAILABLE", "SUBMIT_VERIFIED_EVIDENCE"),
    "NO_RECOVERY_ROUTE": ("SOURCE_UNAVAILABLE", "SUBMIT_VERIFIED_EVIDENCE"),
    "AUTOMATIC_RECOVERY_ACTIVE": ("RECOVERABLE", "RECHECK"),
    "AWAITING_FIRST_CHECK": ("RECOVERABLE", "RECHECK"),
}


@dataclass(frozen=True, slots=True)
class Evidence:
    """One retained provider observation of a final (or latest) state."""

    provider: str
    provider_match_id: str
    status: str
    home: int | None
    away: int | None
    basis: str
    kickoff_at: datetime
    observed_at: datetime
    snapshot_id: UUID

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "provider_match_id": self.provider_match_id,
            "status": self.status,
            "score": None if self.home is None else f"{self.home}-{self.away}",
            "basis": self.basis,
            "kickoff_at": self.kickoff_at.isoformat(),
            "observed_at": self.observed_at.isoformat(),
            "snapshot_id": str(self.snapshot_id),
        }


@dataclass(frozen=True, slots=True)
class Twin:
    fixture_id: UUID
    competition_id: UUID
    home_name: str
    away_name: str
    kickoff_at: datetime
    status: str
    home: int | None
    away: int | None
    identity_status: str
    same_team_ids: bool


@dataclass(slots=True)
class Unresolved:
    fixture_id: UUID
    kickoff_at: datetime
    status: str
    identity_status: str
    recovery_reason: str
    competition_id: UUID
    competition: str
    country: str | None
    home_team_id: UUID
    away_team_id: UUID
    home_name: str
    away_name: str
    served: bool
    mappings: list[dict[str, Any]]
    states: list[dict[str, Any]]
    latest: Evidence | None
    final: Evidence | None
    twins: list[Twin] = field(default_factory=list)
    alternates: list[Evidence] = field(default_factory=list)

    def routed(self) -> list[str]:
        return sorted(
            {m["provider"] for m in self.mappings if m["exact"] and m["provider"] in ROUTES}
        )


ROUTES = frozenset(RECOVERY_PROVIDERS)


def names_match(home: str, away: str, other_home: str, other_away: str) -> bool:
    return normalize_team_name(home) == normalize_team_name(other_home) and normalize_team_name(
        away
    ) == normalize_team_name(other_away)


def finished_twin(fixture: Unresolved) -> Twin | None:
    """A finished fixture of the same match: same competition, same teams, near kickoff.

    The kickoff may also equal the one the fixture's own provider now reports
    (a verified kickoff revision), which is how a moved match keeps its twin.
    """
    revised = fixture.final.kickoff_at if fixture.final is not None else None
    for twin in fixture.twins:
        near = abs(twin.kickoff_at - fixture.kickoff_at) <= NEAR or twin.kickoff_at == revised
        teams = twin.same_team_ids or names_match(
            fixture.home_name, fixture.away_name, twin.home_name, twin.away_name
        )
        if (
            near
            and teams
            and twin.competition_id == fixture.competition_id
            and twin.status == "FINISHED"
            and twin.home is not None
        ):
            return twin
    return None


def alternate_evidence(fixture: Unresolved) -> Evidence | None:
    """A final observation from a provider the fixture is not mapped to."""
    mapped = {m["provider"] for m in fixture.mappings}
    for item in fixture.alternates:
        if item.provider not in mapped and item.basis in FINAL_BASES:
            return item
    return None


def _window_expired(states: Sequence[Mapping[str, Any]]) -> bool:
    return bool(states) and all(
        s["outcome"] in {"PROVIDER_UNAVAILABLE", RESULT_UNAVAILABLE}
        and str(s.get("detail") or "").startswith((OUTSIDE_WINDOW, EXHAUSTED_WINDOW_DETAIL))
        for s in states
    )


def _retained_path(fixture: Unresolved, final: Evidence) -> str:
    if final.basis not in FINAL_BASES:
        return "RETAINED_FINAL_BASIS_UNKNOWN"
    if abs(final.kickoff_at - fixture.kickoff_at) > KICKOFF_TOLERANCE:
        return "RETAINED_FINAL_KICKOFF_MOVED"
    if fixture.identity_status != "VERIFIED" or any(
        _own_replay_refused_identity(s, final) for s in fixture.states
    ):
        return "RETAINED_FINAL_IDENTITY_BLOCKED"
    return "RETAINED_FINAL_REPLAYABLE"


def _own_replay_refused_identity(state: Mapping[str, Any], final: Evidence) -> bool:
    if state["provider"] != final.provider:
        return False
    checked_at = state.get("last_checked_at")
    if checked_at and datetime.fromisoformat(str(checked_at)) < final.observed_at:
        return False
    return state["outcome"] == "IDENTITY_UNRESOLVED" or (
        state["outcome"] == "QUALIFICATION_FAILED"
        and retained_replay_identity_refused(state.get("detail"))
    )


def _route_path(fixture: Unresolved, outcomes: set[str]) -> str:
    routed = fixture.routed()
    if not routed:
        return "NO_RECOVERY_ROUTE"
    routed_states = [s for s in fixture.states if s["provider"] in routed]
    if len(routed_states) == len(routed) and _window_expired(routed_states):
        return "PROVIDER_WINDOW_EXPIRED"
    if len(routed_states) == len(routed) and all(
        s["outcome"] == RESULT_UNAVAILABLE for s in routed_states
    ):
        return "RECOVERY_HORIZON_REACHED"
    return "AUTOMATIC_RECOVERY_ACTIVE" if outcomes else "AWAITING_FIRST_CHECK"


def classify(fixture: Unresolved) -> str:
    """One recovery path, most decisive evidence first."""
    if fixture.status == "POSTPONED":
        return "NOT_PLAYED_POSTPONED"
    if finished_twin(fixture) is not None:
        return "DUPLICATE_OF_FINISHED_FIXTURE"
    outcomes = {s["outcome"] for s in fixture.states}
    if fixture.final is not None and fixture.final.home is not None:
        return _retained_path(fixture, fixture.final)
    if alternate_evidence(fixture) is not None:
        return "ALTERNATE_PROVIDER_EVIDENCE"
    if "RESULT_CONFLICT" in outcomes:
        return "RESULT_CONFLICT"
    if fixture.identity_status != "VERIFIED" or "IDENTITY_UNRESOLVED" in outcomes:
        return "IDENTITY_NOT_VERIFIED"
    return _route_path(fixture, outcomes)


def fixture_record(fixture: Unresolved, path: str) -> dict[str, object]:
    category, action = PATHS[path]
    twin = finished_twin(fixture)
    alternate = alternate_evidence(fixture)
    return {
        "fixture_id": str(fixture.fixture_id),
        "match": f"{fixture.home_name} v {fixture.away_name}",
        "competition": fixture.competition,
        "country": fixture.country,
        "kickoff_at": fixture.kickoff_at.isoformat(),
        "status": fixture.status,
        "identity_status": fixture.identity_status,
        "recovery_reason": fixture.recovery_reason,
        "served": fixture.served,
        "providers": [f"{m['provider']}:{m['provider_match_id']}" for m in fixture.mappings],
        "routed_providers": fixture.routed(),
        "recovery_state": fixture.states,
        "latest_observation": fixture.latest.to_dict() if fixture.latest else None,
        "final_evidence": fixture.final.to_dict() if fixture.final else None,
        "finished_twin": None
        if twin is None
        else {
            "fixture_id": str(twin.fixture_id),
            "match": f"{twin.home_name} v {twin.away_name}",
            "kickoff_at": twin.kickoff_at.isoformat(),
            "score": f"{twin.home}-{twin.away}",
            "identity_status": twin.identity_status,
            "same_team_ids": twin.same_team_ids,
        },
        "alternate_evidence": alternate.to_dict() if alternate else None,
        "path": path,
        "category": category,
        "next_action": action,
    }


def summarize(records: Iterable[Mapping[str, Any]], zone: ZoneInfo) -> dict[str, object]:
    records = list(records)

    def group(key: str) -> dict[str, int]:
        return dict(Counter(str(r[key]) for r in records).most_common())

    by_date: dict[str, Counter[str]] = defaultdict(Counter)
    by_provider: Counter[str] = Counter()
    for record in records:
        local = datetime.fromisoformat(str(record["kickoff_at"])).astimezone(zone).date()
        by_date[local.isoformat()][str(record["category"])] += 1
        for provider in record["routed_providers"] or ["none"]:
            by_provider[f"{provider}:{record['path']}"] += 1
    recoverable = sum(r["category"] == "RECOVERABLE" for r in records)
    review = sum(r["next_action"] == "REVIEW_IDENTITY" for r in records)
    return {
        "unresolved": len(records),
        "served": sum(bool(r["served"]) for r in records),
        "recoverable_automatically": recoverable,
        "recoverable_after_identity_review_with_evidence": sum(
            r["path"]
            in {
                "DUPLICATE_OF_FINISHED_FIXTURE",
                "RETAINED_FINAL_KICKOFF_MOVED",
                "RETAINED_FINAL_IDENTITY_BLOCKED",
                "ALTERNATE_PROVIDER_EVIDENCE",
            }
            for r in records
        ),
        "identity_review": review,
        "by_category": group("category"),
        "by_path": group("path"),
        "by_status": group("status"),
        "by_reason": group("recovery_reason"),
        "by_identity": group("identity_status"),
        "by_provider_path": dict(by_provider.most_common()),
        "by_local_date": {day: dict(c) for day, c in sorted(by_date.items())},
        "by_competition": dict(
            Counter(f"{r['country']} / {r['competition']}" for r in records).most_common(40)
        ),
    }


# -- Database loading (read-only) -----------------------------------------------------

_UNRESOLVED = f"""
SELECT c.fixture_id,c.kickoff_at,c.status,c.identity_status,c.recovery_reason,
       f.competition_id,comp.name,COALESCE(comp.geographic_scope,comp.country),
       f.home_team_id,f.away_team_id,home.name,away.name,
       EXISTS (SELECT 1 FROM football.product_serving_fixtures s
               WHERE s.fixture_id=c.fixture_id),
       COALESCE((SELECT jsonb_agg(jsonb_build_object('provider',p.code,
                   'provider_match_id',m.provider_match_id,
                   'exact',({_EXACT_MAPPING})) ORDER BY p.code)
                 FROM football.match_provider_mappings m
                 JOIN football.providers p ON p.id=m.provider_id
                 WHERE m.match_id=c.fixture_id AND m.valid_to IS NULL),'[]'),
       COALESCE((SELECT jsonb_agg(jsonb_build_object('provider',s.provider_code,
                   'outcome',s.outcome,'attempts',s.attempts,
                   'last_checked_at',s.last_checked_at,'next_check_at',s.next_check_at,
                   'detail',s.detail) ORDER BY s.provider_code)
                 FROM football.product_result_recovery_state s
                 WHERE s.fixture_id=c.fixture_id),'[]')
FROM football.product_result_recovery_candidates c
JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
JOIN football.product_competitions comp ON comp.competition_id=f.competition_id
JOIN football.product_teams home ON home.team_id=f.home_team_id
JOIN football.product_teams away ON away.team_id=f.away_team_id
WHERE c.kickoff_at>=%(start)s AND c.kickoff_at<%(end)s
  AND (%(reasons)s::text[] IS NULL OR c.recovery_reason=ANY(%(reasons)s))
ORDER BY c.kickoff_at,c.fixture_id
"""

# The newest observation linked to the fixture or carried by its own current mapping,
# and separately the newest final one.
_OWN_EVIDENCE = """
WITH own AS (
    SELECT o.*,f.fixture_id AS target
    FROM unnest(%(ids)s::uuid[]) f(fixture_id)
    JOIN football.product_provider_fixture_observations o ON o.canonical_fixture_id=f.fixture_id
    UNION
    SELECT o.*,f.fixture_id
    FROM unnest(%(ids)s::uuid[]) f(fixture_id)
    JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id AND m.valid_to IS NULL
    JOIN football.providers p ON p.id=m.provider_id
    JOIN football.product_provider_fixture_observations o
      ON o.provider_code=p.code AND o.provider_match_id=m.provider_match_id
)
SELECT DISTINCT ON (target,final) target,final,provider_code,provider_match_id,
       canonical_status,home_score,away_score,result_score_basis,kickoff_at,observed_at,
       source_snapshot_id
FROM (SELECT own.*,(canonical_status='FINISHED' AND home_score IS NOT NULL) AS final
      FROM own JOIN football.source_snapshots s ON s.id=own.source_snapshot_id
      WHERE s.status='validated') o
ORDER BY target,final,(result_score_basis<>'UNKNOWN') DESC,observed_at DESC,observation_id DESC
"""

_TWINS = """
SELECT c.fixture_id,t.fixture_id,t.competition_id,th.name,ta.name,t.kickoff_at,t.status,
       t.home_score,t.away_score,t.identity_status,
       t.home_team_id=c.home_team_id AND t.away_team_id=c.away_team_id
FROM unnest(%(ids)s::uuid[],%(kickoffs)s::timestamptz[],%(revised)s::timestamptz[])
     AS c0(fixture_id,kickoff_at,revised)
JOIN football.product_fixtures c ON c.fixture_id=c0.fixture_id
JOIN football.product_fixtures t ON t.fixture_id<>c.fixture_id
 AND t.competition_id=c.competition_id
 AND (t.kickoff_at BETWEEN c.kickoff_at-%(near)s AND c.kickoff_at+%(near)s
      OR t.kickoff_at=c0.revised)
JOIN football.product_teams th ON th.team_id=t.home_team_id
JOIN football.product_teams ta ON ta.team_id=t.away_team_id
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id=t.fixture_id AND r.active
      AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
           OR r.representative_fixture_id<>t.fixture_id))
"""

# Final observations no fixture holds yet, near each candidate's kickoff.
_ALTERNATES = """
SELECT DISTINCT ON (c.fixture_id,o.provider_code,o.provider_match_id)
       c.fixture_id,o.provider_code,o.provider_match_id,o.canonical_status,o.home_score,
       o.away_score,o.result_score_basis,o.kickoff_at,o.observed_at,o.source_snapshot_id,
       o.provider_home_team_name,o.provider_away_team_name
FROM unnest(%(ids)s::uuid[],%(kickoffs)s::timestamptz[]) AS c(fixture_id,kickoff_at)
JOIN football.product_provider_fixture_observations o
  ON o.kickoff_at BETWEEN c.kickoff_at-%(near)s AND c.kickoff_at+%(near)s
 AND o.canonical_fixture_id IS NULL AND o.canonical_status='FINISHED'
 AND o.home_score IS NOT NULL
 AND o.provider_home_team_name IS NOT NULL AND o.provider_away_team_name IS NOT NULL
JOIN football.source_snapshots s ON s.id=o.source_snapshot_id AND s.status='validated'
WHERE NOT EXISTS (
    SELECT 1 FROM football.match_provider_mappings m
    JOIN football.providers p ON p.id=m.provider_id AND p.code=o.provider_code
    WHERE m.provider_match_id=o.provider_match_id AND m.valid_to IS NULL)
ORDER BY c.fixture_id,o.provider_code,o.provider_match_id,o.observed_at DESC
"""


def _evidence(row: Sequence[Any]) -> Evidence:
    return Evidence(*row)


def _final_kickoff(fixture: Unresolved) -> datetime | None:
    return fixture.final.kickoff_at if fixture.final is not None else None


def load_unresolved(
    connection: Connection[Any],
    start: datetime,
    end: datetime,
    reasons: Sequence[str] | None = ("OVERDUE_UNFINISHED",),
) -> list[Unresolved]:
    fixtures: dict[UUID, Unresolved] = {}
    for row in connection.execute(
        _UNRESOLVED, {"start": start, "end": end, "reasons": list(reasons) if reasons else None}
    ):
        fixtures[row[0]] = Unresolved(*row, latest=None, final=None)  # type: ignore[misc]
    if not fixtures:
        return []
    ids = list(fixtures)
    for target, final, *rest in connection.execute(_OWN_EVIDENCE, {"ids": ids}):
        if final:
            fixtures[target].final = _evidence(rest)
        else:
            fixtures[target].latest = _evidence(rest)
    for fixture in fixtures.values():
        if fixture.latest is None or (
            fixture.final is not None and fixture.final.observed_at >= fixture.latest.observed_at
        ):
            fixture.latest = fixture.final or fixture.latest
    kickoffs = [fixtures[i].kickoff_at for i in ids]
    revised = [_final_kickoff(fixtures[i]) for i in ids]
    for row in connection.execute(
        _TWINS, {"ids": ids, "kickoffs": kickoffs, "revised": revised, "near": NEAR}
    ):
        fixtures[row[0]].twins.append(Twin(*row[1:]))
    for row in connection.execute(_ALTERNATES, {"ids": ids, "kickoffs": kickoffs, "near": NEAR}):
        fixture = fixtures[row[0]]
        if names_match(fixture.home_name, fixture.away_name, row[10], row[11]):
            fixture.alternates.append(_evidence(row[1:10]))
    connection.commit()
    return list(fixtures.values())


def audit(
    connection: Connection[Any],
    start: datetime,
    end: datetime,
    zone: ZoneInfo,
    reasons: Sequence[str] | None = ("OVERDUE_UNFINISHED",),
) -> dict[str, object]:
    observed_at = datetime.now(UTC)
    records = [
        fixture_record(f, classify(f)) for f in load_unresolved(connection, start, end, reasons)
    ]
    return {
        "contract": "ResultRecoveryAuditV1",
        "audit_version": AUDIT_VERSION,
        "observed_at": observed_at.isoformat(),
        "scope": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "time_zone": str(zone),
            "reasons": list(reasons) if reasons else "ALL",
            "population": "football.product_result_recovery_candidates",
        },
        "summary": summarize(records, zone),
        "fixtures": records,
    }


def add_audit_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from-date", type=lambda v: datetime.fromisoformat(v).date())
    parser.add_argument("--to-date", type=lambda v: datetime.fromisoformat(v).date())
    parser.add_argument("--time-zone", default="UTC", help="calendar zone of the dates")
    parser.add_argument(
        "--all-reasons",
        action="store_true",
        help="include finished fixtures that lack a score, score basis or history",
    )
    parser.add_argument("--output", type=Path, help="write the full audit JSON here")


def run_audit(args: argparse.Namespace) -> int:
    zone = ZoneInfo(args.time_zone)
    start = (
        datetime.combine(args.from_date, datetime.min.time(), zone)
        if args.from_date
        else datetime(1900, 1, 1, tzinfo=UTC)
    )
    end = (
        datetime.combine(args.to_date + timedelta(days=1), datetime.min.time(), zone)
        if args.to_date
        else datetime.now(UTC)
    )
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        result = audit(
            connection, start, end, zone, None if args.all_reasons else ("OVERDUE_UNFINISHED",)
        )
    if args.output:
        args.output.write_text(json.dumps(result, indent=1, default=str) + "\n")
    print(json.dumps(result["summary"], indent=1, default=str))
    return 0
