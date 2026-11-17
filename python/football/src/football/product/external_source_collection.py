"""Collect active registry sources with the existing pick and attempt stores."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from time import monotonic
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.external_prediction_sources import SourceCollection, collect_sources
from football.product.external_predictions import import_predictions
from football.product.external_source_http import SourceAccessError
from football.product.external_source_jobs import Sample, Source, read_source, sample_source

_SKIP = frozenset({"NO_DATE_PAGE", "SOURCE_DISABLED", "SOURCE_BUSY", "SOURCE_COOLDOWN"})


def attempted(result: SourceCollection) -> bool:
    return result.source_code != "forebet" and result.status not in _SKIP


def collect_registry(
    database_url: str,
    target: date,
    today: date,
    requested: str | None,
) -> tuple[list[SourceCollection], int]:
    with psycopg.connect(database_url) as connection:
        codes = connection.execute(
            """SELECT source_code FROM football.external_source_settings
            WHERE (%s::text IS NULL OR source_code=%s) AND engine<>'MANUAL'
            ORDER BY source_code""",
            (requested, requested),
        ).fetchall()
    if requested and not codes:
        raise ValueError("Unknown automated external prediction source")
    with ThreadPoolExecutor(max_workers=3) as workers:
        outputs = list(
            workers.map(
                lambda row: _isolated_run(
                    database_url, row[0], target, today, bulk=requested is None
                ),
                codes,
            )
        )
    return [result for result, _ in outputs], sum(count for _, count in outputs)


def _isolated_run(
    database_url: str, code: str, target: date, today: date, *, bulk: bool
) -> tuple[SourceCollection, int]:
    try:
        with psycopg.connect(database_url, autocommit=True) as connection, connection.transaction():
            return _collect_locked(connection, code, target, today, bulk=bulk)
    except (psycopg.Error, ValueError):
        # Domain, attempt and capture writes roll back together.
        return SourceCollection(
            code, "", "PERSISTENCE_FAILED", error="Source publication failed"
        ), 0


def _collect_locked(
    connection: Connection[Any],
    code: str,
    target: date,
    today: date,
    *,
    bulk: bool,
) -> tuple[SourceCollection, int]:
    state = connection.execute(
        """SELECT lifecycle FROM football.external_source_settings WHERE source_code=%s
        FOR UPDATE SKIP LOCKED""",
        (code,),
    ).fetchone()
    if state is None or (bulk and _active_source_job(connection, code)):
        return SourceCollection(code, "", "SOURCE_BUSY"), 0
    source = read_source(connection, code, approved=True)
    run_id = os.environ.get("MATCHFORGE_SYNC_RUN_ID")
    if prior := _existing_attempt(connection, source, target, run_id):
        return prior, 0
    started = monotonic()
    outcome, sample = _outcome(connection, source, state[0], target, today)
    count = (
        import_predictions(
            connection,
            outcome.rows,
            source_code=code,
            commit=False,
            date_validated=source.engine == "DECLARATIVE",
        )
        if outcome.rows
        else 0
    )
    _record_attempt(
        connection, outcome, source, sample, target, run_id, int((monotonic() - started) * 1000)
    )
    return outcome, count


def _active_source_job(connection: Connection[Any], code: str) -> bool:
    # Check after locking the settings row. A newly claimed review waits on that
    # row before fetching; later bulk attempts see its committed claim and skip.
    return (
        connection.execute(
            """SELECT 1 FROM football.product_sync_run_lane_claims claim
        JOIN football.product_sync_runs run USING (run_id)
        WHERE claim.lane='EXTERNAL_SOURCE:' || %s
          AND coalesce(run.heartbeat_at, run.requested_at) >=
              clock_timestamp() - interval '2 minutes'""",
            (code,),
        ).fetchone()
        is not None
    )


def _existing_attempt(
    connection: Connection[Any],
    source: Source,
    target: date,
    run_id: str | None,
) -> SourceCollection | None:
    if not run_id:
        return None
    prior = connection.execute(
        """SELECT status,error_message FROM football.external_prediction_collection_attempts
        WHERE source_code=%s AND prediction_date=%s AND sync_run_id=%s""",
        (source.code, target, run_id),
    ).fetchone()
    return SourceCollection(source.code, source.url, prior[0], error=prior[1]) if prior else None


def _in_cooldown(connection: Connection[Any], source: Source) -> bool:
    latest = connection.execute(
        """SELECT status,collected_at >= clock_timestamp()-interval '30 minutes'
        FROM football.external_prediction_collection_attempts WHERE source_code=%s AND attempted
        ORDER BY collected_at DESC,attempt_id DESC LIMIT 1""",
        (source.code,),
    ).fetchone()
    return bool(
        latest
        and latest[1]
        and latest[0]
        in {
            "RATE_LIMITED",
            "HTTP_ERROR",
            "TRANSPORT_FAILED",
            "ACCESS_DENIED",
            "ROBOTS_DENIED",
            "AUTH_REQUIRED",
            "PAID_ONLY",
        }
    )


def _outcome(
    connection: Connection[Any],
    source: Source,
    lifecycle: str,
    target: date,
    today: date,
) -> tuple[SourceCollection, Sample | None]:
    if lifecycle != "ACTIVE":
        return SourceCollection(source.code, source.url, "SOURCE_DISABLED"), None
    if _in_cooldown(connection, source):
        return SourceCollection(source.code, source.url, "SOURCE_COOLDOWN"), None
    if source.engine == "CUSTOM":
        (result,) = collect_sources(target, requested_source=source.code, today=today)
        return result, None
    try:
        sample = sample_source(source, target, today)
    except SourceAccessError as error:
        return SourceCollection(source.code, source.url, error.code, error=str(error)), None
    except OSError:
        return SourceCollection(
            source.code,
            source.url,
            "TRANSPORT_FAILED",
            error="Source connection could not be opened",
        ), None
    except ValueError as error:
        return SourceCollection(
            source.code, source.url, "PARSER_BROKEN", error=str(error)[:300]
        ), None
    return _sample_outcome(source, sample), sample


def _sample_outcome(source: Source, sample: Sample) -> SourceCollection:
    if sample.passed:
        status = "ENABLED" if sample.rows else "NO_PREDICTIONS"
        issue = None
    else:
        status = "PARTIAL" if sample.rows else "PARSER_BROKEN"
        issue = "Extraction has rejected, conflicting or missing rows. Review the attempt evidence."
    outcome = SourceCollection(source.code, source.url, status, rows=sample.rows, error=issue)
    return replace(outcome, source_page=sample.rows[0].source_page) if sample.rows else outcome


def _record_attempt(
    connection: Connection[Any],
    outcome: SourceCollection,
    source: Source,
    sample: Sample | None,
    target: date,
    run_id: str | None,
    elapsed_ms: int,
) -> None:
    connection.execute(
        """INSERT INTO football.external_prediction_collection_attempts
        (source_code,prediction_date,source_page,status,attempted,parsed,error_message,
         configuration_version,elapsed_ms,requests,response_bytes,pages,detected,accepted,
         rejected,duplicates,conflicts,sync_run_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            source.code,
            target,
            outcome.source_page,
            outcome.status,
            attempted(outcome),
            len(outcome.rows),
            outcome.error,
            source.version,
            elapsed_ms,
            sample.requests if sample else None,
            sample.response_bytes if sample else None,
            sample.pages if sample else None,
            sample.detected if sample else None,
            len(outcome.rows) if attempted(outcome) else None,
            Jsonb(sample.rejected) if sample else None,
            sample.duplicates if sample else None,
            sample.conflicts if sample else None,
            run_id,
        ),
    )
