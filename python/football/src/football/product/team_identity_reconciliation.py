"""V3 R08_ID: automatic team identity reconciliation.

Two owner-approved contracts settle duplicate canonical teams without a
per-merge decision:

* ``ProductTeamMergeAutomationPolicyV1.1`` for two IDs that store the same
  matches (the ``ProductTeamMergeV1`` gate, ``team_merge.apply_merge``);
* ``ProductTeamContinuityMergeV1`` for one club recorded under two IDs over
  consecutive periods, which share no stored match.

A contradiction caused only by the candidate pair is evidence for that pair
(``SCOPE_DUPLICATE_CAUSED_CONTRADICTIONS_V1``). Name similarity is supporting
evidence only. Anything a contract does not settle is held with its reason and
re-evaluated later, never guessed. See
``docs/operations/score-integrity-remediation-plans-2026-11-17.md``.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product import team_merge
from football.product.domain import normalize_team_name, stable_id
from football.product.schedule_corroboration import PAIR_WINDOW, category
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

SHARED_POLICY = "ProductTeamMergeAutomationPolicyV1.1"
SHARED_DECISION = "SCOPE_DUPLICATE_CAUSED_CONTRADICTIONS_V1"
CONTINUITY_CONTRACT = "ProductTeamContinuityMergeV1"
CONTINUITY_DECISION = "APPROVE_PRODUCT_TEAM_CONTINUITY_MERGE_V1"
OUTCOME_RULE = "team_identity_merge_resolved_v1"
TEAM_CONTRADICTION = "verified team_provider_mappings contradicts exact-name candidate"

MIN_SHARED_MATCHES = 5  # census threshold, owner-approved 17 November 2026
MIN_PAIRS_PER_SEASON = 3  # preview gate, owner-approved 17 November 2026
BOUNDARY_MATCHES = 3
MIN_PROVIDER_ALIGNED = 5
MIN_CORROBORATION_ALIGNED = 3  # Soccerway team admission minimum (schedule corroboration)
# Providers whose trusted mappings feed scheduled and live sync.
SYNC_PROVIDERS = ("fotmob", "pitchapi", "soccerway", "api_football")
_FAMILY = {"soccerway": "livesport", "flashscore": "livesport"}
_GENERIC = frozenset({"fc", "cf", "sc", "ac", "afc", "club", "cd", "ud", "sd", "fk", "sk"})

# One provider team ID's observed matches against one canonical team's copies:
# kickoff within the pair window, the same side and a mapped opponent of the same
# merge group. A native already bound to a fixture of a third team is a conflict.
_ALIGNMENT = """
WITH observed AS (
    SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id, o.kickoff_at,
           o.provider_home_team_id = %(native)s AS home,
           CASE WHEN o.provider_home_team_id = %(native)s THEN o.provider_away_team_id
                ELSE o.provider_home_team_id END AS opponent_native
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code = %(provider)s
      AND %(native)s IN (o.provider_home_team_id, o.provider_away_team_id)
    ORDER BY o.provider_match_id, o.observed_at DESC
), copies AS (
    SELECT c.fixture_id, c.kickoff_at, c.home_team_id = %(team)s AS home,
           CASE WHEN c.home_team_id = %(team)s THEN c.away_team_id ELSE c.home_team_id END
               AS opponent
    FROM (__COPIES__) c
), aligned AS (
    SELECT o.provider_match_id, c.fixture_id
    FROM observed o
    JOIN copies c ON c.home = o.home
     AND c.kickoff_at BETWEEN o.kickoff_at - %(window)s AND o.kickoff_at + %(window)s
    JOIN football.providers p ON p.code = %(provider)s
    JOIN football.product_effective_team_mappings m
      ON m.provider_id = p.id AND m.provider_team_id = o.opponent_native AND m.valid_to IS NULL
    WHERE football.product_team_merge_at(m.effective_team_id, statement_timestamp())
        = football.product_team_merge_at(c.opponent, statement_timestamp())
)
SELECT count(DISTINCT a.fixture_id),
       count(DISTINCT a.provider_match_id) FILTER (WHERE EXISTS (
           SELECT 1 FROM football.match_provider_mappings bound
           JOIN football.providers p ON p.id = bound.provider_id AND p.code = %(provider)s
           JOIN football.product_fixtures f ON f.fixture_id = bound.match_id
           WHERE bound.provider_match_id = a.provider_match_id AND bound.valid_to IS NULL
             AND NOT (%(team)s IN (f.home_team_id, f.away_team_id)
                      OR %(other)s IN (f.home_team_id, f.away_team_id))))
