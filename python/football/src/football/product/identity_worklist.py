"""Read-only duplicate worklist for fixtures that still lack a qualified result.

A *twin* is another canonical fixture within two hours of a verified recovery candidate
whose teams are the same canonical teams or carry the same normalized names. Names only
discover twins; they never decide a tier. The tier is decided by identity:

* tier 1: same teams, same competition and exact kickoff, either as canonical fixture
  rows or through the twin's provider IDs whose current mappings are trusted;
* tier 2: same teams and exact kickoff, different competition;
* tier 3: anything else.

The exact kickoff may also be the one the candidate's own provider now reports (a
kickoff revision): a fixture moved by its provider keeps its twin at the new kickoff.
A *provisional* overdue fixture whose verified twin already finished is the same
problem seen from the other side: the case is built for the verified twin, so binding
the provisional fixture's provider match resolves the duplicate that is still served
as an unplayed match.

Every case names the provider match that the Resolution Center would bind with
``RESOLVE_DUPLICATE``; this module never applies it.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.competition_identity import competition_scope
from football.product.domain import normalize_team_name

TWIN_WINDOW_HOURS = 2


@dataclass(frozen=True, slots=True)
class FixtureRow:
    fixture_id: UUID
    competition_id: UUID
    home: UUID
    away: UUID
    home_name: str
    away_name: str
    kickoff_at: datetime
    status: str | None
    home_score: int | None
    away_score: int | None
    identity_status: str
    providers: tuple[str, ...]
    history: bool
    # The kickoff the fixture's own provider mapping now reports, when it differs.
    revised_kickoff: datetime | None = None

    def score(self) -> str | None:
        if self.home_score is None or self.away_score is None:
            return None
        return f"{self.home_score}-{self.away_score}"


@dataclass(frozen=True, slots=True)
class ProviderMatch:
    provider_code: str
    provider_match_id: str
    canonical_fixture_id: UUID
    provider_competition_id: str
    home: str
    away: str
    kickoff_at: datetime
    source_snapshot_id: UUID
    status: str | None
    home_score: int | None
    away_score: int | None
    provider_competition_name: str | None = None


@dataclass(frozen=True, slots=True)
class TrustedIdentities:
    """Current trusted provider mappings: (provider, provider ID) -> canonical UUID."""

    teams: Mapping[tuple[str, str], UUID]
    competitions: Mapping[tuple[str, str], UUID]
    scoped_competitions: Mapping[tuple[str, str], Mapping[str, UUID]] = field(default_factory=dict)


def names_match(candidate: FixtureRow, twin: FixtureRow) -> bool:
    return all(
        left_id == right_id or normalize_team_name(left) == normalize_team_name(right)
        for left_id, right_id, left, right in (
            (candidate.home, twin.home, candidate.home_name, twin.home_name),
            (candidate.away, twin.away, candidate.away_name, twin.away_name),
        )
    )


def mapped_identity(
    candidate: FixtureRow, match: ProviderMatch, trusted: TrustedIdentities
) -> tuple[bool, bool, str | None]:
    """Whether the twin's provider IDs resolve, through trusted mappings, to the candidate."""
    code = match.provider_code
    teams = (
        trusted.teams.get((code, match.home)) == candidate.home
        and trusted.teams.get((code, match.away)) == candidate.away
    )
    key = code, match.provider_competition_id
    scopes = trusted.scoped_competitions.get(key)
    if scopes is None:
        return teams, trusted.competitions.get(key) == candidate.competition_id, None
    target = scopes.get(competition_scope(match.provider_competition_name))
    if target is None:
        return teams, False, "UNVERIFIED_COMPETITION_SCOPE"
    if target != candidate.competition_id:
        return teams, False, "TRUSTED_COMPETITION_SCOPE_CONFLICT"
    return teams, True, None


def tier_of(same_teams: bool, same_competition: bool, same_kickoff: bool) -> int:
    if same_teams and same_kickoff:
        return 1 if same_competition else 2
    return 3


