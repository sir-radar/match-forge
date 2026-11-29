"""Typed full-match count statistics from retained evidence (V3 R09_STATS).

Football-Data.co.uk archives that MatchForge already acquired, checksum-registered
and imported for scores also carry corners (HC, AC), yellow cards (HY, AY), red
cards (HR, AR) and the referee. This module publishes them as typed observations
in `football.fixture_statistic_observations`, through the owner-defined routine
`football.publish_fixture_statistic_observations`, for qualified bindings only:

- the row's provider match ID has an active, full-confidence match mapping (the
  same identity the score import created);
- the mapped match is eligible qualified history (its latest history decision);
- the row agrees with that history on the score and, within a day, on the date,
  so a stale or wrong binding never carries statistics onto another match.

The availability time is when MatchForge acquired the bytes (the routine reads it
from the source resource), never the match date. A missing or half-missing field
publishes nothing; zero is a value. A re-run writes nothing.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.football_data_uk import (
    PROVIDER_CODE,
    StatisticsRow,
    csv_members,
    parse_statistics_csv,
)

PARSER_VERSION = "football-data-uk-statistics-v1"
# Metric -> (home column, away column). Definitions stay the provider's own until
# cross-provider reconciliation decides what each one counts.
COUNT_COLUMNS: dict[str, tuple[str, str]] = {
    "corners": ("HC", "AC"),
    "yellow_cards": ("HY", "AY"),
    "red_cards": ("HR", "AR"),
}
REFEREE_COLUMN = "Referee"
PERIOD = "FULL_MATCH"
MAX_COUNT = 99
BATCH_ROWS = 5000
_COUNT = re.compile(r"\d{1,3}")

QUALIFIED = "QUALIFIED"
UNBOUND = "UNBOUND"
UNQUALIFIED = "UNQUALIFIED"
BINDING_MISMATCH = "BINDING_MISMATCH"


def definition(metric: str) -> str:
    if metric == "referee":
        return f"{PROVIDER_CODE}:{REFEREE_COLUMN}"
    home, away = COUNT_COLUMNS[metric]
    return f"{PROVIDER_CODE}:{home}/{away}"


@dataclass(frozen=True, slots=True)
class SourceResource:
    resource_id: UUID
    snapshot_id: UUID
    provider_path: str
    sha256: str
    archive: bool
    acquired_at: datetime


@dataclass(frozen=True, slots=True)
class Binding:
    fixture_id: UUID
    eligible: bool | None
    home_goals: int | None
    away_goals: int | None
    kickoff_day: Any


@dataclass
class PublicationSummary:
    resources: int = 0
    resources_missing_bytes: int = 0
    resources_checksum_mismatch: int = 0
    resources_unreadable: int = 0
    rows: int = 0
    bindings: Counter[str] = field(default_factory=Counter)
    written: int = 0
    candidates: int = 0
    metrics: dict[str, Counter[str]] = field(default_factory=dict)

    def metric(self, name: str, outcome: str) -> None:
        self.metrics.setdefault(name, Counter())[outcome] += 1

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": PROVIDER_CODE,
            "parser_version": PARSER_VERSION,
            "resources": self.resources,
            "resources_missing_bytes": self.resources_missing_bytes,
            "resources_checksum_mismatch": self.resources_checksum_mismatch,
            "resources_unreadable": self.resources_unreadable,
            "rows": self.rows,
            "bindings": dict(sorted(self.bindings.items())),
            "observations_offered": self.candidates,
            "observations_written": self.written,
            "metrics": {k: dict(sorted(v.items())) for k, v in sorted(self.metrics.items())},
        }


def parse_count(value: str | None) -> int | None | str:
    """A count, None when absent, or "MALFORMED"; a blank is absence, never zero."""
    text = (value or "").strip()
    if not text:
        return None
    if text.endswith(".0"):
        text = text[:-2]
    if not _COUNT.fullmatch(text) or int(text) > MAX_COUNT:
        return "MALFORMED"
    return int(text)


def row_observations(
    row: StatisticsRow, summary: PublicationSummary | None = None
) -> list[dict[str, Any]]:
    """The typed observations one row carries; missing and malformed fields publish nothing."""
    out: list[dict[str, Any]] = []
    for metric, (home_column, away_column) in COUNT_COLUMNS.items():
        home = parse_count(row.fields.get(home_column))
        away = parse_count(row.fields.get(away_column))
        if home == "MALFORMED" or away == "MALFORMED":
            outcome = "MALFORMED"
        elif home is None and away is None:
            outcome = "MISSING"
        elif home is None or away is None:
            outcome = "PARTIAL"
        else:
            outcome = "OFFERED"
            out.append(
                {
                    "metric": metric,
                    "home_value": home,
                    "away_value": away,
                    "text_value": None,
                    "original": {
                        home_column: row.fields[home_column],
                        away_column: row.fields[away_column],
                    },
                }
            )
        if summary is not None:
            summary.metric(metric, outcome)
    referee = " ".join((row.fields.get(REFEREE_COLUMN) or "").split())
    if referee:
        out.append(
            {
                "metric": "referee",
                "home_value": None,
                "away_value": None,
                "text_value": referee,
                "original": {REFEREE_COLUMN: row.fields[REFEREE_COLUMN]},
            }
        )
    if summary is not None:
        summary.metric("referee", "OFFERED" if referee else "MISSING")
    return out


def classify_binding(row: StatisticsRow, binding: Binding | None) -> str:
    if binding is None:
        return UNBOUND
    if not binding.eligible:
        return UNQUALIFIED
    if (binding.home_goals, binding.away_goals) != (row.home_goals, row.away_goals):
        return BINDING_MISMATCH
    if binding.kickoff_day is None or abs((binding.kickoff_day - row.day.date()).days) > 1:
        return BINDING_MISMATCH
    return QUALIFIED


RESOURCES_SQL = """
SELECT r.id, r.source_snapshot_id, r.provider_path, r.sha256,
       r.media_type = 'application/zip', r.acquired_at