FROM aligned a
"""

_COPIES = team_merge._TEAM_COPIES  # serving fixtures plus eligible history-only copies


def _sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _family(provider: str) -> str:
    return _FAMILY.get(provider, provider)


@dataclass
class PairEvaluation:
    teams: tuple[UUID, UUID]
    contract: str | None = None
    status: str = "HELD"
    reasons: list[str] = field(default_factory=list)
    survivor: UUID | None = None
    absorbed: UUID | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    evidence_sha256: str | None = None
    natives: int = 0

    @property
    def eligible(self) -> bool:
        return self.status == "ELIGIBLE"

    def record(self) -> dict[str, Any]:
        return {
            "teams": [str(team) for team in self.teams],
            "contract": self.contract,
            "status": self.status,
            "reasons": sorted(set(self.reasons)),
            "survivor_team_id": str(self.survivor) if self.survivor else None,
            "absorbed_team_id": str(self.absorbed) if self.absorbed else None,
            "evidence_sha256": self.evidence_sha256,
            "contradicted_natives": self.natives,
        }


# Duplicate pairs behind open team-mapping contradictions: the provider team ID
# maps to one canonical team while the native matched a fixture of another.
_CONTRADICTION_PAIRS = """
SELECT s.provider_code, s.provider_match_id, side.fixture_team, m.effective_team_id
FROM football.native_identity_states s
JOIN football.product_provider_mapping_decisions d ON d.decision_id = s.open_contradiction_id
JOIN LATERAL (
    SELECT provider_home_team_id, provider_away_team_id
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code = s.provider_code AND o.provider_match_id = s.provider_match_id
    ORDER BY o.observed_at DESC LIMIT 1) obs ON true
JOIN football.product_fixtures f ON f.fixture_id = d.candidate_fixture_id
JOIN LATERAL (VALUES (obs.provider_home_team_id, f.home_team_id),
                     (obs.provider_away_team_id, f.away_team_id)) side(native, fixture_team) ON true
JOIN football.providers p ON p.code = s.provider_code
JOIN football.product_effective_team_mappings m
  ON m.provider_id = p.id AND m.provider_team_id = side.native AND m.valid_to IS NULL
WHERE s.state = 'CONTRADICTED' AND d.reason = %s
  AND m.effective_team_id <> side.fixture_team
  AND football.product_team_merge_at(m.effective_team_id, statement_timestamp())
      <> football.product_team_merge_at(side.fixture_team, statement_timestamp())