def build_case(
    candidate: FixtureRow,
    reason: str,
    twin: FixtureRow,
    matches: Iterable[ProviderMatch],
    trusted: TrustedIdentities,
) -> dict[str, Any]:
    fixture_teams = (candidate.home, candidate.away) == (twin.home, twin.away)
    fixture_competition = candidate.competition_id == twin.competition_id
    revised = candidate.revised_kickoff == twin.kickoff_at
    same_kickoff = candidate.kickoff_at == twin.kickoff_at or revised
    fixture_tier = tier_of(fixture_teams, fixture_competition, same_kickoff)
    best: tuple[int, ProviderMatch | None, bool, bool] = (4, None, False, False)
    scope_blockers = set()
    for item in matches:
        teams, competition, blocker = mapped_identity(candidate, item, trusted)
        if blocker is not None:
            scope_blockers.add(blocker)
        tier = tier_of(
            fixture_teams or teams,
            fixture_competition or competition,
            same_kickoff and item.kickoff_at in (candidate.kickoff_at, candidate.revised_kickoff),
        )
        if tier < best[0]:
            best = (tier, item, teams, competition)
    _, match, mapped_teams, mapped_competition = best
    tier = 3 if scope_blockers else min(fixture_tier, best[0])
    twin_score = twin.score()
    if match is not None and match.home_score is not None and match.away_score is not None:
        twin_score = f"{match.home_score}-{match.away_score}"
    return {
        "candidate": str(candidate.fixture_id),
        "reason": reason,
        "case_key": f"fixture_record:{twin.fixture_id}",
        "twin": str(twin.fixture_id),
        "twin_identity": twin.identity_status,
        "twin_providers": ",".join(twin.providers),
        "same_teams": fixture_teams,
        "same_teams_mapped": mapped_teams,
        "same_competition": fixture_competition,
        "same_competition_mapped": mapped_competition,
        "competition_scope_blocker": min(scope_blockers, default=None),
        "same_kickoff": same_kickoff,
        "kickoff_revised": revised,
        "kickoff_delta_minutes": int(
            (twin.kickoff_at - candidate.kickoff_at).total_seconds() // 60
        ),
        "score": candidate.score(),
        "twin_score": twin_score,
        "score_agrees": None
        if candidate.score() is None or twin_score is None
        else candidate.score() == twin_score,
        "twin_history": twin.history,
        "tier": tier,
        "tier_fixture_rows": tier_of(fixture_teams, fixture_competition, same_kickoff),
        "provider_case": _provider_case(match),
    }


def _provider_case(match: ProviderMatch | None) -> dict[str, str] | None:
    if match is None:
        return None
    return {
        "case_key": f"fixture:{match.provider_code}:{match.provider_match_id}",
        "provider_code": match.provider_code,
        "provider_match_id": match.provider_match_id,
        "provider_competition_id": match.provider_competition_id,
        "provider_home_team_id": match.home,
        "provider_away_team_id": match.away,
        "source_snapshot_id": str(match.source_snapshot_id),
    }


def build_worklist(
    candidates: Mapping[UUID, str],
    fixtures: Mapping[UUID, FixtureRow],
    matches: Mapping[UUID, list[ProviderMatch]],
    trusted: TrustedIdentities,
) -> list[dict[str, Any]]:
    by_hour: dict[datetime, list[FixtureRow]] = defaultdict(list)
    for row in fixtures.values():
        by_hour[row.kickoff_at.replace(minute=0, second=0, microsecond=0)].append(row)
    cases = []
    for key, reason in candidates.items():
        candidate = fixtures[key]
        for twin in _near(candidate, by_hour):
            if twin.fixture_id == key or not names_match(candidate, twin):
                continue
            if candidate.identity_status == "VERIFIED":
                cases.append(
                    build_case(candidate, reason, twin, matches.get(twin.fixture_id, []), trusted)
                )
            elif twin.identity_status == "VERIFIED" and twin.score() is not None:
                cases.append(
                    build_case(
                        twin,
                        f"PROVISIONAL_TWIN_{reason}",
                        candidate,
                        matches.get(key, []),
                        trusted,
                    )
                )
    return sorted(cases, key=lambda item: (item["tier"], item["candidate"], item["twin"]))


