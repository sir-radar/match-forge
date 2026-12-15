"""Majority-provider consensus for conflicting final scores."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product import fixture_kickoff_authority as kickoff_authority
from football.product.fixture_attribution import fixture_attribution
from football.product.fixture_same_day import SERVED
from football.product.history_corrections import correct_stale_history
from football.product.live_resources import feed_family
from football.product.matchday_integrity import OBSERVATION_TOLERANCE, VALID_SCORE_BASES
from football.product.shared_feed_identity import FEED_ORIGIN, same_published_name


@dataclass(frozen=True, slots=True)
class ConsensusObservation:
    provider_code: str
    home_score: int | None
    away_score: int | None
    result_score_basis: str
    kickoff_at: datetime | None
    observed_at: datetime
    source_snapshot_id: UUID | None
    canonical_status: str
    stale: bool = False


@dataclass(frozen=True, slots=True)
class ConsensusDecision:
    status: str
    selected_score: tuple[int, int, str] | None
    selected_snapshot_id: UUID | None
    selected_provider: str | None
    agreeing_providers: tuple[str, ...]
    dissenting_providers: tuple[str, ...]
    excluded_observations: tuple[dict[str, str], ...]
    independent_vote_counts: dict[str, int]
    total_independent_votes: int
    needs_verification: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "selected_score": (
                {
                    "home": self.selected_score[0],
                    "away": self.selected_score[1],
                    "basis": self.selected_score[2],
                }
                if self.selected_score is not None
                else None
            ),
            "selected_provider": self.selected_provider,
            "agreeing_providers": list(self.agreeing_providers),
            "dissenting_providers": list(self.dissenting_providers),
            "excluded_observations": list(self.excluded_observations),
            "independent_vote_counts": dict(self.independent_vote_counts),
            "total_independent_votes": self.total_independent_votes,
            "needs_verification": self.needs_verification,
        }


def _exclusion_reason(
    obs: ConsensusObservation, canonical_kickoff: datetime, tolerance: timedelta
) -> str | None:
    if obs.stale:
        return "STALE_OBSERVATION"
    if obs.canonical_status != "FINISHED":
        return "NON_FINAL_STATUS"
    if obs.home_score is None or obs.away_score is None:
        return "INCOMPLETE_SCORE"
    if obs.result_score_basis not in VALID_SCORE_BASES:
        return "INVALID_SCORE_BASIS"
    if obs.kickoff_at is None or abs(obs.kickoff_at - canonical_kickoff) > tolerance:
        return "KICKOFF_OUT_OF_TOLERANCE"
    return None


def _dedupe_by_provider(
    observations: Sequence[ConsensusObservation],
    canonical_kickoff: datetime,
    tolerance: timedelta,
) -> tuple[dict[str, ConsensusObservation], list[dict[str, str]]]:
    by_provider: dict[str, ConsensusObservation] = {}
    excluded: list[dict[str, str]] = []
    for obs in observations:
        reason = _exclusion_reason(obs, canonical_kickoff, tolerance)
        if reason is not None:
            excluded.append({"provider": obs.provider_code, "reason": reason})
            continue
        prev = by_provider.get(obs.provider_code)
        if prev is None or obs.observed_at > prev.observed_at:
            by_provider[obs.provider_code] = obs
    return by_provider, excluded


def _collapse_families(
    by_provider: dict[str, ConsensusObservation],
    excluded: list[dict[str, str]],
) -> dict[tuple[str, ...], ConsensusObservation]:
    families: dict[tuple[str, ...], list[ConsensusObservation]] = defaultdict(list)
    for provider_code, obs in by_provider.items():
        families[tuple(feed_family(provider_code))].append(obs)
    votes: dict[tuple[str, ...], ConsensusObservation] = {}
    for family_key, members in families.items():
        if len(members) == 1:
            votes[family_key] = members[0]
            continue
        newest_ts = max(m.observed_at for m in members)
        freshest = [m for m in members if m.observed_at == newest_ts]
        distinct_scores = {(m.home_score, m.away_score, m.result_score_basis) for m in freshest}
        if len(distinct_scores) > 1:
            for m in members:
                excluded.append({"provider": m.provider_code, "reason": "FAMILY_INTERNAL_CONFLICT"})
            continue
        votes[family_key] = sorted(freshest, key=lambda m: m.provider_code)[0]
    return votes


def evaluate_consensus(
    observations: Sequence[ConsensusObservation],
    canonical_kickoff: datetime,
    *,
    tolerance: timedelta = OBSERVATION_TOLERANCE,
) -> ConsensusDecision:
    """Evaluate strict majority consensus across independent provider families."""
    by_provider, excluded = _dedupe_by_provider(observations, canonical_kickoff, tolerance)
    family_votes = _collapse_families(by_provider, excluded)
    total = len(family_votes)
    if total == 0:
        return ConsensusDecision(
            "NO_ELIGIBLE_OBSERVATIONS", None, None, None, (), (), tuple(excluded), {}, 0, False
        )
    score_counts: Counter[tuple[int, int, str]] = Counter()
    for obs in family_votes.values():
        assert obs.home_score is not None and obs.away_score is not None
        score_counts[(obs.home_score, obs.away_score, obs.result_score_basis)] += 1
    vote_counts = {f"{h}-{a}:{b}": n for (h, a, b), n in sorted(score_counts.items())}
    if total < 2:
        only = next(iter(family_votes.values()))
        return ConsensusDecision(
            "INSUFFICIENT_CONSENSUS",
            None,
            None,
            None,
            (only.provider_code,),
            (),
            tuple(excluded),
            vote_counts,
            total,
            False,
        )
    ranked = score_counts.most_common()
    top_score, top_votes = ranked[0]
    tied_top = len(ranked) > 1 and ranked[1][1] == top_votes
    if tied_top:
        return ConsensusDecision(
            "NO_MAJORITY_TIE", None, None, None, (), (), tuple(excluded), vote_counts, total, True
        )
    if top_votes * 2 <= total:
        return ConsensusDecision(
            "NO_MAJORITY_PLURALITY",
            None,
            None,
            None,
            (),
            (),
            tuple(excluded),
            vote_counts,
            total,
            True,
        )
    agreeing = tuple(
        sorted(
            obs.provider_code
            for obs in by_provider.values()
            if (obs.home_score, obs.away_score, obs.result_score_basis) == top_score
        )
    )
    dissenting = tuple(
        sorted(
            obs.provider_code
            for obs in by_provider.values()
            if (obs.home_score, obs.away_score, obs.result_score_basis) != top_score
        )
    )
    best_obs = max(
        (
            obs
            for obs in family_votes.values()
            if (obs.home_score, obs.away_score, obs.result_score_basis) == top_score
            and obs.source_snapshot_id is not None
        ),
        key=lambda o: o.observed_at,
        default=next(
            obs
            for obs in family_votes.values()
            if (obs.home_score, obs.away_score, obs.result_score_basis) == top_score
        ),
    )
    status = "MAJORITY_APPLIED" if dissenting else "UNANIMOUS"
    return ConsensusDecision(
        status,
        top_score,
        best_obs.source_snapshot_id,
        best_obs.provider_code,
        agreeing,
        dissenting,
        tuple(excluded),
        vote_counts,
        total,
        bool(dissenting),
    )


_FIXTURES_FOR_CONSENSUS_SQL = f"""
SELECT f.fixture_id, f.kickoff_at, f.status, f.home_score, f.away_score, f.result_score_basis
FROM football.product_fixtures f
WHERE f.fixture_id = ANY(%s::uuid[])
  AND f.identity_status = 'VERIFIED'
  AND {SERVED.format(f="f")}
  AND NOT EXISTS (
      SELECT 1 FROM football.product_result_quarantines q
      WHERE q.fixture_id = f.fixture_id AND q.released_at IS NULL
  )
  AND NOT EXISTS (SELECT 1 FROM football.official_result_in_force(f.fixture_id))