"""


def discover(
    connection: Connection[Any], census: dict[str, Any] | None = None
) -> dict[tuple[UUID, UUID], int]:
    """Candidate pairs: duplicates behind open contradictions, plus census candidates.

    The value is the number of contradicted natives the pair explains.
    """
    natives: dict[tuple[UUID, UUID], set[tuple[str, str]]] = {}
    for provider, native, fixture_team, mapped_team in connection.execute(
        _CONTRADICTION_PAIRS, (TEAM_CONTRADICTION,)
    ):
        natives.setdefault(team_merge._team_pair(fixture_team, mapped_team), set()).add(
            (provider, native)
        )
    pairs = {pair: len(found) for pair, found in natives.items()}
    for candidate in (census or {}).get("candidates", []):
        left, right = map(UUID, candidate["teams"])
        pairs.setdefault(team_merge._team_pair(left, right), 0)
    return pairs


def _names(connection: Connection[Any], teams: Iterable[UUID]) -> dict[UUID, str]:
    return team_merge._team_names(connection, set(teams))


def name_support(left: str | None, right: str | None) -> dict[str, Any]:
    """Name similarity is recorded as supporting evidence only; it never decides."""
    words = [
        {word for word in normalize_team_name(name or "").split() if word not in _GENERIC}
        for name in (left, right)
    ]
    shared = sorted(words[0] & words[1])
    union = words[0] | words[1]
    return {"shared_words": shared, "jaccard": round(len(shared) / len(union), 3) if union else 0}


def _copies(connection: Connection[Any], team: UUID) -> list[tuple[Any, ...]]:
    return connection.execute(
        f"""SELECT fixture_id,competition_id,kickoff_at,home_team_id,away_team_id
            FROM ({_COPIES}) copies ORDER BY kickoff_at,fixture_id""",
        {"team": team},
    ).fetchall()


def _upcoming_verified(connection: Connection[Any], team: UUID) -> int:
    row = connection.execute(
        """SELECT count(*) FROM football.product_fixtures
           WHERE %s IN (home_team_id,away_team_id) AND kickoff_at > statement_timestamp()
             AND identity_status='VERIFIED' AND status IN ('SCHEDULED','LIVE')""",
        (team,),
    ).fetchone()
    return int(row[0]) if row else 0


def _exclusions(connection: Connection[Any], teams: tuple[UUID, UUID]) -> list[str]:
    """V1.1 exclusions shared by both contracts."""
    a, b = teams
    reasons: list[str] = []
    for team in teams:
        merged = connection.execute(
            """SELECT 1 FROM football.product_team_merge_decisions
               WHERE %s IN (survivor_team_id,absorbed_team_id) LIMIT 1""",
            (team,),
        ).fetchone()
        if merged:
            reasons.append(f"EARLIER_MERGE_DECISION:{team}")
        quarantined = connection.execute(
            """SELECT 1 FROM football.product_result_quarantines q
               JOIN football.product_fixtures f ON f.fixture_id=q.fixture_id
               WHERE %s IN (f.home_team_id,f.away_team_id) AND q.released_at IS NULL LIMIT 1""",
            (team,),
        ).fetchone()
        if quarantined:
            reasons.append(f"QUARANTINED_RESULT:{team}")
        held = connection.execute(
            """SELECT r.resolution_status FROM football.fixture_identity_resolutions r
               JOIN football.product_fixtures f ON f.fixture_id=r.member_fixture_id
               WHERE r.active AND %s IN (f.home_team_id,f.away_team_id)
                 AND r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED') LIMIT 1""",
            (team,),
        ).fetchone()
        if held:
            reasons.append(f"ACTIVE_RESOLUTION:{held[0]}:{team}")
        provisional = connection.execute(
            """SELECT 1 FROM football.product_fixtures
               WHERE %s IN (home_team_id,away_team_id) AND kickoff_at > statement_timestamp()
                 AND identity_status<>'VERIFIED' LIMIT 1""",
            (team,),
        ).fetchone()
        if provisional:
            reasons.append(f"PROVISIONAL_UPCOMING_FIXTURE:{team}")
    # Unresolved fixture identity, minus contradictions this pair itself causes
    # (SCOPE_DUPLICATE_CAUSED_CONTRADICTIONS_V1).
    unrelated = connection.execute(
        """SELECT count(*) FROM football.native_identity_states s
           JOIN football.product_fixtures f ON f.fixture_id=s.candidate_fixture_id
           LEFT JOIN football.product_provider_mapping_decisions d
             ON d.decision_id=s.open_contradiction_id
           WHERE (%(a)s IN (f.home_team_id,f.away_team_id)
                  OR %(b)s IN (f.home_team_id,f.away_team_id))
             AND f.kickoff_at > statement_timestamp()
             AND s.state IN ('CONTRADICTED','REVIEW_REQUIRED')
             AND NOT (s.state='CONTRADICTED' AND d.reason=%(reason)s
                      AND football.native_contradiction_explained_by(s.provider_code,
                              s.provider_match_id,%(a)s,%(b)s))""",
        {"a": a, "b": b, "reason": TEAM_CONTRADICTION},
    ).fetchone()
    if unrelated and unrelated[0]:
        reasons.append(f"UNRESOLVED_UPCOMING_FIXTURE_IDENTITY:{unrelated[0]}")
    return reasons


