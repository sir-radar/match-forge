"""Collect active registry sources with the existing pick and attempt stores."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.external_prediction_sources import SourceCollection, collect_sources
from football.product.external_predictions import PredictionPublication, retain_predictions
from football.product.external_source_http import Page, SourceAccessError
from football.product.external_source_jobs import (
    Sample,
    Source,
    read_source,
    sample_issue,
    sample_source,
)

_SKIP = frozenset(
    {
        "NO_DATE_PAGE",
        "NOT_YET_PUBLISHED",
        "SOURCE_DISABLED",
        "SOURCE_BUSY",
        "SOURCE_COOLDOWN",
        "SOURCE_ACCESS_REVIEW",
    }
)


def attempted(result: SourceCollection) -> bool:
    return result.source_code != "forebet" and result.status not in _SKIP


@dataclass(frozen=True)
class CollectionAttempt:
    outcome: SourceCollection
    requested_date: date
    configuration_version: int | None = None
    observed_at: datetime | None = None
    publication: PredictionPublication | None = None
    parsed: int = 0


def collect_registry(
    database_url: str,
    target: date,
    today: date,
    requested: str | None,
    *,
    from_date: date | None = None,
) -> list[CollectionAttempt]:
    start = from_date or target
    if start > target:
        raise ValueError("from_date must not be after date")
    with psycopg.connect(database_url) as connection:
        codes = connection.execute(
            """SELECT source_code FROM football.external_source_settings
            WHERE (%s::text IS NULL OR source_code=%s) AND engine<>'MANUAL'
            ORDER BY source_code""",
            (requested, requested),
        ).fetchall()
    if requested and not codes:
        raise ValueError("Unknown automated external prediction source")

    def source_range(code: str) -> list[CollectionAttempt]:
        # A dated archive page is a single observed snapshot for the whole range.
        cached_pages: dict[str, Page] | None = (
            {} if from_date and code in {"freepickz_com", "freesupertips_eu", "slybet"} else None
        )
        return [
            _isolated_run(
                database_url,
                code,
                date.fromordinal(ordinal),
                today,
                bulk=requested is None,
                cached_pages=cached_pages,
            )
            for ordinal in range(start.toordinal(), target.toordinal() + 1)
        ]

    with ThreadPoolExecutor(max_workers=3) as workers:
        results = [
            attempt
            for batch in workers.map(source_range, (row[0] for row in codes))
            for attempt in batch
        ]
    return sorted(
        results, key=lambda attempt: (attempt.requested_date, attempt.outcome.source_code)
    )


def _isolated_run(
    database_url: str,
    code: str,
    target: date,
    today: date,
    *,
    bulk: bool,
    cached_pages: dict[str, Page] | None = None,
) -> CollectionAttempt:
    result = None
    try:
        with psycopg.connect(database_url, autocommit=True) as connection, connection.transaction():
            result = _collect_locked(
                connection, code, target, today, bulk=bulk, cached_pages=cached_pages
            )
    except (psycopg.Error, ValueError):
        if result is None:
            return CollectionAttempt(
                SourceCollection(
                    code,
                    "",
                    "PERSISTENCE_FAILED",
                    operational_error=True,
                    error="The collection transaction failed before an attempt could be recorded",
                ),
                target,
            )
        return replace(
            result,
            outcome=_publication_failure(result.outcome),
            publication=PredictionPublication(persistence_failures=result.parsed),
        )
    return result


def _collect_locked(
    connection: Connection[Any],
    code: str,
    target: date,
    today: date,
    *,
    bulk: bool,
    cached_pages: dict[str, Page] | None = None,
) -> CollectionAttempt:
    # Admin owns the source lifecycle (V3 R13); the row lock is taken by the owner routine.
    state = connection.execute(
        "SELECT source_lifecycle FROM football.external_source_lock(%s, true)", (code,)
    ).fetchone()
    if state is None or (bulk and _active_source_job(connection, code)):
        return CollectionAttempt(
            SourceCollection(code, "", "SOURCE_BUSY", error="Another operation owns this source"),
            target,
        )
    source = read_source(connection, code, approved=True)
    run_id = os.environ.get("MATCHFORGE_SYNC_RUN_ID")
    if prior := _existing_attempt(connection, source, target, run_id):
        return prior
    started = monotonic()
    outcome, sample = _outcome(connection, source, state[0], target, today, cached_pages)
    observed_at = datetime.now(UTC)
    attempt_id = uuid4()
    if sample is not None:
        outcome = replace(
            outcome,
            detected=sample.detected,
            rejected=sample.rejected,
            duplicates=sample.duplicates,
            conflicts=sample.conflicts,
            operational_error=sample.operational_error,
        )
    accepted = len(outcome.rows)
    publication = None
    if accepted:
        # Roll back all publications for this source/date, then retain the failed
        # attempt and its accepted count in the outer transaction.
        try:
            with connection.transaction():
                publication = retain_predictions(
                    connection,
                    outcome.rows,
                    source_code=code,
                    collected_at=observed_at,
                    commit=False,
                    date_validated=source.engine == "DECLARATIVE" or outcome.date_verified,
                    collection_attempt_id=attempt_id,
                )
        except (psycopg.Error, ValueError):
            publication = PredictionPublication(persistence_failures=accepted)
            outcome = _publication_failure(outcome)
    elif attempted(outcome):
        publication = PredictionPublication()
    result = CollectionAttempt(outcome, target, source.version, observed_at, publication, accepted)
    _record_attempt(
        connection, result, sample, run_id, attempt_id, int((monotonic() - started) * 1000)
    )
    return result


def _publication_failure(outcome: SourceCollection) -> SourceCollection:
    return replace(
        outcome,
        status="PERSISTENCE_FAILED",
        operational_error=True,
        error="Accepted predictions could not be saved. Retry this source and date.",
    )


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
) -> CollectionAttempt | None:
    if not run_id:
        return None
    prior = connection.execute(
        """SELECT source_page,status,error_message,configuration_version,collected_at,parsed,
                  detected,rejected,duplicates,conflicts,publication,operational_error
        FROM football.external_prediction_collection_attempts
        WHERE source_code=%s AND prediction_date=%s AND sync_run_id=%s""",
        (source.code, target, run_id),
    ).fetchone()
    if prior is None:
        return None
    (
        page,
        status,
        issue,
        version,
        observed_at,
        parsed,
        detected,
        rejected,
        duplicates,
        conflicts,
        publication,
        operational_error,
    ) = prior
    outcome = SourceCollection(
        source.code,
        page,
        status,
        error=issue,
        detected=detected,
        rejected=rejected or {},
        duplicates=duplicates,
        conflicts=conflicts,
        operational_error=operational_error,
    )
    return CollectionAttempt(
        outcome,
        target,
        version,
        observed_at,
        PredictionPublication(**publication) if publication is not None else None,
        parsed,
    )


_ACCESS_BLOCKS = frozenset({"ACCESS_DENIED", "ROBOTS_DENIED", "AUTH_REQUIRED", "PAID_ONLY"})


def _source_circuit(connection: Connection[Any], source: Source) -> SourceCollection | None:
    latest = connection.execute(
        """SELECT status,collected_at,collected_at >= clock_timestamp()-interval '30 minutes',
                  operational_error
        FROM football.external_prediction_collection_attempts WHERE source_code=%s AND attempted
        ORDER BY collected_at DESC,attempt_id DESC LIMIT 1""",
        (source.code,),
    ).fetchone()
    if latest is None:
        return None
    status, recorded, cooling, operational = latest
    if status in _ACCESS_BLOCKS and (source.reviewed_at is None or source.reviewed_at <= recorded):
        return SourceCollection(
            source.code,
            source.url,
            "SOURCE_ACCESS_REVIEW",
            error=f"An access review is required after {status}",
        )
    transient = status in {
        "RATE_LIMITED",
        "HTTP_TRANSIENT",
        "TRANSPORT_FAILED",
        "TECHNICALLY_UNAVAILABLE",
    }
    if cooling and (transient or (status == "PARTIAL" and operational)):
        return SourceCollection(
            source.code,
            source.url,
            "SOURCE_COOLDOWN",
            error="The source is cooling down after a failed request",
        )
    return None


def _outcome(
    connection: Connection[Any],
    source: Source,
    lifecycle: str,
    target: date,
    today: date,
    cached_pages: dict[str, Page] | None,
) -> tuple[SourceCollection, Sample | None]:
    if lifecycle != "ACTIVE":
        return SourceCollection(
            source.code, source.url, "SOURCE_DISABLED", error="The source is not active"
        ), None
    if blocked := _source_circuit(connection, source):
        return blocked, None
    if source.engine == "CUSTOM":
        (result,) = collect_sources(
            target,
            requested_source=source.code,
            today=today,
            observed_at=datetime.now(UTC),
            cached_pages=cached_pages,
        )
        return result, None
    try:
        sample = sample_source(source, target, today)
    except SourceAccessError as error:
        return SourceCollection(
            source.code, source.url, error.code, error=str(error), operational_error=True
        ), None
    except OSError:
        return SourceCollection(
            source.code,
            source.url,
            "TRANSPORT_FAILED",
            error="Source connection could not be opened",
            operational_error=True,
        ), None
    except ValueError as error:
        return SourceCollection(
            source.code, source.url, "PARSER_BROKEN", error=str(error)[:300]
        ), None
    return _sample_outcome(source, sample, target), sample


def _sample_outcome(source: Source, sample: Sample, target: date) -> SourceCollection:
    if sample.unpublished:
        status = "NOT_YET_PUBLISHED"
    elif sample.outside_window:
        status = "NO_DATE_PAGE"
    elif sample.passed:
        status = "ENABLED" if sample.rows else "NO_PREDICTIONS"
    else:
        status = "PARTIAL" if sample.rows else "PARSER_BROKEN"
    outcome = SourceCollection(
        source.code,
        source.url,
        status,
        rows=sample.rows,
        error=sample_issue(sample, target),
    )
    return replace(outcome, source_page=sample.rows[0].source_page) if sample.rows else outcome


def _record_attempt(
    connection: Connection[Any],
    result: CollectionAttempt,
    sample: Sample | None,
    run_id: str | None,
    attempt_id: UUID,
    elapsed_ms: int,
) -> None:
    outcome = result.outcome
    connection.execute(
        """INSERT INTO football.external_prediction_collection_attempts
        (attempt_id,source_code,prediction_date,source_page,status,attempted,parsed,error_message,
         configuration_version,elapsed_ms,requests,response_bytes,pages,detected,accepted,
         rejected,duplicates,conflicts,sync_run_id,collected_at,publication,operational_error)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            attempt_id,
            outcome.source_code,
            result.requested_date,
            outcome.source_page,
            outcome.status,
            attempted(outcome),
            result.parsed,
            outcome.error,
            result.configuration_version,
            elapsed_ms,
            sample.requests if sample else outcome.requests,
            sample.response_bytes if sample else outcome.response_bytes,
            sample.pages if sample else outcome.pages,
            outcome.detected,
            result.parsed if attempted(outcome) else None,
            Jsonb(outcome.rejected) if outcome.detected is not None else None,
            outcome.duplicates,
            outcome.conflicts,
            run_id,
            result.observed_at,
            Jsonb(asdict(result.publication)) if result.publication else None,
            outcome.operational_error,
        ),
    )