"""

_DIRECT_OBS_SQL = """
SELECT DISTINCT ON (mp.match_id, o.provider_code, o.provider_match_id)
       mp.match_id, o.provider_code, o.home_score, o.away_score, o.result_score_basis,
       o.kickoff_at, o.observed_at, o.source_snapshot_id, o.canonical_status
FROM football.match_provider_mappings mp
JOIN football.providers p ON p.id = mp.provider_id
JOIN football.product_provider_fixture_observations o
  ON o.provider_code = p.code AND o.provider_match_id = mp.provider_match_id
WHERE mp.match_id = ANY(%s::uuid[]) AND mp.valid_to IS NULL
ORDER BY mp.match_id, o.provider_code, o.provider_match_id,
         o.observed_at DESC, o.observation_id DESC
"""

_ORIGIN_OBS_SQL = """
SELECT DISTINCT ON (mp.match_id, o.provider_code, o.provider_match_id)
       mp.match_id, o.provider_code, o.home_score, o.away_score, o.result_score_basis,
       o.kickoff_at, o.observed_at, o.source_snapshot_id, o.canonical_status,
       o.provider_home_team_name, o.provider_away_team_name,
       ao.provider_home_team_name, ao.provider_away_team_name, ao.kickoff_at
FROM football.match_provider_mappings mp
JOIN football.providers p ON p.id = mp.provider_id AND p.code = %(origin)s
JOIN football.product_provider_fixture_observations o
  ON o.provider_code = %(provider)s AND o.provider_match_id = mp.provider_match_id