def _survivor(
    connection: Connection[Any], teams: tuple[UUID, UUID]
) -> tuple[UUID | None, list[str]]:
    """Survivor checks: each names the same ID or abstains; no tie-break."""
    votes: list[UUID] = []
    reasons: list[str] = []
    upcoming = {team: _upcoming_verified(connection, team) for team in teams}
    if all(upcoming.values()):
        return None, ["SPLIT_UPCOMING_SCHEDULE"]
    holders = [team for team, count in upcoming.items() if count]
    if holders:
        votes.append(holders[0])
    feeding = {
        team: {
            code
            for (code,) in connection.execute(
                """SELECT DISTINCT p.code FROM football.team_provider_mappings m
                   JOIN football.providers p ON p.id=m.provider_id
                   WHERE m.team_id=%s AND m.valid_to IS NULL AND p.code = ANY(%s)
                     AND football.product_mapping_trusted('team', m.id, m.team_id)""",
                (team, list(SYNC_PROVIDERS)),
            )
        }
        for team in teams
    }
    with_feeds = [team for team, codes in feeding.items() if codes]
    if len(with_feeds) == 1:
        votes.append(with_feeds[0])
    if not votes:
        return None, ["SURVIVOR_ALL_ABSTAIN"]
    if len(set(votes)) > 1:
        return None, ["SURVIVOR_CHECKS_DISAGREE"]
    return votes[0], reasons


def _provider_scoped(team: UUID, connection: Connection[Any]) -> bool:
    return any(
        team == stable_id("provider-scoped-team", code, native)
        for code, native in connection.execute(
            """SELECT p.code,m.provider_team_id FROM football.team_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               WHERE m.team_id=%s AND m.valid_to IS NULL""",
            (team,),
        )
    )


def _alignment(
    connection: Connection[Any], provider: str, native: str, team: UUID, other: UUID
) -> tuple[int, int]:
    row = connection.execute(
        _ALIGNMENT.replace("__COPIES__", _COPIES),
        {
            "provider": provider,
            "native": native,
            "team": team,
            "other": other,
            "window": PAIR_WINDOW,
        },
    ).fetchone()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def _season_start(kickoff: datetime) -> int:
    return int(team_merge.football_season(kickoff)[:4])


def _boundary(
    earlier: list[tuple[Any, ...]], later: list[tuple[Any, ...]]
) -> tuple[dict[str, Any], list[str]]:
    """The last matches of the earlier ID and the first of the later share a competition."""
    left, right = earlier[-BOUNDARY_MATCHES:], later[:BOUNDARY_MATCHES]
    shared = {row[1] for row in left} & {row[1] for row in right}
    gap = _season_start(later[0][2]) - _season_start(earlier[-1][2])
    reasons = []
    if len(left) < BOUNDARY_MATCHES or len(right) < BOUNDARY_MATCHES or not shared or gap > 1:
        reasons.append("CONTINUITY_BOUNDARY_NOT_SHARED")
    return {
        "earlier_last_kickoff": earlier[-1][2].isoformat(),
        "later_first_kickoff": later[0][2].isoformat(),
        "shared_competitions": sorted(str(competition) for competition in shared),
        "season_gap": gap,
    }, reasons


def _provider_continuity(
    connection: Connection[Any], earlier: UUID, later: UUID
) -> tuple[list[dict[str, Any]], list[str]]:
    """Provider team IDs mapped to one side whose matches align with the other side.

    One family must align with at least ``MIN_PROVIDER_ALIGNED`` fixtures and a
    different family corroborate with at least ``MIN_CORROBORATION_ALIGNED``.
    """
    rows: list[dict[str, Any]] = []
    for mapped, other in ((earlier, later), (later, earlier)):
        for provider, native in connection.execute(
            """SELECT p.code,m.provider_team_id FROM football.team_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               WHERE m.team_id=%s AND m.valid_to IS NULL
                 AND football.product_mapping_trusted('team', m.id, m.team_id)""",
            (mapped,),
        ):
            aligned, conflicts = _alignment(connection, provider, native, other, mapped)
            if aligned:
                rows.append(
                    {
                        "provider": provider,
                        "family": _family(provider),
                        "provider_team_id": native,
                        "mapped_team_id": str(mapped),
                        "aligned_fixtures_of_other": aligned,
                        "conflicting_natives": conflicts,
                    }
                )
    clean = [row for row in rows if not row["conflicting_natives"]]
    primary = [row for row in clean if row["aligned_fixtures_of_other"] >= MIN_PROVIDER_ALIGNED]
    support = [
        row for row in clean if row["aligned_fixtures_of_other"] >= MIN_CORROBORATION_ALIGNED
    ]
    reasons = []
    if not primary:
        reasons.append("CONTINUITY_NO_PROVIDER_ALIGNMENT")
    elif not any(row["family"] != first["family"] for first in primary for row in support):
        reasons.append("CONTINUITY_NO_INDEPENDENT_CORROBORATION")
    if len(clean) != len(rows):
        reasons.append("CONTINUITY_PROVIDER_CLAIMS_THIRD_TEAM")
    return rows, reasons


