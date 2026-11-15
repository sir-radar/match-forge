"""Run inspection and isolated adapter tests through the external sync worker."""

from __future__ import annotations

import json
import os
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urljoin

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.external_prediction_sources import collect_sources
from football.product.external_predictions import ImportedPrediction
from football.product.external_source_config import Config, Extraction, extract, validate_config
from football.product.external_source_http import SourceAccessError, SourceReader
from football.product.external_source_inspection import inspect


@dataclass(frozen=True)
class Source:
    code: str
    url: str
    engine: str
    version: int | None
    configuration: object
    rights_review: str | None
    reviewed_at: datetime | None


@dataclass(frozen=True)
class Sample:
    rows: tuple[ImportedPrediction, ...]
    detected: int
    rejected: dict[str, int]
    duplicates: int
    conflicts: int
    empty: bool
    pages: int
    requests: int | None
    response_bytes: int | None

    @property
    def passed(self) -> bool:
        return (bool(self.rows) or self.empty) and not self.rejected and not self.conflicts

    def evidence(self) -> dict[str, object]:
        values = asdict(self)
        values["rows"] = json.loads(json.dumps(values["rows"][:20], default=str))
        values["accepted"] = len(self.rows)
        return values


def read_source(connection: Connection[Any], code: str, *, approved: bool = False) -> Source:
    pointer = "approved_version" if approved else "candidate_version"
    value = connection.execute(
        f"""SELECT registry.source_code, registry.base_url, settings.engine, settings.{pointer},
                   version.configuration, settings.rights_review, settings.reviewed_at
        FROM football.external_source_settings settings
        JOIN football.external_prediction_sources registry USING(source_code)
        LEFT JOIN football.external_source_versions version
          ON version.source_code=settings.source_code AND version.version=settings.{pointer}
        WHERE settings.source_code=%s""",
        (code,),
    ).fetchone()
    if value is None:
        raise ValueError("Source does not exist")
    return Source(*value)


def sample_source(source: Source, day: date, today: date) -> Sample:
    if source.engine == "CUSTOM":
        (result,) = collect_sources(day, requested_source=source.code, today=today)
        rejected = {"deployed adapter " + result.status.lower(): 1} if result.error else {}
        return Sample(
            result.rows,
            len(result.rows),
            rejected,
            0,
            0,
            result.status == "NO_PREDICTIONS",
            1,
            None,
            None,
        )
    if source.engine != "DECLARATIVE" or not source.rights_review:
        raise ValueError("A declarative configuration and recorded access review are required")
    return read_samples(source, validate_config(source.configuration), day)


def read_samples(source: Source, config: Config, day: date) -> Sample:
    reader = SourceReader(source.url)
    url = urljoin(source.url, config["page_path"].replace("{date}", day.isoformat()))
    pages = []
    visited = set()
    for _ in range(config["max_pages"]):
        if url in visited:
            raise ValueError("Pagination repeated a page")
        visited.add(url)
        page = reader(url)
        pages.append(extract(page.body, config, day, page.url))
        if not pages[-1].next_page:
            return _join_samples(pages, reader)
        url = urljoin(page.url, pages[-1].next_page or "")
    raise ValueError("Pagination exceeded the approved page limit")


def _join_samples(pages: list[Extraction], reader: SourceReader) -> Sample:
    rejected: Counter[str] = Counter()
    rows: dict[tuple[str, str, str, str], ImportedPrediction] = {}
    conflicts: set[tuple[str, str, str, str]] = set()
    duplicates = 0
    for page in pages:
        rejected.update(page.rejected)
        if not page.detected and not page.empty:
            rejected["unexpected empty page"] += 1
        for row in page.rows:
            key = (row.competition, row.home_team, row.away_team, row.market)
            previous = rows.setdefault(key, row)
            if previous.selection != row.selection:
                conflicts.add(key)
            elif previous is not row:
                duplicates += 1
    return Sample(
        tuple(row for key, row in rows.items() if key not in conflicts),
        sum(page.detected for page in pages),
        dict(rejected),
        duplicates + sum(page.duplicates for page in pages),
        len(conflicts) + sum(page.conflicts for page in pages),
        all(page.empty for page in pages),
        len(pages),
        reader.requests,
        reader.bytes_read,
    )


