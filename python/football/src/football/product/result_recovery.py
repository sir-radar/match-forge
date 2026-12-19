"""Recover missing results and discover corrections through existing ingestion owners.

Eligibility is decided per fixture and provider in
``football.product_result_recovery_state``. Fixtures that share a provider's UTC
date share one request, coordinated by a short lease on the existing
``football.product_provider_refresh_state`` row for that date. The lease only
prevents duplicate concurrent acquisition; it never carries a freshness delay, so
a checked fixture cannot suppress a newly eligible fixture on the same date, and an
operator request is never blocked by an earlier background check. Provider-enforced
deadlines and quotas remain with the provider clients (``HistoryRequestBudget`` and
the API-Football budget), which raise before any network request is made.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg import Connection, Error

from football.product.api_football import ApiFootballError, CapabilityStatus
from football.product.domain import stable_id
from football.product.external_predictions import settle_external_predictions
from football.product.fixture_reconciliation import (
    drain_same_event_queue,
    reconcile_product_fixtures,
    settle_fixture_identity,
)
from football.product.fixture_reschedule import resolve_reschedules
from football.product.fixture_same_event import retry_deadlocks
from football.product.history_requests import HistoryDeferred
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import (
    IDENTITY_CONFLICT as IDENTITY_CONFLICT,
)
from football.product.operational_support import (
    IDENTITY_CONFLICT_BLOCKED as IDENTITY_CONFLICT_BLOCKED,
)
from football.product.operational_support import (
    FixtureObservation,
    SyncCounts,
)
from football.product.provider_admission import ProviderSuspendedError, require_provider_permission
from football.product.shared_feed_identity import FEED_ORIGIN
from football.product.sync_support import _api_football_score_basis, _mapping
from football.providers.base import ProviderFetchError
from football.providers.btfscores import BTFScoresResponse
from football.providers.fotmob import FotmobResponse
from football.providers.pitchapi import PitchApiResponse
from football.providers.soccervital import SoccervitalResponse
from football.providers.soccerway import SoccerwayResponse
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

if TYPE_CHECKING:
    from football.product.sync import ProductSync

Calendar = (
    BTFScoresResponse | FotmobResponse | PitchApiResponse | SoccerwayResponse | SoccervitalResponse
)

RECOVERY_PROVIDERS = ("fotmob", "pitchapi", "soccerway", "api_football", "soccervital", "btfscores")
LEASE = timedelta(minutes=15)
ACCESS_DENIED_BACKOFF = timedelta(hours=6)
# Finished results are rechecked for provider corrections at these offsets from
# kickoff, then no longer: unchanged historical seasons are not downloaded again.
CORRECTION_SCHEDULE = (timedelta(days=1), timedelta(days=7), timedelta(days=28))
CORRECTION_HORIZON = CORRECTION_SCHEDULE[-1] + timedelta(days=1)
RESOLVED = frozenset({"RECOVERED", "CORRECTED", "VERIFIED_UNCHANGED"})
# A missing result is retried for this long after kickoff. After it, a provider that
# answered without a final (or could not be asked) records RESULT_UNAVAILABLE: the
# fixture stays in review, is never given a score, and is checked again only for an
# operator request, a new exact mapping or a newer identity decision.
RECOVERY_HORIZON = timedelta(days=14)
RESULT_UNAVAILABLE = "RESULT_UNAVAILABLE"
# Outcomes that only mean "no final yet": nothing returned, or the date refused
# under the provider's plan. Conflicts, identity refusals, unqualified evidence, rate
# limits and transient request failures keep their own outcome and schedule, so
# review still sees the cause and a provider outage never ends recovery.
EXHAUSTIBLE = frozenset({"NOT_RETURNED", "NOT_YET_PUBLISHED"})
# A newer identity decision for the fixture, its teams or its competition makes a
# blocked fixture due at once instead of waiting out its recheck.
_IDENTITY_WAKE = """EXISTS (
    SELECT 1 FROM football.product_identity_admissions a
    WHERE a.decided_at>s.last_checked_at
      AND a.canonical_id IN (f.home_team_id,f.away_team_id,f.competition_id))
 OR EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.representative_fixture_id=f.fixture_id AND r.active
      AND r.created_at>s.last_checked_at)"""
_EXACT_MAPPING = """m.valid_to IS NULL AND m.mapping_confidence=1
    AND (m.valid_from IS NULL OR m.valid_from<=statement_timestamp())
    AND m.mapping_method IN ('deterministic','explicit_crosswalk','manual')"""


# Use the same proof to wake a deferred route and to select the retained replay.
_REPLAYABLE_FINAL = """snapshot.acquired_at<=statement_timestamp()
          AND o.observed_at<=statement_timestamp()
          AND (o.source_updated_at IS NULL OR o.source_updated_at<=o.observed_at)
          AND o.canonical_status='FINISHED'
          AND o.result_score_basis IN ('REGULATION_90','EXTRA_TIME','PENALTY_SHOOTOUT')
          AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
          AND o.provider_home_team_id IS NOT NULL AND o.provider_away_team_id IS NOT NULL
          AND o.provider_home_team_name IS NOT NULL AND o.provider_away_team_name IS NOT NULL"""
# Providers that keep retained fixture observations. New final evidence for one of
# them wakes a fixture whose recovery horizon has passed; Soccerway's archived
# season pages deliver exactly such evidence long after kickoff.
_OBSERVING_PROVIDERS = "'fotmob','pitchapi','soccerway','soccervital','api_football','btfscores'"
_RETAINED_EVIDENCE_WAKE = f"""EXISTS (
    SELECT 1 FROM football.product_provider_fixture_observations o
    JOIN football.source_snapshots snapshot
      ON snapshot.id=o.source_snapshot_id AND snapshot.status='validated'
    WHERE o.provider_code=p.code AND o.provider_match_id=m.provider_match_id
      AND o.observed_at>s.last_checked_at AND {_REPLAYABLE_FINAL}
)"""


@dataclass(frozen=True, slots=True)
class DueFixture:
    fixture_id: UUID
    provider_match_id: str
    day: date
    kickoff_at: datetime
    purpose: str
    attempts: int
    previous_outcome: str | None
    last_checked_at: datetime | None
    urgent_live: bool = False
    cross_key: tuple[str, str, str] | None = None


def _result_key(fixture: DueFixture) -> str:
    if fixture.provider_match_id:
        return fixture.provider_match_id
    if fixture.cross_key is not None:
        comp_id, home_id, away_id = fixture.cross_key
        return f"cross:{comp_id}:{home_id}:{away_id}"
    return ""


@dataclass(frozen=True, slots=True)
class ReturnedResult:
    status: str
    home: int | None
    away: int | None
    basis: str


@dataclass(frozen=True, slots=True)
class CanonicalResult:
    status: str
    home: int | None
    away: int | None
    basis: str
    candidate: bool

    @property
    def final(self) -> bool:
        return self.status == "FINISHED" and self.home is not None and self.away is not None


@dataclass(slots=True)
class RecoveryReport:
    counts: SyncCounts = field(default_factory=SyncCounts)
    outcomes: Counter[str] = field(default_factory=Counter)
    fixtures: dict[str, str] = field(default_factory=dict)
    coordinated: int = 0
    deferred_until: datetime | None = None
    selected_dates: int = 0

    def record(self, fixture: DueFixture, outcome: str) -> None:
        self.outcomes[outcome] += 1
        self.fixtures[str(fixture.fixture_id)] = outcome

    def to_dict(self, *, include_fixtures: bool) -> dict[str, object]:
        unresolved = sum(n for o, n in self.outcomes.items() if o not in RESOLVED)
        result: dict[str, object] = {
            "status": "COMPLETED_WITH_ERRORS" if self.counts.failed else "COMPLETED",
            **self.counts.to_dict(),
            "selected_dates": self.selected_dates,
            "outcomes": dict(sorted(self.outcomes.items())),
            "recovered": self.outcomes["RECOVERED"],
            "corrected": self.outcomes["CORRECTED"],
            "verified_unchanged": self.outcomes["VERIFIED_UNCHANGED"],
            "unavailable": self.outcomes[RESULT_UNAVAILABLE],
            "unresolved": unresolved,
            "coordinated": self.coordinated,
            "deferred_until": self.deferred_until.isoformat() if self.deferred_until else None,
        }
        if include_fixtures:
            result["fixtures"] = dict(sorted(self.fixtures.items()))
        return result


@dataclass(frozen=True, slots=True)
class RecoveryRequest:
    limit: int
    day: date | None = None
    fixture_id: UUID | None = None
    # A score refresh: the [start, end) kickoff window of one local matchday. It
    # selects only missing results whose kickoff has passed (no correction rechecks)
    # and keeps post-processing scoped to the fixtures it resolved.
    window: tuple[datetime, datetime] | None = None
    competition_root: UUID | None = None
    fixture_ids: tuple[UUID, ...] | None = None

    @property
    def manual(self) -> bool:
        return (
            self.day is not None
            or self.fixture_id is not None
            or self.window is not None
            or bool(self.fixture_ids)
        )

    @property
    def window_params(self) -> dict[str, object]:
        start, end = self.window or (None, None)
        return {"window_start": start, "window_end": end}


class ProviderDeferred(Exception):
    """The provider client refused to issue a request before a deadline."""

    def __init__(self, reason: str, until: datetime) -> None:
        super().__init__(reason)
        self.reason = reason
        self.until = until


class ProviderScopeUnsupported(Exception):
    """The provider refused the requested scope under the account's plan.

    The refusal is the provider's own statement (for example API-Football's
    "Free plans do not have access to this date"), so the scope is deferred for
    this provider only and stays eligible for every other provider.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RecoveryRoute:
    """Provider-specific acquisition through the provider's existing ingestion owner."""

    provider: str
    connection: Connection[Any]
    pace: Callable[[], None]
    acquire: Callable[[date, frozenset[str], SyncCounts], tuple[dict[str, ReturnedResult], UUID]]
    # Returns, per provider match id, why retained evidence could not be applied.
    replay: Callable[[date, frozenset[str], SyncCounts], Mapping[str, str] | None] | None = None
    # A provider plan may serve only recent dates. Retained evidence is still replayed
    # for any date; only the request is skipped, so quota is not spent on a refusal.
    requestable: Callable[[date], bool] | None = None
    # Returns a deadline while the provider's remaining capacity is reserved for other
    # work (live synchronization); recovery then holds its requests without failing.
    held_until: Callable[[date], datetime | None] | None = None
    # Why requests are held: the live-sync reserve unless a provider deadline applies.
    hold_reason: str | None = None
    # Operational providers whose retained observations can be offered to the identity
    # resolver for fixtures that have no exact mapping for this provider yet.
    discovery_tolerance: timedelta | None = None
    # Unmapped VERIFIED fixtures that have trusted competition + team mappings for
    # this provider and should trigger a day fetch during score-only refresh.
    cross_due: tuple[DueFixture, ...] = ()