def evaluate_continuity(
    connection: Connection[Any], teams: tuple[UUID, UUID], names: dict[UUID, str]
) -> PairEvaluation:
    """``ProductTeamContinuityMergeV1``: one club under two IDs in consecutive periods."""
    result = PairEvaluation(teams, contract=CONTINUITY_CONTRACT)
    copies = {team: _copies(connection, team) for team in teams}
    if not all(copies.values()):
        result.reasons.append("CONTINUITY_NO_HISTORY_ON_ONE_SIDE")
        return result
    earlier, later = sorted(teams, key=lambda team: copies[team][0][2])
    last_earlier = copies[earlier][-1][2]
    first_later = copies[later][0][2]
    if last_earlier >= first_later:
        result.reasons.append("CONTINUITY_HISTORIES_OVERLAP")
        return result
    meets = connection.execute(
        """SELECT count(*) FROM football.product_fixtures
           WHERE (home_team_id,away_team_id) IN ((%(a)s,%(b)s),(%(b)s,%(a)s))""",
        {"a": earlier, "b": later},
    ).fetchone()
    if meets and meets[0]:
        result.reasons.append(f"TEAMS_MEET:{meets[0]}")
    boundary, boundary_reasons = _boundary(copies[earlier], copies[later])
    result.reasons.extend(boundary_reasons)
    markers = {str(team): sorted(category(names.get(team, ""))) for team in teams}
    if markers[str(teams[0])] != markers[str(teams[1])]:
        result.reasons.append("CATEGORY_MARKERS_DIFFER")
    for team in teams:
        if _provider_scoped(team, connection):
            result.reasons.append(f"PROVIDER_SCOPED_TEAM:{team}")

    continuity, continuity_reasons = _provider_continuity(connection, earlier, later)
    result.reasons.extend(continuity_reasons)

    result.evidence = {
        "contract": CONTINUITY_CONTRACT,
        "decision": CONTINUITY_DECISION,
        "survivor_team_id": str(later),
        "absorbed_team_id": str(earlier),
        "names": {"survivor": names.get(later), "absorbed": names.get(earlier)},
        "name_support": name_support(names.get(later), names.get(earlier)),
        "thresholds": {
            "boundary_matches": BOUNDARY_MATCHES,
            "min_provider_aligned": MIN_PROVIDER_ALIGNED,
            "min_corroboration_aligned": MIN_CORROBORATION_ALIGNED,
            "kickoff_window_minutes": int(PAIR_WINDOW / timedelta(minutes=1)),
        },
        "boundary": boundary,
        "category": markers,
        "provider_continuity": continuity,
        "gate": {"passed": not result.reasons, "failures": sorted(set(result.reasons))},
    }
    result.survivor, result.absorbed = later, earlier
    return result


def evaluate_shared(
    connection: Connection[Any], teams: tuple[UUID, UUID], names: dict[UUID, str]
) -> PairEvaluation:
    """``ProductTeamMergeAutomationPolicyV1.1`` through the ``ProductTeamMergeV1`` gate."""
    result = PairEvaluation(teams, contract=SHARED_POLICY)
    survivor, reasons = _survivor(connection, teams)
    result.reasons.extend(reasons)
    if survivor is None:
        return result
    absorbed = teams[1] if survivor == teams[0] else teams[0]
    if _provider_scoped(survivor, connection):
        result.reasons.append(f"PROVIDER_SCOPED_TEAM:{survivor}")
    planned = team_merge.preview(connection, survivor, absorbed, MIN_PAIRS_PER_SEASON)
    evidence = planned["evidence"]
    result.reasons.extend(evidence["gate"]["failures"])
    blocked, _ = team_merge._blocking_resolutions(connection, evidence["pairs"])
    result.reasons.extend(blocked)
    markers = {str(team): sorted(category(names.get(team, ""))) for team in teams}
    if markers[str(teams[0])] != markers[str(teams[1])]:
        result.reasons.append("CATEGORY_MARKERS_DIFFER")
    result.survivor, result.absorbed = survivor, absorbed
    result.evidence = evidence
    result.evidence_sha256 = planned["evidence_sha256"]
    return result