def run_review(
    connection: Connection[Any],
    code: str,
    operation: str,
    day: date,
    timezone: str,
    today: date,
) -> dict[str, object]:
    run_id = os.environ.get("MATCHFORGE_SYNC_RUN_ID")
    prior = (
        connection.execute(
            "SELECT status,evidence FROM football.external_source_reviews WHERE sync_run_id=%s",
            (run_id,),
        ).fetchone()
        if run_id
        else None
    )
    if prior:
        return {"status": prior[0], "source": code, "evidence": prior[1]}
    source = read_source(connection, code)
    connection.commit()
    configuration = None
    try:
        if operation == "INSPECT":
            configuration, evidence = _inspect_source(source, timezone)
            status = "CANDIDATE" if configuration else "CUSTOM_ADAPTER_REQUIRED"
        else:
            sample = sample_source(source, day, today)
            evidence = sample.evidence()
            status = "PASSED" if sample.passed else "FAILED"
            evidence["access_reviewed_at"] = (
                source.reviewed_at.isoformat() if source.reviewed_at else None
            )
            if not sample.rows and not sample.empty:
                evidence["issue"] = "No verified prediction rows for the selected date"
    except (OSError, ValueError, RecursionError) as error:
        status = "FAILED"
        code_name = error.code if isinstance(error, SourceAccessError) else "SOURCE_TEST_FAILED"
        evidence = {"issue": str(error)[:300], "code": code_name}
    with connection.transaction():
        version = _record_review(
            connection, source, operation, day, status, evidence, configuration, run_id
        )
    return {"status": status, "source": code, "version": version, "evidence": evidence}


def _inspect_source(source: Source, timezone: str) -> tuple[Config | None, dict[str, object]]:
    reader = SourceReader(source.url)
    page = reader(source.url)
    candidate, explanation = inspect(page.body, page.content_type, timezone)
    return candidate, {
        "explanation": explanation,
        "url": page.url,
        "content_type": page.content_type,
        "requests": reader.requests,
        "response_bytes": reader.bytes_read,
        "confidence": "candidate" if candidate else "unmapped",
        "suggested_configuration": candidate,
        "changed_mapping": candidate is not None and candidate != source.configuration,
    }


def _record_review(
    connection: Connection[Any],
    source: Source,
    operation: str,
    day: date,
    status: str,
    evidence: dict[str, object],
    config: Config | None,
    run_id: str | None,
) -> int | None:
    settings = connection.execute(
        """SELECT candidate_version,lifecycle FROM football.external_source_settings
           WHERE source_code=%s FOR UPDATE""",
        (source.code,),
    ).fetchone()
    if settings is None:
        raise ValueError("Source no longer exists")
    version = source.version
    if operation == "INSPECT" and settings == (None, "DRAFT"):
        version = _save_detected(connection, source.code, config, evidence)
    connection.execute(
        """INSERT INTO football.external_source_reviews
           (source_code,configuration_version,operation,prediction_date,status,evidence,sync_run_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(sync_run_id) DO NOTHING""",
        (
            source.code,
            version,
            operation,
            day if operation == "TEST" else None,
            status,
            Jsonb(evidence),
            run_id,
        ),
    )
    return version


def _save_detected(
    connection: Connection[Any],
    code: str,
    config: Config | None,
    evidence: dict[str, object],
) -> int | None:
    if config is None:
        if "explanation" in evidence:
            connection.execute(
                """UPDATE football.external_source_settings SET lifecycle='CUSTOM_ADAPTER_REQUIRED'
                   WHERE source_code=%s""",
                (code,),
            )
        return None
    connection.execute(
        """INSERT INTO football.external_source_versions
           (source_code,version,configuration,origin,evidence)
           VALUES (%s,1,%s,'DETECTED',%s)""",
        (code, Jsonb(config), evidence.get("explanation", "")),
    )
    connection.execute(
        """UPDATE football.external_source_settings SET candidate_version=1,lifecycle='CONFIGURING'
           WHERE source_code=%s""",
        (code,),
    )
    return 1
