"""Count-statistics coverage per competition, season and resource (V3 R09_STATS).

Two denominators, never mixed:

- ``VERIFIED_FIXTURES``: eligible qualified history (`product_eligible_history_at`)
  per competition and canonical season ID, with dates shown when available;
- ``OFFICIAL_ORGANIZER_SCHEDULE`` (R08): the official results of an enabled official
  scope (`official_coverage`), with statistics counted over the fixtures those
  results matched. A competition without an enabled official schedule has an
  unknown official denominator and is reported as such, never as complete or zero.

Each fixture-resource is classified by its effective decision
(`fixture_statistic_facts_at`): ``WITH_VALUE`` (ACCEPTED or SINGLE_SOURCE),
``DISPUTED``, ``NOT_COMPARABLE`` or ``NO_FINAL_EVIDENCE`` (no decision). Missing is
never zero, and ACCEPTED (independently corroborated) is reported apart from
SINGLE_SOURCE. This module only reads.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg import Connection

RESOURCES = (
    "corners",
    "yellow_cards",
    "red_cards",
    "second_yellow_red_cards",
    "straight_red_cards",
)
CLASSES = ("ACCEPTED", "SINGLE_SOURCE", "DISPUTED", "NOT_COMPARABLE", "NO_FINAL_EVIDENCE")

VERIFIED_SQL = """
WITH h AS (
    SELECT e.fixture_id, e.competition_id, m.season_id
    FROM football.product_eligible_history_at(%(now)s) e
    JOIN football.matches m ON m.id = e.fixture_id
), d AS (
    SELECT fixture_id, metric, disposition
    FROM football.fixture_statistic_facts_at(%(now)s) WHERE period = 'FULL_MATCH'
)
SELECT h.competition_id, coalesce(c.name, h.competition_id::text), h.season_id,
       coalesce(to_char(s.start_date, 'YYYY') || CASE
                  WHEN extract(year FROM s.start_date) = extract(year FROM s.end_date) THEN ''
                  ELSE '/' || to_char(s.end_date, 'YY') END, 'UNKNOWN'),
       r.metric, coalesce(d.disposition, 'NO_FINAL_EVIDENCE'), count(*)
FROM h
CROSS JOIN unnest(%(resources)s::text[]) AS r(metric)
LEFT JOIN d ON d.fixture_id = h.fixture_id AND d.metric = r.metric
LEFT JOIN football.seasons s ON s.id = h.season_id
LEFT JOIN football.product_competitions c ON c.competition_id = h.competition_id
GROUP BY 1, 2, 3, 4, 5, 6
"""

OFFICIAL_FIXTURES_SQL = """
WITH latest AS (
    SELECT DISTINCT ON (official_match_key) fixture_id
    FROM football.official_result_decisions
    WHERE publisher_code = %(publisher)s AND scope_code = %(scope)s
    ORDER BY official_match_key, decided_at DESC, decision_id DESC
), d AS (
    SELECT fixture_id, metric, disposition
    FROM football.fixture_statistic_facts_at(%(now)s) WHERE period = 'FULL_MATCH'
)
SELECT (f.kickoff_at AT TIME ZONE 'UTC')::date, r.metric,
       coalesce(d.disposition, 'NO_FINAL_EVIDENCE'), count(*)