def _shares_stored_matches(connection: Connection[Any], teams: tuple[UUID, UUID]) -> bool:
    row = connection.execute(
        f"""SELECT EXISTS (
              SELECT 1 FROM ({_COPIES.replace("%(team)s", "%(a)s")}) a
              JOIN ({_COPIES.replace("%(team)s", "%(b)s")}) b
                ON a.competition_id=b.competition_id AND a.kickoff_at::date=b.kickoff_at::date)""",
        {"a": teams[0], "b": teams[1]},
    ).fetchone()
    return bool(row and row[0])


def _same_day(connection: Connection[Any], teams: tuple[UUID, UUID]) -> bool:
    row = connection.execute(
        f"""SELECT EXISTS (
              SELECT 1 FROM ({_COPIES.replace("%(team)s", "%(a)s")}) a
              JOIN ({_COPIES.replace("%(team)s", "%(b)s")}) b
                ON a.kickoff_at::date=b.kickoff_at::date AND a.competition_id<>b.competition_id)""",
        {"a": teams[0], "b": teams[1]},
    ).fetchone()
    return bool(row and row[0])


def evaluate(
    connection: Connection[Any],
    pairs: dict[tuple[UUID, UUID], int],
    census: dict[str, Any],
) -> list[PairEvaluation]:
    """Classify every candidate pair under the contract its evidence fits."""
    membership = Counter(team for pair in pairs for team in pair)
    census_pairs = {
        team_merge._team_pair(*map(UUID, candidate["teams"]))
        for candidate in census.get("candidates", [])
    }
    census_membership = Counter(team for pair in census_pairs for team in pair)
    names = _names(connection, {team for pair in pairs for team in pair})
    results: list[PairEvaluation] = []
    for pair, natives in sorted(pairs.items()):
        if any(membership[team] > 1 or census_membership[team] > 1 for team in pair):
            result = PairEvaluation(pair, reasons=["MULTI_ID_GROUP"])
        elif _same_day(connection, pair):
            result = PairEvaluation(pair, reasons=["SAME_DAY_IN_DIFFERENT_COMPETITIONS"])
        elif _shares_stored_matches(connection, pair):
            result = evaluate_shared(connection, pair, names)
        else:
            result = evaluate_continuity(connection, pair, names)
            if "CONTINUITY_HISTORIES_OVERLAP" in result.reasons:
                result.reasons.append("INTERLEAVED_WITHOUT_SHARED_MATCHES")
        if result.contract:
            result.reasons.extend(_exclusions(connection, pair))
        result.natives = natives
        if result.contract == CONTINUITY_CONTRACT and result.evidence:
            result.evidence["gate"] = {
                "passed": not result.reasons,
                "failures": sorted(set(result.reasons)),
            }
            result.evidence_sha256 = _sha256(result.evidence)
        result.status = "ELIGIBLE" if result.contract and not result.reasons else "HELD"
        results.append(result)
    return results


def plan(connection: Connection[Any]) -> dict[str, Any]:
    """Read-only plan: every candidate pair, its contract and its outcome."""
    census = team_merge.census(connection, MIN_SHARED_MATCHES)
    pairs = discover(connection, census)
    evaluations = evaluate(connection, pairs, census)
    counts = Counter((item.contract or "NONE", item.status) for item in evaluations)
    reasons = Counter(reason.split(":")[0] for item in evaluations for reason in set(item.reasons))
    return {
        "planned_at": datetime.now(UTC).isoformat(),
        "pairs": len(evaluations),
        "eligible": sum(item.eligible for item in evaluations),
        "counts": {f"{contract}:{status}": n for (contract, status), n in sorted(counts.items())},
        "held_reasons": dict(reasons.most_common()),
        "evaluations": evaluations,
    }


def _approval(evaluation: PairEvaluation) -> str:
    decision = SHARED_DECISION if evaluation.contract == SHARED_POLICY else CONTINUITY_DECISION
    return f"{evaluation.contract}:{decision}:{evaluation.evidence_sha256}"


