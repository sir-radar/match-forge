"""Competition identity redirects (V3 R08_ID, COMP-01, RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1).

A competition stored under several IDs gets one redirect per copy to its verified
root in ``football.competition_identity_redirects``. Team identity gates compare
competitions through ``football.product_competition_root``, so one match recorded
under a copy and under its root is one match, not a same-day conflict.

Rules:

- ``crosswalk_successor_v1``: every provider mapping of the copy is closed and the
  same provider competition IDs are open on exactly one other competition, which is
  VERIFIED. This is the state competition discovery leaves when it crosswalks a
  superseded FotMob group-id edition to its successor without moving its fixtures.
- ``schedule_corroborated_competition_v1``: see ``schedule_candidates``.

Redirects are append-only and reversible (``football.reverse_competition_redirect``);
no fixture is moved or deleted here.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo, available_timezones

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from football.identity.names import normalize_team_name
from football.identity.resolver import IdentityResolver
from football.product.competition_identity import (
    CompetitionNameKey,
    competition_markers,
    competition_name_key,
    competition_name_variants,
    country_slug,
    extract_competition_edition,
    names_agree,
    normalize_canonical_competition,
)
from football.product.competition_identity_aliases import CompetitionAliases
from football.product.competition_language import translated_names_agree
from football.product.external_match_context import name_form
from football.product.schedule_corroboration import (
    MIN_COMPETITION_FIXTURES,
    MIN_TEAM_FIXTURES,
    PAIR_WINDOW,
    Alignment,
    Canonical,
    Observed,
    _seeds,
    _unique_fixture_pairs,
    align,
    category,
)

DECISION = "RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1"
CROSSWALK_RULE = "crosswalk_successor_v1"
SCHEDULE_RULE = "schedule_corroborated_competition_v1"
PROVISIONAL_CANONICAL_RULE = "provisional_canonical_match_v1"
FIXTURELESS_DUPLICATE_RULE = "fixtureless_duplicate_copy_v1"
YEAR_EDITION_SUBRULE = "year_edition_duplicate_v1"
# The schedule corroboration competition thresholds (schedule_corroboration.py).
MIN_ALIGNED_FIXTURES = 5
MAX_CONFLICT_SHARE = 0.2
# Matches a copy must share with a root whose name agrees only in translation.
MIN_TRANSLATED_FIXTURES = 2


def _sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


@dataclass
class Redirect:
    competition: UUID
    root: UUID
    rule: str
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def evidence_sha256(self) -> str:
        return _sha256(self.evidence)

    def record(self) -> dict[str, Any]:
        return {
            "competition_id": str(self.competition),
            "root_competition_id": str(self.root),
            "rule": self.rule,
            "evidence_sha256": self.evidence_sha256,
        }


_CROSSWALK_SUCCESSORS = """
WITH copies AS (
    SELECT c.competition_id FROM football.product_competitions c
    WHERE EXISTS (SELECT 1 FROM football.competition_provider_mappings m
                  WHERE m.competition_id = c.competition_id)
      AND NOT EXISTS (SELECT 1 FROM football.competition_provider_mappings m
                      WHERE m.competition_id = c.competition_id AND m.valid_to IS NULL)
      AND NOT EXISTS (SELECT 1 FROM football.competition_identity_redirects r
                      WHERE r.reversed_at IS NULL
                        AND c.competition_id IN (r.competition_id, r.root_competition_id))
), successors AS (
    SELECT c.competition_id,
           array_agg(DISTINCT s.competition_id) AS roots,
           jsonb_agg(DISTINCT jsonb_build_object(
               'provider', p.code, 'provider_competition_id', old.provider_competition_id,
               'closed_at', old.valid_to, 'successor_mapping_id', s.id,
               'successor_method', s.mapping_method)) AS mappings
    FROM copies c
    JOIN football.competition_provider_mappings old ON old.competition_id = c.competition_id
    JOIN football.providers p ON p.id = old.provider_id
    JOIN football.competition_provider_mappings s
      ON s.provider_id = old.provider_id
     AND s.provider_competition_id = old.provider_competition_id
     AND s.valid_to IS NULL AND s.competition_id <> c.competition_id
    GROUP BY c.competition_id
)
SELECT s.competition_id, s.roots[1], s.mappings, src.name, root.name
FROM successors s
JOIN football.product_competitions src ON src.competition_id = s.competition_id
JOIN football.product_competitions root ON root.competition_id = s.roots[1]
WHERE cardinality(s.roots) = 1 AND root.metadata_status = 'VERIFIED'
  AND NOT EXISTS (SELECT 1 FROM football.competition_identity_redirects r
                  WHERE r.reversed_at IS NULL AND r.competition_id = s.roots[1])
ORDER BY s.competition_id
"""


def crosswalk_candidates(connection: Connection[Any]) -> list[Redirect]:
    redirects = []
    for competition, root, mappings, name, root_name in connection.execute(_CROSSWALK_SUCCESSORS):
        # Women's, youth and reserve markers never cross, whatever the mappings say.
        if competition_markers(name or "") != competition_markers(root_name or ""):
            continue
        redirects.append(
            Redirect(
                competition,
                root,
                CROSSWALK_RULE,
                {
                    "rule": CROSSWALK_RULE,
                    "decision": DECISION,
                    "names": [name, root_name],
                    "mappings": sorted(mappings, key=json.dumps),
                },
            )
        )
    return redirects


# Countries that do not separate competitions (continental and unknown scopes).
_ANY_COUNTRY = frozenset({"", "international", "world", "unknown", "europe"})
# Providers whose open mappings mark the competition the live product syncs into.
SYNC_PROVIDERS = ("fotmob", "pitchapi", "soccerway", "api_football")

_COMPETITIONS = """
SELECT c.competition_id, c.name, coalesce(c.country, ''), count(f.fixture_id),
       min(f.kickoff_at), max(f.kickoff_at),
       EXISTS (SELECT 1 FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id = m.provider_id
               WHERE m.competition_id = c.competition_id AND m.valid_to IS NULL
                 AND p.code = ANY(%(sync)s))
