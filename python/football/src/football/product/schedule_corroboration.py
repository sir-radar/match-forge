"""Admit a provider's competition and teams when its schedule aligns with verified fixtures.

Names only propose candidates. A provider team is accepted as a canonical team
only when its own fixtures and the canonical team's verified fixtures agree on
kickoff, orientation and opponent at least ``MIN_TEAM_FIXTURES`` times inside one
canonical competition, no other team claims either side, and no aligned kickoff
contradicts it. The competition is accepted only when at least
``MIN_COMPETITION_FIXTURES`` fixtures align with both teams accepted, no more than
``MAX_CONFLICT_SHARE`` of the provider fixtures that touch that competition carry
conflicting evidence, and exactly one canonical competition qualifies. Women's,
youth and reserve teams must carry the same marker on both sides.

In an admitted competition, a final the provider shows played on another date
than MatchForge's unfinished fixture moves that fixture's kickoff
(``rescheduled``) when the pairing is unique on both sides within the revised
kickoff window; the move is an ``AUTO_ACCEPTED`` schedule revision.

Accepted fixtures are written through the operational sync's existing mapping
owner as ``explicit_crosswalk`` mappings with an ``AUTO_ACCEPTED`` decision whose
evidence names this rule; identity admission verifies the retained bytes and that
decision before the mapping is trusted. Results then follow the ordinary
qualification, precedence and settlement path.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg import Error
from psycopg.types.json import Jsonb

from football.product.domain import normalize_team_name
from football.product.fixture_schedule import SCHEDULE_REVISION, conflicts_with_official_kickoff
from football.product.identity_admission import SCHEDULE_CORROBORATION, admit_provider_mappings
from football.product.live_resources import SAME_FEED
from football.product.operational_identity import REVISED_KICKOFF_WINDOW
from football.product.operational_support import IDENTITY_CONFLICT
from football.product.season_identity import SEASON_CALENDAR_SUPERSESSION_VERSION
from football.product.soccerway_discovery import ALIGNMENT_RETRY, record_discovery
from football.providers.pitchapi import PitchApiFixture
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

if TYPE_CHECKING:
    from football.product.operational_provider_sync import OperationalProviderSync
    from football.product.operational_support import SyncCounts

PAIR_WINDOW = timedelta(minutes=15)
ALIGNMENT_REPLAY_VERSION = "SoccerwayAlignmentReplayV1"
INDEPENDENT_FINAL_VERSION = "SoccerwayIndependentFinalV1"
CONFLICTING_SCHEDULE = "CONFLICTING_SCHEDULE_EVIDENCE"
MIN_TEAM_FIXTURES = 3
MIN_COMPETITION_FIXTURES = 5
MAX_CONFLICT_SHARE = 0.2
# Held natives bound through existing trusted crosswalks only (no inference).
TRUSTED_CROSSWALK = "TRUSTED_CROSSWALK"
TRUSTED_CROSSWALK_RULE = "trusted_crosswalk_fixture_identity_v1"
# Each provider sync spends at most this on reassessment, before any request.
TRUSTED_REPAIR_LIMIT = 25
TRUSTED_REPAIR_BUDGET = timedelta(seconds=60)
_WOMEN = re.compile(r"\b(w|women|womens|ladies|feminin[oa]?|femenin[oa]?|frauen|damen|dames)\b")
_YOUTH = re.compile(r"\bu ?(1[3-9]|2[0-3])\b|\b(youth|juniors?|juvenil)\b")
_RESERVE = re.compile(r"\b(b|c|ii|iii|reserves?|jong)\b")


@dataclass(frozen=True, slots=True)
class Observed:
    """The newest retained provider observation of one native match."""

    match: str
    home: str
    home_name: str
    away: str
    away_name: str
    kickoff: datetime


@dataclass(frozen=True, slots=True)
class Canonical:
    fixture_id: UUID
    competition_id: UUID
    home: UUID
    home_names: frozenset[str]
    away: UUID
    away_names: frozenset[str]
    kickoff: datetime


@dataclass(slots=True)
class Alignment:
    competition_id: UUID | None
    teams: dict[str, UUID] = field(default_factory=dict)
    fixtures: list[tuple[Observed, Canonical]] = field(default_factory=list)
    reason: str = "NO_CANDIDATE_COMPETITION"
    evidence: dict[str, Any] = field(default_factory=dict)


def category(name: str) -> frozenset[str]:
    """Women's, youth and reserve markers a team name carries."""
    text = re.sub(r"[^a-z0-9]+", " ", name.casefold())
    return frozenset(
        marker
        for marker, pattern in (("women", _WOMEN), ("youth", _YOUTH), ("reserve", _RESERVE))
        if pattern.search(text)
    )


def align(
    observed: Sequence[Observed],
    canonical: Sequence[Canonical],
    trusted: Mapping[str, UUID],
    *,
    names: Mapping[UUID, str],
) -> Alignment:
    """Align one provider competition's matches with verified canonical fixtures.

    ``trusted`` holds provider teams already admitted to a canonical team; such a
    team can only align with that team. ``names`` gives each canonical team's
    display name for the category check.
    """
    by_competition: dict[UUID, list[tuple[Observed, Canonical]]] = defaultdict(list)
    for row, fixture in _seeds(observed, canonical, trusted):
        by_competition[fixture.competition_id].append((row, fixture))
    results = [
        _align_competition(competition, pairs, trusted, names)
        for competition, pairs in sorted(by_competition.items(), key=lambda item: str(item[0]))
    ]
    qualified = [result for result in results if result.reason == "ALIGNED"]
    if len(qualified) == 1:
        return qualified[0]
    if qualified:
        return Alignment(
            None,
            reason="AMBIGUOUS_COMPETITION",
            evidence={"competitions": sorted(str(r.competition_id) for r in qualified)},
        )
    best = max(results, key=lambda r: len(r.fixtures), default=None)
    return best if best is not None else Alignment(None)