def apply(connection: Connection[Any], evaluation: PairEvaluation) -> dict[str, Any]:
    """Apply one eligible pair; the evidence is rebuilt under the identity fence."""
    if not evaluation.eligible or evaluation.survivor is None or evaluation.absorbed is None:
        raise ValueError("only an eligible evaluation can be applied")
    if evaluation.contract == SHARED_POLICY:
        return team_merge.apply_merge(
            connection,
            evaluation.survivor,
            evaluation.absorbed,
            MIN_PAIRS_PER_SEASON,
            _approval(evaluation),
            confirm=True,
            expected_evidence_sha256=evaluation.evidence_sha256,
        )
    with connection.transaction() as transaction:
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        names = _names(connection, evaluation.teams)
        rebuilt = evaluate_continuity(connection, evaluation.teams, names)
        rebuilt.reasons.extend(_exclusions(connection, evaluation.teams))
        rebuilt.evidence["gate"] = {
            "passed": not rebuilt.reasons,
            "failures": sorted(set(rebuilt.reasons)),
        }
        digest = _sha256(rebuilt.evidence)
        result = {
            "survivor_team_id": str(rebuilt.survivor),
            "absorbed_team_id": str(rebuilt.absorbed),
            "evidence_sha256": digest,
            "applied": False,
        }
        if rebuilt.reasons:
            transaction.force_rollback = True
            return result | {"status": "REFUSED_GATE", "failures": rebuilt.evidence["gate"]}
        if digest != evaluation.evidence_sha256:
            transaction.force_rollback = True
            return result | {"status": "REFUSED_EVIDENCE_CHANGED"}
        row = connection.execute(
            """INSERT INTO football.product_team_merge_decisions (contract,disposition,
                   survivor_team_id,absorbed_team_id,evidence,evidence_sha256,approval_reference)
               VALUES (%s,'MERGED',%s,%s,%s,%s,%s) RETURNING decision_id""",
            (
                CONTINUITY_CONTRACT,
                rebuilt.survivor,
                rebuilt.absorbed,
                Jsonb(rebuilt.evidence),
                digest,
                _approval(evaluation),
            ),
        ).fetchone()
        assert row is not None
        return result | {"status": "APPLIED", "applied": True, "decision_id": str(row[0])}


def _forecast_digest(connection: Connection[Any], cutoff: datetime) -> str:
    row = connection.execute(
        """SELECT count(*),
                  coalesce(md5(string_agg(f.payload_sha256, ',' ORDER BY f.forecast_id)), '')
           FROM football.product_forecasts f WHERE f.created_at <= %s""",
        (cutoff,),
    ).fetchone()
    assert row is not None
    return f"{row[0]}:{row[1]}"


def snapshot(connection: Connection[Any]) -> dict[str, Any]:
    """Published forecasts and accepted settlements, which a merge must not change.

    Forecasts are append-only, so the rows that already exist are compared.
    Settlement refresh state (queued, requested_at) may move; accepted revisions may not.
    """
    row = connection.execute("SELECT statement_timestamp()").fetchone()
    assert row is not None
    settlements = connection.execute(
        """SELECT prediction_id::text, accepted_revision_id::text, accepted_state
           FROM football.external_settlement_integrity WHERE accepted_revision_id IS NOT NULL"""
    ).fetchall()
    return {
        "cutoff": row[0],
        "forecasts": _forecast_digest(connection, row[0]),
        "settlements": {item[0]: (item[1], item[2]) for item in settlements},
    }


def verify(
    connection: Connection[Any], survivor: UUID, absorbed: UUID, before: dict[str, Any]
) -> list[str]:
    """The policy's after-merge checks; any failure reverses the merge."""
    failures: list[str] = []
    twice = connection.execute(
        """SELECT count(*) FROM (
               SELECT competition_id, kickoff_at::date FROM
                   football.product_eligible_history_at(statement_timestamp())
               WHERE %s IN (home_team_id,away_team_id)
               GROUP BY 1,2 HAVING count(*) > 1) duplicated""",
        (survivor,),
    ).fetchone()
    if twice and twice[0]:
        failures.append(f"SURVIVOR_MATCH_TWICE:{twice[0]}")
    left = connection.execute(
        """SELECT count(*) FROM football.product_eligible_history_at(statement_timestamp())
           WHERE %s IN (home_team_id,away_team_id)""",
        (absorbed,),
    ).fetchone()
    if left and left[0]:
        failures.append(f"ABSORBED_HISTORY_LEFT:{left[0]}")
    if _forecast_digest(connection, before["cutoff"]) != before["forecasts"]:
        failures.append("PUBLISHED_FORECASTS_CHANGED")
    after = snapshot(connection)["settlements"]
    if any(
        after.get(prediction) != accepted for prediction, accepted in before["settlements"].items()
    ):
        failures.append("ACCEPTED_SETTLEMENTS_CHANGED")
    return failures