FROM football.source_resources r
JOIN football.source_snapshots s ON s.id = r.source_snapshot_id
JOIN football.providers p ON p.id = s.provider_id
WHERE p.code = %(provider)s AND s.status = 'validated' AND r.parse_status = 'parsed'
  AND r.validation_status IN ('valid', 'warnings')
  AND r.media_type IN ('application/zip', 'text/csv')
  AND (%(path)s::text IS NULL OR r.provider_path = %(path)s)
ORDER BY r.acquired_at, r.provider_path, r.id
"""

BINDINGS_SQL = """
SELECT m.provider_match_id, m.match_id, d.eligible, d.home_goals, d.away_goals,
       (d.kickoff_at AT TIME ZONE 'UTC')::date
FROM football.match_provider_mappings m
JOIN football.providers p ON p.id = m.provider_id AND p.code = %(provider)s
LEFT JOIN LATERAL (
    SELECT eligible, home_goals, away_goals, kickoff_at
    FROM football.product_match_history_decisions d
    WHERE d.fixture_id = m.match_id
    ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1
) d ON true
WHERE m.provider_match_id = ANY(%(ids)s) AND m.valid_to IS NULL AND m.mapping_confidence = 1
"""


def statistic_resources(
    connection: Connection[Any], provider_path: str | None = None
) -> list[SourceResource]:
    return [
        SourceResource(*row)
        for row in connection.execute(
            RESOURCES_SQL, {"provider": PROVIDER_CODE, "path": provider_path}
        ).fetchall()
    ]


def retained_bytes(data_root: Path, resource: SourceResource) -> bytes | None:
    """The checksum-registered bytes under the data root, or None when not retained."""
    extension = ".zip" if resource.archive else ".csv"
    for candidate in sorted((data_root / PROVIDER_CODE).glob(f"*/{resource.sha256}{extension}")):
        if candidate.is_file():
            return candidate.read_bytes()
    return None


def resource_members(resource: SourceResource, payload: bytes) -> list[str]:
    """The CSV members of a resource: archive member names, or the CSV path itself."""
    if not resource.archive:
        return [resource.provider_path]
    return [name for name, _ in csv_members(payload)]


def resource_rows(
    resource: SourceResource,
    payload: bytes,
    *,
    division: str | None = None,
    member: str | None = None,
) -> list[StatisticsRow]:
    hint = None if resource.archive else PurePosixPath(resource.provider_path).stem.upper()
    sources: Iterable[tuple[str, bytes]] = (
        (
            (f"{resource.provider_path}!{name}", body)
            for name, body in csv_members(payload)
            if member is None or name == member
        )
        if resource.archive
        else ((resource.provider_path, payload),)
    )
    rows = [
        row
        for path, body in sources
        for row in parse_statistics_csv(body, source_path=path, division_hint=hint)
    ]
    if division is not None:
        rows = [row for row in rows if row.division.casefold() == division.casefold()]
    return rows


def _bindings(connection: Connection[Any], ids: Sequence[str]) -> dict[str, Binding]:
    found: dict[str, Binding] = {}
    for start in range(0, len(ids), BATCH_ROWS):
        for native, fixture, eligible, home, away, day in connection.execute(
            BINDINGS_SQL, {"provider": PROVIDER_CODE, "ids": list(ids[start : start + BATCH_ROWS])}
        ).fetchall():
            found[native] = Binding(fixture, eligible, home, away, day)
    return found


def _publish(connection: Connection[Any], rows: Sequence[Mapping[str, Any]]) -> int:
    written = 0
    for start in range(0, len(rows), BATCH_ROWS):
        batch = json.dumps(list(rows[start : start + BATCH_ROWS]), default=str)
        result = connection.execute(
            "SELECT football.publish_fixture_statistic_observations(%s::jsonb)", (batch,)
        ).fetchone()
        written += int(result[0]) if result else 0
    return written


def publish_resource(
    connection: Connection[Any],
    data_root: Path,
    resource: SourceResource,
    summary: PublicationSummary,
    *,
    division: str | None = None,
    season: str | None = None,
    member: str | None = None,
) -> None:
    """Publish one registered resource (or one CSV member) in one transaction.

    Its failures stay its own: missing, altered or unreadable bytes are counted, and
    nothing of that resource is published.
    """
    summary.resources += 1
    payload = retained_bytes(data_root, resource)
    if payload is None:
        summary.resources_missing_bytes += 1
        return
    if hashlib.sha256(payload).hexdigest() != resource.sha256:
        summary.resources_checksum_mismatch += 1
        return
    try:
        rows = resource_rows(resource, payload, division=division, member=member)
    except (ValueError, UnicodeDecodeError, OSError):
        summary.resources_unreadable += 1
        return
    if season is not None:
        rows = [row for row in rows if _season_of(row) == season]
    summary.rows += len(rows)
    bindings = _bindings(connection, [row.provider_match_id for row in rows])
    offered: list[dict[str, Any]] = []
    for row in rows:
        binding = bindings.get(row.provider_match_id)
        outcome = classify_binding(row, binding)
        summary.bindings[outcome] += 1
        if outcome != QUALIFIED or binding is None:
            continue
        for item in row_observations(row, summary):
            offered.append(
                {
                    **item,
                    "fixture_id": str(binding.fixture_id),
                    "provider_code": PROVIDER_CODE,
                    "provider_match_id": row.provider_match_id,
                    "period": PERIOD,
                    # A post-match archive publishes final counts only.
                    "capture_state": "FINAL",
                    "definition": definition(item["metric"]),
                    "source_snapshot_id": str(resource.snapshot_id),
                    "source_resource_id": str(resource.resource_id),
                    "resource_observation_id": None,
                    "parser_version": PARSER_VERSION,
                }
            )
    summary.candidates += len(offered)
    with connection.transaction():
        summary.written += _publish(connection, offered)


def _season_of(row: StatisticsRow) -> str:
    start = row.day.year if row.day.month >= 7 else row.day.year - 1
    return f"{start}-{start + 1}"


def publish_football_data_statistics(
    connection: Connection[Any],
    data_root: Path,
    *,
    provider_path: str | None = None,
    division: str | None = None,
    season: str | None = None,
) -> dict[str, object]:
    """Publish every retained resource (oldest acquisition first, so the first known
    time of a fact is kept), optionally scoped to one resource, division or season."""
    summary = PublicationSummary()
    for resource in statistic_resources(connection, provider_path):
        publish_resource(connection, data_root, resource, summary, division=division, season=season)
        connection.commit()
    return summary.to_dict()


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    import psycopg

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("publish-football-data",))
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument(
        "--data-root", type=Path, default=Path(os.environ.get("FOOTBALL_DATA_ROOT", "data"))
    )
    parser.add_argument(
        "--resource", help="one registered provider path, e.g. mmz4281/1617/data.zip"
    )
    parser.add_argument("--division", help="one Football-Data division code, e.g. E0")
    parser.add_argument("--season", help="one season label, e.g. 2016-2017")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("DATABASE_URL is required")
    with psycopg.connect(
        args.database_url, application_name="matchforge-worker-statistics"
    ) as connection:
        report = publish_football_data_statistics(
            connection,
            args.data_root,
            provider_path=args.resource,
            division=args.division,
            season=args.season,
        )
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
