"""Read-only inventory of retained product fixture identity collisions."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import asdict, replace
from datetime import timedelta
from itertools import batched, groupby
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

import psycopg
from psycopg import Connection, sql
from psycopg.rows import dict_row

from football.product.competition_structure import RoundStructure, StructureStatus, normalize_round
from football.product.fixture_same_event import same_event_edges
from football.product.identity_admission import RetainedIdentityVerifier
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.reviewed_schedule import trusted_api_football_fixture_schedules

PAIR_FIELDS = ("home_team_id", "away_team_id")


def _fixture_rows(connection: Connection[Any], page_size: int) -> Iterator[dict[str, Any]]:
    with connection.cursor("fixture_duplicate_audit", row_factory=dict_row) as cursor:
        cursor.itersize = page_size
        cursor.execute(
            """WITH potentially_corrected AS MATERIALIZED (
                 SELECT DISTINCT tm.team_id
                 FROM football.product_identity_admissions a
                 JOIN football.team_provider_mappings tm ON tm.id=a.mapping_id
                 WHERE a.entity_type='team' AND a.canonical_id<>tm.team_id
               )
               SELECT f.fixture_id,football.product_season_root(m.season_id) AS season_id,
                      f.competition_id,
                      f.kickoff_at,f.round_name,
                      CASE WHEN home.team_id IS NOT NULL THEN football.product_fixture_team_at(
                           f.fixture_id,f.home_team_id,statement_timestamp())
                           ELSE f.home_team_id END AS home_team_id,
                      CASE WHEN away.team_id IS NOT NULL THEN football.product_fixture_team_at(
                           f.fixture_id,f.away_team_id,statement_timestamp())
                           ELSE f.away_team_id END AS away_team_id
               FROM football.product_fixtures f
               JOIN football.matches m ON m.id=f.fixture_id
               LEFT JOIN potentially_corrected home ON home.team_id=f.home_team_id
               LEFT JOIN potentially_corrected away ON away.team_id=f.away_team_id
               ORDER BY home_team_id,away_team_id,f.kickoff_at,f.fixture_id"""
        )
        yield from cursor


def _possible_pair(left: dict[str, Any], right: dict[str, Any], window: timedelta) -> bool:
    gap = right["kickoff_at"] - left["kickoff_at"]
    if gap <= timedelta(days=1):
        return True
    if left["competition_id"] != right["competition_id"]:
        return False
    return gap <= window or (
        left["season_id"] == right["season_id"]
        and bool(left["round_name"])
        and _round_name(left["round_name"]) == _round_name(right["round_name"])
    )


def _structured_round_pair(
    left: dict[str, Any],
    right: dict[str, Any],
    rounds: dict[str | None, RoundStructure],
) -> bool:
    if left["competition_id"] != right["competition_id"] or left["season_id"] != right["season_id"]:
        return False
    first, second = rounds[left["round_name"]], rounds[right["round_name"]]
    return (
        first.status is StructureStatus.RECOGNIZED
        and (first.round_number is not None or first.knockout_stage is not None)
        and replace(first, raw=second.raw) == second
    )


def _round_name(value: str | None) -> str | None:
    return value.removeprefix("Regular Season - ") if value else None


def _occurrence_pairs(
    connection: Connection[Any],
    page_size: int,
    window: timedelta,
    counts: Counter[str],
    output: TextIO,
) -> Iterator[tuple[UUID, UUID]]:
    for _, group in groupby(
        _fixture_rows(connection, page_size), key=lambda row: tuple(row[k] for k in PAIR_FIELDS)
    ):
        rows = list(group)
        counts["fixture_rows"] += len(rows)
        counts["ordered_team_pairs"] += 1
        if len(rows) < 2:
            continue
        rounds = {label: normalize_round(label) for label in {row["round_name"] for row in rows}}
        for index, left in enumerate(rows):
            for right in rows[index + 1 :]:
                if _possible_pair(left, right, window):
                    yield tuple(sorted((left["fixture_id"], right["fixture_id"])))
                elif _structured_round_pair(left, right, rounds):
                    counts["structured_round_candidates"] += 1
                    _write_round_candidate(output, left, right, rounds)


def _write_round_candidate(
    output: TextIO,
    left: dict[str, Any],
    right: dict[str, Any],
    rounds: dict[str | None, RoundStructure],
) -> None:
    print(
        json.dumps(
            {
                "kind": "round_candidate",
                "competition_id": str(left["competition_id"]),
                "season_id": str(left["season_id"]),
                "round_rule_version": RoundStructure.rule_version,
                "members": [
                    {
                        "fixture_id": str(row["fixture_id"]),
                        "kickoff_at": row["kickoff_at"].isoformat(),
                        "round_structure": asdict(rounds[row["round_name"]]),
                    }
                    for row in (left, right)
                ],
            },
            sort_keys=True,
        ),
        file=output,
    )


def _native_pairs(connection: Connection[Any], page_size: int) -> Iterator[tuple[UUID, UUID]]:
    with connection.cursor("fixture_duplicate_native_audit") as cursor:
        cursor.itersize = page_size
        cursor.execute(
            """WITH reused_native AS (
                 SELECT array_agg(DISTINCT m.match_id) AS members
                 FROM football.match_provider_mappings m
                 JOIN football.product_fixtures f ON f.fixture_id=m.match_id
                 GROUP BY m.provider_id,m.provider_match_id
                 HAVING count(DISTINCT m.match_id)>1
               )
               SELECT a.id,b.id FROM reused_native
               CROSS JOIN LATERAL unnest(members) a(id)
               CROSS JOIN LATERAL unnest(members) b(id)
               WHERE a.id<b.id ORDER BY a.id,b.id"""
        )
        yield from cursor


def _clusters(edges: set[tuple[UUID, UUID]]) -> Iterator[list[UUID]]:
    links: dict[UUID, set[UUID]] = {}
    for left, right in edges:
        links.setdefault(left, set()).add(right)
        links.setdefault(right, set()).add(left)
    for start in sorted(links):
        if not links[start]:
            continue
        members: set[UUID] = set()
        pending = [start]
        while pending:
            fixture = pending.pop()
            if fixture in members:
                continue
            members.add(fixture)
            pending.extend(links[fixture])
            links[fixture].clear()
        yield sorted(members)


def _registrations(connection: Connection[Any], fixtures: list[UUID]) -> list[dict[str, Any]]:
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """SELECT m.match_id AS fixture_id,p.code AS provider,m.provider_match_id,
                      m.mapping_method,m.mapping_confidence,m.valid_from,m.valid_to,
                      m.source_snapshot_id,s.status AS snapshot_status,s.manifest_sha256,
                      s.manifest_path
               FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               LEFT JOIN football.source_snapshots s ON s.id=m.source_snapshot_id
               WHERE m.match_id=ANY(%s)
               ORDER BY m.match_id,p.code,m.provider_match_id,m.valid_from,m.id""",
            (fixtures,),
        ).fetchall()


def _references(connection: Connection[Any], fixtures: list[UUID]) -> dict[UUID, dict[str, int]]:
    keys = {
        "history": ("product_team_match_history", "fixture_id"),
        "forecasts": ("product_forecasts", "fixture_id"),
        "external_bindings": ("external_prediction_bindings", "fixture_id"),
        "context_refresh": ("product_context_report_refresh_work", "fixture_id"),
        "forecast_refresh": ("product_forecast_refresh_work", "fixture_id"),
        "live": ("product_provider_resource_observations", "canonical_fixture_id"),
    }
    references: dict[UUID, dict[str, int]] = {}
    for key, (table, column) in keys.items():
        field = sql.Identifier(column)
        rows = connection.execute(
            sql.SQL("SELECT {},count(*) FROM football.{} WHERE {}=ANY(%s) GROUP BY 1").format(
                field, sql.Identifier(table), field
            ),
            (fixtures,),
        )
        for fixture, count in rows:
            references.setdefault(fixture, {})[key] = count
    return references


def _schedule_proof(
    connection: Connection[Any],
    verifier: RetainedIdentityVerifier,
    fixtures: list[UUID],
) -> tuple[dict[str, Any] | None, str]:
    if len(fixtures) != 2:
        return None, "MULTIPLE_MEMBERS_REQUIRE_INDEPENDENT_LINKS"
    options = connection.execute(
        """SELECT DISTINCT m.provider_match_id,t.fixture_id,o.source_snapshot_id
           FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='fotmob'
           JOIN football.product_fixtures t ON t.fixture_id=ANY(%s) AND t.fixture_id<>m.match_id
           JOIN football.product_provider_fixture_observations o
             ON o.provider_code=p.code AND o.provider_match_id=m.provider_match_id
            AND o.kickoff_at=t.kickoff_at AND o.canonical_status='SCHEDULED'
           WHERE m.match_id=ANY(%s) AND m.valid_to IS NULL
           ORDER BY m.provider_match_id,t.fixture_id,o.source_snapshot_id""",
        (fixtures, fixtures),
    ).fetchall()
    sync = OperationalProviderSync(connection, verifier.root, provider_code="fotmob")
    blocker = "NO_RETAINED_NATIVE_SCHEDULE_LINK"
    for native, target, snapshot in options:
        try:
            proof = sync.preview_reviewed_mapping(
                native, target, source_snapshot_id=snapshot, verifier=verifier
            )
        except (ValueError, OSError) as error:
            blocker = str(error)
            continue
        if proof.get("schedule_move"):
            return proof, ""
    return None, blocker


def _distinct_league_occurrences(
    connection: Connection[Any], verifier: RetainedIdentityVerifier, fixtures: list[UUID]
) -> dict[str, Any] | None:
    if len(fixtures) != 2:
        return None
    first, second = (
        trusted_api_football_fixture_schedules(connection, verifier, f) for f in fixtures
    )
    if len(first) != 1 or len(second) != 1:
        return None
    snapshot, left = first[0]
    other_snapshot, right = second[0]
    if (
        snapshot != other_snapshot
        or left.native_context[0] == right.native_context[0]
        or left.native_context[1:] != right.native_context[1:]
        or left.season != right.season
        or left.round_name == right.round_name
        or not (left.round_name.isdecimal() and right.round_name.isdecimal())
    ):
        return None
    return {
        "source_snapshot_id": snapshot,
        "sha256": left.sha256,
        "season": left.season,
        "provider_match_ids": [left.native_context[0], right.native_context[0]],
        "distinct_rounds": [left.round_name, right.round_name],
    }


def _cluster_page(
    connection: Connection[Any],
    verifier: RetainedIdentityVerifier,
    clusters: tuple[list[UUID], ...],
    references: dict[UUID, dict[str, int]],
) -> Iterator[dict[str, Any]]:
    fixtures = [fixture for cluster in clusters for fixture in cluster]
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT f.*,football.product_season_root(m.season_id) AS season_id,
                      raw.competition_id AS stored_competition_id,
                      raw.home_team_id AS stored_home_team_id,
                      raw.away_team_id AS stored_away_team_id,
                      ht.name AS home,at.name AS away
               FROM football.product_effective_fixtures f
               JOIN football.matches m ON m.id=f.fixture_id
               JOIN football.product_fixtures raw ON raw.fixture_id=f.fixture_id
               LEFT JOIN football.product_teams ht ON ht.team_id=f.home_team_id
               LEFT JOIN football.product_teams at ON at.team_id=f.away_team_id
               WHERE f.fixture_id=ANY(%s) ORDER BY f.fixture_id""",
            (fixtures,),
        ).fetchall()
        resolutions = cursor.execute(
            """SELECT * FROM football.fixture_identity_resolutions
               WHERE member_fixture_id=ANY(%s) ORDER BY member_fixture_id,created_at""",
            (fixtures,),
        ).fetchall()
    fixture_rows = {row["fixture_id"]: row for row in rows}
    resolutions_by_member: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for resolution in resolutions:
        resolutions_by_member[resolution["member_fixture_id"]].append(resolution)
    mappings_by_fixture: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for mapping in _registrations(connection, fixtures):
        mappings_by_fixture[mapping["fixture_id"]].append(mapping)
    for cluster in clusters:
        yield _cluster(
            connection,
            verifier,
            cluster,
            [fixture_rows[fixture] for fixture in cluster],
            [row for fixture in cluster for row in resolutions_by_member[fixture]],
            [row for fixture in cluster for row in mappings_by_fixture[fixture]],
            {str(fixture): references.get(fixture, {}) for fixture in cluster},
        )


