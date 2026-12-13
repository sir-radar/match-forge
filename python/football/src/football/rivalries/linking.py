"""Link clubs whose registry names differ from MatchForge team names.

Rule ``name-variant-meeting-v1``, used only for clubs that still have no team
after ``name-country-v1``. A team links to a club when all of these hold:

* every word of the team's name (product name or provider alias, normalized) is
  a word of one of the club's names, and the team name has a distinctive word;
  a short list of city spellings counts as the same word (Prague and Praha);
* the team's country evidence includes the club's country;
* the team has played a competitive (league or cup) match against a team
  already linked to one of the club's rivals;
* no other club matches the team and the team is not linked elsewhere.

Every other plausible team becomes a review suggestion with a plain reason, so
a person sees one actionable row instead of guessing. Suggestions are rebuilt on
each run and are never repeated for a team that already has a decision.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import normalize_team_name
from football.rivalries.bindings import SQUAD_MARKER, club_country_keys, country_keys

RULE = "name-variant-meeting-v1"
# Words that never identify a club on their own.
GENERIC = frozenset(
    {
        "fc",
        "club",
        "clube",
        "united",
        "city",
        "sport",
        "sports",
        "sporting",
        "real",
        "athletic",
        "atletico",
        "deportivo",
        "de",
        "del",
        "do",
        "da",
        "la",
        "le",
        "the",
        "of",
        "and",
        "sc",
        "sv",
        "fk",
        "nk",
        "sk",
        "hnk",
        "gnk",
        "rnk",
        "pfc",
        "fci",
        "ac",
        "as",
        "ps",
        "cd",
        "cf",
        "ud",
        "rc",
        "sd",
        "us",
        "ss",
        "if",
        "is",
        "bk",
        "afc",
        "sfc",
        "football",
        "futbol",
        "fotboll",
        "fodbold",
        "fotball",
        "calcio",
        "association",
        "sportive",
        "esporte",
        "town",
        "rovers",
        "wanderers",
        "stars",
        "star",
        "lions",
        "rangers",
        "olympic",
        "national",
        "nacional",
        "union",
        "inter",
        "dynamo",
        "dinamo",
        "spartak",
        "lokomotiv",
        "torpedo",
        "academy",
        "juniors",
        "res",
        "reserves",
    }
)
# Local and English spellings of the same city.
SPELLINGS = {
    "prague": "praha",
    "praha": "prague",
    "moscow": "moskva",
    "moskva": "moscow",
    "saint": "st",
    "st": "saint",
    "warsaw": "warszawa",
    "warszawa": "warsaw",
    "belgrade": "beograd",
    "beograd": "belgrade",
    "bucharest": "bucuresti",
    "bucuresti": "bucharest",
    "kyiv": "kiev",
    "kiev": "kyiv",
    "vienna": "wien",
    "wien": "vienna",
    "cologne": "koln",
    "koln": "cologne",
    "munich": "munchen",
    "munchen": "munich",
    "athens": "athina",
    "athina": "athens",
    "lisbon": "lisboa",
    "lisboa": "lisbon",
}
REASONS = {
    "NO_RECORDED_MEETING": "Name matches, but MatchForge has no recorded league or cup match "
    "between this team and the rival yet. Link it if it is the same club.",
    "NO_COUNTRY_EVIDENCE": "Name matches, but MatchForge does not know this team's country. "
    "Link it if it is the same club.",
    "TEAM_LINKED_ELSEWHERE": "Name matches, but this team is already linked to another club. "
    "Check which club it is.",
    "SEVERAL_CLUBS_MATCH": "This team's name fits more than one club. Link it to the right one.",
}


def words(value: str) -> frozenset[str]:
    return frozenset(normalize_team_name(value.replace(".", " ")).split())


def with_spellings(tokens: frozenset[str]) -> frozenset[str]:
    return tokens | {SPELLINGS[token] for token in tokens if token in SPELLINGS}


def distinctive(tokens: Iterable[str]) -> frozenset[str]:
    return frozenset(token for token in tokens if len(token) >= 4 and token not in GENERIC)


@dataclass(frozen=True)
class TargetClub:
    club_key: str
    name: str
    country: str
    names: tuple[frozenset[str], ...]
    rivals: frozenset[str]


@dataclass
class Candidate:
    team_id: UUID
    team_name: str
    names: set[frozenset[str]] = field(default_factory=set)
    countries: set[str] = field(default_factory=set)
    squad_side: bool = False


@dataclass
class LinkSummary:
    linked: int = 0
    suggestions: int = 0
    clubs_considered: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": RULE,
            "linked": self.linked,
            "suggestions": self.suggestions,
            "clubs_considered": self.clubs_considered,
        }


def name_fits(team_names: Iterable[frozenset[str]], club: TargetClub) -> frozenset[str] | None:
    """Return the matching team name when one fits inside a club name."""
    for team in team_names:
        if not distinctive(team):
            continue
        for club_name in club.names:
            if team <= with_spellings(club_name):
                return team
    return None


MAX_PASSES = 4


def link_by_meetings(connection: Connection[Any], actor: str) -> LinkSummary:
    """Link what the rule proves and rebuild review suggestions. Caller owns the transaction.

    A link made in one pass can anchor the rival club in the next, so passes
    repeat until nothing new links.
    """
    total = LinkSummary()
    for _ in range(MAX_PASSES):
        summary = _link_pass(connection, actor)
        total.linked += summary.linked
        total.suggestions = summary.suggestions
        total.clubs_considered = max(total.clubs_considered, summary.clubs_considered)
        if summary.linked == 0:
            break
    return total


def _link_pass(connection: Connection[Any], actor: str) -> LinkSummary:
    clubs = _target_clubs(connection)
    summary = LinkSummary(clubs_considered=len(clubs))
    candidates = _candidates(connection, clubs)
    linked_elsewhere = dict(
        connection.execute(
            "SELECT team_id, club_key FROM football.rivalry_team_bindings WHERE status='ACTIVE'"
        ).fetchall()
    )
    decided = {
        (club, team)
        for club, team in connection.execute(
            "SELECT club_key, team_id FROM football.rivalry_team_bindings"
        )
    }
    # A team whose known country contradicts the club's is a different club.
    fits = [
        fit
        for fit in _fits(clubs, candidates)
        if _country(clubs[fit[0]], candidates[fit[1]]) is not False
    ]
    per_team: dict[UUID, set[str]] = defaultdict(set)
    for club_key, team_id, _ in fits:
        per_team[team_id].add(club_key)
    # A clean fit (one club, country agrees, team not linked elsewhere) can anchor
    # its rival: two name-fitting teams that played each other prove both links.
    clean_fits = [
        (club_key, team_id)
        for club_key, team_id, _ in fits
        if len(per_team[team_id]) == 1
        and team_id not in linked_elsewhere
        and _country(clubs[club_key], candidates[team_id])
    ]
    meetings = _meetings(connection, clubs, {team for _, team, _ in fits}, clean_fits)
    suggestions: list[tuple[str, UUID, str, dict[str, Any]]] = []
    for club_key, team_id, matched in fits:
        if (club_key, team_id) in decided:
            continue
        club, team = clubs[club_key], candidates[team_id]
        evidence = {
            "rule": RULE,
            "matched_name": " ".join(sorted(matched)),
            "team_countries": sorted(team.countries),
        }
        reason = _blocking_reason(
            club, team, per_team[team_id], linked_elsewhere, meetings.get((club_key, team_id))
        )
        if reason is None:
            evidence["meeting_fixture_id"] = str(meetings[(club_key, team_id)])
            _link(connection, actor, club_key, team_id, evidence)
            linked_elsewhere[team_id] = club_key
            summary.linked += 1
        else:
            suggestions.append((club_key, team_id, reason, evidence))
    summary.suggestions = _store_suggestions(connection, suggestions)
    return summary


def _blocking_reason(
    club: TargetClub,
    team: Candidate,
    matching_clubs: set[str],
    linked_elsewhere: Mapping[UUID, str],
    meeting: UUID | None,
) -> str | None:
    if len(matching_clubs) > 1:
        return "SEVERAL_CLUBS_MATCH"
    if team.team_id in linked_elsewhere:
        return "TEAM_LINKED_ELSEWHERE"
    if not frozenset().union(*(country_keys(c) for c in team.countries)) & club_country_keys(
        club.country
    ):
        return "NO_COUNTRY_EVIDENCE"
    if meeting is None:
        return "NO_RECORDED_MEETING"
    return None


def _country(club: TargetClub, team: Candidate) -> bool | None:
    """True when the team's countries include the club's, False when they contradict it."""
    known = frozenset().union(*(country_keys(country) for country in team.countries))
    if not known:
        return None
    return bool(known & club_country_keys(club.country))


def _target_clubs(connection: Connection[Any]) -> dict[str, TargetClub]:
    """Clubs in a verified or candidate rivalry that still have no linked team."""
    rows = connection.execute(
        """SELECT c.club_key, c.name, c.country, c.aliases,
                  array_agg(DISTINCT CASE WHEN d.club_a = c.club_key
                                          THEN d.club_b ELSE d.club_a END)
           FROM football.rivalry_clubs c
           JOIN football.rivalry_definitions d
             ON c.club_key IN (d.club_a, d.club_b) AND d.review_status IN ('VERIFIED', 'CANDIDATE')
           WHERE NOT EXISTS (SELECT 1 FROM football.rivalry_team_bindings b
                             WHERE b.club_key = c.club_key AND b.status = 'ACTIVE')
           GROUP BY c.club_key, c.name, c.country, c.aliases"""
    ).fetchall()
    return {
        key: TargetClub(
            key,
            name,
            country,
            tuple(sorted({words(alias) for alias in [name, *aliases]}, key=sorted)),
            frozenset(rivals),
        )
        for key, name, country, aliases, rivals in rows
    }


def _candidates(
    connection: Connection[Any], clubs: Mapping[str, TargetClub]
) -> dict[UUID, Candidate]:
    wanted = frozenset().union(
        *(distinctive(with_spellings(n)) for c in clubs.values() for n in c.names)
    )
    found: dict[UUID, Candidate] = {}
    for team_id, name, team_country, alias, alias_country in connection.execute(
        """SELECT t.team_id, t.name, t.country, a.normalized_name, a.country
           FROM football.product_teams t
           LEFT JOIN football.product_team_aliases a ON a.team_id = t.team_id"""
    ):
        names = [words(name)] + ([frozenset(alias.split())] if alias else [])
        if not any(distinctive(n) & wanted for n in names):
            continue
        team = found.setdefault(
            team_id, Candidate(team_id, name, squad_side=bool(SQUAD_MARKER.search(name)))
        )
        team.names.update(names)
        team.countries.update(c for c in (team_country, alias_country) if c)
    for team_id, country in connection.execute(
        """SELECT side.team_id, COALESCE(pc.geographic_scope, pc.country)
           FROM football.product_fixtures f
           JOIN football.product_competitions pc ON pc.competition_id = f.competition_id
           CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) side(team_id)
           WHERE pc.competition_type = 'LEAGUE'
             AND (f.home_team_id = ANY(%(ids)s) OR f.away_team_id = ANY(%(ids)s))""",
        {"ids": list(found)},
    ):
        if team_id not in found:
            continue
        found[team_id].countries.add(country)
    return {team_id: team for team_id, team in found.items() if not team.squad_side}


def _fits(
    clubs: Mapping[str, TargetClub], candidates: Mapping[UUID, Candidate]
) -> list[tuple[str, UUID, frozenset[str]]]:
    index: dict[str, list[Candidate]] = defaultdict(list)
    for team in candidates.values():
        for token in frozenset().union(*team.names):
            index[token].append(team)
    shared = _shared_words(candidates)
    fits = []
    for club in clubs.values():
        seen: set[UUID] = set()
        for token in distinctive(frozenset().union(*(with_spellings(n) for n in club.names))):
            for team in index.get(token, ()):
                if team.team_id in seen:
                    continue
                seen.add(team.team_id)
                matched = name_fits(team.names, club)
                if matched is not None and not _place_only(matched, team, shared):
                    fits.append((club.club_key, team.team_id, matched))
    return sorted(fits, key=lambda item: (item[0], str(item[1])))


def _shared_words(candidates: Mapping[UUID, Candidate]) -> dict[tuple[str, str], set[str]]:
    """Distinct team names per (country, word): a word in several names is a place."""
    names: dict[tuple[str, str], set[str]] = defaultdict(set)
    for team in candidates.values():
        label = " ".join(sorted(words(team.team_name)))
        for country in frozenset().union(*(country_keys(c) for c in team.countries)):
            for token in distinctive(words(team.team_name)):
                names[(country, token)].add(label)
    return names


def _place_only(
    matched: frozenset[str], team: Candidate, shared: Mapping[tuple[str, str], set[str]]
) -> bool:
    """True when the name's only distinctive word is also in another team's name there.

    "FK Podgorica" fits "FK Buducnost Podgorica" by the city alone, and another
    Podgorica team exists, so the city does not identify the club.
    """
    tokens = distinctive(matched)
    if len(tokens) != 1:
        return False
    token = next(iter(tokens))
    own = " ".join(sorted(words(team.team_name)))
    return any(
        names - {own}
        for country in frozenset().union(*(country_keys(c) for c in team.countries))
        if (names := shared.get((country, token)))
    )


def _meetings(
    connection: Connection[Any],
    clubs: Mapping[str, TargetClub],
    teams: set[UUID],
    clean_fits: Iterable[tuple[str, UUID]] = (),
) -> dict[tuple[str, UUID], UUID]:
    """One competitive fixture between each candidate team and a team of a rival club.

    A rival's team is one already linked to it, or its clean name fit.
    """
    rival_teams: dict[UUID, set[str]] = defaultdict(set)
    rivals = {rival: key for key, club in clubs.items() for rival in club.rivals}
    by_rival: dict[str, set[str]] = defaultdict(set)
    for key, club in clubs.items():
        for rival in club.rivals:
            by_rival[rival].add(key)
    for club_key, team_id in connection.execute(
        "SELECT club_key, team_id FROM football.rivalry_team_bindings "
        "WHERE status='ACTIVE' AND club_key = ANY(%s)",
        (sorted(rivals),),
    ):
        rival_teams[team_id] |= by_rival[club_key]
    for club_key, team_id in clean_fits:
        rival_teams[team_id] |= by_rival.get(club_key, set())
    found: dict[tuple[str, UUID], UUID] = {}
    if not teams or not rival_teams:
        return found
    for fixture_id, home, away in connection.execute(
        """SELECT f.fixture_id, f.home_team_id, f.away_team_id
           FROM football.product_fixtures f
           JOIN football.product_competitions pc ON pc.competition_id = f.competition_id
           WHERE football.product_competition_scope(pc.competition_type, pc.name)
                 IN ('LEAGUE','CUP')
             AND ((f.home_team_id = ANY(%(teams)s) AND f.away_team_id = ANY(%(rivals)s))
               OR (f.away_team_id = ANY(%(teams)s) AND f.home_team_id = ANY(%(rivals)s)))
           ORDER BY f.kickoff_at, f.fixture_id""",
        {"teams": list(teams), "rivals": list(rival_teams)},
    ):
        team, rival = (home, away) if home in teams else (away, home)
        for club_key in rival_teams[rival]:
            found.setdefault((club_key, team), fixture_id)
    return found


def _link(
    connection: Connection[Any], actor: str, club_key: str, team_id: UUID, evidence: dict[str, Any]
) -> None:
    connection.execute(
        "INSERT INTO football.rivalry_team_bindings "
        "(club_key,team_id,status,method,evidence,decided_by) "
        "VALUES (%s,%s,'ACTIVE','NAME_VARIANT_MEETING',%s,%s)",
        (club_key, team_id, Jsonb(evidence), actor),
    )
    connection.execute(
        "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
        "VALUES ('BINDING',%s,'BOUND',%s,%s)",
        (f"{club_key}|{team_id}", actor, Jsonb(evidence)),
    )


def _store_suggestions(
    connection: Connection[Any], rows: list[tuple[str, UUID, str, dict[str, Any]]]
) -> int:
    keys = [(club, team) for club, team, _, _ in rows]
    connection.execute(
        """DELETE FROM football.rivalry_link_suggestions s
           WHERE NOT ((s.club_key, s.team_id) IN (SELECT * FROM unnest(%s::text[], %s::uuid[])))""",
        ([club for club, _ in keys], [team for _, team in keys]),
    )
    for club_key, team_id, reason, evidence in rows:
        connection.execute(
            """INSERT INTO football.rivalry_link_suggestions
                   (club_key, team_id, reason, explanation, evidence)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (club_key, team_id) DO UPDATE SET reason=EXCLUDED.reason,
                   explanation=EXCLUDED.explanation, evidence=EXCLUDED.evidence,
                   last_seen_at=statement_timestamp()""",
            (club_key, team_id, reason, REASONS[reason], Jsonb(evidence)),
        )
    return len(rows)
