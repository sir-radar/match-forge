"""Read-only identity diagnostics: where stored identities disagree or are unresolved.

The report applies the shared rule (``same-identity-v1``) to every pair of team IDs that
settled duplicate fixtures join but no merge does, and groups them the way a merge would.
A group is ``CONFLICTING`` when its links join two teams that direct evidence says
differ (they played each other, are different kinds of side, or their countries
disagree). Nothing is written; proposed groups are evidence for review, not merges.

Locally: ``python -m football.identity.audit --database-url URL``. On the operating
database: ``uv run python -m scripts.identity_audit``, which runs the same queries
through the bounded read-only path of ``make operating-sql``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID

import psycopg

from football.identity.countries import country_keys
from football.identity.decisions import RESOLVER_VERSION, Outcome
from football.identity.evidence import (
    MERGES_SQL,
    SETTLED_SQL,
    IdentityGraph,
    Target,
    build_graph,
    same_team,
)
from football.identity.names import normalize_team_name

SAMPLES = 25
# Evidence that two teams differ; a group joining such a pair must not be merged.
DIFFERENT = frozenset({"PLAYED_EACH_OTHER", "SQUAD_SIDE", "COUNTRY_DIFFERS"})

_TOTALS_SQL = """SELECT
 (SELECT count(*) FROM football.product_teams) AS team_records,
 (SELECT count(*) FROM football.product_teams
   WHERE football.product_team_merge_at(team_id, statement_timestamp()) = team_id) AS teams,
 (SELECT count(*) FROM football.product_competitions) AS competition_records,
 (SELECT count(*) FROM football.product_competitions
   WHERE football.product_competition_root(competition_id) = competition_id) AS competitions,
 (SELECT count(*) FROM football.team_provider_mappings WHERE valid_to IS NULL)
   AS team_mappings,
 (SELECT count(*) FROM football.competition_provider_mappings WHERE valid_to IS NULL)
   AS competition_mappings,
 (SELECT count(*) FROM football.product_teams t WHERE NOT EXISTS (
   SELECT 1 FROM football.team_provider_mappings m
   WHERE m.team_id = t.team_id AND m.valid_to IS NULL)) AS teams_without_mapping,
 (SELECT count(*) FROM football.product_competitions c WHERE NOT EXISTS (
   SELECT 1 FROM football.competition_provider_mappings m
   WHERE m.competition_id = c.competition_id AND m.valid_to IS NULL))
   AS competitions_without_mapping,
 (SELECT count(*) FROM football.product_team_aliases
   WHERE football.product_team_merge_at(team_id, statement_timestamp()) <> team_id)
   AS provider_aliases_on_merged_teams,
 (SELECT count(*) FROM football.product_team_aliases a
   JOIN football.providers p ON p.code = a.provider_code
   JOIN football.product_effective_team_mappings m
     ON m.provider_id = p.id AND m.provider_team_id = a.provider_team_id AND m.valid_to IS NULL
   WHERE football.product_team_merge_at(a.team_id, statement_timestamp())
      <> football.product_team_merge_at(m.effective_team_id, statement_timestamp()))
   AS provider_alias_mapping_disagreements"""
_TEAMS_SQL = "SELECT team_id, name FROM football.product_teams"
_COUNTRIES_SQL = """SELECT t.team_id, t.country FROM football.product_teams t
WHERE t.country IS NOT NULL
UNION
SELECT side.team_id, COALESCE(pc.geographic_scope, pc.country)
FROM football.product_fixtures f
JOIN football.product_competitions pc ON pc.competition_id = f.competition_id
CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) side(team_id)
WHERE pc.competition_type = 'LEAGUE'"""
# Settled duplicates filed under two competitions that no redirect joins.
_COMPETITION_SQL = """SELECT football.product_competition_root(m.competition_id) AS member_root,
       football.product_competition_root(p.competition_id) AS representative_root,
       count(*) AS settled
