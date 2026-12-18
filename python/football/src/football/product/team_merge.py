"""Evidence, append-only apply and reversal for ProductTeamMergeV1."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

CONTRACT = "ProductTeamMergeV1"
# CORRECT_RESTRICTIVE_TEAM_MERGE_GATES_V1: copies of one match that active resolutions
# already settle into one representative count as one copy, not a one-to-one failure.
SETTLED_COPIES = "SETTLED_DUPLICATE_COPIES_V1"
# EXTEND_TEAM_MERGE_GATES_FOR_UNRELIABLE_KICKOFFS_V1 (owner decision, 12 December 2026):
# a season in which one ID holds only copies without a usable kickoff asks for no exact
# pairs, and an eligible-history copy represents a match whose representative is not.
KICKOFF_ERROR = "KICKOFF_ERROR"
# Quarantines a duplicate team identity can cause, which the merge that removes the
# duplicate supersedes (APPROVE_TEAM_GROUP_MERGE_QUARANTINE_SCOPE_AND_SURVIVOR_TIEBREAK_V1).
# AUTONOMOUS_DUPLICATE_PREREQUISITES_V1 (owner directive 6 December 2026): a provisional
# provider-identity quarantine on a copy of a match another ID of the club also holds is
# the same kind of duplicate-caused hold.
SUPERSEDABLE_QUARANTINES = """(resolution_status='IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED'
    OR (resolution_status='AMBIGUOUS_QUARANTINED'
        AND resolution_reason='PROVISIONAL_PROVIDER_IDENTITY'))"""
SUPERSEDABLE_STATUSES = frozenset({"IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED", "AMBIGUOUS_QUARANTINED"})

# Eligible history rows recording one real match twice: same competition, exact
# kickoff and score, different source provider, and at least one split side.
# Two copies record the same match on an equal kickoff, or on the same date with an
# equal recorded score: date-only sources store a placeholder time and some
# providers carry shifted kickoffs, provided one side is the same team. This is the
# fixture identity rule
# ``verified_competition_team_ids_unique_kickoff_or_date_score`` (V3 R08_ID); the
# preview still checks side and score per pair and the thresholds are unchanged.
_HISTORY_PAIRS = """
WITH comp_roots AS MATERIALIZED (
    SELECT competition_id, root_competition_id
    FROM football.competition_identity_redirects
    WHERE reversed_at IS NULL
), eligible AS MATERIALIZED (
    SELECT h.fixture_id, coalesce(cr.root_competition_id, h.competition_id) AS competition_id,
           h.kickoff_at, h.kickoff_at::date AS day, h.home_team_id, h.away_team_id,
           h.home_goals, h.away_goals, h.source_provider_code
    FROM football.product_eligible_history_at(COALESCE(%s, statement_timestamp())) h
    LEFT JOIN comp_roots cr ON cr.competition_id = h.competition_id
    WHERE h.source_kickoff_precision IN ('EXACT','DATE_ONLY')
), matched AS (
    -- Equi-joins only, so each branch is a hash join (a single OR-ed join compared
    -- every pair of one competition's matches). UNION keeps each pair once.
    SELECT a.fixture_id AS a_id,b.fixture_id AS b_id
    FROM eligible a JOIN eligible b
      ON (b.competition_id,b.kickoff_at)=(a.competition_id,a.kickoff_at)
    WHERE b.fixture_id>a.fixture_id
    UNION
    -- A date-level pair needs one identical side: two different matches of
    -- one matchday with the same score are a coincidence, not a duplicate.
    SELECT a.fixture_id,b.fixture_id
    FROM eligible a JOIN eligible b
      ON (b.competition_id,b.day,b.home_team_id)=(a.competition_id,a.day,a.home_team_id)
    WHERE b.fixture_id>a.fixture_id AND a.home_goals IS NOT NULL AND a.away_goals IS NOT NULL
    UNION
    SELECT a.fixture_id,b.fixture_id
    FROM eligible a JOIN eligible b
      ON (b.competition_id,b.day,b.away_team_id)=(a.competition_id,a.day,a.away_team_id)
    WHERE b.fixture_id>a.fixture_id AND a.home_goals IS NOT NULL AND a.away_goals IS NOT NULL
)
SELECT a.fixture_id AS left_fixture,b.fixture_id AS right_fixture,a.competition_id,
       a.home_team_id AS left_home,b.home_team_id AS right_home,
       a.away_team_id AS left_away,b.away_team_id AS right_away,a.kickoff_at::date
FROM matched m
JOIN eligible a ON a.fixture_id=m.a_id
JOIN eligible b ON b.fixture_id=m.b_id
WHERE (b.home_goals,b.away_goals) IS NOT DISTINCT FROM (a.home_goals,a.away_goals)
  AND b.source_provider_code<>a.source_provider_code
  AND (a.home_team_id,a.away_team_id) <> (b.home_team_id,b.away_team_id)
  AND a.home_team_id <> b.away_team_id AND a.away_team_id <> b.home_team_id
"""


def _sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _team_pair(left: UUID, right: UUID) -> tuple[UUID, UUID]:
    return min(left, right), max(left, right)


def _candidate_support(rows: list[Any], min_shared: int) -> dict[tuple[UUID, UUID], int]:
    # Multiple stored copies of the same kickoff cannot supply independent evidence.
    matches: dict[tuple[UUID, UUID], set[tuple[UUID, datetime]]] = defaultdict(set)
    for _, _, competition, lh, rh, la, ra, kickoff in rows:
        for left, right in ((lh, rh), (la, ra)):
            if left != right:
                matches[_team_pair(left, right)].add((competition, kickoff))
    return {pair: len(games) for pair, games in matches.items() if len(games) >= min_shared}


def census(
    connection: Connection[Any], min_shared: int, *, knowledge_time: datetime | None = None
) -> dict[str, Any]:
    """Count eligible same-match pairs; each split side must have repeated support."""
    if min_shared < 2:
        raise ValueError("min_shared must be at least 2")
    rows = connection.execute(_HISTORY_PAIRS, (knowledge_time,)).fetchall()
    support = _candidate_support(rows, min_shared)
    by_competition: Counter[str] = Counter()
    for _, _, competition, lh, rh, la, ra, _ in rows:
        if (lh == rh or _team_pair(lh, rh) in support) and (
            la == ra or _team_pair(la, ra) in support
        ):
            by_competition[str(competition)] += 1
    consistent = by_competition.total()
    candidates = sorted(support.items(), key=lambda item: (-item[1], item[0]))
    names = _team_names(connection, {team for pair, _ in candidates for team in pair})
    # A team in several pairs needs group-level review.
    membership = Counter(team for pair, _ in candidates for team in pair)
    return {
        "contract": CONTRACT,
        "thresholds": {"min_shared_pairs": min_shared},
        "same_match_pairs": len(rows),
        "consistent_fixture_pairs": consistent,
        "unexplained_fixture_pairs": len(rows) - consistent,
        "candidate_team_pairs": len(candidates),
        "teams_in_several_candidate_pairs": sum(1 for n in membership.values() if n > 1),
        "consistent_pairs_by_competition": dict(by_competition.most_common()),
        "candidates": [
            {
                "teams": [str(left), str(right)],
                "names": [names.get(left), names.get(right)],
                "shared_pairs": n,
            }
            for (left, right), n in candidates
        ],
    }


def _team_names(connection: Connection[Any], teams: set[UUID]) -> dict[UUID, str]:
    if not teams:
        return {}
    return dict(
        connection.execute(
            "SELECT team_id,name FROM football.product_teams WHERE team_id=ANY(%s)",
            (list(teams),),
        ).fetchall()
    )


def _providers(connection: Connection[Any], team: UUID) -> dict[str, list[str]]:
    found: dict[str, list[str]] = defaultdict(list)
    for code, provider_team_id in connection.execute(
        """SELECT p.code,m.provider_team_id FROM football.team_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id
           WHERE m.team_id=%s AND m.valid_to IS NULL ORDER BY 1,2""",
        (team,),
    ).fetchall():
        found[code].append(provider_team_id)
    return dict(found)


# Every recorded copy of a team's matches: serving fixtures, and eligible history rows
# with no serving fixture. The census pairs history, so the preview must see the same
# copies; a history-only copy is a finished match with its recorded score.
# A team's copies of its matches. Competitions compare by root
# (RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1, COMP-01): one match stored under a
# superseded competition copy and under its verified root is one match.
_TEAM_COPIES = """
WITH team_fixtures AS (
    SELECT f.fixture_id, f.competition_id, f.kickoff_at, f.status,
           f.home_score, f.away_score, f.home_team_id, f.away_team_id
    FROM football.product_fixtures f
    WHERE f.home_team_id = %(team)s
    UNION ALL
    SELECT f.fixture_id, f.competition_id, f.kickoff_at, f.status,
           f.home_score, f.away_score, f.home_team_id, f.away_team_id
    FROM football.product_fixtures f
    WHERE f.away_team_id = %(team)s AND f.home_team_id <> %(team)s
), team_history AS (
    SELECT h.fixture_id, h.competition_id, h.kickoff_at,
           'FINISHED'::text AS status, h.home_goals, h.away_goals,
           h.home_team_id, h.away_team_id
    FROM football.product_eligible_fixture_history_at(statement_timestamp(), ARRAY(
        SELECT d.fixture_id FROM football.product_match_history_decisions d
        WHERE d.home_team_id = %(team)s
        UNION
        SELECT d.fixture_id FROM football.product_match_history_decisions d
        WHERE d.away_team_id = %(team)s
    )) h
    WHERE NOT EXISTS (SELECT 1 FROM football.product_fixtures f WHERE f.fixture_id = h.fixture_id)
)
SELECT t.fixture_id, coalesce(cr.root_competition_id, t.competition_id) AS competition_id,
       t.kickoff_at, t.status, t.home_score, t.away_score,
       t.home_team_id, t.away_team_id
FROM (
    SELECT * FROM team_fixtures
    UNION ALL
    SELECT * FROM team_history
) t
LEFT JOIN football.competition_identity_redirects cr
  ON cr.competition_id = t.competition_id AND cr.reversed_at IS NULL
"""


# One read of a team's copies per reconciliation pass: evaluating a candidate pair
# reads both teams' copies several times, and every read rescans eligible history.
_COPIES_CACHE: ContextVar[dict[UUID, list[tuple[Any, ...]]] | None] = ContextVar(
    "team_copies", default=None
)
# Each team's impact counts, read once per pass: a team appears in many candidates.
_IMPACT_CACHE: ContextVar[dict[UUID, dict[str, int]] | None] = ContextVar(
    "team_impact", default=None
)


@contextmanager
def copies_pass() -> Iterator[None]:
    """Serve each team's copies from one read for the enclosed evaluation."""
    if _COPIES_CACHE.get() is not None:
        yield
        return
    token = _COPIES_CACHE.set({})
    impact_token = _IMPACT_CACHE.set({})
    try:
        yield
    finally:
        _IMPACT_CACHE.reset(impact_token)
        _COPIES_CACHE.reset(token)


def team_copies(connection: Connection[Any], team: UUID) -> list[tuple[Any, ...]]:
    """(fixture_id, competition root, kickoff_at, status, home_score, away_score,
    home_team_id, away_team_id) for every serving and history-only copy of ``team``."""
    cache = _COPIES_CACHE.get()
    if cache is not None and team in cache:
        return cache[team]
    rows = connection.execute(_TEAM_COPIES, {"team": team}).fetchall()
    if cache is not None:
        cache[team] = rows
    return rows


_PAIR_FLAGS = """
SELECT f.id,
       COALESCE((SELECT h.eligible AND h.source_known_at <= statement_timestamp()
                 FROM football.product_match_history_decisions h
                 WHERE h.fixture_id=f.id AND h.decided_at <= statement_timestamp()
                 ORDER BY h.decided_at DESC,h.decision_id DESC LIMIT 1), false),
       EXISTS (SELECT 1 FROM football.product_forecasts pf WHERE pf.fixture_id=f.id),
       m.season_id, pf.fixture_id IS NOT NULL, pf.identity_status='VERIFIED'
FROM unnest(%s::uuid[]) AS f(id)
LEFT JOIN football.matches m ON m.id=f.id
LEFT JOIN football.product_fixtures pf ON pf.fixture_id=f.id
"""


def _pair_fixtures(
    connection: Connection[Any], survivor: UUID, absorbed: UUID
) -> list[dict[str, Any]]:
    """Every (absorbed copy, survivor copy) of one match in the same competition root.

    Copies pair on an equal kickoff, or on the same date with the same final score and
    the same opponent (a split opponent needs an equal kickoff). Pairs are built from
    ``team_copies``, so a planning pass reads each team's copies once instead of
    rescanning eligible history for every candidate pair.
    """
    by_day: dict[tuple[Any, Any], list[tuple[Any, ...]]] = {}
    for row in team_copies(connection, survivor):
        by_day.setdefault((row[1], row[2].date()), []).append(row)
    found: list[dict[str, Any]] = []
    for a in team_copies(connection, absorbed):
        a_home = a[6] == absorbed
        a_opponent = a[7] if a_home else a[6]
        for s in by_day.get((a[1], a[2].date()), ()):
            s_home = s[6] == survivor
            s_opponent = s[7] if s_home else s[6]
            if s[2] != a[2] and not (
                a[4] is not None
                and a[5] is not None
                and (s[4], s[5]) == (a[4], a[5])
                and s_opponent == a_opponent
            ):
                continue
            found.append(
                {
                    "absorbed_fixture": a[0],
                    "survivor_fixture": s[0],
                    "competition_id": a[1],
                    "kickoff_at": a[2],
                    "absorbed_status": a[3],
                    "survivor_status": s[3],
                    "absorbed_home": a[4],
                    "absorbed_away": a[5],
                    "survivor_home": s[4],
                    "survivor_away": s[5],
                    "same_side": a_home == s_home,
                    "same_kickoff": s[2] == a[2],
                    "absorbed_opponent": a_opponent,
                    "survivor_opponent": s_opponent,
                }
            )
    found.sort(
        key=lambda pair: (pair["kickoff_at"], pair["absorbed_fixture"], pair["survivor_fixture"])
    )
    ids = sorted(
        {pair[side] for pair in found for side in ("absorbed_fixture", "survivor_fixture")}
    )
    flags = {
        row[0]: row[1:]
        for row in (connection.execute(_PAIR_FLAGS, (ids,)).fetchall() if ids else ())
    }
    for pair in found:
        for role in ("absorbed", "survivor"):
            history, forecasts, season, served, verified = flags[pair[f"{role}_fixture"]]
            pair[f"{role}_in_history"] = bool(history)
            pair[f"{role}_forecasts"] = bool(forecasts)
            pair[f"{role}_lineage"] = (season, bool(served), bool(verified))
    return found


def _lineage_serves(pair: dict[str, Any], member: UUID, representative: UUID) -> bool:
    """Whether forecast lineage serves ``member``'s forecasts under ``representative``.

    ``football.product_fixture_successors`` follows a duplicate resolution to a served
    product fixture of the same competition root (R08 pairs share it) and the same season
    or kickoff.
    Evaluation and settlement read only VERIFIED fixtures, so a verified copy never
    resolves into an unverified one. Pairs without lineage facts never qualify.
    """
    roles = {pair["absorbed_fixture"]: "absorbed", pair["survivor_fixture"]: "survivor"}
    facts = {fixture: pair.get(f"{role}_lineage") for fixture, role in roles.items()}
    held, served = facts.get(member), facts.get(representative)
    if held is None or served is None:
        return False
    same_event = (held[0] is not None and held[0] == served[0]) or pair.get("same_kickoff", False)
    return served[1] and same_event and (served[2] or not held[2])


def _keep_served_copy(
    pair: dict[str, Any], representative: Any, member: Any, member_in_history: bool
) -> tuple[Any, Any, bool]:
    """A served product fixture is never resolved into a copy that is not served.

    A history-only copy (no product fixture) cannot serve the result, forecasts or
    predictions of the copy it would hide; the commit-time backstop refuses that as
    RESULT_STRANDED (Cottbus–Nürnberg, 16 October 2026, failed R08 on 7 December).
    When the served copy is eligible history it becomes the representative and the
    history-only copy is retired into it; otherwise nothing is resolved: the
    history-only copy keeps the eligible history and the served copy stays served.
    """
    roles = {pair["absorbed_fixture"]: "absorbed", pair["survivor_fixture"]: "survivor"}

    def served(fixture: Any) -> bool:
        lineage = pair.get(f"{roles[fixture]}_lineage")
        return True if lineage is None else bool(lineage[1])

    if not served(member) or served(representative):
        return representative, member, member_in_history
    if pair[f"{roles[member]}_in_history"]:
        return member, representative, bool(pair[f"{roles[representative]}_in_history"])
    return representative, None, False


def _pair_conflicts(
    pair: dict[str, Any],
    scored: bool,
    same_score: bool,
    settled: tuple[UUID, UUID | None] | None,
) -> list[str]:
    fixture = pair["absorbed_fixture"]
    failures: list[str] = []
    if not pair["same_side"]:
        failures.append(f"SIDE_CONFLICT:{fixture}")
    if not scored:
        if settled is None or settled[1] is not None:
            failures.append(f"UNSCORED_PAIR:{fixture}")
    elif not same_score:
        failures.append(f"SCORE_CONFLICT:{fixture}")
    return failures


def _final_unserved(pair: dict[str, Any], representative: Any, member: Any) -> bool:
    """A FINISHED copy would be resolved into one that states no final result (for
    example ABANDONED): the served match would no longer show the result that was
    played. The after-merge check counts that as a hidden result.

    A served AWARDED copy with the same score does state the result. The FINISHED copy
    keeps its row and source evidence through its resolution, and its claim becomes a
    RESULT_STATUS_CONFLICT of the served fixture's result review case, so the merge
    goes ahead (#1163, 30 April 2023: FINISHED 3-0 against AWARDED 3-0)."""
    statuses = {
        pair["absorbed_fixture"]: pair["absorbed_status"],
        pair["survivor_fixture"]: pair["survivor_status"],
    }
    return (
        statuses.get(member) == "FINISHED"
        and representative in statuses
        and statuses[representative] not in SERVED_FINALS
    )


# Served statuses that state a FINISHED copy's final result (with the same score).
SERVED_FINALS = frozenset({"FINISHED", "AWARDED"})


def _prefer_served_final(
    pair: dict[str, Any], representative: Any, member: Any, member_in_history: bool
) -> tuple[Any, Any, bool]:
    """Keep a FINISHED/AWARDED copy as representative over an unplayed copy when safe."""
    roles = {pair["absorbed_fixture"]: "absorbed", pair["survivor_fixture"]: "survivor"}
    statuses = {
        pair["absorbed_fixture"]: pair["absorbed_status"],
        pair["survivor_fixture"]: pair["survivor_status"],
    }
    if statuses.get(member) not in SERVED_FINALS or statuses.get(representative) != "SCHEDULED":
        return representative, member, member_in_history
    rep_role, mem_role = roles[representative], roles[member]
    if pair.get(f"{rep_role}_in_history") and not pair.get(f"{mem_role}_in_history"):
        return representative, member, member_in_history
    if pair.get(f"{rep_role}_forecasts") and not _lineage_serves(pair, representative, member):
        return representative, member, member_in_history
    rep_lin = pair.get(f"{rep_role}_lineage")
    mem_lin = pair.get(f"{mem_role}_lineage")
    if rep_lin is not None and mem_lin is not None and rep_lin[2] and not mem_lin[2]:
        return representative, member, member_in_history
    return member, representative, bool(pair.get(f"{rep_role}_in_history"))


@dataclass(frozen=True, slots=True)
class _PairOutcome:
    record: dict[str, Any]
    failures: tuple[str, ...]
    exact: bool
    ineligible: dict[str, str] | None


def _classify_pair(
    pair: dict[str, Any], settled: tuple[UUID, UUID | None] | None = None
) -> _PairOutcome:
    """Gate findings for one paired fixture and the history row it would retire.

    The survivor's copy is the representative, so the merged club keeps its own
    fixture, unless only the absorbed copy is eligible history: a merge never leaves a
    match without an eligible copy. A pair inside copies that active resolutions
    already settle into one representative (``settled``: that representative and the
    one further copy to resolve, if any) keeps the representative; a pair with nothing
    to resolve needs no score (SETTLED_DUPLICATE_COPIES_V1).
    """
    fixture = pair["absorbed_fixture"]
    scored = pair["absorbed_home"] is not None and pair["survivor_home"] is not None
    same_score = (pair["absorbed_home"], pair["absorbed_away"]) == (
        pair["survivor_home"],
        pair["survivor_away"],
    )
    failures = _pair_conflicts(pair, scored, same_score, settled)
    member: UUID | None
    if settled is not None:
        representative, member = settled
        # A representative that yields to an eligible copy may be a third ID's: it is not
        # in this pair and not eligible history (``_extra_copy``).
        member_in_history = bool(
            {
                fixture: pair["absorbed_in_history"],
                pair["survivor_fixture"]: pair["survivor_in_history"],
            }.get(member, False)
        )
    elif pair["absorbed_in_history"] and not pair["survivor_in_history"]:
        representative, member = fixture, pair["survivor_fixture"]
        member_in_history = False
    else:
        representative, member = pair["survivor_fixture"], fixture
        member_in_history = pair["absorbed_in_history"]
    if settled is None and member is not None:
        representative, member, member_in_history = _keep_served_copy(
            pair, representative, member, member_in_history
        )
        representative, member, member_in_history = _prefer_served_final(
            pair, representative, member, member_in_history
        )
    # Forecasts on a resolved copy are served under the representative through forecast
    # lineage (#869). A pair whose lineage would not serve them swaps representative
    # when that keeps eligible history and serves the other copy's forecasts; otherwise
    # it holds, and both copies stay served.
    forecasts = {
        fixture: bool(pair.get("absorbed_forecasts")),
        pair["survivor_fixture"]: bool(pair.get("survivor_forecasts")),
    }
    if (
        member is not None
        and forecasts.get(member, False)
        and not _lineage_serves(pair, member, representative)
    ):
        history = {
            fixture: pair["absorbed_in_history"],
            pair["survivor_fixture"]: pair["survivor_in_history"],
        }
        if (
            settled is None
            and (history[member] or not history[representative])
            and (not forecasts[representative] or _lineage_serves(pair, representative, member))
        ):
            representative, member = member, representative
            member_in_history = history[member]
        else:
            failures.append(f"FORECASTS_ON_ABSORBED_COPY:{member}")
    # A copy is resolved into another only when both state the same outcome. A FINISHED
    # copy resolved into an AWARDED one serves a different final result; the after-merge
    # check counts it as hidden and reverses the merge, so the gate holds it first
    # (12 December 2026: a group merge was reversed with RESULTS_HIDDEN:1).
    if _final_unserved(pair, representative, member):
        failures.append(f"FINAL_RESULT_UNSERVED:{fixture}")
    record = {
        "absorbed_fixture_id": str(fixture),
        "survivor_fixture_id": str(pair["survivor_fixture"]),
        "competition_id": str(pair["competition_id"]),
        "kickoff_at": pair["kickoff_at"].isoformat(),
        "season": football_season(pair["kickoff_at"]),
        "status": [pair["absorbed_status"], pair["survivor_status"]],
        "score": [
            [pair["absorbed_home"], pair["absorbed_away"]],
            [pair["survivor_home"], pair["survivor_away"]],
        ],
        "same_side": pair["same_side"],
        "in_history": [pair["absorbed_in_history"], pair["survivor_in_history"]],
        "forecasts": [forecasts[fixture], forecasts[pair["survivor_fixture"]]],
        "representative_fixture_id": str(representative),
        "member_fixture_id": None if member is None else str(member),
    }
    return _PairOutcome(
        record,
        tuple(failures),
        bool(pair["same_side"]) and scored and same_score,
        {"fixture_id": str(member), "representative_fixture_id": str(representative)}
        if member_in_history
        else None,
    )


def _season_report(
    seasons: list[dict[str, Any]],
    per_season: Counter[tuple[str, str]],
    minimum: int,
    untimed: Callable[[str, str], bool] = lambda _competition, _season: False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Exact pairs in every competition season where both IDs have fixtures.

    A season needs ``minimum`` exact pairs, or every fixture of the side with fewer
    fixtures paired when that side has fewer than ``minimum`` (a short cup run). Only
    fixtures inside the stretch of the season both IDs cover can pair, so only those
    count (SEASON_OVERLAP_WINDOW_V1): when one ID's season ends before the other's
    starts, the season asks for no pairs, provided another season shows ``minimum``.
    A short season whose copies ``untimed`` finds unable to pair on a kickoff asks for
    none on the same condition.
    """
    failures: list[str] = []
    season_report = []
    proven = any(count >= minimum for count in per_season.values())
    for row in seasons:
        key = (row["competition_id"], row["season"])
        exact = per_season.get(key, 0)
        overlap = row.get(
            "overlapping_fixtures", [row["survivor_fixtures"], row["absorbed_fixtures"]]
        )
        required = min(minimum, *overlap)
        excused = exact < required and proven and untimed(*key)
        if excused:
            required = 0
        season_report.append(
            {**row, "exact_pairs": exact, "required_pairs": required}
            | ({"unreliable_kickoffs": True} if excused else {})
        )
        if exact < required:
            failures.append(f"SEASON_BELOW_THRESHOLD:{key[0]}:{key[1]}:{exact}")
        elif required == 0 and not proven:
            failures.append(f"SEASON_WINDOWS_DISJOINT:{key[0]}:{key[1]}")
    return season_report, failures


def _untimed_season(
    connection: Connection[Any], survivor: UUID, absorbed: UUID, competition: str, season: str
) -> bool:
    """One ID holds only copies without a usable kickoff where both IDs play, and no
    copy the two IDs hold on one date disagrees on side or score.

    A copy has no usable kickoff when it is date-only (the end-of-day placeholder) or an
    open quarantine names a kickoff error.
    """

    def copies(team: UUID) -> list[tuple[Any, ...]]:
        return [
            row
            for row in team_copies(connection, team)
            if str(row[1]) == competition and football_season(row[2]) == season
        ]

    ours, theirs = copies(survivor), copies(absorbed)
    start = max(min(row[2] for row in ours), min(row[2] for row in theirs)) - timedelta(days=1)
    end = min(max(row[2] for row in ours), max(row[2] for row in theirs)) + timedelta(days=1)
    ours, theirs = ([row for row in rows if start <= row[2] <= end] for rows in (ours, theirs))
    flagged = {
        row[0]
        for row in connection.execute(
            """SELECT fixture_id FROM football.product_result_quarantines
               WHERE released_at IS NULL AND fixture_id = ANY(%s::uuid[])
                 AND %s = ANY(string_to_array(evidence->>'categories','+'))""",
            ([row[0] for row in (*ours, *theirs)], KICKOFF_ERROR),
        )
    }
    if not any(
        all(row[0] in flagged or row[2].astimezone(UTC).time() == time.max for row in rows)
        for rows in (ours, theirs)
    ):
        return False
    matches: dict[Any, set[tuple[Any, ...]]] = defaultdict(set)
    for team, rows in ((survivor, ours), (absorbed, theirs)):
        for row in rows:
            matches[row[2].date()].add((row[6] == team, row[4], row[5]))
    return all(len(found) == 1 for found in matches.values())


# Eligible history rows of either ID by competition root and date. After a merge the
# survivor may hold one per date; a date with rows of both IDs that the gate did not
# pair would fail the after-merge SURVIVOR_MATCH_TWICE check and be reversed.
_SAME_DATE_ROWS = """
SELECT h.fixture_id, football.product_competition_root(h.competition_id), h.kickoff_at::date,
       %(survivor)s IN (h.home_team_id, h.away_team_id)
FROM football.product_eligible_team_history_at(
    statement_timestamp(), ARRAY[%(survivor)s, %(absorbed)s]::uuid[]
) h
"""


def _unpaired_same_date(
    connection: Connection[Any], params: dict[str, Any], pairs: list[dict[str, Any]]
) -> list[str]:
    """Copies of one match the gate could not pair (typically a split opponent with a
    different kickoff) hold the merge until they pair, instead of failing it after."""
    paired = {
        str(pair[side]) for pair in pairs for side in ("absorbed_fixture", "survivor_fixture")
    }
    by_date: dict[tuple[Any, Any], list[tuple[str, bool]]] = defaultdict(list)
    for fixture, competition, day, survivor_side in connection.execute(_SAME_DATE_ROWS, params):
        by_date[(competition, day)].append((str(fixture), bool(survivor_side)))
    return sorted(
        f"UNPAIRED_SAME_DATE:{fixture}"
        for rows in by_date.values()
        if len({side for _, side in rows}) > 1
        for fixture, _ in rows
        if fixture not in paired
    )


def _drop_excusable_unscored_pairs(
    failures: list[str],
    pairs: list[dict[str, Any]],
    season_failures: list[str],
    per_season: Counter[tuple[str, str]],
    min_pairs_per_season: int,
) -> list[str]:
    """Excuse UNSCORED_PAIR on same-kickoff, same-side copies when seasons are proven."""
    if season_failures or not any(count >= min_pairs_per_season for count in per_season.values()):
        return failures
    excusable = {
        f"UNSCORED_PAIR:{pair['absorbed_fixture']}"
        for pair in pairs
        if pair.get("same_kickoff")
        and pair.get("same_side")
        and (
            (pair["absorbed_home"] is None and pair["survivor_home"] is None)
            or pair["absorbed_status"] in SERVED_FINALS
            or pair["survivor_status"] in SERVED_FINALS
        )
    }
    return [f for f in failures if f not in excusable]


def preview(
    connection: Connection[Any], survivor: UUID, absorbed: UUID, min_pairs_per_season: int
) -> dict[str, Any]:
    """Evidence, gate result and impact of merging ``absorbed`` into ``survivor``.

    Read-only. The gate passes only when every condition of the plan holds:
    paired fixtures exist; every overlapping season has at least
    ``min_pairs_per_season`` exact pairs; no pair conflicts on score or side; no
    provider maps the two IDs to different club IDs; and the two IDs never meet.
    """
    if survivor == absorbed:
        raise ValueError("survivor and absorbed must differ")
    if min_pairs_per_season < 1:
        raise ValueError("min_pairs_per_season must be at least 1")
    params = {"survivor": survivor, "absorbed": absorbed}
    pairs = _pair_fixtures(connection, survivor, absorbed)
    seasons = _season_rows(connection, params)
    meetings = connection.execute(
        """SELECT count(*) FROM football.product_fixtures
           WHERE (home_team_id,away_team_id) IN ((%(survivor)s,%(absorbed)s),
                                                 (%(absorbed)s,%(survivor)s))""",
        params,
    ).fetchone()
    providers = {
        "survivor": _providers(connection, survivor),
        "absorbed": _providers(connection, absorbed),
    }
    provider_conflicts = sorted(
        code
        for code in set(providers["survivor"]) & set(providers["absorbed"])
        if set(providers["survivor"][code]) != set(providers["absorbed"][code])
    )

    terminals = _settled_representatives(connection, pairs)
    covered = _settled_components(
        pairs,
        terminals,
        _in_history(connection, terminals),
        lambda representative, extra: _yields_to(connection, representative, extra),
    )
    failures = [
        f"PAIR_NOT_ONE_TO_ONE:{fixture}"
        for fixture, count in Counter(
            pair[side] for pair in pairs for side in ("absorbed_fixture", "survivor_fixture")
        ).items()
        if count > 1 and fixture not in covered
    ]
    records: list[dict[str, Any]] = []
    per_season: Counter[tuple[str, str]] = Counter()
    split_opponents: Counter[tuple[UUID, UUID]] = Counter()
    eligibility_changes: list[dict[str, Any]] = []
    settled_pairs = 0
    for pair in pairs:
        found = covered.get(pair["absorbed_fixture"])
        settled: tuple[UUID, UUID | None] | None = None
        if found is not None:
            representative, extra, joining = found
            # Only the exact pair that joins the extra copy resolves it.
            here = (pair["absorbed_fixture"], pair["survivor_fixture"])
            settled = (representative, extra if joining == here else None)
        settled_pairs += settled is not None
        outcome = _classify_pair(pair, settled)
        records.append(outcome.record)
        failures.extend(outcome.failures)
        if outcome.exact:
            per_season[(str(pair["competition_id"]), football_season(pair["kickoff_at"]))] += 1
        if pair["absorbed_opponent"] != pair["survivor_opponent"]:
            split_opponents[(pair["survivor_opponent"], pair["absorbed_opponent"])] += 1
        if outcome.ineligible is not None:
            eligibility_changes.append(outcome.ineligible)
    if not pairs:
        failures.append("NO_PAIRED_FIXTURES")
    if meetings is not None and meetings[0]:
        failures.append(f"TEAMS_MEET:{meetings[0]}")
    failures.extend(f"PROVIDER_ID_CONFLICT:{code}" for code in provider_conflicts)
    season_report, season_failures = _season_report(
        seasons,
        per_season,
        min_pairs_per_season,
        lambda competition, season: _untimed_season(
            connection, survivor, absorbed, competition, season
        ),
    )
    failures.extend(season_failures)
    failures = _drop_excusable_unscored_pairs(
        failures, pairs, season_failures, per_season, min_pairs_per_season
    )
    failures.extend(_unpaired_same_date(connection, params, pairs))

    impact = _impact(connection, survivor, absorbed)
    names = _team_names(
        connection, {survivor, absorbed} | {team for pair in split_opponents for team in pair}
    )
    evidence: dict[str, Any] = {
        "contract": CONTRACT,
        "survivor_team_id": str(survivor),
        "absorbed_team_id": str(absorbed),
        "names": {"survivor": names.get(survivor), "absorbed": names.get(absorbed)},
        "thresholds": {"min_pairs_per_season": min_pairs_per_season},
        "settled_duplicate_copies": {"rule": SETTLED_COPIES, "pairs": settled_pairs},
        "providers": providers,
        "gate": {"passed": not failures, "failures": sorted(set(failures))},
        "seasons": season_report,
        "pairs": records,
    }
    return {
        "evidence": evidence,
        "evidence_sha256": _sha256(evidence),
        "impact": {
            **impact,
            "history_rows_becoming_ineligible": eligibility_changes,
            "split_opponents": [
                {
                    "survivor_side": str(left),
                    "absorbed_side": str(right),
                    "names": [names.get(left), names.get(right)],
                    "pairs": n,
                }
                for (left, right), n in split_opponents.most_common()
            ],
        },
    }


def _settled_representatives(
    connection: Connection[Any], pairs: list[dict[str, Any]]
) -> dict[UUID, UUID]:
    """The copy each paired fixture is served as, through active duplicate resolutions.

    Resolutions are followed to the copy that represents itself: one without an active
    resolution, or with a UNIQUE or self-naming one. A fixture that reaches a
    quarantine or a cycle settles nothing and is left out.
    """
    fixtures = sorted(
        {pair[side] for pair in pairs for side in ("absorbed_fixture", "survivor_fixture")},
        key=str,
    )
    if not fixtures:
        return {}
    rows = connection.execute(
        """WITH RECURSIVE walk (start, here, depth, path) AS (
               SELECT id, id, 0, ARRAY[id] FROM unnest(%s::uuid[]) AS f(id)
               UNION ALL
               SELECT walk.start, r.representative_fixture_id, walk.depth + 1,
                      walk.path || r.representative_fixture_id
               FROM walk JOIN football.fixture_identity_resolutions r
                 ON r.member_fixture_id = walk.here AND r.active
                AND r.resolution_status = 'DUPLICATE_RESOLVED'
                AND r.representative_fixture_id <> r.member_fixture_id
               WHERE NOT r.representative_fixture_id = ANY (walk.path) AND walk.depth < 64)
           SELECT DISTINCT ON (start) start, here,
                  EXISTS (SELECT 1 FROM football.fixture_identity_resolutions x
                          WHERE x.member_fixture_id = here AND x.active
                            AND (x.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                                 OR x.representative_fixture_id <> here))
           FROM walk ORDER BY start, depth DESC""",
        (fixtures,),
    ).fetchall()
    return {start: here for start, here, unsettled in rows if not unsettled}


def _in_history(connection: Connection[Any], terminals: dict[UUID, UUID]) -> set[UUID]:
    """Copies, of those settled and their representatives, that are eligible history."""
    fixtures = sorted(set(terminals) | set(terminals.values()), key=str)
    rows = connection.execute(
        """SELECT f.id FROM unnest(%s::uuid[]) AS f(id)
           WHERE COALESCE((SELECT h.eligible AND h.source_known_at <= statement_timestamp()
                           FROM football.product_match_history_decisions h
                           WHERE h.fixture_id=f.id AND h.decided_at <= statement_timestamp()
                           ORDER BY h.decided_at DESC,h.decision_id DESC LIMIT 1), false)""",
        (fixtures,),
    ).fetchall()
    return {row[0] for row in rows}


def _settled_components(
    pairs: list[dict[str, Any]],
    terminals: dict[UUID, UUID],
    history: set[UUID],
    yields: Callable[[UUID, UUID], bool] = lambda _representative, _extra: False,
) -> dict[UUID, tuple[UUID, UUID | None, tuple[UUID, UUID] | None]]:
    """Copies whose connected pairs can only be one match, with how to settle them.

    Pairs link copies. A component counts as one match when every copy in it is
    already served as the same representative: nothing is resolved. It also counts when
    exactly one further copy, which nothing settles into, pairs exactly with that
    representative, or with a copy served as it when a third ID's copy represents:
    that copy is resolved into the representative. When only the further copy is
    eligible history, the representative is resolved into it instead, if it ``yields``.
    Anything else keeps the ordinary rule (PAIR_NOT_ONE_TO_ONE when not one-to-one).
    """
    parent: dict[UUID, UUID] = {}

    def root(item: UUID) -> UUID:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for pair in pairs:
        parent[root(pair["absorbed_fixture"])] = root(pair["survivor_fixture"])
    components: dict[UUID, set[UUID]] = defaultdict(set)
    for item in list(parent):
        components[root(item)].add(item)
    covered: dict[UUID, tuple[UUID, UUID | None, tuple[UUID, UUID] | None]] = {}
    for members in components.values():
        found = {terminals.get(member) for member in members}
        if None in found:
            continue
        if len(found) == 1:
            (representative,) = found
            assert representative is not None
            covered.update(dict.fromkeys(members, (representative, None, None)))
            continue
        if len(found) != 2:
            continue
        extra = _extra_copy(pairs, terminals, members, found, history, yields)
        if extra is not None:
            covered.update(dict.fromkeys(members, extra))
    return covered


def _extra_copy(
    pairs: list[dict[str, Any]],
    terminals: dict[UUID, UUID],
    members: set[UUID],
    found: set[UUID | None],
    history: set[UUID],
    yields: Callable[[UUID, UUID], bool],
) -> tuple[UUID, UUID, tuple[UUID, UUID]] | None:
    """The representative, the one copy to resolve into it and the exact pair that
    joins them.

    The pair joins the copy to the representative itself when that is one of the
    copies, otherwise to a copy already served as it (a third ID's copy represents).
    """
    for extra in members:
        if terminals[extra] != extra or sum(terminals[m] == extra for m in members) != 1:
            continue
        representative = next(item for item in found if item != extra)
        assert representative is not None
        if representative not in members and len(members) < 2:
            continue
        if representative in members and len(members) < 3:
            continue  # A plain one-to-one pair keeps the ordinary rule.
        targets = {representative} if representative in members else members - {extra}
        joining = sorted(
            (
                pair
                for pair in pairs
                if extra in (pair["absorbed_fixture"], pair["survivor_fixture"])
                and ({pair["absorbed_fixture"], pair["survivor_fixture"]} - {extra}) <= targets
                and _exact_pair(pair)
            ),
            key=lambda pair: (str(pair["absorbed_fixture"]), str(pair["survivor_fixture"])),
        )
        if not joining:
            continue
        joined = (joining[0]["absorbed_fixture"], joining[0]["survivor_fixture"])
        if extra not in history or representative in history:
            return representative, extra, joined
        if yields(representative, extra):
            return extra, representative, joined
    return None


def _yields_to(connection: Connection[Any], representative: UUID, extra: UUID) -> bool:
    """Whether ``representative`` and every copy served as it can be served as ``extra``.

    Both are served product fixtures of one match (competition root, date and score),
    and forecast lineage follows each copy with forecasts to ``extra``
    (``_lineage_serves``).
    """
    row = connection.execute(
        """WITH RECURSIVE served (id, path) AS (
               SELECT %(representative)s::uuid, ARRAY[%(representative)s::uuid]
               UNION ALL
               SELECT r.member_fixture_id, served.path || r.member_fixture_id
               FROM served JOIN football.fixture_identity_resolutions r
                 ON r.representative_fixture_id = served.id AND r.active
                AND r.resolution_status = 'DUPLICATE_RESOLVED'
               WHERE NOT r.member_fixture_id = ANY (served.path))
           SELECT NOT EXISTS (
               SELECT 1 FROM served
               JOIN football.product_fixtures f ON f.fixture_id = served.id
               LEFT JOIN football.matches m ON m.id = served.id
               WHERE EXISTS (SELECT 1 FROM football.product_forecasts p
                             WHERE p.fixture_id = served.id)
                 AND NOT (COALESCE(m.season_id = xm.season_id OR f.kickoff_at = x.kickoff_at,
                                   false)
                          AND (x.identity_status = 'VERIFIED'
                               OR f.identity_status <> 'VERIFIED')))
           FROM football.product_fixtures x
           JOIN football.product_fixtures r ON r.fixture_id = %(representative)s
           LEFT JOIN football.matches xm ON xm.id = x.fixture_id
           WHERE x.fixture_id = %(extra)s
             AND (x.home_score,x.away_score) = (r.home_score,r.away_score)
             AND x.kickoff_at::date = r.kickoff_at::date
             AND football.product_competition_root(x.competition_id)
                 = football.product_competition_root(r.competition_id)""",
        {"representative": representative, "extra": extra},
    ).fetchone()
    return row is not None and bool(row[0])


def _exact_pair(pair: dict[str, Any]) -> bool:
    return (
        bool(pair["same_side"])
        and pair["absorbed_home"] is not None
        and (pair["absorbed_home"], pair["absorbed_away"])
        == (pair["survivor_home"], pair["survivor_away"])
    )


def football_season(kickoff: datetime) -> str:
    """July-June football year of a kickoff, for example ``2024-25``.

    Many retained season rows carry no dates, so the gate buckets by kickoff. A
    calendar-year league is split into two buckets, which only makes the gate stricter.
    """
    start = kickoff.year if kickoff.month >= 7 else kickoff.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def _season_rows(connection: Connection[Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    """Fixture counts per competition and football year in which both IDs play, with
    the counts inside the stretch (one day either side) that both IDs cover."""
    kickoffs: dict[tuple[str, str], dict[str, list[datetime]]] = defaultdict(
        lambda: {"survivor": [], "absorbed": []}
    )
    for role in ("survivor", "absorbed"):
        for _, competition, kickoff, *_ in team_copies(connection, params[role]):
            kickoffs[(str(competition), football_season(kickoff))][role].append(kickoff)
    rows = []
    for key, value in sorted(kickoffs.items(), key=lambda item: (item[0][1], item[0][0])):
        survivor, absorbed = value["survivor"], value["absorbed"]
        if not survivor or not absorbed:
            continue
        start = max(min(survivor), min(absorbed)) - timedelta(days=1)
        end = min(max(survivor), max(absorbed)) + timedelta(days=1)
        rows.append(
            {
                "competition_id": key[0],
                "season": key[1],
                "survivor_fixtures": len(survivor),
                "absorbed_fixtures": len(absorbed),
                "overlapping_fixtures": [
                    sum(start <= kickoff <= end for kickoff in survivor),
                    sum(start <= kickoff <= end for kickoff in absorbed),
                ],
            }
        )
    return rows


def _impact(connection: Connection[Any], survivor: UUID, absorbed: UUID) -> dict[str, Any]:
    counts = {}
    cache = _IMPACT_CACHE.get()
    for role, team in (("survivor", survivor), ("absorbed", absorbed)):
        if cache is not None and team in cache:
            counts[role] = cache[team]
            continue
        fixtures, history, forecasts = connection.execute(
            """WITH team_fixtures AS (
                   SELECT f.fixture_id FROM football.product_fixtures f
                   WHERE f.home_team_id = %(team)s
                   UNION ALL
                   SELECT f.fixture_id FROM football.product_fixtures f
                   WHERE f.away_team_id = %(team)s AND f.home_team_id <> %(team)s
               )
               SELECT count(*),
                      count(*) FILTER (WHERE EXISTS (
                          SELECT 1 FROM football.product_team_match_history h
                          WHERE h.fixture_id = tf.fixture_id)),
                      -- One indexed lookup per fixture. A plain join read every forecast
                      -- in the database for each team (about 230 MB, 12 December 2026).
                      (SELECT coalesce(sum(found.forecasts), 0)::bigint
                       FROM team_fixtures tf2 CROSS JOIN LATERAL (
                           SELECT count(*) AS forecasts
                           FROM football.product_prematch_forecasts pf
                           WHERE pf.fixture_id = tf2.fixture_id) found)
               FROM team_fixtures tf""",
            {"team": team},
        ).fetchone() or (0, 0, 0)
        counts[role] = {"fixtures": fixtures, "history_rows": history, "forecasts": forecasts}
        if cache is not None:
            cache[team] = counts[role]
    return {"teams": counts}


def _blocking_resolutions(
    connection: Connection[Any],
    pairs: list[dict[str, Any]],
    superseded: frozenset[str] = frozenset(),
) -> tuple[list[str], set[str]]:
    """Pairs another resolution already owns, and those this merge already resolved.

    A member or representative under an active non-UNIQUE resolution belongs to some
    other decision; it is never overwritten here.
    """
    expected = {}
    settled: set[str] = set()
    for pair in pairs:
        representative = pair["representative_fixture_id"]
        member = _pair_member(pair)
        if member is None:
            # SETTLED_DUPLICATE_COPIES_V1: both copies are already served as the
            # representative; there is nothing to resolve.
            settled.add(f"settled:{pair['absorbed_fixture_id']}:{pair['survivor_fixture_id']}")
            continue
        expected[member] = representative
    keys = sorted(expected.keys() | set(expected.values()))
    rows = connection.execute(
        """SELECT member_fixture_id::text,representative_fixture_id::text,resolution_status
           FROM football.fixture_identity_resolutions
           WHERE active AND member_fixture_id=ANY(%s::uuid[])
           ORDER BY member_fixture_id""",
        (keys,),
    ).fetchall()
    blocked: list[str] = []
    done: set[str] = set(settled)
    served = {member: representative for member, representative, _ in rows}
    for member, representative, status in rows:
        # SHARED_REPRESENTATIVE_SETTLES_PAIR_V1: when a club is split over three or more
        # IDs, both copies of this pair can already resolve into a third copy of the
        # same match. Both are served as that one record, which is the decision this
        # merge would make; it is kept, not overwritten.
        target = expected.get(member)
        if (
            status == "DUPLICATE_RESOLVED"
            and target is not None
            and served.get(target, target) == representative
        ):
            done.add(member)
            continue
        if status in {"UNIQUE", "DUPLICATE_RESOLVED"} and representative == member:
            continue
        if status == "DUPLICATE_RESOLVED" and expected.get(member) == representative:
            done.add(member)
            continue
        # RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1: an earlier resolution that already
        # settled this pair's own two copies of the match, with the other copy as its
        # representative, is the same decision; it is kept, not overwritten.
        if status == "DUPLICATE_RESOLVED" and expected.get(representative) == member:
            done.add(representative)
            continue
        # APPROVE_TEAM_GROUP_MERGE_QUARANTINE_SCOPE_AND_SURVIVOR_TIEBREAK_V1: a
        # quarantine the pair itself caused is superseded by this merge.
        if status in SUPERSEDABLE_STATUSES and member in superseded:
            continue
        blocked.append(f"RESOLUTION_HELD:{member}:{status}")
    return blocked, done


def _pair_member(pair: dict[str, Any]) -> str | None:
    """The copy a pair record resolves into its representative; ``None`` resolves none.

    Records written before SETTLED_DUPLICATE_COPIES_V1 carry no member: it is the copy
    that is not the representative.
    """
    if "member_fixture_id" in pair:
        member: str | None = pair["member_fixture_id"]
        return member
    if pair["representative_fixture_id"] == pair["survivor_fixture_id"]:
        return str(pair["absorbed_fixture_id"])
    return str(pair["survivor_fixture_id"])


def _validate_candidates(
    connection: Connection[Any], result: dict[str, Any], min_pairs_per_season: int
) -> None:
    if min_pairs_per_season < 1:
        raise ValueError("min_pairs_per_season must be at least 1")
    candidates = result["candidates"]
    membership = Counter(team for candidate in candidates for team in candidate["teams"])
    totals: Counter[str] = Counter()
    for candidate in candidates:
        # Census UUID order provides a repeatable preview for review. An apply must
        # choose and approve its survivor independently.
        survivor, absorbed = map(UUID, candidate["teams"])
        planned = preview(connection, survivor, absorbed, min_pairs_per_season)
        evidence = planned["evidence"]
        gate = evidence["gate"]
        blocked, _ = _blocking_resolutions(connection, evidence["pairs"])
        if any(membership[team] > 1 for team in candidate["teams"]):
            status = "MULTI_ID_REVIEW"
        elif not gate["passed"]:
            status = "PAIR_GATE_FAILED"
        elif blocked:
            status = "FIXTURE_RESOLUTION_HELD"
        else:
            status = "PAIR_GATE_PASSED"
        candidate.update(
            status=status, gate=gate, blocked=blocked, preview_sha256=planned["evidence_sha256"]
        )
        totals[status] += 1
    result["thresholds"]["min_pairs_per_season"] = min_pairs_per_season
    result["validation_counts"] = dict(totals)


def _release_superseded_representatives(
    connection: Connection[Any],
    pairs: list[dict[str, Any]],
    superseded: frozenset[str],
    decision: UUID,
) -> int:
    """A representative quarantined only because of this duplicate serves again."""
    released = 0
    for pair in pairs:
        representative = pair["representative_fixture_id"]
        if representative not in superseded:
            continue
        row = connection.execute(
            f"""UPDATE football.fixture_identity_resolutions SET active=false
               WHERE member_fixture_id=%s AND active AND {SUPERSEDABLE_QUARANTINES}
               RETURNING member_fixture_id,resolution_status""",
            (representative,),
        ).fetchone()
        if row is None:
            continue
        evidence = {
            "contract": CONTRACT,
            "team_merge_decision_id": str(decision),
            "superseded_quarantine": row[1],
            "pair": pair,
        }
        connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,
                   evidence_json,evidence_sha256,resolution_version,active,created_at)
               VALUES (%s,%s,%s,'UNIQUE',%s,
                       'Quarantine caused by a merged duplicate team (ProductTeamMergeV1)',
                       %s,%s,%s,true,clock_timestamp())""",
            (
                representative,
                representative,
                representative,
                pair["competition_id"],
                Jsonb(evidence),
                _sha256(evidence),
                f"team-merge:{decision}",
            ),
        )
        released += 1
    return released


def apply_merge(
    connection: Connection[Any],
    survivor: UUID,
    absorbed: UUID,
    min_pairs_per_season: int,
    approval_reference: str,
    *,
    confirm: bool,
    expected_evidence_sha256: str | None = None,
    superseded_quarantines: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Record one approved merge and resolve its duplicate fixtures, or plan it.

    Everything happens in one transaction under the identity fence: the preview is
    rebuilt there, so the evidence recorded is the evidence checked. Without
    ``confirm`` the transaction is rolled back after planning. Re-running an applied
    merge writes nothing. A merge is undone only by a REVERSED decision.
    With ``expected_evidence_sha256`` the merge is refused when the evidence rebuilt
    under the fence differs from the evidence the caller classified (V3 R07).
    """
    if not approval_reference.strip():
        raise ValueError("an approval reference is required")
    with connection.transaction() as transaction:
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        planned = preview(connection, survivor, absorbed, min_pairs_per_season)
        evidence, digest = planned["evidence"], planned["evidence_sha256"]
        current = connection.execute(
            """SELECT decision_id,disposition,survivor_team_id,evidence_sha256
               FROM football.product_team_merge_current(%s,'infinity')""",
            (absorbed,),
        ).fetchone()
        blocked, done = _blocking_resolutions(connection, evidence["pairs"], superseded_quarantines)
        result: dict[str, Any] = {
            "survivor_team_id": str(survivor),
            "absorbed_team_id": str(absorbed),
            "evidence_sha256": digest,
            "gate": evidence["gate"],
            "pairs": len(evidence["pairs"]),
            "already_resolved": len(done),
            "blocked": blocked,
            "applied": False,
        }
        if current is not None and current[1] == "MERGED":
            if current[2] != survivor:
                result["status"] = "REFUSED_MERGED_ELSEWHERE"
            elif not blocked and len(done) == len(evidence["pairs"]):
                result.update(status="ALREADY_APPLIED", decision_id=str(current[0]))
            else:
                result["status"] = "REFUSED_INCOMPLETE_EARLIER_APPLY"
            transaction.force_rollback = True
            return result
        if not evidence["gate"]["passed"] or blocked:
            result["status"] = "REFUSED_GATE" if not evidence["gate"]["passed"] else "REFUSED_HELD"
            transaction.force_rollback = True
            return result
        if expected_evidence_sha256 is not None and digest != expected_evidence_sha256:
            result["status"] = "REFUSED_EVIDENCE_CHANGED"
            transaction.force_rollback = True
            return result
        if not confirm:
            result["status"] = "PLANNED"
            transaction.force_rollback = True
            return result
        row = connection.execute(
            """INSERT INTO football.product_team_merge_decisions (disposition,survivor_team_id,
                   absorbed_team_id,evidence,evidence_sha256,approval_reference)
               VALUES ('MERGED',%s,%s,%s,%s,%s) RETURNING decision_id""",
            (survivor, absorbed, Jsonb(evidence), digest, approval_reference),
        ).fetchone()
        assert row is not None
        decision = row[0]
        resolved = 0
        for pair in evidence["pairs"]:
            representative = pair["representative_fixture_id"]
            member = _pair_member(pair)
            if member is None or member in done:
                continue
            pair_evidence = {
                "contract": CONTRACT,
                "team_merge_decision_id": str(decision),
                "pair": pair,
            }
            # Only a UNIQUE self-resolution can be active here (others refuse above);
            # it is superseded, never deleted.
            connection.execute(
                """UPDATE football.fixture_identity_resolutions SET active=false
                   WHERE member_fixture_id=%s AND active""",
                (member,),
            )
            connection.execute(
                """INSERT INTO football.fixture_identity_resolutions (
                       canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                       resolution_status,selected_competition_id,resolution_reason,
                       evidence_json,evidence_sha256,resolution_version,active,created_at)
                   VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,
                           'Canonical team merge (ProductTeamMergeV1)',%s,%s,%s,true,
                           clock_timestamp())""",
                (
                    representative,
                    member,
                    representative,
                    pair["competition_id"],
                    Jsonb(pair_evidence),
                    _sha256(pair_evidence),
                    f"team-merge:{decision}",
                ),
            )
            resolved += 1
        released = _release_superseded_representatives(
            connection, evidence["pairs"], superseded_quarantines, decision
        )
        result.update(
            status="APPLIED",
            applied=True,
            decision_id=str(decision),
            resolved_pairs=resolved,
            released_quarantines=released,
        )
    from football.product.standings_snapshots import invalidate_standings_after_identity_change

    invalidate_standings_after_identity_change(connection, team_ids=(survivor, absorbed))
    return result


def reverse_merge(
    connection: Connection[Any], absorbed: UUID, approval_reference: str, *, confirm: bool
) -> dict[str, Any]:
    """Undo the merge in force for ``absorbed`` with a later REVERSED decision.

    The fixture resolutions that merge created are deactivated, not deleted, so each
    copy again counts under its own team ID. History is re-recorded by the decision
    trigger. Earlier cutoffs still see the merge they saw.
    """
    if not approval_reference.strip():
        raise ValueError("an approval reference is required")
    with connection.transaction() as transaction:
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        current = connection.execute(
            """SELECT decision_id,disposition,survivor_team_id
               FROM football.product_team_merge_current(%s,'infinity')""",
            (absorbed,),
        ).fetchone()
        if current is None or current[1] != "MERGED":
            transaction.force_rollback = True
            return {"absorbed_team_id": str(absorbed), "status": "NOT_MERGED"}
        merged, _disposition, survivor = current
        version = f"team-merge:{merged}"
        resolutions = connection.execute(
            """SELECT count(*) FROM football.fixture_identity_resolutions
               WHERE resolution_version=%s AND active""",
            (version,),
        ).fetchone()
        result: dict[str, Any] = {
            "absorbed_team_id": str(absorbed),
            "survivor_team_id": str(survivor),
            "reverses_decision_id": str(merged),
            "resolutions_to_deactivate": resolutions[0] if resolutions else 0,
        }
        if not confirm:
            transaction.force_rollback = True
            return result | {"status": "PLANNED"}
        evidence = {"contract": CONTRACT, "reverses_decision_id": str(merged)}
        row = connection.execute(
            """INSERT INTO football.product_team_merge_decisions (disposition,survivor_team_id,
                   absorbed_team_id,evidence,evidence_sha256,approval_reference,
                   reverses_decision_id)
               VALUES ('REVERSED',%s,%s,%s,%s,%s,%s) RETURNING decision_id""",
            (survivor, absorbed, Jsonb(evidence), _sha256(evidence), approval_reference, merged),
        ).fetchone()
        assert row is not None
        released = connection.execute(
            """UPDATE football.fixture_identity_resolutions SET active=false
               WHERE resolution_version=%s AND active RETURNING member_fixture_id""",
            (version,),
        ).fetchall()
        # A quarantine the merge superseded applies again (copied, never reactivated).
        restored = connection.execute(
            f"""INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,
                   evidence_json,evidence_sha256,resolution_version,active,created_at)
               SELECT DISTINCT ON (q.member_fixture_id)
                      q.canonical_real_fixture_id,q.member_fixture_id,q.representative_fixture_id,
                      q.resolution_status,q.selected_competition_id,q.resolution_reason,
                      q.evidence_json,q.evidence_sha256,%s,true,clock_timestamp()
               FROM football.fixture_identity_resolutions q
               WHERE q.member_fixture_id = ANY(%s::uuid[]) AND NOT q.active
                 AND {SUPERSEDABLE_QUARANTINES.replace("resolution_", "q.resolution_")}
                 AND q.created_at < (SELECT decided_at FROM football.product_team_merge_decisions
                                     WHERE decision_id=%s)
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions a
                                 WHERE a.member_fixture_id=q.member_fixture_id AND a.active)
               ORDER BY q.member_fixture_id,q.created_at DESC""",
            (f"team-merge-reversal:{row[0]}", [member for (member,) in released], merged),
        ).rowcount
        return result | {
            "status": "REVERSED",
            "decision_id": str(row[0]),
            "restored_quarantines": restored,
        }


def add_census_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--min-shared",
        type=int,
        required=True,
        help="pairs a team-ID pair must share to count as a duplicate (owner threshold)",
    )
    parser.add_argument("--output", type=Path, help="write the full census JSON here")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--knowledge-time", type=_knowledge_time, help="timezone-qualified ISO 8601 cutoff"
    )
    mode.add_argument(
        "--validate-min-pairs-per-season",
        type=int,
        metavar="N",
        help="revalidate every current candidate at the given owner-approved season threshold",
    )


def _knowledge_time(value: str) -> datetime:
    try:
        cutoff = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if cutoff.tzinfo is None:
        raise argparse.ArgumentTypeError("knowledge time requires a timezone")
    return cutoff


def add_preview_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--survivor", type=UUID, required=True)
    parser.add_argument("--absorbed", type=UUID, required=True)
    parser.add_argument(
        "--min-pairs-per-season",
        type=int,
        required=True,
        help="exact pairs every overlapping season needs (owner threshold)",
    )
    parser.add_argument("--output", type=Path, help="write the full preview JSON here")


def add_apply_arguments(parser: argparse.ArgumentParser) -> None:
    add_preview_arguments(parser)
    parser.add_argument(
        "--approval-reference",
        required=True,
        help="the owner decision that approves this merge (evidence path or decision ID)",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="write the decision; without it the plan is printed and rolled back",
    )


def add_reverse_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--absorbed", type=UUID, required=True)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--confirm", action="store_true")


def _read_only(url: str) -> Connection[Any]:
    connection = psycopg.connect(url)
    connection.read_only = True
    return connection


def run_census(args: argparse.Namespace) -> int:
    with _read_only(args.database_url) as connection:
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        result = census(connection, args.min_shared, knowledge_time=args.knowledge_time)
        if args.validate_min_pairs_per_season is not None:
            _validate_candidates(connection, result, args.validate_min_pairs_per_season)
    if args.output:
        args.output.write_text(json.dumps(result, indent=1, default=str) + "\n")
    summary = {key: value for key, value in result.items() if key != "candidates"}
    print(json.dumps(summary, indent=1, default=str))
    return 0


def run_preview(args: argparse.Namespace) -> int:
    with _read_only(args.database_url) as connection:
        result = preview(connection, args.survivor, args.absorbed, args.min_pairs_per_season)
    if args.output:
        args.output.write_text(json.dumps(result, indent=1, default=str) + "\n")
    evidence = result["evidence"]
    print(
        json.dumps(
            {
                "names": evidence["names"],
                "gate": evidence["gate"],
                "pairs": len(evidence["pairs"]),
                "seasons": evidence["seasons"],
                "evidence_sha256": result["evidence_sha256"],
                "impact": {
                    "teams": result["impact"]["teams"],
                    "history_rows_becoming_ineligible": len(
                        result["impact"]["history_rows_becoming_ineligible"]
                    ),
                    "split_opponents": len(result["impact"]["split_opponents"]),
                },
            },
            indent=1,
            default=str,
        )
    )
    return 0 if evidence["gate"]["passed"] else 3


def run_apply(args: argparse.Namespace) -> int:
    with psycopg.connect(args.database_url) as connection:
        result = apply_merge(
            connection,
            args.survivor,
            args.absorbed,
            args.min_pairs_per_season,
            args.approval_reference,
            confirm=args.confirm,
        )
    if args.output:
        args.output.write_text(json.dumps(result, indent=1, default=str) + "\n")
    print(json.dumps(result, indent=1, default=str))
    return 0 if result["status"] in {"APPLIED", "ALREADY_APPLIED", "PLANNED"} else 3


def run_reverse(args: argparse.Namespace) -> int:
    with psycopg.connect(args.database_url) as connection:
        result = reverse_merge(
            connection, args.absorbed, args.approval_reference, confirm=args.confirm
        )
    print(json.dumps(result, indent=1, default=str))
    return 0 if result["status"] in {"REVERSED", "PLANNED"} else 3