def close_resolved_contradictions(connection: Connection[Any], decision_id: UUID) -> int:
    """Close open contradictions the merge explains, as reconciliation outcomes."""
    merge = connection.execute(
        """SELECT survivor_team_id,absorbed_team_id FROM football.product_team_merge_decisions
           WHERE decision_id=%s AND disposition='MERGED'""",
        (decision_id,),
    ).fetchone()
    if merge is None:
        return 0
    survivor, absorbed = merge
    rows = connection.execute(
        """SELECT s.provider_code,s.provider_match_id,s.open_contradiction_id
           FROM football.native_identity_states s
           JOIN football.product_provider_mapping_decisions d
             ON d.decision_id=s.open_contradiction_id
           WHERE s.state='CONTRADICTED' AND d.reason=%s
             AND football.native_contradiction_explained_by(
                     s.provider_code,s.provider_match_id,%s,%s)""",
        (TEAM_CONTRADICTION, survivor, absorbed),
    ).fetchall()
    for provider, native, contradiction in rows:
        evidence = {
            "rule": OUTCOME_RULE,
            "team_merge_decision_id": str(decision_id),
            "contradiction_decision_id": str(contradiction),
            "survivor_team_id": str(survivor),
            "absorbed_team_id": str(absorbed),
        }
        connection.execute(
            """INSERT INTO football.identity_reconciliation_outcomes (
                   semantic_sha256,provider_code,provider_match_id,contradiction_decision_id,
                   outcome,rule,evidence)
               VALUES (%s,%s,%s,%s,'CLOSED',%s,%s) ON CONFLICT (semantic_sha256) DO NOTHING""",
            (_sha256(evidence), provider, native, contradiction, OUTCOME_RULE, Jsonb(evidence)),
        )
    return len(rows)


def reopen(connection: Connection[Any], decision_id: UUID, reason: str) -> int:
    """Reopen the contradictions a reversed merge had closed."""
    rows = connection.execute(
        """SELECT o.provider_code,o.provider_match_id,o.contradiction_decision_id
           FROM football.identity_reconciliation_outcomes o
           WHERE o.outcome='CLOSED' AND o.evidence->>'team_merge_decision_id'=%s""",
        (str(decision_id),),
    ).fetchall()
    for provider, native, contradiction in rows:
        evidence = {
            "rule": OUTCOME_RULE,
            "reopens_for_reversed_merge": str(decision_id),
            "contradiction_decision_id": str(contradiction),
            "reason": reason,
        }
        connection.execute(
            """INSERT INTO football.identity_reconciliation_outcomes (
                   semantic_sha256,provider_code,provider_match_id,contradiction_decision_id,
                   outcome,rule,evidence)
               VALUES (%s,%s,%s,%s,'REOPENED',%s,%s) ON CONFLICT (semantic_sha256) DO NOTHING""",
            (_sha256(evidence), provider, native, contradiction, OUTCOME_RULE, Jsonb(evidence)),
        )
    return len(rows)


def run_batch(
    connection: Connection[Any], evaluations: list[PairEvaluation], limit: int
) -> dict[str, Any]:
    """Apply up to ``limit`` eligible pairs; a failed check reverses and stops."""
    applied: list[dict[str, Any]] = []
    for evaluation in [item for item in evaluations if item.eligible][:limit]:
        before = snapshot(connection)
        result = apply(connection, evaluation)
        record = evaluation.record() | {"apply": result}
        if result.get("status") not in {"APPLIED", "ALREADY_APPLIED"}:
            applied.append(record)
            continue
        decision = UUID(result["decision_id"])
        assert evaluation.survivor is not None and evaluation.absorbed is not None
        failures = verify(connection, evaluation.survivor, evaluation.absorbed, before)
        if failures:
            reason = f"{evaluation.contract} after-merge check failed: {', '.join(failures)}"
            team_merge.reverse_merge(connection, evaluation.absorbed, reason, confirm=True)
            reopen(connection, decision, reason)
            applied.append(record | {"failures": failures, "reversed": True})
            return {"applied": applied, "stopped": reason}
        record["closed_contradictions"] = close_resolved_contradictions(connection, decision)
        connection.commit()
        applied.append(record)
    return {"applied": applied, "stopped": None}
