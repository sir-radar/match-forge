"""Coverage measured against an independent denominator: official organizer schedules (V3 R08).

The expected inventory of a competition season is the set of final results its
organizer publishes, read from the retained official snapshots, which come from
neither FotMob, PitchAPI nor Soccerway. Every official result counts once (the
newest snapshot's record wins) and is classified by the latest reconciliation
decision recorded for it:

- ``MATCHED``: the decision bound it to a MatchForge fixture;
- ``UNMATCHED``, ``AMBIGUOUS``: no or several candidate fixtures;
- ``UNDECIDED``: no decision recorded yet.

``matchforge_finished`` counts the competition's finished MatchForge fixtures in the
season, and ``missing_lower_bound`` (official results minus that count, at least 0)
is a lower bound on official results MatchForge does not hold at all. Unmatched
results beyond it are identity or season-mapping failures, not missing fixtures.
A competition without a usable official result inventory has an unknown denominator.
An enabled scope can have no retained snapshots, no parseable snapshot or no final
results. The scope remains visible and its expected count is null.

This module only reads: snapshots are verified against their checksum and parsed
in memory; no extraction or decision is recorded.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

from football.product.official_results import OfficialResult, official_results

DENOMINATOR = "OFFICIAL_ORGANIZER_SCHEDULE"
OUTCOMES = ("MATCHED", "UNMATCHED", "AMBIGUOUS", "UNDECIDED")

Parser = Callable[[dict[str, Any], bytes, dict[str, Any]], Iterable[object]]


def _default_parser(scope: dict[str, Any], raw: bytes, snapshot: dict[str, Any]) -> list[object]:
    from football.product.official_sources import ADAPTERS, _options, _source_competition

    adapter = ADAPTERS[scope["adapter"]]
    result = adapter.parse(
        raw,
        publisher=scope["publisher_code"],
        competition=_source_competition(scope),
        season=scope.get("season_label"),
        kickoff_timezone=scope.get("kickoff_timezone"),
        options=_options(scope, snapshot["url"]),
    )
    return list(result.observations)


def _scopes(connection: Connection[Any]) -> list[dict[str, Any]]:
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """SELECT s.* FROM football.official_source_scopes s
               WHERE s.status='ENABLED' AND s.competition_id IS NOT NULL AND s.adapter IS NOT NULL
               ORDER BY s.publisher_code, s.scope_code"""
        ).fetchall()


def _official_inventory(
    connection: Connection[Any], data_root: Path, scope: dict[str, Any], parse: Parser
) -> tuple[dict[str, OfficialResult], list[dict[str, str]], int]:
    """Every distinct official final result of the scope, newest snapshot first."""
    with connection.cursor(row_factory=dict_row) as cursor:
        snapshots = cursor.execute(
            """SELECT snapshot_id, url, sha256, raw_path FROM football.official_source_snapshots
               WHERE publisher_code=%s AND scope_code=%s ORDER BY acquired_at DESC""",
            (scope["publisher_code"], scope["scope_code"]),
        ).fetchall()
    inventory: dict[str, OfficialResult] = {}
    unreadable: list[dict[str, str]] = []
    for snapshot in snapshots:
        path = data_root / snapshot["raw_path"]
        try:
            raw = path.read_bytes()
        except OSError as error:
            unreadable.append({"snapshot_id": str(snapshot["snapshot_id"]), "reason": str(error)})
            continue
        if hashlib.sha256(raw).hexdigest() != snapshot["sha256"]:
            unreadable.append({"snapshot_id": str(snapshot["snapshot_id"]), "reason": "CHECKSUM"})
            continue
        try:
            results = official_results(parse(scope, raw, snapshot))
        except (ValueError, KeyError, TypeError) as error:
            unreadable.append({"snapshot_id": str(snapshot["snapshot_id"]), "reason": str(error)})
            continue
        for result in results:
            inventory.setdefault(result.key, result)
    return inventory, unreadable, len(snapshots)


def _seasons(connection: Connection[Any], competition: Any) -> list[tuple[date, date, str]]:
    rows = connection.execute(
        """SELECT start_date, end_date FROM football.seasons
           WHERE competition_id=%s AND start_date IS NOT NULL AND end_date IS NOT NULL
           ORDER BY start_date""",
        (competition,),
    ).fetchall()
    return [(start, end, _label(start, end)) for start, end in rows]


def _label(start: date, end: date) -> str:
    return str(start.year) if start.year == end.year else f"{start.year}/{str(end.year)[-2:]}"


def _season_of(day: date, seasons: list[tuple[date, date, str]]) -> tuple[date, date, str]:
    for start, end, label in seasons:
        if start <= day <= end:
            return start, end, label
    # No registered season covers the day: fall back to its calendar year, labelled so.
    return date(day.year, 1, 1), date(day.year, 12, 31), f"{day.year} (calendar)"


def _latest_decisions(connection: Connection[Any], scope: dict[str, Any]) -> dict[str, str]:
    rows = connection.execute(
        """SELECT DISTINCT ON (official_match_key) official_match_key,
                  CASE WHEN fixture_id IS NOT NULL THEN 'MATCHED'
                       WHEN outcome='AMBIGUOUS' THEN 'AMBIGUOUS' ELSE 'UNMATCHED' END
           FROM football.official_result_decisions
           WHERE publisher_code=%s AND scope_code=%s
           ORDER BY official_match_key, decided_at DESC, decision_id DESC""",
        (scope["publisher_code"], scope["scope_code"]),
    ).fetchall()
    return dict(rows)


def _finished(connection: Connection[Any], competition: Any, start: date, end: date) -> int:
    row = connection.execute(
        """SELECT count(*) FROM football.product_fixtures
           WHERE competition_id=%s AND status='FINISHED'
             AND kickoff_at >= %s AND kickoff_at < %s::date + 1""",
        (competition, start, end),
    ).fetchone()
    return int(row[0]) if row else 0


def official_coverage(
    connection: Connection[Any], data_root: Path, *, parse: Parser = _default_parser
) -> dict[str, Any]:
    """Coverage per official scope and season, plus the competitions with unknown denominators."""
    scopes = []
    totals: Counter[str] = Counter()
    measured: set[Any] = set()
    for scope in _scopes(connection):
        inventory, unreadable, snapshot_count = _official_inventory(
            connection, data_root, scope, parse
        )
        decisions = _latest_decisions(connection, scope)
        seasons = _seasons(connection, scope["competition_id"])
        by_season: dict[tuple[date, date, str], Counter[str]] = defaultdict(Counter)
        for key, result in inventory.items():
            by_season[_season_of(result.day, seasons)][decisions.get(key, "UNDECIDED")] += 1
        rows: list[dict[str, Any]] = []
        expected_total = 0
        for (start, end, label), counts in sorted(by_season.items()):
            expected = sum(counts.values())
            finished = _finished(connection, scope["competition_id"], start, end)
            rows.append(
                {
                    "season": label,
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "expected": expected,
                    **{outcome.lower(): counts[outcome] for outcome in OUTCOMES},
                    "matched_share": round(counts["MATCHED"] / expected, 4),
                    "matchforge_finished": finished,
                    "missing_lower_bound": max(0, expected - finished),
                }
            )
            totals.update(counts)
            totals["expected"] += expected
            expected_total += expected
            totals["missing_lower_bound"] += max(0, expected - finished)
        if by_season:
            measured.add(scope["competition_id"])
        scopes.append(
            {
                "scope": f"{scope['publisher_code']}/{scope['scope_code']}",
                "competition_id": str(scope["competition_id"]),
                "expected": expected_total if by_season else None,
                "retained_snapshots": snapshot_count,
                "seasons": rows,
                "unreadable_snapshots": unreadable,
            }
        )
    unknown = connection.execute(
        """SELECT count(DISTINCT competition_id) FROM football.product_fixtures
           WHERE competition_id <> ALL(%s::uuid[])""",
        ([str(item) for item in measured],),
    ).fetchone()
    return {
        "denominator": DENOMINATOR,
        "generated_at": datetime.now(UTC).isoformat(),
        "scopes": scopes,
        "totals": {
            "expected": totals["expected"],
            **{outcome.lower(): totals[outcome] for outcome in OUTCOMES},
            "missing_lower_bound": totals["missing_lower_bound"],
        },
        "competitions_measured": len(measured),
        "competitions_with_unknown_denominator": int(unknown[0]) if unknown else 0,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    import os

    import psycopg

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument(
        "--data-root", type=Path, default=Path(os.environ.get("FOOTBALL_DATA_ROOT", "data"))
    )
    parser.add_argument("--output", type=Path, help="write the report JSON here")
    args = parser.parse_args(argv)
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        report = official_coverage(connection, args.data_root)
    text = json.dumps(report, indent=1) + "\n"
    if args.output:
        args.output.write_text(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