def _cluster(
    connection: Connection[Any],
    verifier: RetainedIdentityVerifier,
    fixtures: list[UUID],
    rows: list[dict[str, Any]],
    resolutions: list[dict[str, Any]],
    mappings: list[dict[str, Any]],
    references: dict[str, dict[str, int]],
) -> dict[str, Any]:
    active_members = {
        row["member_fixture_id"]
        for row in resolutions
        if row["active"]
        and row["resolution_status"] == "DUPLICATE_RESOLVED"
        and row["representative_fixture_id"] in fixtures
        and row["member_fixture_id"] != row["representative_fixture_id"]
    }
    if len(active_members) == len(fixtures) - 1:
        proof, blocker, classification = None, None, "RESOLVED"
    else:
        proof, blocker = _schedule_proof(connection, verifier, fixtures)
        classification = "CONFIRMED_DUPLICATE" if proof else "UNRESOLVED"
        if proof is None and all(row["round_name"] for row in rows):
            distinct = _distinct_league_occurrences(connection, verifier, fixtures)
            if distinct is not None:
                proof, blocker, classification = distinct, None, "LEGITIMATE_DISTINCT"
    return {
        "kind": "cluster",
        "classification": classification,
        "blocker": blocker,
        "fixtures": rows,
        "round_structure": {
            str(row["fixture_id"]): asdict(normalize_round(row["round_name"])) for row in rows
        },
        "round_rule_version": RoundStructure.rule_version,
        "mappings": mappings,
        "resolutions": resolutions,
        "references": references,
        "proof": proof,
    }