FROM football.fixture_identity_resolutions r
JOIN football.product_fixtures m ON m.fixture_id = r.member_fixture_id
JOIN football.product_fixtures p ON p.fixture_id = r.representative_fixture_id
WHERE r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
  AND football.product_competition_root(m.competition_id)
   <> football.product_competition_root(p.competition_id)
GROUP BY 1, 2"""
_COMPETITION_NAMES_SQL = "SELECT competition_id, country, name FROM football.product_competitions"


def _uuid(value: str) -> UUID:
    return UUID(value)


def _text(value: str) -> str:
    return value


def _flag(value: bool) -> bool:
    return value


Parser = Callable[[Any], Any]
QUERIES: dict[str, tuple[str, tuple[Parser, ...]]] = {
    "totals": (_TOTALS_SQL, (int,) * 10),
    "merges": (MERGES_SQL, (_uuid, _uuid, _text, _uuid)),
    "settled": (SETTLED_SQL, (_uuid, _uuid, int, _uuid, _flag)),
    "teams": (_TEAMS_SQL, (_uuid, _text)),
    "countries": (_COUNTRIES_SQL, (_uuid, _text)),
    "competition_pairs": (_COMPETITION_SQL, (_uuid, _uuid, int)),
    "competition_names": (_COMPETITION_NAMES_SQL, (_uuid, _text, _text)),
}
Rows = Mapping[str, Sequence[Sequence[Any]]]


def read_database(connection: psycopg.Connection[Any]) -> tuple[dict[str, list[Any]], list[str]]:
    rows: dict[str, list[Any]] = {}
    columns: list[str] = []
    for name, (sql, _) in QUERIES.items():
        cursor = connection.execute(sql)
        rows[name] = cursor.fetchall()
        if name == "totals":
            columns = [column.name for column in cursor.description or ()]
    return rows, columns


def exported_sql(sql: str) -> str:
    """One query as a single JSON value, so any text (tabs, newlines) survives export."""
    return f"SELECT coalesce(json_agg(q), '[]')::text AS rows FROM ({sql}) q"


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("an exported query repeats a column name")
    return record


def read_exported(texts: Mapping[str, str]) -> tuple[dict[str, list[Any]], list[str]]:
    """Read each ``exported_sql`` result as ``make operating-sql`` prints it."""
    rows: dict[str, list[Any]] = {}
    columns: list[str] = []
    for name, (_, parsers) in QUERIES.items():
        header, _, body = texts[name].partition("\n")
        if header != "rows" or "... stopped after" in body:
            raise ValueError(f"{name} export is incomplete")
        records = json.loads(body, object_pairs_hook=_unique_keys)
        if name == "totals":
            columns = list(records[0])
        rows[name] = [
            tuple(
                None if raw is None else parse(raw)
                for parse, raw in zip(parsers, record.values(), strict=True)
            )
            for record in records
        ]
    return rows, columns


def report(rows: Rows, total_columns: Sequence[str]) -> dict[str, Any]:
    names = {team: name for team, name in rows["teams"]}
    graph = build_graph(rows["merges"], rows["settled"], names)
    roots = _merge_roots(rows["merges"])
    countries: dict[UUID, set[str]] = defaultdict(set)
    for team, country in rows["countries"]:
        countries[team] |= country_keys(country)
    return {
        "rule": RESOLVER_VERSION,
        "totals": dict(zip(total_columns, rows["totals"][0], strict=True)),
        "team_duplicates": _team_duplicates(graph, roots, countries),
        "competition_duplicates": _competition_duplicates(rows),
    }


def _merge_roots(merge_rows: Iterable[Sequence[Any]]) -> dict[UUID, UUID]:
    return {
        absorbed: survivor
        for absorbed, survivor, disposition, _ in merge_rows
        if disposition == "MERGED"
    }


def _team_duplicates(
    graph: IdentityGraph, roots: Mapping[UUID, UUID], countries: Mapping[UUID, set[str]]
) -> dict[str, Any]:
    def root(team: UUID) -> UUID:
        return roots.get(team, team)

    decisions: dict[frozenset[UUID], Any] = {}
    for team, others in graph.fixtures.items():
        for other in others:
            pair = frozenset((team, other))
            if pair in decisions or root(team) == root(other):
                continue
            target = Target(
                str(other),
                frozenset({other}),
                frozenset(countries.get(other, ())),
                frozenset({normalize_team_name(graph.names.get(other, ""))}),
                pair in graph.met,
            )
            decisions[pair] = same_team(graph, team, target, frozenset(countries.get(team, ())))
    reasons = Counter(d.reason for d in decisions.values() if d.outcome is Outcome.AMBIGUOUS)
    linked = [pair for pair, d in decisions.items() if d.outcome is Outcome.RESOLVED]
    groups = _groups(root, linked)
    different = {pair for pair, d in decisions.items() if d.reason in DIFFERENT}
    group_rows: list[dict[str, Any]] = []
    for members in groups:
        clash = sorted([sorted(map(str, pair)) for pair in different if pair <= members], key=str)
        group_rows.append(
            {
                "outcome": Outcome.CONFLICTING.value if clash else Outcome.RESOLVED.value,
                "team_ids": sorted(map(str, members)),
                "identities": len({root(team) for team in members}),
                "names": sorted({graph.names.get(team, "?") for team in members}),
                "differing_pairs": clash,
            }
        )
    group_rows.sort(key=lambda row: (-len(row["team_ids"]), row["names"]))
    clean = [row for row in group_rows if row["outcome"] == Outcome.RESOLVED.value]
    conflicting = [row for row in group_rows if row["outcome"] != Outcome.RESOLVED.value]
    return {
        "unmerged_pairs": len(decisions),
        "pairs_resolved_by_evidence": len(linked),
        "pairs_held": dict(sorted(reasons.items())),
        "pairs_without_evidence": sum(
            1 for d in decisions.values() if d.outcome is Outcome.NO_MATCH
        ),
        "groups": len(group_rows),
        "groups_resolvable": len(clean),
        "groups_conflicting": len(conflicting),
        "identities_in_resolvable_groups": sum(row["identities"] for row in clean),
        "redundant_identities": sum(row["identities"] - 1 for row in clean),
        "resolvable_samples": clean[:SAMPLES],
        "conflicting_samples": conflicting[:SAMPLES],
    }


def _groups(root: Callable[[UUID], UUID], pairs: Iterable[frozenset[UUID]]) -> list[set[UUID]]:
    """Connected teams, joined by evidence and by merges already in force."""
    parent: dict[UUID, UUID] = {}

    def find(team: UUID) -> UUID:
        parent.setdefault(team, team)
        while parent[team] != team:
            parent[team] = parent[parent[team]]
            team = parent[team]
        return team

    for pair in pairs:
        left, right = sorted(pair, key=str)
        for team in pair:
            parent[find(team)] = find(root(team))
        parent[find(left)] = find(right)
    found: dict[UUID, set[UUID]] = defaultdict(set)
    for team in list(parent):
        found[find(team)].add(team)
    return [members for members in found.values() if len(members) > 1]


def _competition_duplicates(rows: Rows) -> dict[str, Any]:
    names = {
        competition: (country, name) for competition, country, name in rows["competition_names"]
    }
    pairs: Counter[frozenset[UUID]] = Counter()
    for left, right, count in rows["competition_pairs"]:
        pairs[frozenset((left, right))] += count
    samples = [
        {
            "competition_ids": sorted(map(str, pair)),
            "names": sorted(" / ".join(filter(None, names.get(c, ("?", "?")))) for c in pair),
            "settled_duplicates": count,
        }
        for pair, count in pairs.most_common(SAMPLES)
    ]
    return {"unredirected_pairs": len(pairs), "samples": samples}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args(argv)
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        rows, columns = read_database(connection)
    print_report(rows, columns)
    return 0


def print_report(rows: Rows, columns: Sequence[str]) -> None:
    json.dump(report(rows, columns), sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    raise SystemExit(main())
