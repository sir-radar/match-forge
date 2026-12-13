"""Provisional team admission (V3 R08_ID prevention, AUTHORIZE_PROVISIONAL_TEAM_ADMISSION_V1).

Every inserted product team is recorded PROVISIONAL in
``football.team_identity_admissions`` by a database trigger, whichever ingestion
pathway inserted it. This resolver settles each provisional team with the schedule
corroboration contract (``schedule_corroborated_crosswalk_v1``):

- its provider's fixtures align, under the contract's thresholds, with exactly one
  existing canonical team: a **crosswalk** is proposed. It is applied by the team
  identity reconciliation as an ordinary gated, backed-up and reversible team merge
  into that canonical team; the merge trigger then marks the admission CROSSWALKED;
- none of its fixtures meets any canonical team at the same kickoff, it has at least
  ``MIN_TEAM_FIXTURES`` observed matches and is ``CONFIRM_AFTER`` old: it is
  **confirmed** as a new club;
- otherwise (too little evidence, conflicting or ambiguous alignment, a split
  schedule) it stays PROVISIONAL with the reason and is retried.

Names only propose candidates, as in the contract. Canonical candidates are teams
that are themselves CONFIRMED, so two provisional copies never vouch for each other.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.identity.names import normalize_team_name, similar_names
from football.product.domain import stable_id
from football.product.schedule_corroboration import (
    MIN_TEAM_FIXTURES,
    PAIR_WINDOW,
    Canonical,
    Observed,
    _seeds,
    align,
    category,
)

CONTRACT = "TeamProvisionalAdmissionV1"
DECISION = "AUTHORIZE_PROVISIONAL_TEAM_ADMISSION_V1"
RULE_CROSSWALK = "schedule_corroborated_crosswalk_v1"
RULE_NEW_CLUB = "schedule_corroborated_new_club_v1"
REOPEN_RULE = "provider_scoped_placeholder_v1"
# A new club is confirmed only once other providers had time to report the same
# matches; until then it serves normally but stays PROVISIONAL.
CONFIRM_AFTER = timedelta(days=7)
RETRY_AFTER = timedelta(hours=6)
# Reasons that mean the evidence points at more than one identity: never confirm.
# A CONFIRMED team of one competition with a similar name and the same category
# markers that never plays on any of this team's match days is the same club seen
# through another provider (NAME_TWIN_ADMISSION_GUARD_V1): never confirm a second
# identity; team identity reconciliation evaluates the pair instead.
NAME_TWIN = "NAME_TWIN_IN_COMPETITION"
CONFLICTING = frozenset(
    {"CONFLICTING_SCHEDULE_EVIDENCE", "AMBIGUOUS_COMPETITION", "SPLIT_CANONICAL_CANDIDATES"}
)


def _sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


@dataclass
class Assessment:
    team: UUID
    outcome: str  # CROSSWALK | CONFIRM | DEFER
    reason: str
    target: UUID | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def evidence_sha256(self) -> str:
        return _sha256(self.evidence)

    def record(self) -> dict[str, Any]:
        return {
            "team_id": str(self.team),
            "outcome": self.outcome,
            "reason": self.reason,
            "target_team_id": str(self.target) if self.target else None,
            "evidence_sha256": self.evidence_sha256,
        }


def due(
    connection: Connection[Any], now: datetime, *, team_ids: Sequence[UUID] | None = None
) -> list[tuple[UUID, datetime]]:
    """Provisional teams due for assessment, prioritizing live and imminent fixtures.

    When ``team_ids`` is given, those provisional teams are returned immediately
    regardless of ``next_attempt_at`` so urgent live/imminent reconciliation never
    waits for backoff.
    """
    if team_ids is not None:
        if not team_ids:
            return []
        return [
            (row[0], row[1])
            for row in connection.execute(
                """SELECT team_id, admitted_at FROM football.team_identity_admissions
                   WHERE state = 'PROVISIONAL' AND team_id = ANY(%s)
                   ORDER BY next_attempt_at, team_id""",
                (list(team_ids),),
            )
        ]
    return [
        (row[0], row[1])
        for row in connection.execute(
            """SELECT a.team_id, a.admitted_at
               FROM football.team_identity_admissions a
               LEFT JOIN LATERAL (
                   SELECT min(CASE
                       WHEN f.status IN ('LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
                        AND f.kickoff_at BETWEEN %(now)s - interval '4 hours'
                                             AND %(now)s + interval '15 minutes'
                       THEN 1
                       WHEN f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
                        AND f.kickoff_at < %(now)s - interval '4 hours'
                       THEN 2
                       WHEN f.status = 'SCHEDULED'
                        AND f.kickoff_at BETWEEN %(now)s - interval '4 hours'
                                             AND %(now)s + interval '48 hours'
                       THEN 3
                       ELSE 4
                   END) AS urgency
                   FROM football.product_fixtures f
                   WHERE f.identity_status = 'PROVISIONAL'
                     AND a.team_id IN (f.home_team_id, f.away_team_id)
               ) u ON true
               WHERE a.state = 'PROVISIONAL' AND a.next_attempt_at <= %(now)s
               ORDER BY coalesce(u.urgency, 5), a.next_attempt_at, a.team_id""",
            {"now": now},
        )
    ]


def states(connection: Connection[Any], teams: Sequence[UUID]) -> dict[UUID, str]:
    """Admission state per team; a team without a ledger row counts as CONFIRMED."""
    found = dict(
        connection.execute(
            "SELECT team_id, state FROM football.team_identity_admissions WHERE team_id = ANY(%s)",
            (list(teams),),
        ).fetchall()
    )
    return {team: found.get(team, "CONFIRMED") for team in teams}


def _natives(connection: Connection[Any], team: UUID) -> list[tuple[str, str]]:
    return [
        (row[0], row[1])
        for row in connection.execute(
            """SELECT p.code, m.provider_team_id FROM football.team_provider_mappings m
               JOIN football.providers p ON p.id = m.provider_id
               WHERE m.team_id = %(team)s AND m.valid_to IS NULL
               UNION
               SELECT provider_code, provider_team_id FROM football.product_team_aliases
               WHERE team_id = %(team)s
               ORDER BY 1, 2""",
            {"team": team},
        )
    ]


def _observed(connection: Connection[Any], provider: str, native: str) -> list[Observed]:
    """The provider's newest observation of every match in the provider competitions
    the native team plays in, so the competition-level thresholds can be met."""
    return [
        Observed(row[0], row[1], row[2], row[3], row[4], row[5])
        for row in connection.execute(
            """WITH competitions AS (
                   SELECT DISTINCT provider_competition_id
                   FROM football.product_provider_fixture_observations
                   WHERE provider_code = %(provider)s
                     AND %(native)s IN (provider_home_team_id, provider_away_team_id))
               SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id,
                      o.provider_home_team_id, o.provider_home_team_name,
                      o.provider_away_team_id, o.provider_away_team_name, o.kickoff_at
               FROM football.product_provider_fixture_observations o
               JOIN competitions c USING (provider_competition_id)
               JOIN football.source_snapshots s
                 ON s.id = o.source_snapshot_id AND s.status = 'validated'
               -- A listing without both native team IDs can never prove identity.
               WHERE o.provider_code = %(provider)s
                 AND o.provider_home_team_id IS NOT NULL AND o.provider_away_team_id IS NOT NULL
               ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC""",
            {"provider": provider, "native": native},
        )
    ]


def _canonical(
    connection: Connection[Any], observed: Sequence[Observed], team: UUID
) -> list[Canonical]:
    """Verified fixtures at the observed kickoffs between CONFIRMED teams, never
    the provisional team's own copies."""
    kickoffs = sorted({row.kickoff for row in observed})
    if not kickoffs:
        return []
    records = connection.execute(
        # Each kickoff window is its own range scan on product_fixtures_date_idx; the
        # OFFSET fence stops the planner flattening it into a scan of every fixture.
        """WITH k AS (SELECT DISTINCT unnest(%(kickoffs)s::timestamptz[]) AS kickoff),
           near AS MATERIALIZED (
               SELECT DISTINCT f.fixture_id, f.competition_id, f.home_team_id,
                      f.away_team_id, f.kickoff_at
               FROM k CROSS JOIN LATERAL (
                   SELECT f.fixture_id, f.competition_id, f.home_team_id, f.away_team_id,
                          f.kickoff_at
                   FROM football.product_fixtures f
                   WHERE f.kickoff_at BETWEEN k.kickoff - %(window)s AND k.kickoff + %(window)s
                     AND f.identity_status = 'VERIFIED'
                   OFFSET 0
               ) f
               WHERE %(team)s NOT IN (f.home_team_id, f.away_team_id)
           )
           SELECT f.fixture_id, f.competition_id, f.home_team_id, f.away_team_id,
                  f.kickoff_at, h.name, a.name,
                  ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
                        WHERE x.team_id = f.home_team_id),
                  ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
                        WHERE x.team_id = f.away_team_id)
           FROM near f
           JOIN football.product_competitions c ON c.competition_id = f.competition_id
           JOIN football.product_teams h ON h.team_id = f.home_team_id
           JOIN football.product_teams a ON a.team_id = f.away_team_id
           WHERE c.metadata_status = 'VERIFIED'
             AND NOT EXISTS (
                 SELECT 1 FROM football.team_identity_admissions ad
                 WHERE ad.team_id IN (f.home_team_id, f.away_team_id)
                   AND ad.state <> 'CONFIRMED')
             AND NOT EXISTS (
                 SELECT 1 FROM football.fixture_identity_resolutions r
                 WHERE r.member_fixture_id = f.fixture_id AND r.active
                   AND (r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                        OR r.representative_fixture_id <> f.fixture_id))""",
        {"kickoffs": kickoffs, "window": PAIR_WINDOW, "team": team},
    ).fetchall()
    return [
        Canonical(
            r[0],
            r[1],
            r[2],
            frozenset({normalize_team_name(r[5]), *r[7]}),
            r[3],
            frozenset({normalize_team_name(r[6]), *r[8]}),
            r[4],
        )
        for r in records
    ]


def _trusted(
    connection: Connection[Any], provider: str, observed: Sequence[Observed], team: UUID
) -> dict[str, UUID]:
    """Provider teams already admitted to a CONFIRMED canonical team (merge roots)."""
    natives = sorted({side for row in observed for side in (row.home, row.away)})
    return {
        row[0]: row[1]
        for row in connection.execute(
            """SELECT m.provider_team_id,
                      football.product_team_merge_at(m.effective_team_id, statement_timestamp())
               FROM football.product_effective_team_mappings m
               JOIN football.providers p ON p.id = m.provider_id AND p.code = %(provider)s
               LEFT JOIN football.team_identity_admissions ad
                 ON ad.team_id = football.product_team_merge_at(
                        m.effective_team_id, statement_timestamp())
               WHERE m.provider_team_id = ANY(%(natives)s) AND m.valid_to IS NULL
                 AND coalesce(ad.state, 'CONFIRMED') = 'CONFIRMED'
                 AND m.effective_team_id <> %(team)s""",
            {"provider": provider, "natives": natives, "team": team},
        )
    }


def _names(connection: Connection[Any], canonical: Sequence[Canonical]) -> dict[UUID, str]:
    teams = sorted({t for f in canonical for t in (f.home, f.away)})
    return dict(
        connection.execute(
            "SELECT team_id, name FROM football.product_teams WHERE team_id = ANY(%s)", (teams,)
        ).fetchall()
    )


def _native_assessment(
    connection: Connection[Any], team: UUID, provider: str, native: str
) -> dict[str, Any]:
    observed = _observed(connection, provider, native)
    own = [row for row in observed if native in (row.home, row.away)]
    canonical = _canonical(connection, observed, team)
    trusted = _trusted(connection, provider, observed, team)
    trusted.pop(native, None)
    names = _names(connection, canonical)
    # Same-side canonical teams at the native's kickoffs: any is a candidate.
    candidates: dict[UUID, int] = defaultdict(int)
    for row, fixture in _seeds(own, canonical, trusted):
        if abs(row.kickoff - fixture.kickoff) <= PAIR_WINDOW:
            candidates[fixture.home if row.home == native else fixture.away] += 1
    alignment = align(observed, canonical, trusted, names=names)
    target = alignment.teams.get(native) if alignment.reason == "ALIGNED" else None
    reason = alignment.reason
    if target is None and native in alignment.evidence.get("canonical_duplicate_teams", []):
        reason = "SPLIT_CANONICAL_CANDIDATES"
    return {
        "provider": provider,
        "native": native,
        "observed_matches": len(own),
        "candidates": {str(k): v for k, v in sorted(candidates.items(), key=str)},
        "alignment_reason": reason,
        "target_team_id": str(target) if target else None,
        "aligned_fixtures": [
            {"provider_match_id": row.match, "fixture_id": str(fixture.fixture_id)}
            for row, fixture in alignment.fixtures
            if native in (row.home, row.away)
        ],
        "alignment": alignment.evidence,
    }


def assess(
    connection: Connection[Any], team: UUID, admitted_at: datetime, now: datetime
) -> Assessment:
    """Read-only: what the contract says about one provisional team now."""
    natives = _natives(connection, team)
    found = [_native_assessment(connection, team, p, n) for p, n in natives]
    evidence: dict[str, Any] = {
        "contract": CONTRACT,
        "decision": DECISION,
        "team_id": str(team),
        "assessed_at": now.isoformat(),
        "natives": found,
        "thresholds": {
            "min_team_fixtures": MIN_TEAM_FIXTURES,
            "confirm_after_days": CONFIRM_AFTER.days,
            "pair_window_seconds": int(PAIR_WINDOW.total_seconds()),
        },
    }
    if not found:
        return Assessment(team, "DEFER", "NO_PROVIDER_NATIVE", evidence=evidence)
    targets = {item["target_team_id"] for item in found if item["target_team_id"]}
    if len(targets) > 1:
        return Assessment(team, "DEFER", "NATIVES_ALIGN_DIFFERENTLY", evidence=evidence)
    if targets:
        evidence["rule"] = RULE_CROSSWALK
        return Assessment(team, "CROSSWALK", "ALIGNED", UUID(targets.pop()), evidence)
    conflicting = sorted({item["alignment_reason"] for item in found} & CONFLICTING)
    if conflicting:
        return Assessment(team, "DEFER", conflicting[0], evidence=evidence)
    if any(item["candidates"] for item in found):
        # Some fixture meets a canonical team without full alignment yet: wait for
        # more evidence; a possible duplicate is never confirmed.
        return Assessment(team, "DEFER", "CANDIDATE_NOT_YET_ALIGNED", evidence=evidence)
    if sum(item["observed_matches"] for item in found) < MIN_TEAM_FIXTURES:
        return Assessment(team, "DEFER", "TOO_FEW_OBSERVED_MATCHES", evidence=evidence)
    if now - admitted_at < CONFIRM_AFTER:
        return Assessment(team, "DEFER", "AWAITING_OTHER_PROVIDERS", evidence=evidence)
    twins = name_twins(connection, team)
    if twins:
        evidence["name_twins"] = [str(twin) for twin in twins]
        return Assessment(team, "DEFER", f"{NAME_TWIN}:{twins[0]}", evidence=evidence)
    evidence["rule"] = RULE_NEW_CLUB
    return Assessment(team, "CONFIRM", "NO_CANONICAL_TEAM_ALIGNS", evidence=evidence)


def name_twins(connection: Connection[Any], team: UUID) -> list[UUID]:
    """CONFIRMED teams of the team's competitions with a similar name and the same
    category markers that never play on one of the team's match days (so never meet
    it). Distinct clubs of one league share match days; a reserve, youth or women's
    side carries other markers."""
    rows = connection.execute(
        """WITH mine AS MATERIALIZED (
               SELECT competition_id, kickoff_at::date AS day
               FROM football.product_fixtures
               WHERE %(team)s IN (home_team_id, away_team_id)),
           others AS (
               SELECT DISTINCT side.team_id
               FROM football.product_fixtures f
               CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) side(team_id)
               WHERE f.competition_id IN (SELECT competition_id FROM mine)
                 AND side.team_id <> %(team)s)
           SELECT t.team_id, t.name
           FROM others o
           JOIN football.product_teams t ON t.team_id = o.team_id
           LEFT JOIN football.team_identity_admissions ad ON ad.team_id = o.team_id
           WHERE coalesce(ad.state, 'CONFIRMED') = 'CONFIRMED'
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_fixtures g
                 WHERE o.team_id IN (g.home_team_id, g.away_team_id)
                   AND g.kickoff_at::date IN (SELECT day FROM mine))""",
        {"team": team},
    ).fetchall()
    own = connection.execute(
        "SELECT name FROM football.product_teams WHERE team_id = %s", (team,)
    ).fetchone()
    if not own:
        return []
    label = {normalize_team_name(own[0])} - {""}
    return sorted(
        other
        for other, name in rows
        if category(name) == category(own[0])
        and similar_names(label, {normalize_team_name(name)} - {""})
    )


def assess_due(
    connection: Connection[Any],
    now: datetime,
    budget: timedelta | None = None,
    stop: Callable[[], bool] | None = None,
) -> list[Assessment]:
    """Assess due teams oldest first; with ``budget`` stop when it is spent, and once
    ``stop`` (a release waiting to cut over) is true after one assessment. Teams not
    reached stay due, so the next cycle resumes with them."""
    started = time.monotonic()
    found: list[Assessment] = []
    for team, admitted in due(connection, now):
        if budget is not None and time.monotonic() - started >= budget.total_seconds():
            break
        if found and stop is not None and stop():
            break
        found.append(assess(connection, team, admitted, now))
    return found


def legacy_placeholders(connection: Connection[Any]) -> list[tuple[UUID, str, str]]:
    """Teams recorded CONFIRMED before the ledger whose ID is the provider-scoped
    identity a provider minted for one of its natives (REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1)."""
    rows = connection.execute(
        """SELECT a.team_id, p.code, m.provider_team_id
           FROM football.team_identity_admissions a
           JOIN football.team_provider_mappings m
             ON m.team_id = a.team_id AND m.valid_to IS NULL
            AND m.mapping_method = 'deterministic'
           JOIN football.providers p ON p.id = m.provider_id
           WHERE a.state = 'CONFIRMED' AND a.rule = 'PRE_ADMISSION_LEDGER_V1'
             AND a.pathway = 'pre-admission-ledger'
           ORDER BY a.team_id"""
    ).fetchall()
    return [
        (team, provider, native)
        for team, provider, native in rows
        if team == stable_id("provider-scoped-team", provider, native)
    ]


def reopen_legacy_placeholders(connection: Connection[Any]) -> dict[str, int]:
    """Return proven legacy placeholders to PROVISIONAL so admission settles them.

    The owner routine refuses a team another provider or a trusted mapping vouches
    for; a refused team stays CONFIRMED and is counted, never forced.
    """
    counts = {"reopened": 0, "refused": 0}
    for team, provider, native in legacy_placeholders(connection):
        row = connection.execute(
            "SELECT football.reopen_legacy_team_admission(%s,%s,%s,%s)",
            (team, provider, native, Jsonb({"rule": REOPEN_RULE})),
        ).fetchone()
        counts["reopened" if row and row[0] else "refused"] += 1
    return counts


def record(connection: Connection[Any], assessments: Sequence[Assessment]) -> dict[str, int]:
    """Write confirmations and deferrals. Crosswalks are left to the merge, whose
    trigger moves the admission; until it applies, the team is deferred with the
    proposal as its reason."""
    counts: dict[str, int] = defaultdict(int)
    for item in assessments:
        if item.outcome == "CONFIRM":
            row = connection.execute(
                "SELECT football.confirm_team_admission(%s,%s,%s,%s,%s)",
                (item.team, RULE_NEW_CLUB, item.reason, Jsonb(item.evidence), item.evidence_sha256),
            ).fetchone()
            counts["confirmed" if row and row[0] else "unchanged"] += 1
            continue
        reason = f"CROSSWALK_PROPOSED:{item.target}" if item.outcome == "CROSSWALK" else item.reason
        connection.execute(
            "SELECT football.defer_team_admission(%s,%s,%s,%s)",
            (
                item.team,
                reason,
                Jsonb(item.evidence | {"evidence_sha256": item.evidence_sha256}),
                RETRY_AFTER,
            ),
        )
        counts["crosswalk_proposed" if item.outcome == "CROSSWALK" else "deferred"] += 1
    return dict(counts)


def proposals(connection: Connection[Any]) -> list[tuple[UUID, UUID]]:
    """Crosswalks proposed and not yet applied, and name twins held from
    confirmation, as reconciliation candidate pairs."""
    return [
        (row[0], UUID(row[1]))
        for row in connection.execute(
            """SELECT team_id, split_part(reason, ':', 2)
               FROM football.team_identity_admissions
               WHERE state = 'PROVISIONAL'
                 AND (reason LIKE 'CROSSWALK_PROPOSED:%%' OR reason LIKE %s)
               ORDER BY team_id""",
            (f"{NAME_TWIN}:%",),
        )
    ]
