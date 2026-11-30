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
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.competition_identity import competition_markers, competition_name_key
from football.product.domain import normalize_team_name
from football.product.schedule_corroboration import PAIR_WINDOW, Canonical, Observed, align

DECISION = "RESOLVE_REMAINING_TEAM_IDENTITY_HOLDS_V1"
CROSSWALK_RULE = "crosswalk_successor_v1"
SCHEDULE_RULE = "schedule_corroborated_competition_v1"
# The schedule corroboration competition thresholds (schedule_corroboration.py).
MIN_ALIGNED_FIXTURES = 5
MAX_CONFLICT_SHARE = 0.2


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
_YEAR = re.compile(r"(19|20)\d\d|\d\d")
# Providers whose open mappings mark the competition the live product syncs into.
_SYNC_PROVIDERS = ("fotmob", "pitchapi", "soccerway", "api_football")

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
  AND NOT EXISTS (SELECT 1 FROM football.competition_identity_redirects r
                  WHERE r.reversed_at IS NULL
                    AND c.competition_id IN (r.competition_id, r.root_competition_id))
GROUP BY c.competition_id
"""

_FIXTURES = """
SELECT f.fixture_id, f.competition_id, f.kickoff_at,
       football.product_team_merge_at(f.home_team_id, statement_timestamp()),
       football.product_team_merge_at(f.away_team_id, statement_timestamp()),
       h.name, a.name,
       ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
             WHERE x.team_id = f.home_team_id),
       ARRAY(SELECT x.normalized_name FROM football.product_team_aliases x
             WHERE x.team_id = f.away_team_id)
FROM football.product_fixtures f
JOIN football.product_teams h ON h.team_id = f.home_team_id
JOIN football.product_teams a ON a.team_id = f.away_team_id
WHERE f.competition_id = %(competition)s AND f.identity_status = 'VERIFIED'
  AND f.kickoff_at BETWEEN %(lo)s AND %(hi)s
"""


def _words(name: str, country: str) -> frozenset[str]:
    """Name words without the country, season years and the ``uefa`` prefix."""
    drop = set(competition_name_key(country).words) | {"uefa"}
    return frozenset(
        word
        for word in competition_name_key(name).words
        if word not in drop and not _YEAR.fullmatch(word)
    )


def _proposals(rows: list[tuple[Any, ...]]) -> list[tuple[tuple[Any, ...], tuple[Any, ...]]]:
    """Names only propose: same country scope and markers, one name's words inside the
    other's, overlapping fixture dates. The schedule decides."""
    proposed = []
    for index, left in enumerate(rows):
        for right in rows[index + 1 :]:
            countries = {left[2].casefold(), right[2].casefold()}
            if len(countries - _ANY_COUNTRY) > 1:
                continue
            if competition_markers(left[1]) != competition_markers(right[1]):
                continue
            lw, rw = _words(left[1], left[2]), _words(right[1], right[2])
            if not lw or not rw or not (lw <= rw or rw <= lw):
                continue
            if left[5] < right[4] or right[5] < left[4]:
                continue
            proposed.append((left, right))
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
    connection: Connection[Any], competition: UUID, lo: Any, hi: Any
) -> list[tuple[Any, ...]]:
    return connection.execute(
        _FIXTURES, {"competition": competition, "lo": lo, "hi": hi}
    ).fetchall()


def schedule_candidates(connection: Connection[Any]) -> list[Redirect]:
    """``schedule_corroborated_competition_v1``: the copy's fixtures, read as provider
    observations with its teams as native IDs, align with the root's fixtures under
    the schedule corroboration contract (``align``): at least five aligned fixtures,
    every accepted team with at least three, no more than 20% conflicting, category
    markers agreeing, one-to-one teams. The aligned team pairs are recorded as
    evidence and become team identity candidates.
    """
    rows = connection.execute(_COMPETITIONS, {"sync": list(_SYNC_PROVIDERS)}).fetchall()
    redirects: list[Redirect] = []
    for left, right in _proposals(rows):
        ordered = _root_and_copy(left, right)
        if ordered is None:
            continue
        root, copy = ordered
        lo = max(root[4], copy[4]) - PAIR_WINDOW
        hi = min(root[5], copy[5]) + PAIR_WINDOW
        observed_rows = _load(connection, copy[0], lo, hi)
        canonical_rows = _load(connection, root[0], lo, hi)
        observed = [
            Observed(str(r[0]), str(r[3]), r[5], str(r[4]), r[6], r[2]) for r in observed_rows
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
        if alignment.reason != "ALIGNED" or alignment.competition_id != root[0]:
            continue
        teams = {
            native: str(team)
            for native, team in sorted(alignment.teams.items())
            if native != str(team)
        }
        redirects.append(
            Redirect(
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
                },
            )
        )
    return redirects


def team_pairs(connection: Connection[Any]) -> list[tuple[UUID, UUID]]:
    """Team pairs proven one-to-one by active schedule-corroborated redirects."""
    return [
        (UUID(copy), UUID(root))
        for (evidence,) in connection.execute(
            """SELECT evidence FROM football.competition_identity_redirects
               WHERE reversed_at IS NULL AND rule = %s""",
            (SCHEDULE_RULE,),
        )
        for copy, root in (evidence.get("team_pairs") or {}).items()
    ]


def plan(connection: Connection[Any]) -> list[Redirect]:
    """Read-only: every redirect the rules prove now, one per copy."""
    found: dict[UUID, Redirect] = {}
    for redirect in [*crosswalk_candidates(connection), *schedule_candidates(connection)]:
        found.setdefault(redirect.competition, redirect)
    roots = {redirect.root for redirect in found.values()}
    # One level only: a copy that is also another copy's root waits for the next pass.
    return [redirect for redirect in found.values() if redirect.competition not in roots]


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