FROM football.product_competitions c
JOIN football.product_fixtures f ON f.competition_id = c.competition_id
WHERE c.metadata_status = 'VERIFIED'
  -- A copy already redirected is settled. A root may receive further copies (#910):
  -- excluding roots left every season-named copy of a redirected league unresolved.
  AND NOT EXISTS (SELECT 1 FROM football.competition_identity_redirects r
                  WHERE r.reversed_at IS NULL AND r.competition_id = c.competition_id)
GROUP BY c.competition_id
"""

_FIXTURES = """
SELECT f.fixture_id, f.competition_id, f.kickoff_at,
       football.product_team_merge_at(f.home_team_id, statement_timestamp()),
       football.product_team_merge_at(f.away_team_id, statement_timestamp()),
       h.name, a.name
FROM football.product_fixtures f
JOIN football.product_teams h ON h.team_id = f.home_team_id
JOIN football.product_teams a ON a.team_id = f.away_team_id
WHERE f.competition_id = %(competition)s AND f.identity_status = ANY(%(statuses)s)
  AND f.kickoff_at BETWEEN %(lo)s AND %(hi)s
"""


_PHASE_WORDS = frozenset(
    {
        "phase",
        "stage",
        "play",
        "offs",
        "playoffs",
        "playoff",
        "regular",
        "season",
        "qualification",
        "qualifiers",
        "preliminary",
        "elite",
    }
)


def _words(name: str, country: str) -> frozenset[str]:
    """Name words without the country, season years, the ``uefa`` prefix, and
    non-identifying phase/stage qualifiers when other distinguishing words remain."""
    drop = set(competition_name_key(country).words) | {"uefa"}
    edition_free = extract_competition_edition(name).base_name
    base = frozenset(word for word in competition_name_key(edition_free).words if word not in drop)
    trimmed = base - _PHASE_WORDS
    return trimmed if trimmed else base


def _proposals(rows: list[tuple[Any, ...]]) -> list[tuple[tuple[Any, ...], tuple[Any, ...]]]:
    """Names only propose: same country scope and markers, one name's words inside the
    other's or the same meaning in the country's languages, overlapping fixture dates.
    The schedule decides."""
    proposed = []
    for index, left in enumerate(rows):
        for right in rows[index + 1 :]:
            countries = {left[2].casefold(), right[2].casefold()}
            if len(countries - _ANY_COUNTRY) > 1:
                continue
            if competition_markers(left[1]) != competition_markers(right[1]):
                continue
            lw, rw = _words(left[1], left[2]), _words(right[1], right[2])
            if not lw or not rw or left[5] < right[4] or right[5] < left[4]:
                continue
            if not (lw <= rw or rw <= lw) and not translated_names_agree(
                left[1], right[1], country_slug(left[2]) or country_slug(right[2])
            ):
                continue
            proposed.append((left, right))
    return proposed


# Synced competitions sharing the most same-day matches of one club with a copy.
_OVERLAP = """
SELECT o.competition_id, count(DISTINCT c.fixture_id) AS shared
FROM football.product_fixtures c
JOIN football.product_teams ch ON ch.team_id = c.home_team_id
JOIN football.product_teams ca ON ca.team_id = c.away_team_id
JOIN football.product_fixtures o
  ON o.kickoff_at >= (c.kickoff_at AT TIME ZONE 'UTC')::date::timestamp AT TIME ZONE 'UTC'
 AND o.kickoff_at < ((c.kickoff_at AT TIME ZONE 'UTC')::date + 1)::timestamp AT TIME ZONE 'UTC'
 AND o.competition_id <> c.competition_id
JOIN football.product_teams oh ON oh.team_id = o.home_team_id
JOIN football.product_teams oa ON oa.team_id = o.away_team_id
WHERE c.competition_id = %(copy)s AND c.identity_status = 'VERIFIED'
  AND o.competition_id = ANY(%(roots)s)
  AND (c.home_team_id = o.home_team_id OR lower(ch.name) = lower(oh.name)
       OR c.away_team_id = o.away_team_id OR lower(ca.name) = lower(oa.name))
GROUP BY o.competition_id
HAVING count(DISTINCT c.fixture_id) >= %(minimum)s
ORDER BY shared DESC, o.competition_id
LIMIT 3
"""


def _overlap_proposals(
    connection: Connection[Any], rows: list[tuple[Any, ...]]
) -> list[tuple[tuple[Any, ...], tuple[Any, ...]]]:
    """Schedules propose where names cannot (#910, F12): a copy no live provider syncs
    (a season-named import, often with a ``World`` country or another language's
    league name) against the synced competitions sharing most same-day matches of
    one of its clubs. Only a proposal; the schedule alignment decides."""
    synced = [row for row in rows if row[6]]
    by_id = {row[0]: row for row in synced}
    proposed = []
    for copy in rows:
        if copy[6]:
            continue
        for root, _shared in connection.execute(
            _OVERLAP,
            {"copy": copy[0], "roots": list(by_id), "minimum": MIN_ALIGNED_FIXTURES},
        ).fetchall():
            if competition_markers(copy[1]) == competition_markers(by_id[root][1]):
                proposed.append((copy, by_id[root]))
    return proposed


# The canonical identity authority (owner decision
# AUTHORIZE_AUTONOMOUS_IDENTITY_RECONCILIATION_V1). Its competition IDs are stable
# across seasons, so its archive dates a root's schedule before the root synced.
ARCHIVE_PROVIDER = "soccerway"

# Generic words that name no particular club.
_GENERIC_TOKENS = frozenset(
    {"club", "football", "futbol", "sport", "sports", "sporting", "united", "city",
     "athletic", "atletico", "real", "deportivo", "union", "calcio", "esporte"}
)  # fmt: skip


def name_tokens(name: str | None) -> frozenset[str]:
    """Distinctive words of a club name (``name_form``: folded, English city
    exonyms in local spelling) and its category markers, prefixed ``#``.

    Sources spell clubs differently (OpenFootball keeps local names, Soccerway
    English ones), so exact names rarely match across them; ``Slavia Praha`` and
    ``Slavia Prague`` share ``slavia`` and ``praha``.
    """
    form = name_form(name or "")
    words = {
        word
        for word in form.words
        if len(word) >= 4 and not word.isdigit() and word not in _GENERIC_TOKENS
    }
    return frozenset(words | {f"#{marker}" for marker in form.markers})


def clubs_agree(left: frozenset[str], right: frozenset[str]) -> bool:
    """One club: the same category markers (a reserve, youth or women's side never
    stands for its first team) and a shared distinctive word."""
    markers = {token for token in left if token.startswith("#")}
    return markers == {token for token in right if token.startswith("#")} and bool(
        (left & right) - markers
    )


# An unsynced copy's matches, and the retained listings of provider competitions
# mapped to synced roots on the same UTC dates.
_COPY_MATCHES = """
SELECT c.fixture_id, (c.kickoff_at AT TIME ZONE 'UTC')::date, h.name, a.name
FROM football.product_fixtures c
JOIN football.product_teams h ON h.team_id = c.home_team_id
JOIN football.product_teams a ON a.team_id = c.away_team_id
WHERE c.competition_id = %(copy)s AND c.identity_status = 'VERIFIED'
"""
_ARCHIVE_LISTINGS = """
WITH provider AS (SELECT id FROM football.providers WHERE code = %(provider)s),
mapped AS (
    SELECT m.provider_competition_id AS native, m.competition_id
    FROM football.competition_provider_mappings m JOIN provider p ON p.id = m.provider_id
    WHERE m.valid_to IS NULL AND m.mapping_confidence = 1
      AND m.competition_id = ANY(%(roots)s)
      AND football.product_mapping_trusted('competition', m.id, m.competition_id)
)
SELECT DISTINCT mapped.competition_id, mapped.native, (o.kickoff_at AT TIME ZONE 'UTC')::date,
       o.provider_home_team_name, o.provider_away_team_name
FROM football.product_provider_fixture_observations o
JOIN mapped ON mapped.native = o.provider_competition_id
WHERE o.provider_code = %(provider)s AND o.kickoff_at >= %(lo)s AND o.kickoff_at < %(hi)s
"""

# (root, native) -> UTC day -> the clubs listed that day.
_Listings = dict[tuple[UUID, str], dict[Any, list[frozenset[str]]]]


def _archive_listings(
    connection: Connection[Any], roots: list[UUID], copies: Sequence[tuple[Any, ...]]
) -> _Listings:
    """Every retained listing of the roots' archive provider competitions over the
    copies' dates, read in one pass (one scan per copy took ~30 s on production)."""
    listed: _Listings = defaultdict(lambda: defaultdict(list))
    if not roots or not copies:
        return listed
    for root, native, day, home, away in connection.execute(
        _ARCHIVE_LISTINGS,
        {
            "provider": ARCHIVE_PROVIDER,
            "roots": roots,
            "lo": min(copy[4] for copy in copies) - PAIR_WINDOW,
            "hi": max(copy[5] for copy in copies) + PAIR_WINDOW,
        },
    ).fetchall():
        listed[(root, native)][day].extend((name_tokens(home), name_tokens(away)))
    return listed


def _archive_overlap(
    connection: Connection[Any], copy: UUID, listed: _Listings
) -> list[tuple[UUID, str, int]]:
    """Provider competitions mapped to synced roots whose retained matches share
    the most same-day clubs (by distinctive name words) with the copy: at most three
    with at least ``MIN_ALIGNED_FIXTURES`` shared matches, most first."""
    shared: Counter[tuple[UUID, str]] = Counter()
    for _, day, home, away in connection.execute(_COPY_MATCHES, {"copy": copy}).fetchall():
        sides = (name_tokens(home), name_tokens(away))
        for key, days_listed in listed.items():
            if any(clubs_agree(side, club) for side in sides for club in days_listed.get(day, ())):
                shared[key] += 1
    ranked = sorted(
        ((root, native, n) for (root, native), n in shared.items() if n >= MIN_ALIGNED_FIXTURES),
        key=lambda item: (-item[2], str(item[0]), item[1]),
    )
    return ranked[:3]


# The root's schedule as its provider competition's newest retained listing of each
# match. A provider team with an admitted full-confidence mapping stands as its
# (merged) team; any other as a stand-in ID no team carries (``_archive_rows``).
_ARCHIVE_ROWS = """
WITH provider AS (SELECT id FROM football.providers WHERE code = %(provider)s),
latest AS (
    SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id, o.kickoff_at,
           o.provider_home_team_id, o.provider_home_team_name,
           o.provider_away_team_id, o.provider_away_team_name
    FROM football.product_provider_fixture_observations o
    JOIN football.source_snapshots s ON s.id = o.source_snapshot_id AND s.status = 'validated'
    WHERE o.provider_code = %(provider)s AND o.provider_competition_id = %(native)s
      AND o.kickoff_at BETWEEN %(lo)s AND %(hi)s
      AND o.provider_home_team_id <> '' AND o.provider_away_team_id <> ''
    ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC
)
SELECT l.provider_match_id, l.kickoff_at, l.provider_home_team_id, l.provider_home_team_name,
       l.provider_away_team_id, l.provider_away_team_name
FROM latest l
"""


def _stand_in(native: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"{ARCHIVE_PROVIDER}:team:{native}")


def _archive_rows(
    connection: Connection[Any], root: UUID, native: str, lo: Any, hi: Any
) -> tuple[list[tuple[Any, ...]], set[UUID]]:
    """The root's archived schedule as ``_FIXTURES`` rows, and the real team IDs in it."""
    rows: list[tuple[Any, ...]] = []
    real: set[UUID] = set()
    listed = connection.execute(
        _ARCHIVE_ROWS,
        {"provider": ARCHIVE_PROVIDER, "native": native, "lo": lo, "hi": hi},
    ).fetchall()
    identity = IdentityResolver(connection)
    bindings = identity.provider_team_bindings(
        ARCHIVE_PROVIDER, {team for row in listed for team in (row[2], row[4])}
    )
    mapped = {native_id: b.canonical_id for native_id, b in bindings.items() if b.full}
    names = identity.team_names(mapped.values())
    for match, kickoff, home, home_name, away, away_name in listed:
        h, a = mapped.get(home), mapped.get(away)
        h_alias = names[h] if h is not None else frozenset()
        a_alias = names[a] if a is not None else frozenset()
        real.update(team for team in (h, a) if team is not None)
        rows.append(
            (
                uuid5(NAMESPACE_URL, f"{ARCHIVE_PROVIDER}:match:{match}"),
                root,
                kickoff,
                h or _stand_in(home),
                a or _stand_in(away),
                home_name,
                away_name,
                list(h_alias),
                list(a_alias),
            )
        )
    return rows, real


def _archive_proposals(
    connection: Connection[Any], rows: list[tuple[Any, ...]]
) -> list[tuple[tuple[Any, ...], tuple[Any, ...], str]]:
    """A copy no live provider syncs, against each synced root whose mapped archive
    provider competition lists the copy's clubs on the copy's dates (#910, F12).
    Archive reads (``soccerway_recovery``) reach seasons before the root synced, so
    this proves copies holding only seasons the root never held."""
    synced = {row[0]: row for row in rows if row[6]}
    copies = [row for row in rows if not row[6]]
    listed = _archive_listings(connection, list(synced), copies)
    proposed = []
    for copy in copies:
        for root, native, _shared in _archive_overlap(connection, copy[0], listed):
            if competition_markers(copy[1]) == competition_markers(synced[root][1]):
                proposed.append((copy, synced[root], native))
    return proposed


def _root_and_copy(
    left: tuple[Any, ...], right: tuple[Any, ...]
) -> tuple[tuple[Any, ...], tuple[Any, ...]] | None:
    """The root is the competition live sync feeds; else the one with more fixtures."""
    if left[6] != right[6]:
        return (left, right) if left[6] else (right, left)
    if left[3] != right[3]:
        return (left, right) if left[3] > right[3] else (right, left)
    return None


def _load(
    connection: Connection[Any],
    competition: UUID,
    lo: Any,
    hi: Any,
    statuses: Sequence[str] = ("VERIFIED",),
) -> list[tuple[Any, ...]]:
    """A competition's fixtures in a window. The copy aligns with its verified fixtures
    only; the root's provider fixtures still awaiting identity admission are evidence
    of its schedule too (a quarantined fixture never is)."""
    rows = connection.execute(
        _FIXTURES,
        {"competition": competition, "lo": lo, "hi": hi, "statuses": list(statuses)},
    ).fetchall()
    # Each side's names: every name of every identity of the (merged) team.
    names = IdentityResolver(connection).team_names({t for row in rows for t in (row[3], row[4])})
    return [(*row, list(names[row[3]]), list(names[row[4]])) for row in rows]


ROOT_STATUSES = ("VERIFIED", "PROVISIONAL")
# A copy importer that stored local wall-clock times as UTC: the zone must explain
# this share of the copy's same-day matches.
SLIP_SHARE = 0.8
_ZONES = frozenset(available_timezones()) - {"Factory", "localtime"}


def _is_date_only(kickoff: datetime) -> bool:
    return kickoff.astimezone(UTC).timetz().replace(tzinfo=None) == time.max


def _same_day_root(row: tuple[Any, ...], canonical_rows: Sequence[tuple[Any, ...]]) -> set[Any]:
    """Kickoffs of root fixtures on the copy fixture's UTC date sharing either team."""
    day = row[2].astimezone(UTC).date()
    home, away = normalize_team_name(row[5]), normalize_team_name(row[6])
    return {
        other[2]
        for other in canonical_rows
        if other[2].astimezone(UTC).date() == day
        and not _is_date_only(other[2])
        and (
            row[3] == other[3]
            or row[4] == other[4]
            or home in {normalize_team_name(other[5]), *other[7]}
            or away in {normalize_team_name(other[6]), *other[8]}
        )
    }


def _slip_zone(
    observed_rows: Sequence[tuple[Any, ...]], candidates: Sequence[set[Any]]
) -> str | None:
    """The time zone whose local wall-clock times a copy importer stored as UTC.

    Each copy match with exactly one same-day root kickoff votes for every zone in
    which its stored time, read as local time there, is that kickoff. A zone must
    explain at least ``SLIP_SHARE`` of those matches; a copy already right in UTC
    has no slip.
    """
    pairs = [
        (row[2].astimezone(UTC).replace(tzinfo=None), next(iter(found)))
        for row, found in zip(observed_rows, candidates, strict=True)
        if not _is_date_only(row[2]) and len(found) == 1
    ]
    if not pairs or sum(wall.replace(tzinfo=UTC) == kickoff for wall, kickoff in pairs) >= (
        SLIP_SHARE * len(pairs)
    ):
        return None
    votes: Counter[str] = Counter()
    for name in sorted(_ZONES):
        zone = ZoneInfo(name)
        votes[name] = sum(wall.replace(tzinfo=zone) == kickoff for wall, kickoff in pairs)
    if not votes:
        return None
    best = max(votes.values())
    if best < SLIP_SHARE * len(pairs):
        return None
    # Zones that agree on every pair are the same answer; name the first.
    return min(name for name, count in votes.items() if count == best)


def _slots(
    observed_rows: Sequence[tuple[Any, ...]], canonical_rows: Sequence[tuple[Any, ...]]
) -> tuple[list[datetime], str | None]:
    """The kickoff to align each copy fixture at, and the copy's time-zone slip.

    A copy known only by dates (``23:59:59.999999`` UTC, ``kickoff_time.date_only``)
    has no kickoff to compare: it takes the kickoff of the one root fixture that day
    sharing a team. A copy whose importer stored local times as UTC (``_slip_zone``):
    each match whose stored time, read in that zone, is the one same-day root
    kickoff takes it. Everything else keeps its own kickoff. ``align`` then applies
    the whole contract as for an exact kickoff.
    """
    candidates = [_same_day_root(row, canonical_rows) for row in observed_rows]
    slip = _slip_zone(observed_rows, candidates)
    zone = ZoneInfo(slip) if slip is not None else None
    slots = []
    for row, found in zip(observed_rows, candidates, strict=True):
        kickoff = next(iter(found)) if len(found) == 1 else None
        local = row[2].astimezone(UTC).replace(tzinfo=zone) if zone is not None else None
        if kickoff is not None and (_is_date_only(row[2]) or local == kickoff):
            slots.append(kickoff)
        else:
            slots.append(row[2])
    return slots, slip


def schedule_candidates(connection: Connection[Any]) -> list[Redirect]:
    """``schedule_corroborated_competition_v1``: the copy's fixtures, read as provider
    observations with its teams as native IDs, align with the root's schedule under
    the schedule corroboration contract (``align``): at least five aligned fixtures,
    every accepted team with at least three, no more than 20% conflicting, category
    markers agreeing, one-to-one teams. The aligned team pairs are recorded as
    evidence and become team identity candidates.

    The root's schedule is its own fixtures or, for seasons it never held, its
    mapped archive provider competition's retained listings (``_archive_rows``).
    """
    rows = connection.execute(_COMPETITIONS, {"sync": list(SYNC_PROVIDERS)}).fetchall()
    redirects: list[Redirect] = []
    seen: set[frozenset[Any]] = set()
    for left, right in [*_proposals(rows), *_overlap_proposals(connection, rows)]:
        ordered = _root_and_copy(left, right)
        if ordered is None or frozenset((left[0], right[0])) in seen:
            continue
        seen.add(frozenset((left[0], right[0])))
        root, copy = ordered
        lo = max(root[4], copy[4]) - PAIR_WINDOW
        hi = min(root[5], copy[5]) + PAIR_WINDOW
        redirect = _corroborate(
            root,
            copy,
            _load(connection, copy[0], lo, hi),
            _load(connection, root[0], lo, hi, ROOT_STATUSES),
        )
        if redirect is not None:
            redirects.append(redirect)
    proven = {redirect.competition for redirect in redirects}
    for copy, root, native in _archive_proposals(connection, rows):
        if copy[0] in proven:
            continue
        lo, hi = copy[4] - PAIR_WINDOW, copy[5] + PAIR_WINDOW
        canonical_rows, real = _archive_rows(connection, root[0], native, lo, hi)
        redirect = _corroborate(
            root, copy, _load(connection, copy[0], lo, hi), canonical_rows, real=real
        )
        if redirect is not None:
            redirect.evidence["archive"] = {"provider": ARCHIVE_PROVIDER, "competition": native}
            redirects.append(redirect)
            proven.add(copy[0])
    return redirects


def _corroborate(
    root: tuple[Any, ...],
    copy: tuple[Any, ...],
    observed_rows: Sequence[tuple[Any, ...]],
    canonical_rows: Sequence[tuple[Any, ...]],
    *,
    real: set[UUID] | None = None,
) -> Redirect | None:
    """The redirect the copy's schedule proves against the root's, if any.

    ``real`` limits team evidence to these root teams: an archive stand-in ID is a
    provider team no MatchForge team carries yet, never a merge candidate.
    """
    slots, slip = _slots(observed_rows, canonical_rows)
    observed = [
        Observed(str(r[0]), str(r[3]), r[5], str(r[4]), r[6], slot)
        for r, slot in zip(observed_rows, slots, strict=True)
    ]
    canonical = [
        Canonical(
            r[0],
            r[1],
            r[3],
            frozenset({normalize_team_name(r[5]), *r[7]}),
            r[4],
            frozenset({normalize_team_name(r[6]), *r[8]}),
            r[2],
        )
        for r in canonical_rows
    ]
    names = {r[3]: r[5] for r in canonical_rows} | {r[4]: r[6] for r in canonical_rows}
    # A club both competitions already share is the same club on both sides.
    shared = {str(t) for r in observed_rows for t in (r[3], r[4])} & {
        str(t) for r in canonical_rows for t in (r[3], r[4])
    }
    trusted = {native: UUID(native) for native in shared}
    alignment = align(observed, canonical, trusted, names=names)
    groups: dict[str, list[str]] = {}
    if alignment.reason == "ALIGNED" and alignment.competition_id == root[0]:
        teams = {
            native: str(team)
            for native, team in sorted(alignment.teams.items())
            if native != str(team) and (real is None or team in real)
        }
        # Split clubs align does not accept still reach team identity reconciliation.
        groups = {
            native: list(group)
            for native, group in (
                alignment.evidence.get("canonical_duplicate_team_groups") or {}
            ).items()
        }
    else:
        grouped = _group_alignment(observed, canonical, trusted, names, root[0])
        if grouped is None:
            return None
        alignment, groups = grouped
        teams = {}
    if real is not None:
        kept = {str(team) for team in real}
        groups = {
            native: [team for team in group if team in kept]
            for native, group in groups.items()
            if any(team in kept for team in group)
        }
    return Redirect(
        copy[0],
        root[0],
        SCHEDULE_RULE,
        {
            "rule": SCHEDULE_RULE,
            "decision": DECISION,
            "names": [copy[1], root[1]],
            "alignment": alignment.evidence,
            "aligned_fixtures": [
                [row.match, str(fixture.fixture_id)] for row, fixture in alignment.fixtures
            ],
            "team_pairs": teams,
            "team_groups": groups,
            "kickoff_slip_zone": slip,
        },
    )


def team_pairs(connection: Connection[Any]) -> list[tuple[UUID, UUID]]:
    """Team pairs proven by active schedule-corroborated redirects: one-to-one pairs,
    and each copy team with every root team of its split group. Team identity
    reconciliation decides every pair under its own gates."""
    pairs: list[tuple[UUID, UUID]] = []
    for (evidence,) in connection.execute(
        """SELECT evidence FROM football.competition_identity_redirects
           WHERE reversed_at IS NULL AND rule = %s""",
        (SCHEDULE_RULE,),
    ):
        pairs += [(UUID(c), UUID(r)) for c, r in (evidence.get("team_pairs") or {}).items()]
        pairs += [
            (UUID(c), UUID(r))
            for c, group in (evidence.get("team_groups") or {}).items()
            for r in group
            if r != c
        ]
    return pairs


def _group_alignment(
    observed: Sequence[Observed],
    canonical: Sequence[Canonical],
    trusted: dict[str, UUID],
    names: dict[UUID, str],
    root: UUID,
) -> tuple[Alignment, dict[str, list[str]]] | None:
    """``align`` with the root's unmerged duplicate teams (#910).

    ``align`` accepts a copy team only when it votes for exactly one root team. A root
    whose clubs are still split across several IDs (each claimed by no other copy
    team, the ``canonical_duplicate_team_groups`` case) then aligns nothing. Here a
    copy team is accepted for its whole group under the same thresholds: at least
    ``MIN_TEAM_FIXTURES`` votes, every team in the group claimed by it alone, the
    same women's/youth/reserve category, an admitted (shared) team inside its group;
    a fixture aligns when both sides fall in the sides' groups, uniquely; a kickoff
    where grouped teams meet anyone else contradicts both; at most
    ``MAX_CONFLICT_SHARE`` of the touched matches may conflict.
    """
    pairs = [
        (row, fixture)
        for row, fixture in _seeds(observed, canonical, trusted)
        if fixture.competition_id == root
    ]
    votes: dict[str, Counter[UUID]] = defaultdict(Counter)
    claims: dict[UUID, set[str]] = defaultdict(set)
    labels: dict[str, str] = {}
    for row, fixture in pairs:
        for provider, name, team in (
            (row.home, row.home_name, fixture.home),
            (row.away, row.away_name, fixture.away),
        ):
            votes[provider][team] += 1
            claims[team].add(provider)
            labels[provider] = name
    groups = {
        provider: frozenset(counter)
        for provider, counter in votes.items()
        if sum(counter.values()) >= MIN_TEAM_FIXTURES
        and all(claims[team] == {provider} for team in counter)
        and (provider not in trusted or trusted[provider] in counter)
        and all(category(labels[provider]) == category(names.get(t, "")) for t in counter)
    }
    contradicted: set[str] = set()
    for row, fixture in pairs:
        home, away = groups.get(row.home), groups.get(row.away)
        if (
            home is not None
            and away is not None
            and not (fixture.home in home and fixture.away in away)
            and {fixture.home, fixture.away} & (home | away)
        ):
            contradicted |= {row.home, row.away}
    for provider in contradicted:
        groups.pop(provider, None)
    matched = [
        (row, fixture)
        for row, fixture in pairs
        if fixture.home in groups.get(row.home, ()) and fixture.away in groups.get(row.away, ())
    ]
    aligned = _unique_fixture_pairs(matched)
    conflicted = contradicted | {
        provider
        for provider, counter in votes.items()
        if provider not in groups
        and (
            any(claims[team] != {provider} for team in counter)
            or any(category(labels[provider]) != category(names.get(t, "")) for t in counter)
        )
    }
    touched = {row.match for row, _ in pairs}
    conflicts = {row.match for row, _ in pairs if {row.home, row.away} & conflicted}
    share = len(conflicts) / len(touched) if touched else 1.0
    if len(aligned) < MIN_COMPETITION_FIXTURES or share > MAX_CONFLICT_SHARE:
        return None
    evidence = {
        "rule": SCHEDULE_RULE,
        "mode": "SPLIT_GROUPS",
        "canonical_competition_id": str(root),
        "aligned_fixtures": len(aligned),
        "provider_fixtures_touching_competition": len(touched),
        "conflicting_fixtures": len(conflicts),
        "conflict_share": round(share, 4),
        "accepted_teams": len(groups),
        "conflicting_teams": sorted(conflicted),
        "min_team_fixtures": MIN_TEAM_FIXTURES,
        "min_competition_fixtures": MIN_COMPETITION_FIXTURES,
        "max_conflict_share": MAX_CONFLICT_SHARE,
    }
    alignment = Alignment(
        root, {}, sorted(aligned, key=lambda p: (p[0].kickoff, p[0].match)), "ALIGNED", evidence
    )
    # Copy teams are canonical team IDs; a group of just the team itself adds nothing.
    return alignment, {
        provider: sorted(str(team) for team in group)
        for provider, group in sorted(groups.items())
        if group != {UUID(provider)}
    }


_PROVISIONAL_COPIES = """
SELECT c.competition_id, c.name, COALESCE(c.geographic_scope, c.country, ''),
       count(f.fixture_id), min(f.kickoff_at), max(f.kickoff_at)
FROM football.product_competitions c
LEFT JOIN football.product_fixtures f ON f.competition_id = c.competition_id
WHERE c.metadata_status = 'PROVISIONAL'
  AND NOT football.product_competition_retired(c.competition_id)
  AND NOT EXISTS (SELECT 1 FROM football.competition_identity_redirects r
                  WHERE r.reversed_at IS NULL AND r.competition_id = c.competition_id)
GROUP BY c.competition_id
ORDER BY count(f.fixture_id) DESC, c.competition_id
"""

_VERIFIED_ROOTS = """
SELECT c.competition_id, c.name, COALESCE(c.geographic_scope, c.country, ''),
       count(f.fixture_id) AS fixtures,
       EXISTS (SELECT 1 FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id = m.provider_id
               WHERE m.competition_id = c.competition_id AND m.valid_to IS NULL
                 AND p.code = 'soccerway') AS has_soccerway
FROM football.product_competitions c
LEFT JOIN football.product_fixtures f ON f.competition_id = c.competition_id
WHERE c.metadata_status = 'VERIFIED'
  AND NOT football.product_competition_retired(c.competition_id)
  AND NOT EXISTS (SELECT 1 FROM football.competition_identity_redirects r
                  WHERE r.reversed_at IS NULL AND r.competition_id = c.competition_id)
GROUP BY c.competition_id
ORDER BY has_soccerway DESC, fixtures DESC, c.competition_id
"""

_FIXTURELESS_COPIES = """
SELECT c.competition_id, c.name, COALESCE(c.geographic_scope, c.country, '')
FROM football.product_competitions c
WHERE NOT football.product_competition_retired(c.competition_id)
  AND NOT EXISTS (SELECT 1 FROM football.competition_identity_redirects r
                  WHERE r.reversed_at IS NULL
                    AND c.competition_id IN (r.competition_id, r.root_competition_id))
  AND NOT EXISTS (SELECT 1 FROM football.product_fixtures f
                  WHERE f.competition_id = c.competition_id)
  AND NOT EXISTS (SELECT 1 FROM football.product_team_match_history h
                  WHERE h.competition_id = c.competition_id)
  AND NOT EXISTS (SELECT 1 FROM football.competition_provider_mappings m
                  JOIN football.providers p ON p.id = m.provider_id
                  WHERE m.competition_id = c.competition_id AND m.valid_to IS NULL
                    AND p.code = ANY(%(sync)s))
ORDER BY c.competition_id
"""


def _corroborated_small_overlap(connection: Connection[Any], copy_id: UUID, root_id: UUID) -> int:
    """Count exact-date/kickoff matches sharing a normalized team name between copy and root."""
    copy_rows = connection.execute(
        """SELECT (f.kickoff_at AT TIME ZONE 'UTC')::date, lower(h.name), lower(a.name)
           FROM football.product_fixtures f
           JOIN football.product_teams h ON h.team_id = f.home_team_id
           JOIN football.product_teams a ON a.team_id = f.away_team_id
           WHERE f.competition_id = %s""",
        (copy_id,),
    ).fetchall()
    if not copy_rows:
        return 0
    root_rows = connection.execute(
        """SELECT (f.kickoff_at AT TIME ZONE 'UTC')::date, lower(h.name), lower(a.name),
                  ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
                        WHERE x.team_id = f.home_team_id),
                  ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
                        WHERE x.team_id = f.away_team_id)
           FROM football.product_fixtures f
           JOIN football.product_teams h ON h.team_id = f.home_team_id
           JOIN football.product_teams a ON a.team_id = f.away_team_id
           WHERE f.competition_id = %s""",
        (root_id,),
    ).fetchall()
    root_teams: set[str] = set()
    root_by_day: dict[Any, list[tuple[set[str], set[str]]]] = defaultdict(list)
    for day, rh, ra, rha, raa in root_rows:
        h_set = {normalize_team_name(rh), *(rha or ())} - {""}
        a_set = {normalize_team_name(ra), *(raa or ())} - {""}
        root_teams |= h_set | a_set
        root_by_day[day].append((h_set, a_set))
    matched_fixtures = 0
    matched_teams = 0
    for day, ch, ca in copy_rows:
        nh, na = normalize_team_name(ch), normalize_team_name(ca)
        if nh in root_teams or na in root_teams:
            matched_teams += 1
        for h_set, a_set in root_by_day.get(day, ()):
            if (nh and nh in h_set) and (na and na in a_set):
                matched_fixtures += 1
                break
    return matched_fixtures if matched_fixtures > 0 else (1 if matched_teams >= 2 else 0)


def _verified_roots_by_slug(
    connection: Connection[Any], *, require_fixtures: bool = False
) -> dict[str, list[tuple[UUID, str, str, int, bool, set[Any]]]]:
    """Verified roots by country with every reading of their names and verified aliases."""
    by_slug: dict[str, list[tuple[UUID, str, str, int, bool, set[Any]]]] = defaultdict(list)
    aliases = CompetitionAliases.load(connection).names()
    for vid, vname, vgeo, vfix, has_sw in connection.execute(_VERIFIED_ROOTS).fetchall():
        if require_fixtures and int(vfix) <= 0:
            continue
        norm = normalize_canonical_competition("", vname, vgeo)
        slug = country_slug(norm.geographic_scope or vgeo)
        variants = competition_name_variants(norm.name, slug).union(
            *(competition_name_variants(alias, slug) for alias in aliases.get(vid, ()))
        )
        if variants:
            by_slug[slug].append((vid, norm.name, vgeo, int(vfix), bool(has_sw), variants))
    return by_slug


_CUPS = frozenset({"cup", "copa", "trophy"})


def _cup_beside_league(copy: CompetitionNameKey, reading: CompetitionNameKey, root: str) -> bool:
    """A cup named after a league ("QSL Cup") agrees with that league's acronym ("QSL"),
    because a source may drop "Cup". A root that names itself a league is not that cup."""
    own = competition_name_key(root).words
    return (
        bool(copy.words & _CUPS)
        and not reading.words & _CUPS
        and bool(own & {"league", "division"} and not own & _CUPS)
    )


def _provisional_redirect(
    connection: Connection[Any],
    row: tuple[Any, ...],
    by_slug: dict[str, list[tuple[UUID, str, str, int, bool, set[Any]]]],
) -> Redirect | None:
    cid, cname, cgeo, cfix, _min_k, _max_k = row
    norm = normalize_canonical_competition("", cname, cgeo)
    slug = country_slug(norm.geographic_scope or cgeo)
    cvariants = competition_name_variants(norm.name, slug)
    if not cvariants:
        return None
    matching_roots = [
        item
        for item in by_slug.get(slug, ())
        if any(
            names_agree(a, b) and not _cup_beside_league(a, b, item[1])
            for a in cvariants
            for b in item[5]
        )
    ]
    # A translated name needs shared matches, not only shared clubs.
    minimum = 1
    if not matching_roots and int(cfix) > 0:
        minimum = MIN_TRANSLATED_FIXTURES
        matching_roots = [
            item
            for item in by_slug.get(slug, ())
            if translated_names_agree(norm.name, item[1], slug)
        ]
    if not matching_roots:
        return None
    if int(cfix) == 0:
        if len(matching_roots) != 1:
            return None
        root_id, root_name, _, _, _, _ = matching_roots[0]
        return Redirect(
            cid,
            root_id,
            PROVISIONAL_CANONICAL_RULE,
            {
                "rule": PROVISIONAL_CANONICAL_RULE,
                "copy_name": cname,
                "root_name": root_name,
                "country_slug": slug,
                "copy_fixtures": 0,
            },
        )
    corroborated = [
        (root_id, root_name, rfix, has_sw, overlap)
        for root_id, root_name, _, rfix, has_sw, _ in matching_roots
        if rfix > 0
        and (overlap := _corroborated_small_overlap(connection, cid, root_id)) >= minimum
    ]
    if len(corroborated) != 1:
        return None
    root_id, root_name, rfix, has_sw, overlap = corroborated[0]
    return Redirect(
        cid,
        root_id,
        PROVISIONAL_CANONICAL_RULE,
        {
            "rule": PROVISIONAL_CANONICAL_RULE,
            "copy_name": cname,
            "root_name": root_name,
            "country_slug": slug,
            "copy_fixtures": int(cfix),
            "root_fixtures": rfix,
            "overlap_score": overlap,
            "has_soccerway": has_sw,
        },
    )


def provisional_canonical_candidates(
    connection: Connection[Any], competitions: Collection[UUID] | None = None
) -> list[Redirect]:
    """Redirect PROVISIONAL competitions (optionally only the named ones) whose normalized
    identity matches a VERIFIED root."""
    by_slug = _verified_roots_by_slug(connection)
    redirects: list[Redirect] = []
    for row in connection.execute(_PROVISIONAL_COPIES).fetchall():
        if competitions is not None and row[0] not in competitions:
            continue
        redirect = _provisional_redirect(connection, row, by_slug)
        if redirect is not None:
            redirects.append(redirect)
    return redirects


def fixtureless_duplicate_candidates(connection: Connection[Any]) -> list[Redirect]:
    """Redirect unsynced fixtureless season/duplicate copies to their unique VERIFIED root."""
    by_slug = _verified_roots_by_slug(connection, require_fixtures=True)
    redirects: list[Redirect] = []
    for cid, cname, cgeo in connection.execute(
        _FIXTURELESS_COPIES, {"sync": list(SYNC_PROVIDERS)}
    ).fetchall():
        norm = normalize_canonical_competition("", cname, cgeo)
        slug = country_slug(norm.geographic_scope or cgeo)
        cvariants = competition_name_variants(norm.name, slug)
        if not cvariants:
            continue
        matches = [
            item
            for item in by_slug.get(slug, ())
            if item[0] != cid and any(names_agree(a, b) for a in cvariants for b in item[5])
        ]
        if len(matches) == 1:
            root_id, root_name, _, rfix, _, _ = matches[0]
            redirects.append(
                Redirect(
                    cid,
                    root_id,
                    FIXTURELESS_DUPLICATE_RULE,
                    {
                        "rule": FIXTURELESS_DUPLICATE_RULE,
                        "copy_name": cname,
                        "root_name": root_name,
                        "country_slug": slug,
                        "root_fixtures": rfix,
                    },
                )
            )
    return redirects


_YEAR_EDITION_CANDIDATES = """
SELECT c.competition_id, c.name, COALESCE(c.geographic_scope, c.country, ''),
       c.metadata_status, COALESCE(c.season_label, ''),
       (SELECT count(*) FROM football.product_fixtures f WHERE f.competition_id = c.competition_id),
       EXISTS (SELECT 1 FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id = m.provider_id
               WHERE m.competition_id = c.competition_id AND m.valid_to IS NULL
                 AND p.code = ANY(%(sync)s)),
       EXISTS (SELECT 1 FROM football.competition_identity_redirects r2
               WHERE r2.reversed_at IS NULL AND r2.root_competition_id = c.competition_id)
FROM football.product_competitions c
WHERE NOT football.product_competition_retired(c.competition_id)
  AND NOT EXISTS (
      SELECT 1 FROM football.competition_identity_redirects r
      WHERE r.reversed_at IS NULL AND r.competition_id = c.competition_id
  )
"""


def _scope_key_for_edition(norm: Any, cgeo: str) -> tuple[str, str] | None:
    geo_value = (norm.geographic_scope or cgeo).strip()
    slug = country_slug(geo_value)
    if slug:
        return slug, slug
    if geo_value.casefold() in {"international", "world"}:
        return "international", ""
    return None


def _group_edition_redirects(
    key: CompetitionNameKey, items: list[tuple[Any, ...]]
) -> list[Redirect]:
    if len(items) < 2 or not any(item[7] is not None for item in items):
        return []
    verified_items = [item for item in items if item[3] == "VERIFIED"]
    if not verified_items or len([item for item in verified_items if item[7] is None]) > 1:
        return []
    ranked_roots = sorted(
        verified_items,
        key=lambda item: (item[7] is None, item[9], item[6], item[5], str(item[0])),
        reverse=True,
    )
    root = ranked_roots[0]
    root_id = root[0]
    redirects: list[Redirect] = []
    for copy in items:
        if copy[0] == root_id or copy[9]:
            continue
        copy_id, cname, _, _, season_label, fixture_count, _, edition, slug, _ = copy
        if edition is None:
            continue
        rule = PROVISIONAL_CANONICAL_RULE if fixture_count > 0 else FIXTURELESS_DUPLICATE_RULE
        redirects.append(
            Redirect(
                copy_id,
                root_id,
                rule,
                {
                    "rule": rule,
                    "subrule": YEAR_EDITION_SUBRULE,
                    "copy_name": cname,
                    "root_name": root[1],
                    "edition": edition,
                    "season_label": season_label or edition,
                    "country_slug": slug,
                    "markers": sorted(key.markers),
                    "copy_fixtures": fixture_count,
                    "root_fixtures": root[5],
                },
            )
        )
    return redirects


def year_edition_candidates(connection: Connection[Any]) -> list[Redirect]:
    """Redirect year-bearing edition competitions (e.g. 'Reykjavik Cup - 2027') to their
    unique verified canonical base competition in the same country, markers, and confederation."""
    rows = connection.execute(_YEAR_EDITION_CANDIDATES, {"sync": list(SYNC_PROVIDERS)}).fetchall()
    groups: dict[tuple[str, CompetitionNameKey], list[tuple[Any, ...]]] = {}
    for cid, cname, cgeo, status, season_label, fixture_count, has_sync, is_active_root in rows:
        norm = normalize_canonical_competition("", cname, cgeo)
        scoped = _scope_key_for_edition(norm, cgeo)
        if scoped is None:
            continue
        scope_key, slug = scoped
        key = competition_name_key(norm.name)
        if not key.words:
            continue
        if scope_key == "international" and len(key.words) < 2 and key.confederation is None:
            continue
        edition = norm.edition or extract_competition_edition(norm.name).edition
        groups.setdefault((scope_key, key), []).append(
            (
                cid,
                cname,
                cgeo,
                status,
                season_label,
                int(fixture_count),
                bool(has_sync),
                edition,
                slug,
                bool(is_active_root),
            )
        )
    return [
        redirect
        for (_, key), items in groups.items()
        for redirect in _group_edition_redirects(key, items)
    ]


def plan(connection: Connection[Any]) -> list[Redirect]:
    """Read-only: every redirect the rules prove now, one per copy."""
    found: dict[UUID, Redirect] = {}
    for redirect in [
        *crosswalk_candidates(connection),
        *year_edition_candidates(connection),
        *schedule_candidates(connection),
        *provisional_canonical_candidates(connection),
        *fixtureless_duplicate_candidates(connection),
    ]:
        found.setdefault(redirect.competition, redirect)
    roots = {redirect.root for redirect in found.values()}
    # One level only: a copy that is also another copy's root waits for the next pass.
    return [redirect for redirect in found.values() if redirect.competition not in roots]


def record_proven_copies(connection: Connection[Any]) -> dict[str, Any]:
    """Record every provisional copy's redirect the rules prove, without waiting for R08.

    R08 records redirects in its prepare stage, so while R08 waits or fails, copies such
    as Soccerway's "LaLiga" keep their fixtures apart from the verified competition's
    (57 such copies on 13 December 2026). Each redirect commits on its own; one refused
    by the database (another worker recorded it first) does not stop the others.
    """
    planned = [
        *year_edition_candidates(connection),
        *provisional_canonical_candidates(connection),
    ]
    deduped: dict[UUID, Redirect] = {}
    for redirect in planned:
        deduped.setdefault(redirect.competition, redirect)
    planned = list(deduped.values())
    connection.commit()
    roots = {redirect.root for redirect in planned}
    recorded, refused = 0, []
    for redirect in planned:
        if redirect.competition in roots:
            continue  # one level at a time, as plan()
        try:
            recorded += record(connection, [redirect])
        except psycopg.Error as error:
            refused.append({"competition_id": str(redirect.competition),
                            "sqlstate": error.sqlstate})  # fmt: skip
    return {"planned": len(planned), "recorded": recorded, "refused": refused[:20]}


def record(connection: Connection[Any], redirects: Sequence[Redirect]) -> int:
    recorded = 0
    for redirect in redirects:
        with connection.transaction():
            connection.execute(
                "SELECT football.record_competition_redirect(%s,%s,%s,%s,%s)",
                (
                    redirect.competition,
                    redirect.root,
                    redirect.rule,
                    Jsonb(redirect.evidence),
                    redirect.evidence_sha256,
                ),
            )
        recorded += 1
    return recorded