# --------------------------------------------------------------------------- selection


def due_fixtures(
    connection: Connection[Any], provider: str, request: RecoveryRequest
) -> list[DueFixture]:
    """Return every exactly mapped fixture whose next recovery action is due.

    Automatic runs honour each fixture's own next check. An operator's fixture or
    date request selects its fixtures regardless of MatchForge's own schedule.
    """
    origin_provider = FEED_ORIGIN.get(provider)
    provider_codes = (provider, origin_provider) if origin_provider else (provider,)
    if request.fixture_ids is not None:
        if not request.fixture_ids:
            return []
        target_cte = """
            SELECT f.fixture_id, 'RECOVERY'::text AS purpose
            FROM football.product_fixtures f
            WHERE f.fixture_id = ANY(%(fixture_ids)s::uuid[])
              AND f.kickoff_at <= statement_timestamp()
              AND f.status NOT IN ('POSTPONED', 'CANCELLED', 'ABANDONED')
              AND NOT (f.status IN ('FINISHED', 'AWARDED')
                       AND f.home_score IS NOT NULL AND f.away_score IS NOT NULL)
              AND NOT (f.status IN ('LIVE', 'HALF_TIME')
                       AND f.kickoff_at >= statement_timestamp() - interval '4 hours')
              AND NOT EXISTS (
                  SELECT 1 FROM football.fixture_identity_resolutions r
                  WHERE r.member_fixture_id = f.fixture_id AND r.active
                    AND (r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                         OR r.representative_fixture_id <> f.fixture_id))"""
    else:
        target_cte = """
            SELECT c.fixture_id,'RECOVERY'::text AS purpose
            FROM football.product_result_recovery_candidates c
            WHERE (%(fixture)s::uuid IS NULL OR c.fixture_id=%(fixture)s)
              AND (%(day)s::date IS NULL OR (
                  c.kickoff_at>=(%(day)s::date::timestamp AT TIME ZONE 'UTC')
                  AND c.kickoff_at<((%(day)s::date+1)::timestamp AT TIME ZONE 'UTC')))
              AND (%(window_start)s::timestamptz IS NULL OR (
                  c.kickoff_at>=%(window_start)s AND c.kickoff_at<%(window_end)s
                  AND c.kickoff_at<=statement_timestamp()
                  AND c.recovery_reason <> 'HISTORY_UNQUALIFIED'))
            UNION ALL
            SELECT f.fixture_id,'CORRECTION'
            FROM football.product_fixtures f
            WHERE f.status='FINISHED' AND f.home_score IS NOT NULL AND f.away_score IS NOT NULL
              AND %(window_start)s::timestamptz IS NULL
              AND (f.result_score_basis NOT IN ('UNKNOWN','REGULATION_90') OR EXISTS (
                  SELECT 1 FROM football.product_team_match_history h
                  WHERE h.fixture_id=f.fixture_id))
              AND (%(fixture)s::uuid IS NULL OR f.fixture_id=%(fixture)s)
              AND (CASE WHEN %(day)s::date IS NOT NULL THEN
                       f.kickoff_at>=(%(day)s::date::timestamp AT TIME ZONE 'UTC')
                       AND f.kickoff_at<((%(day)s::date+1)::timestamp AT TIME ZONE 'UTC')
                   WHEN %(fixture)s::uuid IS NOT NULL THEN true
                   ELSE f.kickoff_at>=statement_timestamp()-%(horizon)s
                        AND f.kickoff_at<statement_timestamp()-%(first)s END)
              AND NOT EXISTS (
                  SELECT 1 FROM football.fixture_identity_resolutions r
                  WHERE r.member_fixture_id=f.fixture_id AND r.active
                    AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                         OR r.representative_fixture_id<>f.fixture_id))"""
    rows = connection.execute(
        f"""WITH target AS ({target_cte}
        ),
        selected AS (
            SELECT DISTINCT ON (f.fixture_id)
                   f.fixture_id,m.provider_match_id,
                   (f.kickoff_at AT TIME ZONE 'UTC')::date AS utc_day,
                   f.kickoff_at,t.purpose,COALESCE(s.attempts,0) AS attempts,
                   s.outcome,s.last_checked_at,
                   t.purpose='RECOVERY' AND f.status IN ('LIVE','HALF_TIME')
                       AND f.kickoff_at>=statement_timestamp()-interval '2 days' AS live_urgent
            FROM target t
            JOIN football.product_fixtures f ON f.fixture_id=t.fixture_id
            JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id AND {_EXACT_MAPPING}
            JOIN football.providers p ON p.id=m.provider_id AND p.code = ANY(%(providers)s)
            LEFT JOIN football.product_result_recovery_state s
              ON s.fixture_id=f.fixture_id AND s.provider_code=%(provider)s
            WHERE f.identity_status='VERIFIED'
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id)=%(competition_root)s)
              AND (%(manual)s OR s.fixture_id IS NULL OR s.next_check_at<=statement_timestamp()
                   OR s.purpose<>t.purpose OR m.created_at>s.last_checked_at
                   OR (s.outcome IN ('IDENTITY_UNRESOLVED','RESULT_UNAVAILABLE')
                       AND ({_IDENTITY_WAKE}))
                   OR (t.purpose='RECOVERY' AND %(provider)s IN ({_OBSERVING_PROVIDERS})
                       AND {_RETAINED_EVIDENCE_WAKE}))
            ORDER BY f.fixture_id, (p.code = %(provider)s) DESC, m.created_at DESC
        )
        SELECT fixture_id,provider_match_id,utc_day,kickoff_at,purpose,attempts,outcome,
               last_checked_at,live_urgent
        FROM selected
        ORDER BY kickoff_at,fixture_id""",
        {
            "provider": provider,
            "providers": list(provider_codes),
            "fixture": request.fixture_id,
            "fixture_ids": list(request.fixture_ids) if request.fixture_ids is not None else None,
            "day": request.day,
            "manual": request.manual,
            "competition_root": request.competition_root,
            **request.window_params,
            "horizon": CORRECTION_HORIZON,
            "first": CORRECTION_SCHEDULE[0],
        },
    ).fetchall()
    connection.commit()
    return [DueFixture(*row) for row in rows]


def discover_unmapped_fixtures(
    connection: Connection[Any],
    provider: str,
    request: RecoveryRequest,
    tolerance: timedelta,
) -> list[DueFixture]:
    """Recovery candidates this provider has finished evidence for but no mapping yet.

    Only retained, validated, unlinked final observations qualify, and only when the
    provider's competition and both team mappings are already trusted and resolve to
    the candidate's own competition and teams within the resolver's kickoff tolerance.
    Selection proposes nothing: the existing identity resolver decides whether the
    observation resolves to the fixture and records the mapping and its decision.
    """
    rows = connection.execute(
        f"""WITH evidence AS MATERIALIZED (
            SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id,
                   o.provider_competition_id,o.provider_competition_name,o.provider_home_team_id,
                   o.provider_away_team_id,o.kickoff_at
            FROM football.product_provider_fixture_observations o
            JOIN football.source_snapshots s ON s.id=o.source_snapshot_id
             AND s.status='validated'
            WHERE o.provider_code=%(provider)s AND o.canonical_fixture_id IS NULL
              AND o.canonical_status='FINISHED'
              AND o.result_score_basis IN ('REGULATION_90','EXTRA_TIME','PENALTY_SHOOTOUT')
              AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
              AND (%(window_start)s::timestamptz IS NULL OR o.kickoff_at BETWEEN
                   %(window_start)s::timestamptz-%(tolerance)s
                   AND %(window_end)s::timestamptz+%(tolerance)s)
              -- A provider match already mapped to a fixture is a duplicate identity
              -- for review when it is not this candidate's, never a missing mapping.
              -- The exception is the provider's own unverified copy, created before its
              -- teams were admitted: the resolver alone decides whether it is stale.
              AND NOT EXISTS (SELECT 1 FROM football.match_provider_mappings m
                  JOIN football.providers mp ON mp.id=m.provider_id AND mp.code=%(provider)s
                  JOIN football.product_fixtures bound ON bound.fixture_id=m.match_id
                  WHERE m.provider_match_id=o.provider_match_id AND m.valid_to IS NULL
                    AND (m.mapping_method<>'deterministic'
                         OR bound.identity_status<>'PROVISIONAL'))
            ORDER BY o.provider_match_id,o.observed_at DESC
        ), trusted_competitions AS MATERIALIZED (
            SELECT m.provider_id,m.provider_competition_id,m.provider_competition_scope,
                   m.competition_id
            FROM football.competition_provider_mappings m
            JOIN football.providers p ON p.id=m.provider_id
            WHERE p.code=%(provider)s AND m.valid_to IS NULL AND m.mapping_confidence=1
              -- Only competitions and teams the evidence names can match below.
              AND m.provider_competition_id IN (SELECT provider_competition_id FROM evidence)
              AND football.product_mapping_trusted('competition',m.id,m.competition_id)
        ), trusted_teams AS MATERIALIZED (
            SELECT m.provider_id,m.provider_team_id,m.effective_team_id
            FROM football.product_effective_team_mappings m
            JOIN football.providers p ON p.id=m.provider_id
            WHERE p.code=%(provider)s AND m.valid_to IS NULL
              AND m.provider_team_id IN (
                  SELECT provider_home_team_id FROM evidence
                  UNION SELECT provider_away_team_id FROM evidence)
              AND football.product_mapping_trusted('team',m.id,m.effective_team_id)
        ), eligible AS MATERIALIZED (
            SELECT c.fixture_id FROM football.product_result_recovery_candidates c
            WHERE c.identity_status='VERIFIED'
              AND (%(fixture)s::uuid IS NULL OR c.fixture_id=%(fixture)s)
              AND (%(fixture_ids)s::uuid[] IS NULL OR c.fixture_id=ANY(%(fixture_ids)s::uuid[]))
              AND (%(day)s::date IS NULL OR (c.kickoff_at AT TIME ZONE 'UTC')::date=%(day)s)
              AND (%(window_start)s::timestamptz IS NULL OR (
                  c.kickoff_at>=%(window_start)s AND c.kickoff_at<%(window_end)s
                  AND c.kickoff_at<=statement_timestamp()))
        ), matched AS (
            SELECT DISTINCT f.fixture_id,e.provider_match_id,f.kickoff_at
            FROM evidence e
            JOIN football.providers p ON p.code=%(provider)s
            JOIN trusted_competitions cm ON cm.provider_id=p.id
             AND cm.provider_competition_id=e.provider_competition_id
             -- ASCII approximation of competition_scope(); proposals only, the
             -- resolver applies the exact scope.
             AND cm.provider_competition_scope IN ('', trim(regexp_replace(
                 lower(COALESCE(e.provider_competition_name,'')),'[^a-z0-9]+',' ','g')))
            JOIN trusted_teams hm ON hm.provider_id=p.id
             AND hm.provider_team_id=e.provider_home_team_id
            JOIN trusted_teams am ON am.provider_id=p.id
             AND am.provider_team_id=e.provider_away_team_id
            JOIN football.product_fixtures f ON f.competition_id=cm.competition_id
             AND f.home_team_id=hm.effective_team_id AND f.away_team_id=am.effective_team_id
             AND f.kickoff_at BETWEEN e.kickoff_at-%(tolerance)s AND e.kickoff_at+%(tolerance)s
             AND f.identity_status='VERIFIED'
             AND (%(competition_root)s::uuid IS NULL
                  OR football.product_competition_root(f.competition_id)=%(competition_root)s)
            JOIN eligible c ON c.fixture_id=f.fixture_id
            WHERE NOT EXISTS (SELECT 1 FROM football.match_provider_mappings m
                  WHERE m.match_id=f.fixture_id AND m.provider_id=p.id AND m.valid_to IS NULL)
        )
        SELECT m.fixture_id,m.provider_match_id,(m.kickoff_at AT TIME ZONE 'UTC')::date,
               m.kickoff_at,'RECOVERY',COALESCE(s.attempts,0),s.outcome,s.last_checked_at,
               f.status IN ('LIVE','HALF_TIME')
                   AND f.kickoff_at>=statement_timestamp()-interval '2 days'
        FROM matched m
        JOIN football.product_fixtures f ON f.fixture_id=m.fixture_id
        LEFT JOIN football.product_result_recovery_state s
          ON s.fixture_id=m.fixture_id AND s.provider_code=%(provider)s
        WHERE %(manual)s OR s.fixture_id IS NULL OR s.next_check_at<=statement_timestamp()
           OR ({_IDENTITY_WAKE})
        ORDER BY m.kickoff_at,m.fixture_id""",
        {
            "provider": provider,
            "tolerance": tolerance,
            "fixture": request.fixture_id,
            "fixture_ids": list(request.fixture_ids) if request.fixture_ids is not None else None,
            "day": request.day,
            "competition_root": request.competition_root,
            "manual": request.manual,
            **request.window_params,
        },
    ).fetchall()
    connection.commit()
    return [DueFixture(*row) for row in rows]