def _seeds(
    observed: Sequence[Observed],
    canonical: Sequence[Canonical],
    trusted: Mapping[str, UUID],
    *,
    window: timedelta = PAIR_WINDOW,
) -> list[tuple[Observed, Canonical]]:
    """Pairs at the same kickoff whose home or away side is named alike (or admitted)."""
    by_minute: dict[int, list[Canonical]] = defaultdict(list)
    for fixture in canonical:
        by_minute[int(fixture.kickoff.timestamp()) // 60].append(fixture)
    minutes = int(window.total_seconds()) // 60

    def named(provider: str, name: str, team: UUID, aliases: frozenset[str]) -> bool:
        if provider in trusted:
            return trusted[provider] == team
        return normalize_team_name(name) in aliases

    seeds = []
    for row in observed:
        minute = int(row.kickoff.timestamp()) // 60
        for offset in range(-minutes, minutes + 1):
            for fixture in by_minute.get(minute + offset, []):
                if named(row.home, row.home_name, fixture.home, fixture.home_names) or named(
                    row.away, row.away_name, fixture.away, fixture.away_names
                ):
                    seeds.append((row, fixture))
    return seeds


def _unique_fixture_pairs(
    matched: Sequence[tuple[Observed, Canonical]],
) -> list[tuple[Observed, Canonical]]:
    rows_seen = Counter(row.match for row, _ in matched)
    fixtures_seen = Counter(fixture.fixture_id for _, fixture in matched)
    return [
        (row, fixture)
        for row, fixture in matched
        if rows_seen[row.match] == 1 and fixtures_seen[fixture.fixture_id] == 1
    ]


def _trusted_fixture_pairs(
    observed: Sequence[Observed],
    canonical: Sequence[Canonical],
    trusted: Mapping[str, UUID],
    competition: UUID,
    window: timedelta,
) -> list[tuple[Observed, Canonical]]:
    """Prove fixture identity with existing crosswalks, without re-inferring entities."""
    fixtures = [fixture for fixture in canonical if fixture.competition_id == competition]
    return _unique_fixture_pairs(
        [
            (row, fixture)
            for row, fixture in _seeds(observed, fixtures, trusted, window=window)
            if (trusted.get(row.home), trusted.get(row.away)) == (fixture.home, fixture.away)
            and abs(row.kickoff - fixture.kickoff) <= window
        ]
    )


def _align_competition(
    competition: UUID,
    pairs: Sequence[tuple[Observed, Canonical]],
    trusted: Mapping[str, UUID],
    names: Mapping[UUID, str],
) -> Alignment:
    votes: dict[str, Counter[UUID]] = defaultdict(Counter)
    claims: dict[UUID, set[str]] = defaultdict(set)
    provider_names: dict[str, str] = {}
    for row, fixture in pairs:
        for provider, name, team in (
            (row.home, row.home_name, fixture.home),
            (row.away, row.away_name, fixture.away),
        ):
            votes[provider][team] += 1
            claims[team].add(provider)
            provider_names[provider] = name
    teams = {
        provider: next(iter(counter))
        for provider, counter in votes.items()
        if len(counter) == 1
        and next(iter(counter.values())) >= MIN_TEAM_FIXTURES
        and claims[next(iter(counter))] == {provider}
        and trusted.get(provider, next(iter(counter))) == next(iter(counter))
        and category(provider_names[provider]) == category(names.get(next(iter(counter)), ""))
    }
    # A kickoff where an accepted team meets anyone other than the accepted opponent
    # (or with the sides reversed) contradicts the alignment; both teams drop out.
    contradicted: set[str] = set()
    for row, fixture in pairs:
        home, away = teams.get(row.home), teams.get(row.away)
        if (
            home is not None
            and away is not None
            and (home, away) != (fixture.home, fixture.away)
            and {home, away} & {fixture.home, fixture.away}
        ):
            contradicted |= {row.home, row.away}
    for provider in contradicted:
        teams.pop(provider, None)
    matched = [
        (row, fixture)
        for row, fixture in pairs
        if (teams.get(row.home), teams.get(row.away)) == (fixture.home, fixture.away)
    ]
    # A match or fixture paired more than once (a duplicate on either side) is
    # never aligned; it stays for the existing identity review.
    aligned = _unique_fixture_pairs(matched)
    # A provider team whose fixtures align with several canonical teams that no
    # other provider team claims exposes canonical duplicates (an unmerged team),
    # not a contradiction: it is never mapped and is not held against the others.
    split = {
        provider
        for provider, counter in votes.items()
        if len(counter) > 1
        and all(claims[team] == {provider} for team in counter)
        and len({category(names.get(team, "")) for team in counter}) == 1
    }
    # Evidence against the alignment: a team voting for several canonical teams,
    # a canonical team claimed by several provider teams, a contradicted kickoff,
    # a disagreeing earlier admission or a women's/youth/reserve mismatch. A team
    # with too few fixtures is merely unproven and stays neutral.
    conflicted = contradicted | {
        provider
        for provider, counter in votes.items()
        if provider not in split
        and (
            len(counter) > 1
            or any(claims[team] != {provider} for team in counter)
            or trusted.get(provider, next(iter(counter))) != next(iter(counter))
            or category(provider_names[provider]) != category(names.get(next(iter(counter)), ""))
        )
    }
    touched = {row.match for row, _ in pairs}
    conflicts = {row.match for row, _ in pairs if {row.home, row.away} & conflicted}
    conflict_share = len(conflicts) / len(touched) if touched else 1.0
    evidence = {
        "rule": SCHEDULE_CORROBORATION,
        "canonical_competition_id": str(competition),
        "aligned_fixtures": len(aligned),
        "provider_fixtures_touching_competition": len(touched),
        "conflicting_fixtures": len(conflicts),
        "conflict_share": round(conflict_share, 4),
        "accepted_teams": len(teams),
        "duplicate_pairs": len(matched) - len(aligned),
        "canonical_duplicate_teams": sorted(split),
        "conflicting_teams": sorted(conflicted),
        "min_team_fixtures": MIN_TEAM_FIXTURES,
        "min_competition_fixtures": MIN_COMPETITION_FIXTURES,
        "max_conflict_share": MAX_CONFLICT_SHARE,
        "pair_window_seconds": int(PAIR_WINDOW.total_seconds()),
    }
    if len(aligned) < MIN_COMPETITION_FIXTURES:
        reason = "TOO_FEW_ALIGNED_FIXTURES"
    elif conflict_share > MAX_CONFLICT_SHARE:
        reason = CONFLICTING_SCHEDULE
    else:
        reason = "ALIGNED"
    return Alignment(
        competition if reason == "ALIGNED" else None,
        teams if reason == "ALIGNED" else {},
        sorted(aligned, key=lambda pair: (pair[0].kickoff, pair[0].match)),
        reason,
        evidence,
    )


def rescheduled(
    observed: Sequence[Observed],
    finals: set[str],
    canonical: Sequence[tuple[Canonical, bool]],
    teams: Mapping[str, UUID],
    aligned: set[str],
) -> list[tuple[Observed, Canonical]]:
    """Admitted teams' finals played on another date than MatchForge's fixture.

    ``canonical`` holds the admitted competition's verified fixtures with whether
    each is finished. A provider final moves an unfinished fixture's kickoff only
    when, within ``REVISED_KICKOFF_WINDOW``, the ordered pair is unique on both
    sides and MatchForge has no finished copy of it.
    """
    moves: list[tuple[Observed, Canonical]] = []
    for row in observed:
        home, away = teams.get(row.home), teams.get(row.away)
        if row.match in aligned or row.match not in finals or home is None or away is None:
            continue
        near = [
            (fixture, finished)
            for fixture, finished in canonical
            if (fixture.home, fixture.away) == (home, away)
            and abs(fixture.kickoff - row.kickoff) <= REVISED_KICKOFF_WINDOW
        ]
        if len(near) != 1 or near[0][1] or abs(near[0][0].kickoff - row.kickoff) <= PAIR_WINDOW:
            continue
        fixture = near[0][0]
        twins = [
            other
            for other in observed
            if (other.home, other.away) == (row.home, row.away)
            and abs(other.kickoff - fixture.kickoff) <= REVISED_KICKOFF_WINDOW
        ]
        if twins == [row]:
            moves.append((row, fixture))
    return moves


# ------------------------------------------------------------------------ database


def corroborate_competition(
    sync: OperationalProviderSync,
    provider_competition_id: str,
    counts: SyncCounts,
    *,
    bounds: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    """Align one provider competition and admit what the alignment proves."""
    connection = sync.connection
    observed, rows = _observed(sync, provider_competition_id)
    if not observed:
        return {"reason": "NO_RETAINED_OBSERVATIONS", "applied": 0}
    window = sync.kickoff_tolerance
    canonical = _canonical(sync, observed, max(PAIR_WINDOW, window))
    trusted = _trusted_teams(sync, observed)
    names = dict(
        connection.execute(
            "SELECT team_id,name FROM football.product_teams WHERE team_id=ANY(%s)",
            (sorted({t for c in canonical for t in (c.home, c.away)}),),
        ).fetchall()
    )
    connection.commit()
    alignment = align(observed, canonical, trusted, names=names)
    mapped = _trusted_competitions(sync, provider_competition_id)
    if alignment.competition_id is not None and any(
        item != alignment.competition_id for item in mapped
    ):
        return {"reason": "COMPETITION_ALREADY_MAPPED_ELSEWHERE", "applied": 0}
    alignment = _include_trusted_fixtures(alignment, observed, canonical, trusted, mapped, window)
    if sync.provider_code == "soccerway" and alignment.reason == CONFLICTING_SCHEDULE:
        alignment = _independent_final_candidates(
            alignment, observed, canonical, trusted, mapped, window
        )
    if alignment.competition_id is None:
        return {"reason": alignment.reason, "applied": 0, **alignment.evidence}
    return _apply_alignment(sync, observed, rows, alignment, trusted, counts, bounds=bounds)


def corroborate_trusted(
    sync: OperationalProviderSync, provider_competition_id: str, counts: SyncCounts
) -> dict[str, Any]:
    """Bind held retained matches whose competition and both teams are already trusted.

    Nothing is inferred: no team, competition or kickoff move is admitted. A match
    binds only when exactly one trusted competition mapping names its competition,
    both teams' trusted mappings give the canonical fixture's ordered teams, the
    kickoff lies within the sync's tolerance, and the pairing is unique on both
    sides. Natives already bound, or with an open contradiction, are left alone;
    ``_apply`` refuses a fixture another native of this provider already holds.
    """
    mapped = _trusted_competitions(sync, provider_competition_id)
    if len(mapped) != 1:
        return {"reason": "NO_TRUSTED_COMPETITION", "applied": 0}
    observed, rows = _observed(sync, provider_competition_id)
    held = {
        item[0]
        for item in sync.connection.execute(
            """SELECT s.provider_match_id FROM football.native_identity_states s
               WHERE s.provider_code=%s AND s.provider_match_id=ANY(%s)
                 AND s.state='REVIEW_REQUIRED'
                 AND NOT EXISTS (
                     SELECT 1 FROM football.match_provider_mappings m
                     JOIN football.providers p ON p.id=m.provider_id AND p.code=s.provider_code
                     WHERE m.provider_match_id=s.provider_match_id AND m.valid_to IS NULL)""",
            (sync.provider_code, [row.match for row in observed]),
        ).fetchall()
    }
    sync.connection.commit()
    competition = next(iter(mapped))
    evidence: dict[str, Any] = {
        "rule": TRUSTED_CROSSWALK_RULE,
        "canonical_competition_id": str(competition),
        "held_natives": len(held),
        "kickoff_window_seconds": int(sync.kickoff_tolerance.total_seconds()),
    }
    if not held:
        return {"reason": TRUSTED_CROSSWALK, "applied": 0, **evidence}
    observed = [row for row in observed if row.match in held]
    window = sync.kickoff_tolerance
    canonical = _canonical(sync, observed, max(PAIR_WINDOW, window))
    trusted = _trusted_teams(sync, observed)
    pairs = _trusted_fixture_pairs(observed, canonical, trusted, competition, window)
    evidence["trusted_crosswalk_fixtures"] = len(pairs)
    alignment = Alignment(competition, {}, pairs, TRUSTED_CROSSWALK, evidence)
    return _apply_alignment(sync, observed, rows, alignment, trusted, counts, bounds=None)


def repair_trusted_mappings(
    sync: OperationalProviderSync,
    counts: SyncCounts,
    *,
    limit: int = TRUSTED_REPAIR_LIMIT,
    budget: timedelta = TRUSTED_REPAIR_BUDGET,
) -> dict[str, Any]:
    """Reassess held natives of competitions whose identity evidence may have changed.

    Reads only retained observations and requests nothing, so it runs even while
    the provider refuses access. A competition is due when never checked, when it
    received a newer observation, when an identity change (an admission for this
    provider, a team merge, a competition redirect) was decided after its last
    check, or after ``ALIGNMENT_RETRY``.
    Least recently checked come first; the pass stops at ``limit`` or ``budget``.
    """
    started = datetime.now(UTC)
    rows = sync.connection.execute(
        """WITH provider AS (SELECT id FROM football.providers WHERE code=%(provider)s),
           held AS (
               SELECT o.provider_competition_id,max(o.observed_at) AS latest,count(*) AS n
               FROM football.native_identity_states s
               JOIN LATERAL (
                   SELECT o.provider_competition_id,o.observed_at
                   FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code=s.provider_code
                     AND o.provider_match_id=s.provider_match_id
                   ORDER BY o.observed_at DESC LIMIT 1) o ON true
               WHERE s.provider_code=%(provider)s AND s.state='REVIEW_REQUIRED'
               GROUP BY 1
           ), trusted AS (
               SELECT m.provider_competition_id FROM football.competition_provider_mappings m
               JOIN provider p ON p.id=m.provider_id
               WHERE m.valid_to IS NULL AND m.provider_competition_scope=''
                 AND m.mapping_confidence=1
                 AND football.product_mapping_trusted('competition',m.id,m.competition_id)
               GROUP BY 1 HAVING count(DISTINCT m.competition_id)=1
           ), admitted AS (
               -- Any identity change can create a trusted pairing: this provider's
               -- admissions, a team merge, or a competition redirect or its reversal.
               SELECT greatest(
                   (SELECT max(decided_at) FROM football.product_identity_admissions
                    WHERE provider_code=%(provider)s),
                   (SELECT max(decided_at) FROM football.product_team_merge_decisions),
                   (SELECT max(greatest(decided_at,reversed_at))
                    FROM football.competition_identity_redirects)) AS at
           )
           SELECT h.provider_competition_id,count(*) OVER ()
           FROM held h JOIN trusted t USING (provider_competition_id)
           LEFT JOIN football.product_provider_competition_alignments a
             ON a.provider_code=%(provider)s AND a.provider_competition_id=h.provider_competition_id
           WHERE a.checked_at IS NULL OR h.latest>a.checked_at
              OR (SELECT at FROM admitted)>a.checked_at
              OR a.checked_at+%(retry)s<=statement_timestamp()
           ORDER BY a.checked_at NULLS FIRST,h.n DESC,h.provider_competition_id
           LIMIT %(limit)s""",
        {"provider": sync.provider_code, "limit": limit, "retry": ALIGNMENT_RETRY},
    ).fetchall()
    sync.connection.commit()
    outcomes: Counter[str] = Counter()
    checked = applied = refused = 0
    for competition, _ in rows:
        if datetime.now(UTC) - started >= budget:
            break
        checkpoint = sync.connection.execute("SELECT clock_timestamp()").fetchone()
        assert checkpoint is not None
        outcome = corroborate_trusted(sync, competition, counts)
        if outcome["reason"] == TRUSTED_CROSSWALK:
            record_alignment(sync, competition, outcome, checkpoint[0])
        checked += 1
        applied += int(outcome.get("applied") or 0)
        refused += int(outcome.get("refused") or 0)
        outcomes[str(outcome.get("reason"))] += 1
    return {
        "checked": checked,
        "applied": applied,
        "refused": refused,
        "due_after_pass": (rows[0][1] if rows else 0) - checked,
        "outcomes": dict(sorted(outcomes.items())),
    }


def _trusted_teams(sync: OperationalProviderSync, observed: Sequence[Observed]) -> dict[str, UUID]:
    rows = sync.connection.execute(
        """SELECT m.provider_team_id,m.effective_team_id
           FROM football.product_effective_team_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
           WHERE m.valid_to IS NULL AND m.mapping_confidence=1
             AND m.provider_team_id=ANY(%s)
             AND football.product_mapping_trusted('team',m.id,m.effective_team_id)""",
        (sync.provider_code, sorted({t for o in observed for t in (o.home, o.away) if t})),
    ).fetchall()
    return dict(rows)


def _trusted_competitions(sync: OperationalProviderSync, native: str) -> set[UUID]:
    rows = sync.connection.execute(
        """SELECT m.competition_id FROM football.competition_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
           WHERE m.provider_competition_id=%s AND m.valid_to IS NULL
             AND m.provider_competition_scope='' AND m.mapping_confidence=1
             AND football.product_mapping_trusted('competition',m.id,m.competition_id)""",
        (sync.provider_code, native),
    ).fetchall()
    sync.connection.commit()
    return {item[0] for item in rows}


def _include_trusted_fixtures(
    alignment: Alignment,
    observed: Sequence[Observed],
    canonical: Sequence[Canonical],
    teams: Mapping[str, UUID],
    competitions: set[UUID],
    window: timedelta,
) -> Alignment:
    if len(competitions) != 1 or alignment.reason in _CONFLICTING_REASONS:
        return alignment
    competition = next(iter(competitions))
    trusted = _trusted_fixture_pairs(observed, canonical, teams, competition, window)
    if not trusted:
        return alignment
    fixtures = _unique_fixture_pairs(list(dict.fromkeys([*alignment.fixtures, *trusted])))
    return Alignment(
        competition,
        alignment.teams,
        fixtures,
        "ALIGNED",
        {**alignment.evidence, "trusted_crosswalk_fixtures": len(trusted)},
    )


def _independent_final_candidates(
    alignment: Alignment,
    observed: Sequence[Observed],
    canonical: Sequence[Canonical],
    teams: Mapping[str, UUID],
    competitions: set[UUID],
    window: timedelta,
) -> Alignment:
    """Keep the competition conflict open and consider only its undisputed fixtures."""
    if len(competitions) != 1:
        return alignment
    competition = next(iter(competitions))
    conflicted = alignment.evidence.get("conflicting_teams")
    duplicated = alignment.evidence.get("canonical_duplicate_teams")
    if (
        str(competition) != alignment.evidence.get("canonical_competition_id")
        or not isinstance(conflicted, list)
        or not isinstance(duplicated, list)
    ):
        return alignment
    disputed = set(conflicted) | set(duplicated)
    pairs = [
        (row, fixture)
        for row, fixture in _trusted_fixture_pairs(observed, canonical, teams, competition, window)
        if row.kickoff == fixture.kickoff and {row.home, row.away}.isdisjoint(disputed)
    ]
    return replace(alignment, competition_id=competition, teams={}, fixtures=pairs)


def _apply_alignment(
    sync: OperationalProviderSync,
    observed: Sequence[Observed],
    rows: Mapping[str, tuple[PitchApiFixture, UUID]],
    alignment: Alignment,
    trusted: Mapping[str, UUID],
    counts: SyncCounts,
    *,
    bounds: tuple[datetime, datetime] | None,
) -> dict[str, Any]:
    connection = sync.connection
    applied = refused = 0
    for observation, fixture in alignment.fixtures:
        row, snapshot = rows[observation.match]
        if bounds is not None and not _in_scope(row.kickoff_at, fixture.kickoff, bounds):
            continue
        try:
            with connection.transaction():
                if _apply(sync, row, snapshot, fixture, alignment, counts, bounds=bounds):
                    applied += 1
        except (Error, ValueError) as error:
            refused += 1
            reason = "CORROBORATION_REFUSED: " + (str(error).splitlines() or [""])[0][:200]
            counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1
            if sync.provider_code == "soccerway" and IDENTITY_CONFLICT in str(error):
                with connection.transaction():
                    record_discovery(
                        connection,
                        datetime.now(UTC),
                        [
                            (
                                fixture.fixture_id,
                                fixture.kickoff,
                                "CANONICAL_HISTORY_COLLISION",
                                [row.provider_match_id],
                            )
                        ],
                        snapshot,
                        ALIGNMENT_RETRY,
                    )

    connection.commit()
    moved = 0
    if alignment.reason == "ALIGNED":
        moved = _move_rescheduled(sync, observed, rows, alignment, trusted, counts, bounds=bounds)
    return {
        "reason": alignment.reason,
        "competition_id": str(alignment.competition_id),
        "applied": applied,
        "refused": refused,
        "rescheduled": moved,
        **alignment.evidence,
    }


def _in_scope(observed: datetime, canonical: datetime, bounds: tuple[datetime, datetime]) -> bool:
    first, last = bounds
    return first <= observed <= last and first <= canonical <= last


def _move_rescheduled(
    sync: OperationalProviderSync,
    observed: Sequence[Observed],
    rows: Mapping[str, tuple[PitchApiFixture, UUID]],
    alignment: Alignment,
    trusted: Mapping[str, UUID],
    counts: SyncCounts,
    *,
    bounds: tuple[datetime, datetime] | None = None,
) -> int:
    """Move and settle unfinished fixtures the provider shows played on another date."""
    assert alignment.competition_id is not None
    connection = sync.connection
    finals = {match for match, (row, _) in rows.items() if row.status == "FINISHED"}
    if not finals:
        return 0
    span = [row.kickoff for row in observed if row.match in finals]
    records = connection.execute(
        """SELECT f.fixture_id,f.home_team_id,f.away_team_id,f.kickoff_at,f.status='FINISHED'
           FROM football.product_fixtures f
           WHERE f.competition_id=%s AND f.identity_status='VERIFIED'
             AND f.kickoff_at BETWEEN %s AND %s""",
        (
            alignment.competition_id,
            min(span) - REVISED_KICKOFF_WINDOW,
            max(span) + REVISED_KICKOFF_WINDOW,
        ),
    ).fetchall()
    connection.commit()
    canonical = [
        (
            Canonical(r[0], alignment.competition_id, r[1], frozenset(), r[2], frozenset(), r[3]),
            r[4],
        )
        for r in records
    ]
    teams = {**trusted, **alignment.teams}
    aligned = {row.match for row, _ in alignment.fixtures}
    moved = 0
    for observation, fixture in rescheduled(observed, finals, canonical, teams, aligned):
        row, snapshot = rows[observation.match]
        if bounds is not None and not _in_scope(row.kickoff_at, fixture.kickoff, bounds):
            continue
        try:
            with connection.transaction():
                acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
                if conflicts_with_official_kickoff(connection, fixture.fixture_id, row.kickoff_at):
                    raise ValueError(
                        "provider schedule conflicts with the accepted official kickoff"
                    )
                changed = connection.execute(
                    """UPDATE football.product_fixtures SET kickoff_at=%s,updated_at=%s
                       WHERE fixture_id=%s AND kickoff_at=%s AND status<>'FINISHED'""",
                    (row.kickoff_at, row.observed_at, fixture.fixture_id, fixture.kickoff),
                ).rowcount
                if changed != 1:
                    raise ValueError("fixture schedule or result changed")
                sync._record_mapping_decision(
                    row,
                    snapshot,
                    fixture.fixture_id,
                    "AUTO_ACCEPTED",
                    SCHEDULE_REVISION,
                    {
                        "rule": SCHEDULE_CORROBORATION,
                        "prior_kickoff_at": fixture.kickoff.isoformat(),
                        "kickoff_at": row.kickoff_at.isoformat(),
                        "round_name": None,
                    },
                )
                _apply(
                    sync,
                    row,
                    snapshot,
                    replace(fixture, kickoff=row.kickoff_at),
                    alignment,
                    counts,
                    bounds=bounds,
                )
                moved += 1
        except (Error, ValueError) as error:
            reason = "RESCHEDULE_REFUSED: " + (str(error).splitlines() or [""])[0][:200]
            counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1
    connection.commit()
    return moved


def _independently_verified_final(
    sync: OperationalProviderSync, row: PitchApiFixture, fixture: Canonical
) -> UUID | None:
    """Prove the exact existing final under the identity lock before adding a binding."""
    if row.status != "FINISHED" or row.result_score_basis != "REGULATION_90":
        return None
    proof = sync.connection.execute(
        """SELECT h.source_snapshot_id
           FROM football.product_eligible_fixture_history_at(
                statement_timestamp(),ARRAY[%(fixture)s]::uuid[]) h
           JOIN football.source_snapshots s ON s.id=h.source_snapshot_id AND s.status='validated'
           JOIN football.providers p ON p.id=s.provider_id AND p.code=h.source_provider_code
           JOIN football.product_fixtures f ON f.fixture_id=h.fixture_id
           WHERE h.source_provider_code<>ALL(%(same_feed)s)
             AND h.source_kickoff_precision='EXACT'
             AND (h.competition_id,h.home_team_id,h.away_team_id,h.kickoff_at,
                  h.home_goals,h.away_goals) =
                 (%(competition)s,%(home)s,%(away)s,%(kickoff)s,%(goals_home)s,%(goals_away)s)
             AND f.identity_status='VERIFIED' AND f.status='FINISHED'
             AND (f.competition_id,f.home_team_id,f.away_team_id,f.kickoff_at,
                  f.home_score,f.away_score) =
                 (h.competition_id,h.home_team_id,h.away_team_id,h.kickoff_at,h.home_goals,h.away_goals)
             AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                             WHERE r.member_fixture_id=f.fixture_id AND r.active
                               AND (r.representative_fixture_id<>r.member_fixture_id
                                    OR r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')))
             AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
                             WHERE q.fixture_id=f.fixture_id AND q.released_at IS NULL)
             AND NOT EXISTS (SELECT 1 FROM football.product_source_result_conflicts q
                             WHERE q.canonical_match_id=f.fixture_id)""",
        {
            "fixture": fixture.fixture_id,
            "same_feed": sorted(SAME_FEED),
            "competition": fixture.competition_id,
            "home": fixture.home,
            "away": fixture.away,
            "kickoff": row.kickoff_at,
            "goals_home": row.home_score,
            "goals_away": row.away_score,
        },
    ).fetchone()
    return proof[0] if proof is not None else None


def _apply(
    sync: OperationalProviderSync,
    row: PitchApiFixture,
    snapshot: UUID,
    fixture: Canonical,
    alignment: Alignment,
    counts: SyncCounts,
    *,
    bounds: tuple[datetime, datetime] | None = None,
) -> bool:
    """Record one aligned fixture's crosswalk and process its observation."""
    connection = sync.connection
    acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
    if bounds is not None:
        locked = connection.execute(
            """SELECT 1 FROM football.product_fixtures
               WHERE fixture_id=%s AND kickoff_at BETWEEN %s AND %s FOR UPDATE""",
            (fixture.fixture_id, *bounds),
        ).fetchone()
        if locked is None:
            raise ValueError("canonical fixture left the Soccerway date range")
    current = connection.execute(
        """SELECT m.match_id,m.provider_match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
           WHERE m.valid_to IS NULL AND (m.provider_match_id=%s OR m.match_id=%s)""",
        (sync.provider_code, row.provider_match_id, fixture.fixture_id),
    ).fetchall()
    if current and current != [(fixture.fixture_id, row.provider_match_id)]:
        raise ValueError("provider match or canonical fixture already has a different binding")
    evidence = alignment.evidence
    if alignment.reason == CONFLICTING_SCHEDULE:
        if current:
            return False
        proof = _independently_verified_final(sync, row, fixture)
        if proof is None:
            return False
        evidence = {**evidence, "independent_final_snapshot_id": str(proof)}
    if not current:
        sync._persist_deterministic_mapping(
            row,
            snapshot,
            (fixture.fixture_id, fixture.competition_id, fixture.home, fixture.away),
            mapping_method="explicit_crosswalk",
            preserve_observations=bounds is not None,
        )
        sync._record_mapping_decision(
            row,
            snapshot,
            fixture.fixture_id,
            "AUTO_ACCEPTED",
            "schedule-corroborated cross-provider identity",
            {
                **evidence,
                "reviewed_fixture_id": str(fixture.fixture_id),
                "kickoff_difference_seconds": int(
                    abs((row.kickoff_at - fixture.kickoff).total_seconds())
                ),
            },
        )
        admit_provider_mappings(connection, sync.data_root, sync.provider_code, snapshot)
    if bounds is not None:
        sync._store_observation(row, snapshot, fixture.fixture_id)
    if alignment.reason == CONFLICTING_SCHEDULE:
        # A proved final already has qualified history. Publish only the binding.
        return True
    updated = sync._update_canonical_fixture(row, fixture.fixture_id, snapshot)
    history = sync._insert_qualified_history(row, fixture.fixture_id, snapshot)
    counts.updated += updated
    counts.history_inserted += history
    return not current


def _observed(
    sync: OperationalProviderSync, provider_competition_id: str
) -> tuple[list[Observed], dict[str, tuple[PitchApiFixture, UUID]]]:
    records = sync.connection.execute(
        """SELECT DISTINCT ON (o.provider_match_id)
               o.provider_competition_id,o.provider_competition_name,
               o.provider_home_team_id,o.provider_home_team_name,
               o.provider_away_team_id,o.provider_away_team_name,
               o.kickoff_at,o.canonical_status,o.provider_status,o.home_score,o.away_score,
               o.match_minute,o.added_time,o.period,o.source_updated_at,o.observed_at,
               o.source_snapshot_id,o.result_score_basis,o.provider_match_id
           FROM football.product_provider_fixture_observations o
           JOIN football.source_snapshots s ON s.id=o.source_snapshot_id AND s.status='validated'
           WHERE o.provider_code=%s AND o.provider_competition_id=%s
           ORDER BY o.provider_match_id,o.observed_at DESC,o.observation_id DESC""",
        (sync.provider_code, provider_competition_id),
    ).fetchall()
    sync.connection.commit()
    observed: list[Observed] = []
    rows: dict[str, tuple[PitchApiFixture, UUID]] = {}
    for record in records:
        row = PitchApiFixture(
            provider_match_id=record[18],
            provider_competition_id=record[0],
            provider_home_team_id=record[2],
            provider_away_team_id=record[4],
            home_team_name=record[3],
            away_team_name=record[5],
            kickoff_at=record[6],
            status=record[7],
            provider_status=record[8] or "",
            home_score=record[9],
            away_score=record[10],
            minute=record[11],
            added_time=record[12],
            period=record[13],
            source_updated_at=record[14],
            observed_at=record[15],
            provider_competition_name=record[1],
            result_score_basis=record[17],
        )
        rows[row.provider_match_id] = (row, record[16])
        observed.append(
            Observed(
                row.provider_match_id,
                row.provider_home_team_id,
                row.home_team_name,
                row.provider_away_team_id,
                row.away_team_name,
                row.kickoff_at,
            )
        )
    return observed, rows


def _canonical(
    sync: OperationalProviderSync, observed: Sequence[Observed], window: timedelta
) -> list[Canonical]:
    kickoffs = sorted({row.kickoff for row in observed})
    records = sync.connection.execute(
        """WITH k AS (SELECT unnest(%s::timestamptz[]) AS kickoff)
           SELECT DISTINCT f.fixture_id,f.competition_id,f.home_team_id,f.away_team_id,
                  f.kickoff_at,h.name,a.name,
                  ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
                        WHERE x.team_id=f.home_team_id),
                  ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
                        WHERE x.team_id=f.away_team_id)
           FROM k
           JOIN football.product_fixtures f
             ON f.kickoff_at BETWEEN k.kickoff-%s AND k.kickoff+%s
           JOIN football.product_competitions c ON c.competition_id=f.competition_id
           JOIN football.product_teams h ON h.team_id=f.home_team_id
           JOIN football.product_teams a ON a.team_id=f.away_team_id
           WHERE f.identity_status='VERIFIED' AND c.metadata_status='VERIFIED'
             AND NOT EXISTS (
                 SELECT 1 FROM football.fixture_identity_resolutions r
                 WHERE r.member_fixture_id=f.fixture_id AND r.active
                   AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                        OR r.representative_fixture_id<>f.fixture_id))""",
        (kickoffs, window, window),
    ).fetchall()
    sync.connection.commit()
    return [
        Canonical(
            record[0],
            record[1],
            record[2],
            frozenset({normalize_team_name(record[5]), *record[7]}),
            record[3],
            frozenset({normalize_team_name(record[6]), *record[8]}),
            record[4],
        )
        for record in records
    ]


# Reasons that mean the evidence points at more than one identity, not too little.
_CONFLICTING_REASONS = frozenset(
    {
        CONFLICTING_SCHEDULE,
        "AMBIGUOUS_COMPETITION",
        "COMPETITION_ALREADY_MAPPED_ELSEWHERE",
    }
)


def record_alignment(
    sync: OperationalProviderSync,
    provider_competition_id: str,
    outcome: Mapping[str, Any],
    checked_at: datetime,
) -> None:
    """Record full-competition corroboration from the start of its evidence read.

    ``ALIGNED`` records what corroboration admitted; any other reason is an open
    Resolution Center case naming the best candidate and the evidence counts, so
    an operator sees why it was not admitted. Nothing here admits or maps.
    """
    reason = str(outcome.get("reason") or "")
    if not reason or reason == "NO_RETAINED_OBSERVATIONS":
        return
    status = (
        "ALIGNED"
        if reason in {"ALIGNED", TRUSTED_CROSSWALK}
        else "CONFLICTING"
        if reason in _CONFLICTING_REASONS
        else "UNRESOLVED"
    )
    candidate = outcome.get("competition_id") or outcome.get("canonical_competition_id")
    evidence = {k: v for k, v in outcome.items() if k not in {"reason", "competition_id"}}
    if sync.provider_code == "soccerway":
        evidence["season_calendar_rechecked"] = SEASON_CALENDAR_SUPERSESSION_VERSION
        evidence["alignment_replay_version"] = ALIGNMENT_REPLAY_VERSION
        if reason == CONFLICTING_SCHEDULE:
            evidence["independent_final_rechecked"] = INDEPENDENT_FINAL_VERSION
    sync.connection.execute(
        """INSERT INTO football.product_provider_competition_alignments AS a (
               provider_code,provider_competition_id,provider_competition_name,
               candidate_competition_id,status,reason,evidence,checked_at)
           SELECT %(provider)s,%(competition)s,(
                      SELECT o.provider_competition_name
                      FROM football.product_provider_fixture_observations o
                      WHERE o.provider_code=%(provider)s
                        AND o.provider_competition_id=%(competition)s
                      ORDER BY o.observed_at DESC LIMIT 1),
                  c.competition_id,%(status)s,%(reason)s,%(evidence)s,%(checked_at)s
           FROM (SELECT NULL) seed
           LEFT JOIN football.product_competitions c ON c.competition_id=%(candidate)s::uuid
           ON CONFLICT (provider_code,provider_competition_id) DO UPDATE
           SET provider_competition_name=coalesce(EXCLUDED.provider_competition_name,
                                                  a.provider_competition_name),
               candidate_competition_id=EXCLUDED.candidate_competition_id,
               status=EXCLUDED.status,reason=EXCLUDED.reason,evidence=EXCLUDED.evidence,
               checked_at=EXCLUDED.checked_at
           WHERE a.checked_at<=EXCLUDED.checked_at""",
        {
            "provider": sync.provider_code,
            "competition": provider_competition_id,
            "candidate": candidate,
            "checked_at": checked_at,
            "status": status,
            "reason": reason,
            "evidence": Jsonb(json.loads(json.dumps(evidence, default=str))),
        },
    )
    sync.connection.commit()