JOIN LATERAL (
    SELECT provider_home_team_name, provider_away_team_name, kickoff_at
    FROM football.product_provider_fixture_observations
    WHERE provider_code = %(origin)s AND provider_match_id = mp.provider_match_id
    ORDER BY observed_at DESC, observation_id DESC LIMIT 1
) ao ON true
WHERE mp.match_id = ANY(%(match_ids)s::uuid[])
  AND mp.valid_to IS NULL AND mp.mapping_confidence = 1
  AND mp.mapping_method IN ('explicit_crosswalk', 'manual', 'deterministic', 'provider_native')
ORDER BY mp.match_id, o.provider_code, o.provider_match_id,
         o.observed_at DESC, o.observation_id DESC
"""


def _load_observations(
    connection: Connection[Any], fixture_ids: Sequence[UUID]
) -> dict[UUID, list[ConsensusObservation]]:
    direct = connection.execute(_DIRECT_OBS_SQL, (list(fixture_ids),)).fetchall()
    seen = {(row[0], str(row[1])) for row in direct}
    rows = list(direct)
    for feed_provider, origin_provider in FEED_ORIGIN.items():
        origin_rows = connection.execute(
            _ORIGIN_OBS_SQL,
            {"provider": feed_provider, "origin": origin_provider, "match_ids": list(fixture_ids)},
        ).fetchall()
        for item in origin_rows:
            if (item[0], str(item[1])) in seen:
                continue
            if (
                same_published_name(item[9], item[11])
                and same_published_name(item[10], item[12])
                and item[5] is not None
                and item[13] is not None
                and abs(item[5] - item[13]) <= OBSERVATION_TOLERANCE
            ):
                rows.append(item[:9])
                seen.add((item[0], str(item[1])))
    denied = kickoff_authority._denied_canonical_providers(connection, [str(r[1]) for r in rows])
    by_fixture: dict[UUID, list[ConsensusObservation]] = defaultdict(list)
    for row in rows:
        if str(row[1]) in denied:
            continue
        by_fixture[row[0]].append(
            ConsensusObservation(
                provider_code=str(row[1]),
                home_score=row[2],
                away_score=row[3],
                result_score_basis=str(row[4] or "UNKNOWN"),
                kickoff_at=row[5],
                observed_at=row[6],
                source_snapshot_id=row[7],
                canonical_status=str(row[8] or ""),
            )
        )
    return by_fixture


def _apply_consensus_write(
    connection: Connection[Any],
    fixture_id: UUID,
    decision: ConsensusDecision,
    *,
    allow_correction: bool,
) -> tuple[bool, bool]:
    """Write consensus score if permitted; return (applied_new, corrected_existing)."""
    assert decision.selected_score is not None and decision.selected_snapshot_id is not None
    home, away, basis = decision.selected_score
    with connection.transaction():
        locked = connection.execute(
            """SELECT status, home_score, away_score, result_score_basis
                 FROM football.product_fixtures
                WHERE fixture_id = %s AND identity_status = 'VERIFIED' FOR UPDATE""",
            (fixture_id,),
        ).fetchone()
        if locked is None:
            return False, False
        cur_status, cur_home, cur_away, cur_basis = locked
        already_same = cur_status == "FINISHED" and (cur_home, cur_away, cur_basis) == (
            home,
            away,
            basis,
        )
        if already_same:
            return False, False
        has_final = (
            cur_status in {"FINISHED", "AWARDED"}
            and cur_home is not None
            and cur_away is not None
        )
        if has_final and not allow_correction:
            return False, False
        with fixture_attribution(connection, decision.selected_snapshot_id):
            updated = connection.execute(
                """UPDATE football.product_fixtures
                      SET status = 'FINISHED', home_score = %s, away_score = %s,
                          result_score_basis = %s, updated_at = clock_timestamp()
                    WHERE fixture_id = %s""",
                (home, away, basis, fixture_id),
            ).rowcount
        if not updated:
            return False, False
        if has_final and allow_correction:
            correct_stale_history(connection, fixture_id)
            return False, True
        return True, False


def reconcile_consensus_for_fixtures(
    connection: Connection[Any],
    fixture_ids: Sequence[UUID],
    *,
    apply: bool = True,
    allow_correction: bool = False,
) -> dict[str, Any]:
    """Evaluate and apply majority consensus for verified fixtures with provider disagreement."""
    if not fixture_ids:
        return {"applied": [], "corrected": [], "verification_needed": [], "decisions": {}}
    fixtures = connection.execute(_FIXTURES_FOR_CONSENSUS_SQL, (list(fixture_ids),)).fetchall()
    if not fixtures:
        connection.commit()
        return {"applied": [], "corrected": [], "verification_needed": [], "decisions": {}}
    obs_by_fixture = _load_observations(connection, [r[0] for r in fixtures])
    connection.commit()

    applied: list[str] = []
    corrected: list[str] = []
    verification_needed: list[str] = []
    decisions: dict[str, dict[str, object]] = {}

    for fid, kickoff_at, cur_status, cur_home, cur_away, cur_basis in fixtures:
        obs = obs_by_fixture.get(fid, ())
        if len(obs) < 2 and not allow_correction:
            continue
        decision = evaluate_consensus(obs, kickoff_at)
        active_statuses = {"MAJORITY_APPLIED", "NO_MAJORITY_TIE", "NO_MAJORITY_PLURALITY"}
        if decision.status not in active_statuses and not (
            allow_correction and decision.status == "UNANIMOUS"
        ):
            continue
        entry = decision.to_dict()
        entry["previous_score"] = (
            {"status": cur_status, "home": cur_home, "away": cur_away, "basis": cur_basis}
            if cur_home is not None
            else None
        )
        fid_str = str(fid)
        if decision.needs_verification:
            verification_needed.append(fid_str)
        if (
            apply
            and decision.selected_score is not None
            and decision.selected_snapshot_id is not None
        ):
            is_new, is_corr = _apply_consensus_write(
                connection, fid, decision, allow_correction=allow_correction
            )
            if is_new:
                applied.append(fid_str)
            if is_corr:
                corrected.append(fid_str)
                entry["corrected"] = True
        decisions[fid_str] = entry

    return {
        "applied": sorted(applied),
        "corrected": sorted(corrected),
        "verification_needed": sorted(set(verification_needed)),
        "decisions": decisions,
    }