def select_dates(fixtures: Sequence[DueFixture], limit: int) -> list[tuple[date, list[DueFixture]]]:
    """Choose at most ``limit`` dates: half newest, the rest longest waiting.

    Recent overdue live fixtures lead the newest-date half of multi-date runs.
    The rest goes to the dates that have waited longest since their last check
    (or, if never checked, since kickoff), so an old backlog keeps moving and a
    large backlog cannot starve recent results.
    """
    days: dict[date, list[DueFixture]] = {}
    for fixture in fixtures:
        days.setdefault(fixture.day, []).append(fixture)

    def waited(day: date) -> tuple[datetime, date]:
        return min(f.last_checked_at or f.kickoff_at for f in days[day]), day

    recent = sorted(
        days, key=lambda day: (any(fixture.urgent_live for fixture in days[day]), day), reverse=True
    )[: limit // 2]
    rest = sorted((day for day in days if day not in recent), key=waited)
    return [(day, days[day]) for day in (recent + rest)[:limit]]


def explain_unselected(
    connection: Connection[Any], request: RecoveryRequest, providers: Sequence[str]
) -> str:
    """Explain why an operator's request selected no provider work."""
    if request.fixture_id is None:
        return "NO_DUE_FIXTURES_FOR_DATE" if request.day else "NO_DUE_FIXTURES"
    row = connection.execute(
        f"""SELECT f.identity_status,f.status,f.kickoff_at>statement_timestamp(),
                   EXISTS (SELECT 1 FROM football.match_provider_mappings m
                           JOIN football.providers p ON p.id=m.provider_id
                           WHERE m.match_id=f.fixture_id AND p.code=ANY(%s)
                             AND {_EXACT_MAPPING}),
                   EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                           WHERE r.member_fixture_id=f.fixture_id AND r.active
                             AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                                  OR r.representative_fixture_id<>f.fixture_id))
            FROM football.product_fixtures f WHERE f.fixture_id=%s""",
        (list(providers), request.fixture_id),
    ).fetchone()
    connection.commit()
    if row is None:
        return "FIXTURE_NOT_FOUND"
    identity, status, future, mapped, member = row
    if member:
        return "FIXTURE_IS_DUPLICATE_MEMBER"
    if identity != "VERIFIED":
        return "IDENTITY_NOT_VERIFIED"
    if not mapped:
        return "NO_EXACT_PROVIDER_MAPPING"
    if future:
        return "KICKOFF_NOT_REACHED"
    if status != "FINISHED":
        return f"FIXTURE_STATUS_{status}"
    return "NO_ENABLED_PROVIDER_ROUTE"


# --------------------------------------------------------------------- classification


def _final_differs(returned: ReturnedResult | None, canonical: CanonicalResult) -> bool:
    return (
        returned is not None
        and returned.status == "FINISHED"
        and returned.home is not None
        and returned.away is not None
        and (returned.home, returned.away) != (canonical.home, canonical.away)
    )


def _classify_recovery(
    before: CanonicalResult,
    after: CanonicalResult,
    returned: ReturnedResult | None,
    fetched: bool,
) -> str:
    if (after.final and not before.final) or not after.candidate:
        return "RECOVERED"
    if after.final:
        if _final_differs(returned, after):
            return "RESULT_CONFLICT"
        if after.basis == "UNKNOWN" and (returned is None or returned.basis == "UNKNOWN"):
            return "SCORE_BASIS_UNAVAILABLE"
        return "QUALIFICATION_FAILED"
    if returned is None:
        return "NOT_RETURNED" if fetched else "NOT_YET_PUBLISHED"
    if returned.status != "FINISHED" or returned.home is None or returned.away is None:
        return "NOT_YET_PUBLISHED"
    return "IDENTITY_UNRESOLVED"


def classify(
    purpose: str,
    before: CanonicalResult,
    after: CanonicalResult,
    returned: ReturnedResult | None,
    fetched: bool,
) -> str:
    """Name the domain outcome. A successful request is never itself a recovery."""
    if purpose == "RECOVERY":
        return _classify_recovery(before, after, returned, fetched)
    if (before.status, before.home, before.away, before.basis) != (
        after.status,
        after.home,
        after.away,
        after.basis,
    ):
        return "CORRECTED"
    if returned is None:
        return "NOT_RETURNED" if fetched else "NOT_YET_PUBLISHED"
    if returned.status != "FINISHED" or None in (returned.home, returned.away):
        return "NOT_YET_PUBLISHED"
    if _final_differs(returned, after):
        return "RESULT_CONFLICT"
    if returned.basis == "UNKNOWN" or returned.basis != after.basis:
        return "SCORE_BASIS_UNAVAILABLE"
    return "VERIFIED_UNCHANGED"


def exhausted(
    outcome: str, purpose: str, kickoff_at: datetime, now: datetime, detail: str | None
) -> tuple[str, str | None]:
    """RESULT_UNAVAILABLE once a missing result outlives the recovery horizon.

    The last provider answer is kept at the front of the detail, so an operator still
    sees whether the provider returned nothing or refused the date.
    """
    refused = outcome == "PROVIDER_UNAVAILABLE" and (detail or "").startswith(OUTSIDE_WINDOW)
    if (
        purpose != "RECOVERY"
        or (outcome not in EXHAUSTIBLE and not refused)
        or now - kickoff_at < RECOVERY_HORIZON
    ):
        return outcome, detail
    return RESULT_UNAVAILABLE, f"{outcome}: {detail}"[:300] if detail else outcome


def next_check(
    outcome: str,
    kickoff_at: datetime,
    now: datetime,
    attempts: int,
    *,
    until: datetime | None = None,
) -> datetime | None:
    """When this fixture should be checked again; ``None`` means no further check."""
    if outcome == "PROVIDER_RATE_LIMITED":
        return until or now + timedelta(hours=1)
    if outcome == "PROVIDER_UNAVAILABLE":
        if until is not None:
            return until
        return now + min(timedelta(hours=1), timedelta(minutes=5) * (1 << min(attempts - 1, 8)))
    if outcome in {"NOT_RETURNED", "NOT_YET_PUBLISHED"}:
        age = now - kickoff_at
        if age < timedelta(days=2):
            base, cap = timedelta(minutes=15), timedelta(hours=2)
        elif age < timedelta(days=14):
            base, cap = timedelta(hours=2), timedelta(hours=12)
        elif age < timedelta(days=90):
            base, cap = timedelta(hours=12), timedelta(days=1)
        else:
            base, cap = timedelta(days=2), timedelta(days=7)
        return now + min(cap, base * (1 << min(attempts - 1, 8)))
    if outcome == RESULT_UNAVAILABLE:
        return None
    if outcome in {"IDENTITY_UNRESOLVED", "RESULT_CONFLICT", "QUALIFICATION_FAILED"}:
        # These need a mapping, evidence or qualification change; a new exact
        # mapping reactivates the fixture immediately (see due_fixtures).
        return now + timedelta(days=7)
    return next((kickoff_at + d for d in CORRECTION_SCHEDULE if kickoff_at + d > now), None)


# ------------------------------------------------------------------------- execution


def provider_cooldown(
    connection: Connection[Any], provider: str
) -> tuple[datetime, str | None] | None:
    """The latest active retry deadline and the detail recorded with it.

    The detail tells a provider's own deferral apart from MatchForge's
    live-sync reserve hold (``API_FOOTBALL_LIVE_RESERVE``).
    """
    row = connection.execute(
        """SELECT next_check_at,detail FROM football.product_result_recovery_state
           WHERE provider_code=%s AND outcome='PROVIDER_RATE_LIMITED'
             AND next_check_at>statement_timestamp() AND next_check_at<'infinity'
           ORDER BY next_check_at DESC LIMIT 1""",
        (provider,),
    ).fetchone()
    connection.commit()
    return (row[0], row[1]) if row is not None else None


def _canonical(
    connection: Connection[Any], fixtures: Sequence[DueFixture], *, lock_for_state: bool = False
) -> dict[UUID, CanonicalResult]:
    """Read canonical state only for fixtures still at their selected kickoff."""
    query = """SELECT f.fixture_id,f.status,f.home_score,f.away_score,f.result_score_basis,
                      EXISTS (SELECT 1 FROM football.product_result_recovery_candidates c
                              WHERE c.fixture_id=f.fixture_id)
               FROM football.product_fixtures f
               JOIN unnest(%s::uuid[],%s::timestamptz[]) selected(fixture_id,kickoff_at)
                 USING (fixture_id,kickoff_at)"""
    if lock_for_state:
        # Keep the schedule stable through publication, never through provider I/O.
        query += " ORDER BY f.fixture_id FOR SHARE OF f"
    rows = connection.execute(
        query,
        (
            [fixture.fixture_id for fixture in fixtures],
            [fixture.kickoff_at for fixture in fixtures],
        ),
    ).fetchall()
    if not lock_for_state:
        connection.commit()
    return {row[0]: CanonicalResult(*row[1:]) for row in rows}


def _claim_date(connection: Connection[Any], provider: str, day: date) -> datetime | None:
    row = connection.execute(
        """INSERT INTO football.product_provider_refresh_state AS state (
               provider_code,resource_name,last_attempt_at,next_attempt_at)
           VALUES (%s,%s,clock_timestamp(),clock_timestamp()+%s)
           ON CONFLICT (provider_code,resource_name) DO UPDATE
           SET last_attempt_at=EXCLUDED.last_attempt_at,next_attempt_at=EXCLUDED.next_attempt_at
           WHERE state.next_attempt_at<=clock_timestamp()
           RETURNING last_attempt_at""",
        (provider, f"result-recovery-{day.isoformat()}", LEASE),
    ).fetchone()
    connection.commit()
    return row[0] if row is not None else None


def _release_date(
    connection: Connection[Any],
    provider: str,
    day: date,
    claimed: datetime,
    error: str | None,
    *,
    current_scope: bool,
) -> None:
    connection.execute(
        """UPDATE football.product_provider_refresh_state
           -- A refused request stops the source rather than being retried at once
           -- (docs/source-acquisition.md): an access denial holds the date for six
           -- hours (#910: FotMob 401s every minute). Other failures keep the
           -- per-fixture backoff (next_check) and targeted retries.
           SET next_attempt_at=clock_timestamp()+CASE
                   WHEN %(error)s::text ~ 'http_status=(401|403)\\M' THEN %(denied)s
                   ELSE interval '0'
               END,
               last_success_at=CASE WHEN %(current)s AND %(error)s::text IS NULL
                                    THEN clock_timestamp() ELSE last_success_at END,
               failed_requests=CASE WHEN %(error)s::text IS NOT NULL THEN failed_requests+1
                                    WHEN %(current)s THEN 0 ELSE failed_requests END,
               last_error=CASE WHEN %(current)s OR %(error)s::text IS NOT NULL
                               THEN %(error)s ELSE last_error END
           WHERE provider_code=%(provider)s AND resource_name=%(name)s
             AND last_attempt_at=%(claimed)s""",
        {
            "error": error,
            "provider": provider,
            "name": f"result-recovery-{day.isoformat()}",
            "claimed": claimed,
            "current": current_scope,
            "denied": ACCESS_DENIED_BACKOFF,
        },
    )
    connection.commit()


def _store_state(
    connection: Connection[Any],
    provider: str,
    fixture: DueFixture,
    outcome: str,
    purpose: str,
    snapshot: UUID | None,
    *,
    until: datetime | None,
    detail: str | None,
) -> str:
    """Record one provider's outcome for a fixture and return the outcome stored."""
    # Compare recovery state and newly persisted evidence using the same clock,
    # even when the worker and PostgreSQL are running on different hosts.
    clock = connection.execute("SELECT statement_timestamp()").fetchone()
    assert clock is not None
    now: datetime = clock[0]
    outcome, detail = exhausted(outcome, purpose, fixture.kickoff_at, now, detail)
    attempts = fixture.attempts + 1 if fixture.previous_outcome == outcome else 1
    following = next_check(outcome, fixture.kickoff_at, now, attempts, until=until)
    connection.execute(
        """INSERT INTO football.product_result_recovery_state AS s (
               fixture_id,provider_code,purpose,outcome,attempts,first_checked_at,
               last_checked_at,next_check_at,last_snapshot_id,detail)
           VALUES (%(fixture)s,%(provider)s,%(purpose)s,%(outcome)s,%(attempts)s,%(now)s,
                   %(now)s,COALESCE(%(next)s,'infinity'::timestamptz),%(snapshot)s,%(detail)s)
           ON CONFLICT (fixture_id,provider_code) DO UPDATE SET
               purpose=EXCLUDED.purpose,outcome=EXCLUDED.outcome,attempts=EXCLUDED.attempts,
               last_checked_at=EXCLUDED.last_checked_at,next_check_at=EXCLUDED.next_check_at,
               last_snapshot_id=COALESCE(EXCLUDED.last_snapshot_id,s.last_snapshot_id),
               detail=EXCLUDED.detail""",
        {
            "fixture": fixture.fixture_id,
            "provider": provider,
            "purpose": purpose,
            "outcome": outcome,
            "attempts": attempts,
            "now": now,
            "next": following,
            "snapshot": snapshot,
            "detail": detail,
        },
    )
    return outcome


@dataclass(slots=True)
class _Acquisition:
    returned: dict[str, ReturnedResult] = field(default_factory=dict)
    snapshot: UUID | None = None
    fetched: bool = False
    error: str | None = None
    until: datetime | None = None
    outside_window: bool = False
    held_until: datetime | None = None
    replay_declined: Mapping[str, str] = field(default_factory=dict)
    # Per-fixture detail; ``error`` stays a stable aggregate key.
    reason: str | None = None


OUTSIDE_WINDOW = "OUTSIDE_PROVIDER_DATE_WINDOW"
EXHAUSTED_WINDOW_DETAIL = f"PROVIDER_UNAVAILABLE: {OUTSIDE_WINDOW}"
API_FOOTBALL_LIVE_RESERVE = "API_FOOTBALL_LIVE_RESERVE"
# A past date never re-enters a recent-date window; recheck rarely, in case newly
# retained evidence or a changed plan makes it recoverable.
OUTSIDE_WINDOW_RECHECK = timedelta(days=7)


def _needed_provider_ids(
    connection: Connection[Any], fixtures: Sequence[DueFixture]
) -> frozenset[str]:
    current = _canonical(connection, fixtures)
    keys: set[str] = set()
    for fixture in fixtures:
        if fixture.fixture_id not in current:
            continue
        if fixture.purpose == "CORRECTION" or current[fixture.fixture_id].candidate:
            key = _result_key(fixture)
            if key:
                keys.add(key)
    return frozenset(keys)


def _acquire_date(
    route: RecoveryRoute, day: date, fixtures: Sequence[DueFixture], counts: SyncCounts
) -> _Acquisition:
    """Replay retained evidence, then request the date only for fixtures still needing it."""
    result = _Acquisition()
    try:
        replay_ids = frozenset(f.provider_match_id for f in fixtures if f.provider_match_id)
        if route.replay is not None and replay_ids:
            declined = route.replay(day, replay_ids, counts)
            result.replay_declined = declined or {}
        needed = _needed_provider_ids(route.connection, fixtures)
        held = route.held_until(day) if needed and route.held_until is not None else None
        if needed and route.requestable is not None and not route.requestable(day):
            result.outside_window = True
        elif held is not None:
            result.held_until = held
            result.reason = route.hold_reason or API_FOOTBALL_LIVE_RESERVE
            # A hold is reported once per run, however many dates it covers.
            counts.failure_reasons[result.reason] = 1
        elif needed:
            route.pace()
            needed &= _needed_provider_ids(route.connection, fixtures)
            if needed:
                counts.attempted_requests += 1
                result.returned, result.snapshot = route.acquire(day, needed, counts)
                result.fetched = True
    except ProviderSuspendedError:
        # A decision taken during the run stops it here, not as a date failure.
        raise
    except ProviderDeferred as deferred:
        result.error, result.until = deferred.reason, deferred.until
    except ProviderScopeUnsupported as unsupported:
        result.outside_window, result.reason = True, unsupported.reason
        counts.failure_reasons[OUTSIDE_WINDOW] = counts.failure_reasons.get(OUTSIDE_WINDOW, 0) + 1
    except (Error, ProviderFetchError, OSError, ValueError) as failure:
        result.error = str(failure).splitlines()[0] or type(failure).__name__
        # Keep the provider's own reason (for example a plan restriction) for operators.
        cause = (str(failure.__cause__).splitlines() or [""])[0] if failure.__cause__ else ""
        result.reason = f"{result.error}: {cause}"[:300] if cause else result.error
    return result


def _disposition(
    acquired: _Acquisition, fixture: DueFixture, outcome: str, detail: str | None
) -> tuple[str, str | None, datetime | None]:
    """Final outcome, operator detail and recheck deadline for one unresolved fixture."""
    if outcome in RESOLVED:
        return outcome, detail, acquired.until
    if acquired.error is not None:
        status = "PROVIDER_RATE_LIMITED" if acquired.until else "PROVIDER_UNAVAILABLE"
        return status, acquired.reason or acquired.error, acquired.until
    if acquired.outside_window:
        reason = f"{OUTSIDE_WINDOW}: {acquired.reason}" if acquired.reason else OUTSIDE_WINDOW
        return "PROVIDER_UNAVAILABLE", reason, datetime.now(UTC) + OUTSIDE_WINDOW_RECHECK
    if acquired.held_until is not None:
        return "PROVIDER_RATE_LIMITED", acquired.reason, acquired.held_until
    declined = acquired.replay_declined.get(fixture.provider_match_id)
    if declined is not None:
        detail = f"{declined}; {detail}" if detail else declined
        if (
            fixture.purpose == "RECOVERY"
            and outcome == "QUALIFICATION_FAILED"
            and retained_replay_identity_refused(declined)
        ):
            outcome = "IDENTITY_UNRESOLVED"
    return outcome, detail, acquired.until


def _process_date(
    route: RecoveryRoute, day: date, fixtures: Sequence[DueFixture], report: RecoveryReport
) -> bool:
    """Process one shared provider date. Returns False when the provider deferred."""
    connection = route.connection
    claimed = _claim_date(connection, route.provider, day)
    before = _canonical(connection, fixtures)
    fixtures = [
        fixture
        for fixture in fixtures
        if fixture.fixture_id in before
        and not (fixture.purpose == "RECOVERY" and before[fixture.fixture_id].final)
    ]
    if claimed is None:
        # Another worker holds this date; its request covers these fixtures.
        report.coordinated += len(fixtures)
        for fixture in fixtures:
            report.fixtures[str(fixture.fixture_id)] = "IN_PROGRESS"
        return True
    if not fixtures:
        _release_date(connection, route.provider, day, claimed, None, current_scope=False)
        return True
    acquired = _acquire_date(route, day, fixtures, report.counts)
    returned, snapshot, error, until = (
        acquired.returned,
        acquired.snapshot,
        acquired.error,
        acquired.until,
    )
    if error is not None:
        connection.rollback()
        report.counts.failed += 1
        report.counts.failure_reasons[error] = report.counts.failure_reasons.get(error, 0) + 1
    after = _canonical(connection, fixtures, lock_for_state=True)
    for fixture in fixtures:
        current = after.get(fixture.fixture_id)
        if current is None:  # retired or rescheduled during acquisition
            continue
        if current.status == "POSTPONED" and not current.candidate:
            # Postponed at the same kickoff: the case is Awaiting Reschedule, not a
            # recovered result, and keeps no result-recovery obligation.
            continue
        result = returned.get(_result_key(fixture))
        outcome = classify(
            fixture.purpose,
            before[fixture.fixture_id],
            current,
            result,
            acquired.fetched,
        )
        outcome, detail, recheck = _disposition(acquired, fixture, outcome, _detail(result))
        purpose = "RECOVERY" if current.candidate else "CORRECTION"
        outcome = _store_state(
            connection,
            route.provider,
            fixture,
            outcome,
            purpose,
            snapshot,
            until=recheck,
            detail=detail,
        )
        report.record(fixture, outcome)
    connection.commit()
    _release_date(connection, route.provider, day, claimed, error, current_scope=bool(after))
    if until is not None:
        report.deferred_until = until
        return False
    if acquired.held_until is not None:
        # A hold suppresses requests only; later dates may still replay retained
        # evidence or be outside the provider's window, which needs no request.
        report.deferred_until = acquired.held_until
    return True


def _detail(result: ReturnedResult | None) -> str | None:
    if result is None:
        return None
    score = "" if result.home is None else f" {result.home}-{result.away}"
    return f"provider {result.status}{score} {result.basis}"


def _collect_due_fixtures(route: RecoveryRoute, request: RecoveryRequest) -> list[DueFixture]:
    due = due_fixtures(route.connection, route.provider, request)
    seen_ids = {f.fixture_id for f in due}
    if route.discovery_tolerance is not None:
        for fixture in discover_unmapped_fixtures(
            route.connection, route.provider, request, route.discovery_tolerance
        ):
            if fixture.fixture_id not in seen_ids:
                seen_ids.add(fixture.fixture_id)
                due.append(fixture)
    for fixture in route.cross_due:
        if fixture.fixture_id not in seen_ids:
            seen_ids.add(fixture.fixture_id)
            due.append(fixture)
    return due


def run_recovery(route: RecoveryRoute, request: RecoveryRequest) -> dict[str, object]:
    """Run one bounded recovery pass for a provider.

    A provider that may not fetch now (suspended, restricted or disabled) is refused
    before any work: ProviderSuspendedError reaches the caller, which records the
    step as not permitted, and its due fixtures keep their state for later.
    """
    require_provider_permission(route.connection, route.provider)
    route.connection.commit()
    report = RecoveryReport()
    due = _collect_due_fixtures(route, request)
    selected = select_dates(due, request.limit)
    report.selected_dates = len(selected)
    cooldown = provider_cooldown(route.connection, route.provider)
    if cooldown is not None and selected:
        # A provider deadline applies to every request, including an operator's.
        # The live-sync reserve is MatchForge's own budget hold, not a provider
        # failure, so it defers the run without failing it.
        #
        # The hold covers requests only. Each selected date still replays retained
        # evidence, is classified against the provider's window and records its
        # outcome, so a held provider neither blocks evidence that needs no request
        # nor makes the next run select the same dates again.
        until, reason = cooldown
        report.deferred_until = until
        # The reserve itself is rechecked per date by the route (an expiring date may
        # still use its last-chance request); a provider deadline holds every date.
        if reason != API_FOOTBALL_LIVE_RESERVE:
            reason = "PROVIDER_COOLDOWN"
            report.counts.failed += 1
            route = replace(route, held_until=lambda _day: until, hold_reason=reason)
        report.counts.failure_reasons[reason] = 1
    for day, fixtures in selected:
        if not _process_date(route, day, fixtures, report):
            break
    counts = report.counts
    if request.window is not None:
        _finish_scoped(route.connection, report)
    elif counts.updated or counts.history_inserted or counts.stored_observations_reconciled:
        retry_deadlocks(route.connection, lambda: reconcile_product_fixtures(route.connection))
        # A new final can be the replay of a postponed or stale copy of the same match.
        settle_fixture_identity(route.connection)
    return report.to_dict(
        include_fixtures=request.fixture_id is not None or request.window is not None
    )


# Scoped reconciliation accepts at most this many fixtures per call.
_SCOPED_RECONCILE_BATCH = 32
SCORE_REFRESH_DRAIN_SECONDS = 5.0


def _finish_scoped(connection: Connection[Any], report: RecoveryReport) -> None:
    """Post-process only the fixtures a score refresh resolved.

    Each resolved result is already committed and published by its date's own
    transaction; this keeps duplicate and reschedule reconciliation for those
    fixtures without a system-wide pass, so a refresh never waits on unrelated work.
    A broader backlog stays with the scheduled recovery and live synchronization.
    """
    resolved = sorted(UUID(i) for i, outcome in report.fixtures.items() if outcome in RESOLVED)
    for start in range(0, len(resolved), _SCOPED_RECONCILE_BATCH):
        with connection.transaction():
            reconcile_product_fixtures(
                connection, fixture_ids=tuple(resolved[start : start + _SCOPED_RECONCILE_BATCH])
            )
    if resolved:
        drain_same_event_queue(connection, budget_seconds=SCORE_REFRESH_DRAIN_SECONDS)
        resolve_reschedules(connection, fixture_ids=resolved)


# ---------------------------------------------------------------------------- routes


def _replay_retained(
    sync: OperationalProviderSync, provider_ids: Sequence[str], counts: SyncCounts
) -> dict[str, str]:
    """Reprocess the newest validated final observation before requesting the provider.

    Retained evidence is replayed through the same identity and canonical rules as
    new evidence, with its original snapshot and acquisition time. Replays are
    idempotent; the per-fixture schedule prevents repeated replays of evidence that
    stays blocked. A final score without a stated duration is never replayed as a
    regulation-time result.
    """
    sources = sync.connection.execute(
        f"""SELECT DISTINCT ON (o.provider_match_id)
            o.provider_match_id,o.provider_competition_id,o.provider_home_team_id,
            o.provider_away_team_id,o.provider_home_team_name,o.provider_away_team_name,
            o.kickoff_at,o.canonical_status,o.provider_status,o.home_score,o.away_score,
            o.match_minute,o.added_time,o.period,o.source_updated_at,o.observed_at,
            o.provider_competition_name,o.source_snapshot_id,o.result_score_basis
        FROM football.product_provider_fixture_observations o
        JOIN football.source_snapshots snapshot
          ON snapshot.id=o.source_snapshot_id AND snapshot.status='validated'
        WHERE o.provider_code=%s AND o.provider_match_id=ANY(%s)
          AND {_REPLAYABLE_FINAL}
        ORDER BY o.provider_match_id,o.source_updated_at DESC NULLS LAST,o.observed_at DESC,
                 o.observation_id DESC""",
        (sync.provider_code, list(provider_ids)),
    ).fetchall()
    sync.connection.commit()
    declined: dict[str, str] = {}
    for source in sources:
        try:
            with sync.connection.transaction():
                applied = sync.reconcile_retained_observation(source) is not None
            counts.stored_observations_reconciled += int(applied)
            if not applied:
                declined[str(source[0])] = _explain_declined_replay(sync, source)
        except (Error, ValueError) as error:
            # Blocked evidence stays retained; the fixture's outcome and schedule
            # record the block, and the provider request below still runs.
            reason = "RETAINED_REPLAY_BLOCKED: " + (str(error).splitlines() or [""])[0]
            declined[str(source[0])] = reason
        else:
            if applied:
                continue
        key = declined[str(source[0])].split(" ", 1)[0]
        counts.failure_reasons[key] = counts.failure_reasons.get(key, 0) + 1
    return declined


def _explain_declined_replay(sync: OperationalProviderSync, source: tuple[Any, ...]) -> str:
    """Name why retained final evidence did not resolve to its mapped fixture.

    The identity rules stay unchanged; this only records which rule declined, so a
    rescheduled match or an unadmitted team is visible and reaches identity review.
    """
    mapped = sync.connection.execute(
        f"""SELECT f.kickoff_at FROM football.match_provider_mappings m
            JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
            JOIN football.product_fixtures f ON f.fixture_id=m.match_id
            WHERE m.provider_match_id=%s AND {_EXACT_MAPPING}""",
        (sync.provider_code, str(source[0])),
    ).fetchall()
    sync.connection.commit()
    observed = source[6]
    if len(mapped) == 1 and abs(mapped[0][0] - observed) > sync.kickoff_tolerance:
        return (
            f"PROVIDER_KICKOFF_MOVED {mapped[0][0].astimezone(UTC):%Y-%m-%dT%H:%MZ}"
            f" -> {observed.astimezone(UTC):%Y-%m-%dT%H:%MZ}; identity review required"
        )
    if not sync._verified_provider_entities(sync._retained_fixture(source)):
        sync.connection.commit()
        return "PROVIDER_ENTITIES_UNTRUSTED: team or competition mapping not admitted"
    sync.connection.commit()
    return "IDENTITY_UNRESOLVED: retained evidence did not resolve to one verified fixture"


def retained_replay_identity_refused(detail: str | None) -> bool:
    """Recognize a recorded identity refusal, including legacy recovery details."""
    return (detail or "").startswith(
        (
            "IDENTITY_UNRESOLVED:",
            "PROVIDER_ENTITIES_UNTRUSTED:",
            "PROVIDER_KICKOFF_MOVED ",
            f"RETAINED_REPLAY_BLOCKED: {IDENTITY_CONFLICT}",
        )
    )


def _ingest_for_recovery(
    sync: OperationalProviderSync,
    rows: Sequence[FixtureObservation],
    snapshot: UUID,
    counts: SyncCounts,
) -> None:
    """Ingest a recovery response; an identity-guard refusal is a disposition.

    The history identity guard refuses a result while a same-team, same-kickoff
    twin is unresolved. The observation stays recorded as failed for identity
    review, and the fixture keeps its own outcome and schedule. That is the
    identity backlog working as designed, so it does not fail the recovery run.
    Any other ingestion error still does.
    """
    before = counts.failure_reasons.get(IDENTITY_CONFLICT, 0)
    sync._ingest_observations(rows, snapshot, counts, create_missing=False)
    blocked = counts.failure_reasons.get(IDENTITY_CONFLICT, 0) - before
    if blocked:
        counts.failed -= blocked
        if before:
            counts.failure_reasons[IDENTITY_CONFLICT] = before
        else:
            del counts.failure_reasons[IDENTITY_CONFLICT]
        counts.failure_reasons[IDENTITY_CONFLICT_BLOCKED] = (
            counts.failure_reasons.get(IDENTITY_CONFLICT_BLOCKED, 0) + blocked
        )


def trusted_cross_provider_due_fixtures(
    connection: Connection[Any], provider: str, request: RecoveryRequest
) -> tuple[list[DueFixture], dict[date, set[tuple[str, str, str]]]]:
    """Return due unmapped VERIFIED candidates with trusted comp/home/away mappings.

    Only fixtures with already-trusted competition, home-team, and away-team mappings
    for ``provider`` are returned; never matches by name similarity.
    """
    if request.window is None or provider in FEED_ORIGIN:
        return [], {}
    rows = connection.execute(
        """SELECT f.fixture_id,
                  (f.kickoff_at AT TIME ZONE 'UTC')::date AS utc_day,
                  f.kickoff_at,
                  COALESCE(s.attempts, 0) AS attempts,
                  s.outcome,
                  s.last_checked_at,
                  f.status IN ('LIVE', 'HALF_TIME')
                      AND f.kickoff_at >= statement_timestamp() - interval '2 days' AS live_urgent,
                  cm.provider_competition_id,
                  hm.provider_team_id,
                  am.provider_team_id
             FROM football.product_result_recovery_candidates c
             JOIN football.product_fixtures f ON f.fixture_id = c.fixture_id
             JOIN football.providers p ON p.code = %(provider)s
             JOIN football.competition_provider_mappings cm
               ON cm.competition_id = f.competition_id
              AND cm.provider_id = p.id
              AND cm.valid_to IS NULL
              AND cm.mapping_confidence = 1
              AND cm.mapping_method IN ('explicit_crosswalk', 'manual', 'deterministic')
              AND football.product_mapping_trusted('competition', cm.id, cm.competition_id)
             JOIN LATERAL (
                 SELECT m.provider_team_id
                   FROM football.product_effective_team_mappings m
                  WHERE m.provider_id = p.id
                    AND football.product_team_merge_at(m.effective_team_id, statement_timestamp())
                        = football.product_team_merge_at(f.home_team_id, statement_timestamp())
                  ORDER BY m.effective_team_id = f.home_team_id DESC LIMIT 1
             ) hm ON true
             JOIN LATERAL (
                 SELECT m.provider_team_id
                   FROM football.product_effective_team_mappings m
                  WHERE m.provider_id = p.id
                    AND football.product_team_merge_at(m.effective_team_id, statement_timestamp())
                        = football.product_team_merge_at(f.away_team_id, statement_timestamp())
                  ORDER BY m.effective_team_id = f.away_team_id DESC LIMIT 1
             ) am ON true
             LEFT JOIN football.product_result_recovery_state s
               ON s.fixture_id = f.fixture_id AND s.provider_code = %(provider)s
            WHERE f.identity_status = 'VERIFIED'
              AND (%(fixture_ids)s::uuid[] IS NULL OR f.fixture_id = ANY(%(fixture_ids)s::uuid[]))
              AND c.recovery_reason <> 'HISTORY_UNQUALIFIED'
              AND c.kickoff_at >= %(window_start)s
              AND c.kickoff_at < %(window_end)s
              AND c.kickoff_at <= statement_timestamp()
              AND (%(competition_root)s::uuid IS NULL
                   OR football.product_competition_root(f.competition_id) = %(competition_root)s)
              AND (%(manual)s OR s.fixture_id IS NULL OR s.next_check_at <= statement_timestamp())
              AND NOT EXISTS (
                  SELECT 1 FROM football.match_provider_mappings existing
                   WHERE existing.match_id = f.fixture_id
                     AND existing.provider_id = p.id
                     AND existing.valid_to IS NULL
                     AND existing.mapping_confidence = 1
                     AND existing.mapping_method IN (
                         'deterministic', 'explicit_crosswalk', 'manual'
                     )
              )
            ORDER BY f.kickoff_at, f.fixture_id""",
        {
            "provider": provider,
            "manual": request.manual,
            "competition_root": request.competition_root,
            "fixture_ids": list(request.fixture_ids) if request.fixture_ids is not None else None,
            **request.window_params,
        },
    ).fetchall()
    connection.commit()
    due: list[DueFixture] = []
    targets: dict[date, set[tuple[str, str, str]]] = {}
    seen: set[UUID] = set()
    for (
        fixture_id,
        utc_day,
        kickoff_at,
        attempts,
        prev_outcome,
        last_checked_at,
        live_urgent,
        comp_id,
        home_id,
        away_id,
    ) in rows:
        cross_key = (str(comp_id), str(home_id), str(away_id))
        targets.setdefault(utc_day, set()).add(cross_key)
        if fixture_id not in seen:
            seen.add(fixture_id)
            due.append(
                DueFixture(
                    fixture_id=fixture_id,
                    provider_match_id="",
                    day=utc_day,
                    kickoff_at=kickoff_at,
                    purpose="RECOVERY",
                    attempts=int(attempts),
                    previous_outcome=prev_outcome,
                    last_checked_at=last_checked_at,
                    urgent_live=bool(live_urgent),
                    cross_key=cross_key,
                )
            )
    return due, targets


def trusted_cross_provider_targets(
    connection: Connection[Any], provider: str, request: RecoveryRequest
) -> dict[date, set[tuple[str, str, str]]]:
    """Return UTC-date-grouped (comp_id, home_id, away_id) for unmapped VERIFIED candidates.

    Only fixtures with already-trusted competition, home-team, and away-team mappings
    for ``provider`` are returned; never matches by name similarity.
    """
    _, targets = trusted_cross_provider_due_fixtures(connection, provider, request)
    return targets


def _select_cross_target_rows(
    normalized: Sequence[FixtureObservation],
    requested: frozenset[str],
    day_targets: set[tuple[str, str, str]] | tuple[()],
) -> tuple[tuple[FixtureObservation, ...], dict[tuple[str, str, str], FixtureObservation]]:
    cross_matches: dict[tuple[str, str, str], list[FixtureObservation]] = {}
    if day_targets:
        for row in normalized:
            key = (
                row.provider_competition_id,
                row.provider_home_team_id,
                row.provider_away_team_id,
            )
            if key in day_targets:
                cross_matches.setdefault(key, []).append(row)
    unambiguous_cross = {
        key: matches[0] for key, matches in cross_matches.items() if len(matches) == 1
    }
    selected_by_id: dict[str, FixtureObservation] = {
        row.provider_match_id: row for row in normalized if row.provider_match_id in requested
    }
    for row in unambiguous_cross.values():
        selected_by_id[row.provider_match_id] = row
    return tuple(selected_by_id.values()), unambiguous_cross


def operational_route(
    sync: OperationalProviderSync,
    fetch: Callable[[date], Calendar],
    normalize: Callable[[Any], Sequence[FixtureObservation]],
    *,
    requestable: Callable[[date], bool] | None = None,
    cross_targets: Mapping[date, set[tuple[str, str, str]]] | None = None,
    cross_due: Sequence[DueFixture] = (),
) -> RecoveryRoute:
    """FotMob, PitchAPI, BTFScores or Soccerway through the operational observation owner."""

    def acquire(
        day: date, requested: frozenset[str], counts: SyncCounts
    ) -> tuple[dict[str, ReturnedResult], UUID]:
        # Before each request, so a suspension taken during the run sends nothing more.
        require_provider_permission(sync.connection, sync.provider_code)
        sync.connection.commit()
        try:
            response = fetch(day)
        except HistoryDeferred as deferred:
            raise ProviderDeferred(str(deferred), deferred.until) from deferred
        counts.successful_requests += 1
        snapshot = sync._record_response(f"fixtures-{day.isoformat()}", response)
        sync.connection.commit()
        day_targets = cross_targets.get(day, ()) if cross_targets else ()
        selected_rows, unambiguous_cross = _select_cross_target_rows(
            list(normalize(response)), requested, day_targets
        )
        rows = sync._calendar_rows(selected_rows, snapshot, day, counts)
        counts.fetched += len(rows)
        _ingest_for_recovery(sync, rows, snapshot, counts)
        sync.connection.commit()
        returned: dict[str, ReturnedResult] = {
            row.provider_match_id: ReturnedResult(
                row.status, row.home_score, row.away_score, row.result_score_basis
            )
            for row in rows
        }
        rows_by_id = {row.provider_match_id: row for row in rows}
        for (comp_id, home_id, away_id), matched_row in unambiguous_cross.items():
            final_row = rows_by_id.get(matched_row.provider_match_id)
            if final_row is not None:
                returned[f"cross:{comp_id}:{home_id}:{away_id}"] = ReturnedResult(
                    final_row.status,
                    final_row.home_score,
                    final_row.away_score,
                    final_row.result_score_basis,
                )
        return returned, snapshot

    def replay(_day: date, ids: frozenset[str], counts: SyncCounts) -> dict[str, str]:
        return _replay_retained(sync, sorted(ids), counts)

    return RecoveryRoute(
        sync.provider_code,
        sync.connection,
        sync.pacer.wait,
        acquire,
        replay,
        requestable=requestable,
        discovery_tolerance=sync.kickoff_tolerance,
        cross_due=tuple(cross_due),
    )


def recover_provider_results(
    sync: OperationalProviderSync,
    fetch: Callable[[date], Calendar],
    normalize: Callable[[Any], Sequence[FixtureObservation]],
    *,
    limit: int,
    day: date | None = None,
    fixture_id: UUID | None = None,
    window: tuple[datetime, datetime] | None = None,
    competition_root: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    requestable: Callable[[date], bool] | None = None,
) -> dict[str, object]:
    """Recover FotMob, PitchAPI, BTFScores or SoccerVital results for due mappings."""
    scoped_ids = tuple(dict.fromkeys(fixture_ids)) if fixture_ids is not None else None
    request = RecoveryRequest(limit, day, fixture_id, window, competition_root, scoped_ids)
    cross_due: list[DueFixture] = []
    cross_targets: dict[date, set[tuple[str, str, str]]] = {}
    if getattr(sync, "score_only", False):
        cross_due, cross_targets = trusted_cross_provider_due_fixtures(
            sync.connection, sync.provider_code, request
        )
    route = operational_route(
        sync,
        fetch,
        normalize,
        requestable=requestable,
        cross_targets=cross_targets,
        cross_due=cross_due,
    )
    summary = run_recovery(route, request)
    if getattr(sync, "missing_mappings_detected", None):
        summary["missing_mappings_detected"] = list(sync.missing_mappings_detected)
    return summary


def _api_football_terminal_rows(
    sync: ProductSync,
    rows: Sequence[Mapping[str, Any]],
    provider_ids: frozenset[str],
    observed_at: datetime,
) -> list[Mapping[str, Any]]:
    """Select exact mapped final scores. Never create identity from a recovery request."""
    eligible = []
    for row in rows:
        fixture = _mapping(row, "fixture")
        if str(fixture.get("id")) not in provider_ids:
            continue
        if _mapping(fixture, "status").get("short") not in {"FT", "AET", "PEN"}:
            continue
        goals = _mapping(row, "goals")
        if goals.get("home") is None or goals.get("away") is None:
            continue
        league = _mapping(row, "league")
        teams = _mapping(row, "teams")
        proof = sync.connection.execute(
            f"""SELECT f.fixture_id,f.competition_id,match.season_id
               FROM football.product_fixtures f
               JOIN football.matches match ON match.id=f.fixture_id
               JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id
               JOIN football.providers p ON p.id=m.provider_id AND p.code='api_football'
               JOIN football.competition_provider_mappings cm ON cm.provider_id=p.id
                 AND cm.competition_id=f.competition_id AND cm.provider_competition_id=%s
                 AND cm.valid_to IS NULL AND football.product_mapping_trusted(
                     'competition', cm.id, cm.competition_id)
               JOIN football.team_provider_mappings h ON h.provider_id=p.id
                 AND h.team_id=f.home_team_id AND h.provider_team_id=%s
                 AND h.valid_to IS NULL
                 AND football.product_mapping_trusted('team', h.id, h.team_id)
               JOIN football.team_provider_mappings a ON a.provider_id=p.id
                 AND a.team_id=f.away_team_id AND a.provider_team_id=%s
                 AND a.valid_to IS NULL
                 AND football.product_mapping_trusted('team', a.id, a.team_id)
               WHERE m.provider_match_id=%s AND {_EXACT_MAPPING}
                 AND f.identity_status='VERIFIED' AND f.kickoff_at=%s::timestamptz
                 AND f.updated_at <= %s
                 AND (f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED',
                                   'INTERRUPTED','POSTPONED')
                      OR (f.status='FINISHED' AND (
                          (f.home_score=%s AND f.away_score=%s)
                          OR (%s='FT' AND f.result_score_basis='REGULATION_90' AND EXISTS (
                              SELECT 1 FROM football.product_team_match_history h
                              JOIN football.source_snapshots s ON s.id=h.source_snapshot_id
                              WHERE h.fixture_id=f.fixture_id
                                AND h.source_provider_code='api_football'
                                AND (h.home_goals,h.away_goals)=(f.home_score,f.away_score)
                                AND s.acquired_at<%s
                          ))
                      )))""",
            (
                str(league.get("id")),
                str(_mapping(teams, "home").get("id")),
                str(_mapping(teams, "away").get("id")),
                str(fixture["id"]),
                fixture.get("date"),
                observed_at,
                goals["home"],
                goals["away"],
                _mapping(fixture, "status")["short"],
                observed_at,
            ),
        ).fetchall()
        if len(proof) == 1 and proof[0][2] == stable_id(
            "season", proof[0][1], int(league["season"])
        ):
            eligible.append(row)
    return eligible


def _api_football_returned(rows: Sequence[Mapping[str, Any]]) -> dict[str, ReturnedResult]:
    returned = {}
    for row in rows:
        fixture = _mapping(row, "fixture")
        short = str(_mapping(fixture, "status").get("short"))
        goals = _mapping(row, "goals")
        returned[str(fixture.get("id"))] = ReturnedResult(
            "FINISHED" if short in {"FT", "AET", "PEN"} else short,
            goals.get("home"),
            goals.get("away"),
            _api_football_score_basis(short),
        )
    return returned


def _replay_api_football(
    sync: ProductSync,
    day: date,
    requested: frozenset[str],
    counts: SyncCounts,
    *,
    score_only: bool = False,
) -> None:
    """Re-offer retained, checksum-verified responses for this date before a request.

    The same identity proof and result owners run with each snapshot's original
    acquisition time; a stored row newer than the snapshot is never overwritten.
    """
    from football.product.history_requalification import _rows as retained_fixture_rows

    snapshots = sync.connection.execute(
        """SELECT * FROM (
             SELECT s.id,s.acquired_at,s.manifest_path,s.manifest_sha256
             FROM football.source_snapshots s
             JOIN football.providers p ON p.id=s.provider_id AND p.code='api_football'
             WHERE s.source_identity=%s AND s.status='validated'
               AND s.acquired_at<=statement_timestamp()
             ORDER BY s.acquired_at DESC,s.id DESC LIMIT 3) newest
           ORDER BY acquired_at,id""",
        (f"fixtures-{day.isoformat()}",),
    ).fetchall()
    sync.connection.commit()
    for snapshot, acquired_at, path, sha256 in snapshots:
        try:
            rows = retained_fixture_rows(sync.data_root, path, sha256)
            with sync.connection.transaction():
                acquire_locks(sync.connection, (IDENTITY_ADMISSION_LOCK,))
                eligible = _api_football_terminal_rows(sync, rows, requested, acquired_at)
                stored = sync._store_fixtures(
                    eligible, snapshot, acquired_at, requested_day=day,
                    persist_new_fixtures=not score_only, resolve_duplicates=not score_only,
                )  # fmt: skip
                counts.stored_observations_reconciled += len(stored)
                counts.history_inserted += sync._qualify_finished_history(
                    stored, snapshot, acquired_at
                )
        except (Error, OSError, ValueError) as error:
            reason = "RETAINED_REPLAY_BLOCKED: " + (str(error).splitlines() or [""])[0]
            counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1


# In the final hours before a date leaves API-Football's plan window, recovery may use
# one request of the live-sync reserve for that date: it is the last chance to read
# late kickoffs of that date, and a single request is all a date needs.
LAST_CHANCE = timedelta(hours=6)


def _expiring(day: date, window_days: int | None, window_end: datetime) -> bool:
    """Whether ``day`` leaves the request window at ``window_end``."""
    return window_days is not None and day == window_end.date() - timedelta(days=window_days + 1)


def _last_chance(connection: Connection[Any], day: date, window_end: datetime) -> bool:
    """Claim the one reserve request of an expiring date in its window's final hours."""
    if datetime.now(UTC) < window_end - LAST_CHANCE:
        return False
    row = connection.execute(
        """INSERT INTO football.product_provider_refresh_state
               (provider_code,resource_name,last_attempt_at,next_attempt_at)
           VALUES ('api_football',%s,clock_timestamp(),'infinity')
           ON CONFLICT (provider_code,resource_name) DO NOTHING RETURNING 1""",
        (f"result-recovery-last-chance-{day.isoformat()}",),
    ).fetchone()
    connection.commit()
    return row is not None


def _reserve_hold(
    sync: ProductSync, reserve: int, window_days: int | None, day: date
) -> datetime | None:
    """When to recheck while remaining requests are within the live-sync reserve.

    Normally the end of the UTC day. A date leaving the window today is held only
    until its final hours, so its one last-chance request is not slept through.
    """
    row = sync.connection.execute(
        """SELECT remaining_requests FROM football.provider_request_budgets
           WHERE provider_code='api_football'
             AND window_date=(statement_timestamp() AT TIME ZONE 'UTC')::date"""
    ).fetchone()
    sync.connection.commit()
    remaining = None if row is None else row[0]
    if remaining is None or remaining > reserve:
        return None
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    end_of_day = datetime.combine(tomorrow, datetime.min.time(), UTC)
    if remaining <= 0 or not _expiring(day, window_days, end_of_day):
        return end_of_day
    if _last_chance(sync.connection, day, end_of_day):
        return None
    final_hours = end_of_day - LAST_CHANCE
    return final_hours if datetime.now(UTC) < final_hours else end_of_day


def api_football_route(
    sync: ProductSync,
    refresh: OperationalProviderSync,
    window_days: int | None = None,
    reserve: int | None = None,
    *,
    score_only: bool = False,
) -> RecoveryRoute:
    """API-Football through the MVP fixture owner and its request budget.

    ``score_only`` (score refresh) stores results only on entities API-Football
    already maps and resolves no new duplicates: the score writer, not the importer.

    ``window_days`` bounds requests to UTC dates no older than that many days before
    today; ``None`` requests any date. ``reserve`` keeps that many of the provider's
    reported remaining daily requests for live synchronization: recovery defers
    until the next UTC day once remaining requests reach it, except for one request of
    a date in the last hours before it leaves the window.
    """

    def held_until(day: date) -> datetime | None:
        return None if reserve is None else _reserve_hold(sync, reserve, window_days, day)

    def requestable(day: date) -> bool:
        assert window_days is not None
        return day >= datetime.now(UTC).date() - timedelta(days=window_days)

    def acquire(
        day: date, requested: frozenset[str], counts: SyncCounts
    ) -> tuple[dict[str, ReturnedResult], UUID]:
        try:
            response = sync.client.fixtures_for_date(day, paginate=True)
        except ApiFootballError as error:
            if error.capability_status is CapabilityStatus.PLAN_RESTRICTION:
                raise ProviderScopeUnsupported(str(error)[:300]) from error
            if error.retry_after:
                raise ProviderDeferred("PROVIDER_COOLDOWN", error.retry_after) from error
            raise ProviderFetchError("PROVIDER_REQUEST_FAILED") from error
        counts.successful_requests += 1
        counts.fetched += len(response.rows)
        snapshot = sync._record_response(f"fixtures-{day.isoformat()}", response)
        original = sync.connection.execute(
            "SELECT acquired_at FROM football.source_snapshots WHERE id=%s", (snapshot,)
        ).fetchone()
        assert original is not None
        sync.connection.commit()
        with sync.connection.transaction():
            acquire_locks(sync.connection, (IDENTITY_ADMISSION_LOCK,))
            eligible = _api_football_terminal_rows(sync, response.rows, requested, original[0])
            stored = sync._store_fixtures(
                eligible, snapshot, original[0], requested_day=day,
                persist_new_fixtures=not score_only, resolve_duplicates=not score_only,
            )  # fmt: skip
            counts.matched += len(stored)
            counts.updated += len(stored)
            counts.history_inserted += sync._qualify_finished_history(stored, snapshot, original[0])
        requested_rows = [
            row for row in response.rows if str(_mapping(row, "fixture").get("id")) in requested
        ]
        return _api_football_returned(requested_rows), snapshot

    def replay(day: date, requested: frozenset[str], counts: SyncCounts) -> None:
        _replay_api_football(sync, day, requested, counts, score_only=score_only)

    return RecoveryRoute(
        "api_football",
        sync.connection,
        refresh.pacer.wait,
        acquire,
        replay,
        requestable if window_days is not None else None,
        held_until,
    )


def recover_api_football_results(
    sync: ProductSync,
    refresh: OperationalProviderSync,
    *,
    limit: int,
    day: date | None,
    fixture_id: UUID | None,
    window_days: int | None = None,
    reserve: int | None = None,
    window: tuple[datetime, datetime] | None = None,
    competition_root: UUID | None = None,
    fixture_ids: Sequence[UUID] | None = None,
    score_only: bool = False,
) -> dict[str, object]:
    scoped_ids = tuple(dict.fromkeys(fixture_ids)) if fixture_ids is not None else None
    return run_recovery(
        api_football_route(sync, refresh, window_days, reserve, score_only=score_only),
        RecoveryRequest(limit, day, fixture_id, window, competition_root, scoped_ids),
    )


# --------------------------------------------------------------------------- summary


def recovery_coverage(connection: Connection[Any]) -> dict[str, object]:
    """Current recovery population and each fixture's disposition."""
    row = connection.execute(
        f"""WITH c AS MATERIALIZED (
              SELECT c.*,EXISTS (
                  SELECT 1 FROM football.match_provider_mappings m
                  JOIN football.providers p ON p.id=m.provider_id
                  WHERE m.match_id=c.fixture_id AND p.code=ANY(%(providers)s)
                    AND {_EXACT_MAPPING}) AS routed,
                  NOT EXISTS (
                  SELECT 1 FROM football.product_result_recovery_state s
                  WHERE s.fixture_id=c.fixture_id) AS never_checked,
                  NOT EXISTS (
                  SELECT 1 FROM football.product_result_recovery_state s
                  WHERE s.fixture_id=c.fixture_id
                    AND s.next_check_at>statement_timestamp()) AS runnable
              FROM football.product_result_recovery_candidates c)
           SELECT count(*),
                  count(*) FILTER (WHERE status<>'FINISHED'),
                  count(*) FILTER (WHERE identity_status<>'VERIFIED'),
                  count(*) FILTER (WHERE identity_status='VERIFIED' AND NOT routed),
                  count(*) FILTER (WHERE identity_status='VERIFIED' AND routed),
                  count(*) FILTER (WHERE identity_status='VERIFIED' AND routed AND never_checked),
                  count(*) FILTER (WHERE identity_status='VERIFIED' AND routed AND runnable),
                  extract(epoch FROM statement_timestamp()-min(kickoff_at) FILTER (
                      WHERE identity_status='VERIFIED' AND routed AND runnable))::bigint,
                  COALESCE((SELECT jsonb_object_agg(recovery_reason,n) FROM (
                      SELECT recovery_reason,count(*) n FROM c GROUP BY 1) r),'{{}}'::jsonb)
           FROM c""",
        {"providers": list(RECOVERY_PROVIDERS)},
    ).fetchone()
    blockers = connection.execute(
        """SELECT s.outcome,count(*) FROM football.product_result_recovery_state s
           JOIN football.product_result_recovery_candidates c ON c.fixture_id=s.fixture_id
           GROUP BY 1 ORDER BY 1"""
    ).fetchall()
    participation = connection.execute(
        f"""SELECT p.code,
                   count(DISTINCT c.fixture_id) FILTER (WHERE c.identity_status='VERIFIED'),
                   count(DISTINCT c.fixture_id) FILTER (WHERE c.identity_status<>'VERIFIED')
            FROM football.product_result_recovery_candidates c
            JOIN football.match_provider_mappings m ON m.match_id=c.fixture_id AND {_EXACT_MAPPING}
            JOIN football.providers p ON p.id=m.provider_id
            GROUP BY 1 ORDER BY 1"""
    ).fetchall()
    outcomes = connection.execute(
        """SELECT s.provider_code,s.outcome,count(*)
           FROM football.product_result_recovery_state s GROUP BY 1,2"""
    ).fetchall()
    connection.commit()
    assert row is not None
    providers: dict[str, dict[str, object]] = {
        code: {
            "verified_candidates": verified,
            "identity_pending_candidates": pending,
            "recovery_route": code in RECOVERY_PROVIDERS,
            "outcomes": {},
        }
        for code, verified, pending in participation
    }
    for code, outcome, count in outcomes:
        entry = providers.setdefault(
            code,
            {
                "verified_candidates": 0,
                "identity_pending_candidates": 0,
                "recovery_route": True,
                "outcomes": {},
            },
        )
        outcome_counts = entry["outcomes"]
        assert isinstance(outcome_counts, dict)
        outcome_counts[outcome] = count
    return {
        "provider_participation": providers,
        "candidates": row[0],
        "overdue": row[1],
        "identity_pending": row[2],
        "no_operational_route": row[3],
        "routed": row[4],
        "never_checked": row[5],
        "runnable": row[6],
        "oldest_runnable_age_seconds": row[7],
        "by_reason": row[8],
        "dispositions": dict(blockers),
    }


def finish_result_recovery(connection: Connection[Any]) -> dict[str, object]:
    """Use the existing settlement queue and report current recovery dispositions."""
    settled = settle_external_predictions(connection, datetime.now(UTC))
    return {**recovery_coverage(connection), "settled_external_predictions": settled}


def _request_outcome(
    connection: Connection[Any],
    request: RecoveryRequest,
    providers: Sequence[str],
    fixture_outcomes: Mapping[str, str],
    selected: int,
) -> str | None:
    """The best provider outcome for an operator's fixture, or why nothing ran."""
    if request.fixture_id is not None:
        resolved = sorted(o for o in fixture_outcomes.values() if o in RESOLVED)
        if resolved:
            return resolved[0]
        if fixture_outcomes:
            return ",".join(sorted(set(fixture_outcomes.values())))
        return explain_unselected(connection, request, providers)
    if request.day is not None and not selected:
        return explain_unselected(connection, request, providers)
    return None


def summarize_recovery(
    connection: Connection[Any],
    request: RecoveryRequest,
    providers: Mapping[str, object],
    errors: Mapping[str, str],
) -> dict[str, object]:
    """Combine provider passes into one run summary with an explicit request outcome.

    Counts are domain outcomes, not fetched resources. An operator's fixture request
    that ends unresolved reports ``COMPLETED_UNRESOLVED`` rather than success.
    """
    totals: Counter[str] = Counter()
    fixture_outcomes: dict[str, str] = {}
    selected = 0
    deferred: list[str] = []
    for name, result in providers.items():
        if not isinstance(result, Mapping):
            continue
        if result.get("deferred_until"):
            deferred.append(str(result["deferred_until"]))
        for key in ("recovered", "corrected", "verified_unchanged", "unresolved", "coordinated"):
            totals[key] += int(result.get(key) or 0)
        selected += int(result.get("selected_dates") or 0)
        for fixture, outcome in dict(result.get("fixtures") or {}).items():
            if fixture == str(request.fixture_id):
                fixture_outcomes[name] = str(outcome)
    request_outcome = _request_outcome(
        connection, request, list(providers), fixture_outcomes, selected
    )
    status = "COMPLETED_WITH_ERRORS" if errors else "COMPLETED"
    if status == "COMPLETED" and request_outcome is not None and request_outcome not in RESOLVED:
        status = "COMPLETED_UNRESOLVED"
    return {
        "status": status,
        "request_outcome": request_outcome,
        "request_outcomes_by_provider": dict(sorted(fixture_outcomes.items())),
        "deferred_until": max(deferred, key=datetime.fromisoformat) if deferred else None,
        **{
            key: totals[key]
            for key in ("recovered", "corrected", "verified_unchanged", "unresolved", "coordinated")
        },
        "providers": dict(providers),
        "errors": dict(errors),
        **finish_result_recovery(connection),
    }