def _near(candidate: FixtureRow, by_hour: Mapping[datetime, list[FixtureRow]]) -> list[FixtureRow]:
    hour = candidate.kickoff_at.replace(minute=0, second=0, microsecond=0)
    window = TWIN_WINDOW_HOURS * 3600
    rows = []
    for offset in range(-TWIN_WINDOW_HOURS - 1, TWIN_WINDOW_HOURS + 2):
        for row in by_hour.get(hour + timedelta(hours=offset), []):
            if abs((row.kickoff_at - candidate.kickoff_at).total_seconds()) <= window:
                rows.append(row)
    revised = candidate.revised_kickoff
    if revised is not None and abs(revised - candidate.kickoff_at).total_seconds() > window:
        hour = revised.replace(minute=0, second=0, microsecond=0)
        rows.extend(row for row in by_hour.get(hour, []) if row.kickoff_at == revised)
    return rows


def summarize(cases: Iterable[dict[str, Any]]) -> dict[str, Any]:
    cases = list(cases)
    return {
        "cases": len(cases),
        "candidates": len({item["candidate"] for item in cases}),
        "tiers": dict(sorted(Counter(item["tier"] for item in cases).items())),
        "tiers_fixture_rows": dict(
            sorted(Counter(item["tier_fixture_rows"] for item in cases).items())
        ),
        "tier1_score_agrees": sum(
            item["tier"] == 1 and item["score_agrees"] is True for item in cases
        ),
        "score_mismatches": sum(item["score_agrees"] is False for item in cases),
        "kickoff_moved": sum(not item["same_kickoff"] for item in cases),
    }


# -- Database loading (read-only) -------------------------------------------------------

_FIXTURES = """
WITH candidate AS (
    SELECT c.fixture_id, c.recovery_reason, c.kickoff_at, revised.kickoff_at AS revised
    FROM football.product_result_recovery_inventory c
    -- The newest validated observation of the fixture's own current exact mapping.
    LEFT JOIN LATERAL (
        SELECT o.kickoff_at FROM football.match_provider_mappings m
        JOIN football.providers p ON p.id = m.provider_id
        JOIN football.product_provider_fixture_observations o
          ON o.provider_code = p.code AND o.provider_match_id = m.provider_match_id
        JOIN football.source_snapshots s ON s.id = o.source_snapshot_id AND s.status = 'validated'
        WHERE m.match_id = c.fixture_id AND m.valid_to IS NULL AND m.mapping_confidence = 1
        ORDER BY o.observed_at DESC, o.observation_id DESC LIMIT 1
    ) revised ON true
    WHERE c.identity_status = 'VERIFIED'
       OR c.recovery_reason IN ('OVERDUE_UNFINISHED','AWAITING_RESCHEDULE')
), nearby AS (
    SELECT DISTINCT f.fixture_id
    FROM candidate c
    -- Keep both probes on the kickoff index, including revisions outside the window.
    CROSS JOIN LATERAL (
        SELECT fixture_id FROM football.product_fixtures
        WHERE kickoff_at BETWEEN c.kickoff_at - make_interval(hours => %(hours)s)
                             AND c.kickoff_at + make_interval(hours => %(hours)s)
        UNION ALL
        SELECT fixture_id FROM football.product_fixtures WHERE kickoff_at = c.revised
    ) f
    WHERE NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        WHERE r.member_fixture_id = f.fixture_id AND r.active
          AND r.representative_fixture_id <> f.fixture_id)
       OR f.fixture_id IN (SELECT fixture_id FROM candidate)
), effective AS MATERIALIZED (
    SELECT f.fixture_id, f.competition_id, f.kickoff_at, f.status, f.home_score,
           f.away_score, f.identity_status,
           football.product_fixture_team_at(f.fixture_id, f.home_team_id, statement_timestamp())
               AS home,
           football.product_fixture_team_at(f.fixture_id, f.away_team_id, statement_timestamp())
               AS away
    FROM nearby n JOIN football.product_fixtures f ON f.fixture_id = n.fixture_id
)
SELECT f.fixture_id, f.competition_id, f.home, f.away, home.name, away.name, f.kickoff_at,
       f.status, f.home_score, f.away_score, f.identity_status,
       ARRAY(SELECT DISTINCT p.code FROM football.match_provider_mappings m
             JOIN football.providers p ON p.id = m.provider_id
             WHERE m.match_id = f.fixture_id AND m.valid_to IS NULL ORDER BY p.code),
       EXISTS (SELECT 1 FROM football.product_team_match_history h
               WHERE h.fixture_id = f.fixture_id),
       c.recovery_reason, NULLIF(c.revised, f.kickoff_at)
FROM effective f
LEFT JOIN candidate c ON c.fixture_id = f.fixture_id
JOIN football.product_teams home ON home.team_id = f.home
JOIN football.product_teams away ON away.team_id = f.away
"""