def audit_fixture_duplicates(
    connection: Connection[Any], root: Path, output: TextIO, page_size: int, days: int
) -> None:
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    counts: Counter[str] = Counter()
    # Semantic-only candidates are reported separately. Adding their edges to the
    # existing proof clusters could make a previously classified pair unverifiable.
    edges = set(_occurrence_pairs(connection, page_size, timedelta(days=days), counts, output))
    edges.update(_native_pairs(connection, page_size))
    # Same kickoff and one shared team: catches pairs split by an unlinked team ID.
    edges.update(same_event_edges(connection))
    verifier = RetainedIdentityVerifier(root)
    references = _references(connection, sorted({fixture for edge in edges for fixture in edge}))
    for page in batched(_clusters(edges), page_size, strict=False):
        for item in _cluster_page(connection, verifier, page, references):
            counts[item["classification"]] += 1
            print(json.dumps(item, default=str, sort_keys=True), file=output)
    sources = connection.execute(
        """SELECT p.code,count(s.id),min(s.acquired_at),max(s.acquired_at)
           FROM football.providers p LEFT JOIN football.source_snapshots s ON s.provider_id=p.id
           GROUP BY p.code ORDER BY p.code"""
    ).fetchall()
    structured_candidates = counts.pop("structured_round_candidates", 0)
    print(
        json.dumps(
            {
                "kind": "summary",
                "counts": dict(counts),
                "candidate_edges": len(edges),
                "structured_round_candidates": structured_candidates,
                "same_competition_window_days": days,
                "cross_competition_window_days": 1,
                "source_registrations": sources,
                "gaps": [
                    "Rows outside product fixtures",
                    "Unlinked identities sharing neither team, nor a native match ID",
                    "Long moves without round or native links",
                ],
            },
            default=str,
            sort_keys=True,
        ),
        file=output,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--data-root", default=os.environ.get("FOOTBALL_DATA_ROOT"), type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--page-size", default=500, type=int)
    parser.add_argument("--days", default=7, type=int)
    args = parser.parse_args(argv)
    if not args.database_url or not args.data_root or not 1 <= args.page_size <= 2000:
        parser.error("database URL, data root and page size between 1 and 2000 required")
    if not 1 <= args.days <= 31:
        parser.error("--days must be between 1 and 31")
    with psycopg.connect(args.database_url) as connection, args.output.open("x") as output:
        audit_fixture_duplicates(connection, args.data_root, output, args.page_size, args.days)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