FROM latest l
JOIN football.product_fixtures f ON f.fixture_id = l.fixture_id
CROSS JOIN unnest(%(resources)s::text[]) AS r(metric)
LEFT JOIN d ON d.fixture_id = l.fixture_id AND d.metric = r.metric
WHERE l.fixture_id IS NOT NULL
GROUP BY 1, 2, 3
"""


def _row(counts: Mapping[str, int], denominator: int | None) -> dict[str, Any]:
    with_value = counts.get("ACCEPTED", 0) + counts.get("SINGLE_SOURCE", 0)
    return {
        **{name.lower(): counts.get(name, 0) for name in CLASSES},
        "with_value": with_value,
        "share_with_value": round(with_value / denominator, 4) if denominator else None,
        "share_accepted": (
            round(counts.get("ACCEPTED", 0) / denominator, 4) if denominator else None
        ),
    }


def summarize_verified(rows: Iterable[tuple[Any, ...]]) -> dict[str, Any]:
    """Group coverage rows by competition and canonical season."""
    scopes: dict[tuple[str, str, str, str], dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    totals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for competition, name, season_id, season, metric, klass, count in rows:
        scope = (str(name), str(competition), str(season), str(season_id))
        scopes[scope][metric][klass] = int(count)
        totals[metric][klass] += int(count)
    out = []
    for (name, competition, season, season_id), metrics in sorted(scopes.items()):
        fixtures = sum(next(iter(metrics.values())).values())
        out.append(
            {
                "competition_id": competition,
                "competition": name,
                "season_id": season_id,
                "season": season,
                "verified_fixtures": fixtures,
                "resources": {m: _row(metrics.get(m, {}), fixtures) for m in RESOURCES},
            }
        )
    fixtures_total = sum(next(iter(totals.values())).values()) if totals else 0
    return {
        "denominator": "VERIFIED_FIXTURES",
        "verified_fixtures": fixtures_total,
        "totals": {m: _row(totals.get(m, {}), fixtures_total) for m in RESOURCES},
        "competition_seasons": out,
    }


def _official(connection: Connection[Any], data_root: Path, now: datetime) -> dict[str, Any]:
    from football.product.official_coverage import _scopes, _season_of, _seasons, official_coverage

    report = official_coverage(connection, data_root)
    expected = {
        (scope["scope"], season["season"]): season["expected"]
        for scope in report["scopes"]
        for season in scope["seasons"]
    }
    rows = []
    for scope in _scopes(connection):
        name = f"{scope['publisher_code']}/{scope['scope_code']}"
        seasons = _seasons(connection, scope["competition_id"])
        by_season: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
        for day, metric, klass, count in connection.execute(
            OFFICIAL_FIXTURES_SQL,
            {
                "publisher": scope["publisher_code"],
                "scope": scope["scope_code"],
                "now": now,
                "resources": list(RESOURCES),
            },
        ).fetchall():
            label = _season_of(day, seasons)[2]
            by_season[label][metric][klass] = by_season[label][metric].get(klass, 0) + count
        for label in sorted({s for (n, s) in expected if n == name} | set(by_season)):
            denominator = expected.get((name, label))
            metrics = by_season.get(label, {})
            matched = sum(next(iter(metrics.values())).values()) if metrics else 0
            rows.append(
                {
                    "scope": name,
                    "competition_id": str(scope["competition_id"]),
                    "season": label,
                    "official_results": denominator,
                    "matched_fixtures": matched,
                    "resources": {m: _row(metrics.get(m, {}), denominator) for m in RESOURCES},
                }
            )
    return {
        "denominator": report["denominator"],
        "scope_seasons": rows,
        "competitions_measured": report["competitions_measured"],
        "competitions_with_unknown_denominator": report["competitions_with_unknown_denominator"],
    }


def statistics_coverage(connection: Connection[Any], data_root: Path) -> dict[str, Any]:
    now = datetime.now(UTC)
    verified = summarize_verified(
        connection.execute(VERIFIED_SQL, {"now": now, "resources": list(RESOURCES)}).fetchall()
    )
    return {
        "generated_at": now.isoformat(),
        "classes": list(CLASSES),
        "verified": verified,
        "official": _official(connection, data_root, now),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    import psycopg

    parser = argparse.ArgumentParser(description="Report count-statistics coverage (read-only).")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument(
        "--data-root", type=Path, default=Path(os.environ.get("FOOTBALL_DATA_ROOT", "data"))
    )
    parser.add_argument("--output", type=Path, help="write the report JSON here")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("DATABASE_URL is required")
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        report = statistics_coverage(connection, args.data_root)
    text = json.dumps(report, indent=1) + "\n"
    if args.output:
        args.output.write_text(text)
    print(json.dumps({"verified_totals": report["verified"]["totals"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