_PROVIDER_MATCHES = """
SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
       o.provider_code, o.provider_match_id, o.canonical_fixture_id, o.provider_competition_id,
       o.provider_home_team_id, o.provider_away_team_id, o.kickoff_at, o.source_snapshot_id,
       o.canonical_status, o.home_score, o.away_score, o.provider_competition_name
FROM football.product_provider_fixture_observations o
WHERE o.canonical_fixture_id = ANY(%s) AND o.provider_home_team_id IS NOT NULL
  AND o.provider_away_team_id IS NOT NULL AND o.provider_competition_id IS NOT NULL
ORDER BY o.provider_code, o.provider_match_id, o.observed_at DESC, o.observation_id DESC
"""

_TRUSTED = """
SELECT 'team', p.code, m.provider_team_id, m.effective_team_id, ''
FROM football.product_effective_team_mappings m JOIN football.providers p ON p.id = m.provider_id
WHERE m.valid_to IS NULL AND football.product_mapping_trusted('team', m.id, m.effective_team_id)
UNION ALL
SELECT 'competition', p.code, m.provider_competition_id,
       CASE WHEN football.product_mapping_trusted('competition', m.id, m.competition_id)
           THEN m.competition_id END,
       m.provider_competition_scope
FROM football.competition_provider_mappings m JOIN football.providers p ON p.id = m.provider_id
WHERE m.valid_to IS NULL
  AND (m.provider_competition_scope<>'' OR
       football.product_mapping_trusted('competition', m.id, m.competition_id))
"""


def load_worklist_inputs(
    connection: Connection[Any],
) -> tuple[dict[UUID, str], dict[UUID, FixtureRow], dict[UUID, list[ProviderMatch]]]:
    candidates: dict[UUID, str] = {}
    fixtures: dict[UUID, FixtureRow] = {}
    for row in connection.execute(_FIXTURES, {"hours": TWIN_WINDOW_HOURS}):
        fixtures[row[0]] = FixtureRow(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            row[6],
            row[7],
            row[8],
            row[9],
            row[10],
            tuple(row[11]),
            row[12],
            row[14],
        )
        if row[13] is not None:
            candidates[row[0]] = row[13]
    matches: dict[UUID, list[ProviderMatch]] = defaultdict(list)
    for match_row in connection.execute(_PROVIDER_MATCHES, (list(fixtures),)):
        match = ProviderMatch(*match_row)
        matches[match.canonical_fixture_id].append(match)
    return candidates, fixtures, matches


def load_trusted(connection: Connection[Any]) -> TrustedIdentities:
    teams: dict[tuple[str, str], UUID] = {}
    competitions: dict[tuple[str, str], UUID] = {}
    scoped: dict[tuple[str, str], dict[str, UUID]] = defaultdict(dict)
    for kind, provider, identifier, canonical, scope in connection.execute(_TRUSTED):
        if scope:
            scopes = scoped[provider, identifier]
            if canonical is not None:
                scopes[scope] = canonical
        else:
            (teams if kind == "team" else competitions)[(provider, identifier)] = canonical
    return TrustedIdentities(teams, competitions, scoped)


def duplicate_worklist(connection: Connection[Any]) -> list[dict[str, Any]]:
    candidates, fixtures, matches = load_worklist_inputs(connection)
    return build_worklist(candidates, fixtures, matches, load_trusted(connection))
