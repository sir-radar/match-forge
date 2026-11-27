"""Run inspection and isolated adapter tests through the external sync worker."""

from __future__ import annotations

import json
import os
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.external_prediction_sources import PredictionGroups, collect_sources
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
    outside_window: bool = False
    operational_error: bool = False
    unpublished: bool = False

    @property
    def passed(self) -> bool:
        return (bool(self.rows) or self.empty) and not self.rejected and not self.conflicts

    def evidence(self) -> dict[str, object]:
        values = asdict(self)
        values["rows"] = json.loads(json.dumps(values["rows"][:20], default=str))
        values["accepted"] = len(self.rows)
        return values


def read_source(
    connection: Connection[Any], code: str, *, approved: bool = False, lock_settings: bool = False
) -> Source:
    pointer = "approved_version" if approved else "candidate_version"
    lock = " FOR UPDATE OF settings" if lock_settings else ""
    value = connection.execute(
        f"""SELECT registry.source_code, registry.base_url, settings.engine, settings.{pointer},
                   version.configuration, settings.rights_review, settings.reviewed_at
        FROM football.external_source_settings settings
        JOIN football.external_prediction_sources registry USING(source_code)
        LEFT JOIN football.external_source_versions version
          ON version.source_code=settings.source_code AND version.version=settings.{pointer}
        WHERE settings.source_code=%s{lock}""",
        (code,),
    ).fetchone()
    if value is None:
        raise ValueError("Source does not exist")
    return Source(*value)


def sample_source(source: Source, day: date, today: date) -> Sample:
    if source.engine == "CUSTOM":
        (result,) = collect_sources(
            day, requested_source=source.code, today=today, observed_at=datetime.now(UTC)
        )
        rejected = result.rejected
        if (
            result.error
            and not rejected
            and not result.conflicts
            and result.status != "NO_DATE_PAGE"
        ):
            rejected = {result.error: 1}
        return Sample(
            result.rows,
            result.detected if result.detected is not None else len(result.rows),
            rejected,
            result.duplicates or 0,
            result.conflicts or 0,
            result.status == "NO_PREDICTIONS",
            result.pages or 0,
            result.requests,
            result.response_bytes,
            outside_window=result.status == "NO_DATE_PAGE",
            unpublished=result.status == "NOT_YET_PUBLISHED",
            operational_error=result.operational_error,
        )
    if source.engine != "DECLARATIVE" or not source.rights_review:
        raise ValueError("A declarative configuration and recorded access review are required")
    config = validate_config(source.configuration)
    sample = read_samples(source, config, day)
    if sample.outside_window and day >= datetime.now(ZoneInfo(config["timezone"])).date():
        return replace(sample, outside_window=False, unpublished=True)
    return sample


def read_samples(source: Source, config: Config, day: date) -> Sample:
    reader = SourceReader(source.url)
    url = urljoin(source.url, config["page_path"].replace("{date}", day.isoformat()))
    pages: list[Extraction] = []
    visited = set()
    for _ in range(config["max_pages"]):
        if url in visited:
            return _join_samples(pages, reader, "pagination repeated a page")
        visited.add(url)
        try:
            page = reader(url)
            pages.append(extract(page.body, config, day, page.url))
        except (OSError, ValueError) as error:
            if not pages:
                raise
            return _join_samples(
                pages,
                reader,
                f"pagination stopped: {error}",
                operational_error=isinstance(error, OSError),
            )
        if not pages[-1].next_page:
            return _join_samples(pages, reader)
        url = urljoin(page.url, pages[-1].next_page or "")
    return _join_samples(pages, reader, "pagination exceeded the approved page limit")


def _join_samples(
    pages: list[Extraction],
    reader: SourceReader,
    page_issue: str | None = None,
    *,
    operational_error: bool = False,
) -> Sample:
    rejected: Counter[str] = Counter()
    groups = PredictionGroups()
    if page_issue:
        rejected[page_issue] += 1
    for page in pages:
        rejected.update(page.rejected)
        groups.conflicted.update(page.conflict_keys)
        if not page.detected and not page.empty and not page.outside_window:
            rejected["unexpected empty page"] += 1
        for row in page.rows:
            groups.add(row)
    return Sample(
        groups.accepted(),
        sum(page.detected for page in pages),
        dict(rejected),
        groups.duplicates + sum(page.duplicates for page in pages),
        len(groups.conflicted),
        any(page.empty for page in pages)
        and all(page.empty or page.outside_window for page in pages),
        len(pages),
        reader.requests,
        reader.bytes_read,
        not page_issue and all(page.outside_window for page in pages),
        operational_error,
    )


_INSPECTIONS = {"INSPECT", "REPAIR", "PREVIEW"}


def run_review(
    connection: Connection[Any],
    code: str,
    operation: str,
    day: date,
    timezone: str,
    today: date,
) -> dict[str, object]:
    """Run one source job.

    INSPECT proposes a mapping and previews it from the fetched page. REPAIR
    also adopts a changed mapping as the candidate. PREVIEW reads the page with
    the saved candidate. TEST records one dated test, and QUALIFY records the
    two tests that Approve & Activate needs. Only TEST records can qualify a
    revision, and only after a recorded access review.
    """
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
    # Wait if bulk collection already owns this source. After the read, the
    # run's source claim keeps later bulk attempts away without holding a row lock
    # across the website requests.
    source = read_source(connection, code, lock_settings=bool(run_id))
    connection.commit()
    if operation == "QUALIFY":
        return _qualify(connection, source, day, today, run_id)
    configuration = None
    try:
        if operation in {"INSPECT", "REPAIR"}:
            configuration, evidence = _inspect_source(source, timezone, day)
            status = "CANDIDATE" if configuration else "CUSTOM_ADAPTER_REQUIRED"
        elif operation == "PREVIEW":
            status, evidence = _preview_candidate(source, day)
        else:
            status, evidence = _test(source, day, today)
    except (OSError, ValueError, RecursionError) as error:
        status, evidence = "FAILED", _failure(error)
    with connection.transaction():
        version = _record_review(
            connection, source, operation, day, status, evidence, configuration, run_id
        )
    result: dict[str, object] = {
        "status": status,
        "source": code,
        "version": version,
        "evidence": evidence,
    }
    if status == "FAILED":
        result["issue"] = str(evidence.get("issue") or "The source check failed")
    return result


def _failure(error: BaseException) -> dict[str, object]:
    code_name = error.code if isinstance(error, SourceAccessError) else "SOURCE_TEST_FAILED"
    return {"issue": str(error)[:300], "code": code_name}


def _test(source: Source, day: date, today: date) -> tuple[str, dict[str, object]]:
    sample = sample_source(source, day, today)
    evidence = sample.evidence()
    evidence["access_reviewed_at"] = source.reviewed_at.isoformat() if source.reviewed_at else None
    issue = sample_issue(sample, day)
    if issue:
        evidence["issue"] = issue
    return ("PASSED" if sample.passed else "FAILED"), evidence


def sample_issue(sample: Sample, day: date) -> str | None:
    """Explain a sample in plain language, or return None when it is clean."""
    if sample.outside_window:
        return f"The approved source pages do not include {day.isoformat()}."
    if sample.unpublished:
        return f"The source has yet to publish predictions for {day.isoformat()}."
    problems = []
    if sample.rejected:
        reasons = ", ".join(
            f"{reason} ({count})" for reason, count in sorted(sample.rejected.items())
        )
        problems.append(f"rejected rows or pages: {reasons}")
    if sample.conflicts:
        problems.append(f"conflicting picks for {sample.conflicts} fixture markets")
    if problems:
        return f"Extraction on {day.isoformat()} found " + "; ".join(problems) + "."
    if not sample.rows and not sample.empty:
        return f"No verified predictions were found for {day.isoformat()}."
    return None


def qualification_days(preview_days: dict[str, int], day: date) -> list[date]:
    """Choose two test dates, preferring dates the last preview found populated."""
    populated = sorted(
        (date.fromisoformat(key) for key, count in preview_days.items() if count > 0),
        key=lambda value: (-preview_days[value.isoformat()], abs((value - day).days), value),
    )
    chosen: list[date] = []
    for candidate in [*populated, day, day + timedelta(days=1), day - timedelta(days=1)]:
        if candidate not in chosen:
            chosen.append(candidate)
    return sorted(chosen[:2])


def _latest_preview_days(connection: Connection[Any], code: str) -> dict[str, int]:
    value = connection.execute(
        """SELECT evidence->'preview_days' FROM football.external_source_reviews
           WHERE source_code=%s AND operation='INSPECT' AND evidence ? 'preview_days'
           ORDER BY recorded_at DESC, review_id DESC LIMIT 1""",
        (code,),
    ).fetchone()
    days = value[0] if value else None
    if not isinstance(days, dict):
        return {}
    return {str(key): int(count) for key, count in days.items() if isinstance(count, int)}


def _qualify(
    connection: Connection[Any],
    source: Source,
    day: date,
    today: date,
    run_id: str | None,
) -> dict[str, object]:
    """Record two fresh tests for the candidate. A restarted run keeps its tests."""
    recorded = _qualification_tests(connection, source.code, run_id)
    tests: list[dict[str, object]] = []
    for target in qualification_days(_latest_preview_days(connection, source.code), day):
        if target.isoformat() in recorded:
            status, evidence = recorded[target.isoformat()]
        else:
            try:
                status, evidence = _test(source, target, today)
            except (OSError, ValueError, RecursionError) as error:
                status, evidence = "FAILED", _failure(error)
            evidence["qualification_run_id"] = run_id
            with connection.transaction():
                _record_review(connection, source, "TEST", target, status, evidence, None, None)
        tests.append({"date": target.isoformat(), "status": status, **_test_counts(evidence)})
    issue = qualification_issue(tests)
    return {
        "status": "FAILED" if issue else "PASSED",
        "source": source.code,
        "version": source.version,
        "tests": tests,
        **({"issue": issue} if issue else {}),
    }


def _test_counts(evidence: dict[str, object]) -> dict[str, object]:
    return {"accepted": evidence.get("accepted", 0), "issue": evidence.get("issue")}


def qualification_issue(tests: list[dict[str, object]]) -> str | None:
    """Explain why qualification failed, or return None when it passed."""
    for test in tests:
        if test["status"] != "PASSED":
            reason = test.get("issue") or "the test did not pass"
            return f"The test for {test['date']} failed: {reason} The source was not activated."
    accepted = [test.get("accepted") for test in tests]
    if not any(isinstance(count, int) and count > 0 for count in accepted):
        return (
            "Both test dates were empty, so MatchForge could not confirm that predictions "
            "are extracted. Try again on a day the website lists predictions."
        )
    return None


def _qualification_tests(
    connection: Connection[Any], code: str, run_id: str | None
) -> dict[str, tuple[str, dict[str, object]]]:
    if not run_id:
        return {}
    rows = connection.execute(
        """SELECT prediction_date,status,evidence FROM football.external_source_reviews
           WHERE source_code=%s AND operation='TEST' AND evidence->>'qualification_run_id'=%s""",
        (code, run_id),
    ).fetchall()
    return {row[0].isoformat(): (row[1], row[2]) for row in rows}


def _inspect_source(
    source: Source, timezone: str, day: date
) -> tuple[Config | None, dict[str, object]]:
    reader = SourceReader(source.url)
    page = reader(source.url)
    candidate, explanation = inspect(page.body, page.content_type, timezone)
    evidence: dict[str, object] = {
        "explanation": explanation,
        "url": page.url,
        "content_type": page.content_type,
        "requests": reader.requests,
        "response_bytes": reader.bytes_read,
        "confidence": "candidate" if candidate else "unmapped",
        "suggested_configuration": candidate,
        "changed_mapping": candidate is not None and candidate != source.configuration,
    }
    if candidate is not None:
        evidence.update(preview_page(page.body, candidate, page.url, day))
    return candidate, evidence


def preview_page(body: str, config: Config, url: str, day: date) -> dict[str, object]:
    """Preview a fetched page around the prediction day without another request."""
    days: dict[str, int] = {}
    best: Extraction | None = None
    best_day = day
    for target in (day - timedelta(days=1), day, day + timedelta(days=1)):
        try:
            extraction = extract(body, config, target, url)
        except ValueError:
            continue
        days[target.isoformat()] = len(extraction.rows)
        if best is None or len(extraction.rows) > len(best.rows):
            best, best_day = extraction, target
    if best is None:
        return {"preview_days": days, "issue": "The detected mapping could not read this page."}
    return {
        "preview_days": days,
        "preview_date": best_day.isoformat(),
        "detected": best.detected,
        "accepted": len(best.rows),
        "rows": json.loads(json.dumps([asdict(row) for row in best.rows[:20]], default=str)),
    }


def _preview_candidate(source: Source, day: date) -> tuple[str, dict[str, object]]:
    if source.engine != "DECLARATIVE" or source.configuration is None:
        raise ValueError("Save a mapping before previewing it")
    sample = read_samples(source, validate_config(source.configuration), day)
    evidence = sample.evidence()
    evidence.update({"mode": "preview", "preview_date": day.isoformat()})
    issue = sample_issue(sample, day)
    if issue:
        evidence["issue"] = issue
    return ("PASSED" if sample.passed else "FAILED"), evidence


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
    elif operation == "REPAIR" and config is not None and evidence.get("changed_mapping"):
        if settings[0] != source.version:
            raise ValueError("The mapping changed while the website was checked")
        version = _adopt_detected(connection, source.code, config, evidence)
    connection.execute(
        """INSERT INTO football.external_source_reviews
           (source_code,configuration_version,operation,prediction_date,status,evidence,sync_run_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(sync_run_id) DO NOTHING""",
        (
            source.code,
            version,
            "INSPECT" if operation in _INSPECTIONS else operation,
            day if operation == "TEST" else None,
            status,
            Jsonb(evidence),
            run_id,
        ),
    )
    return version


def _adopt_detected(
    connection: Connection[Any], code: str, config: Config, evidence: dict[str, object]
) -> int:
    """Make a changed detected mapping the candidate. The approved revision is kept."""
    row = connection.execute(
        """INSERT INTO football.external_source_versions
           (source_code,version,configuration,origin,evidence)
           SELECT %s,coalesce(max(version),0)+1,%s,'DETECTED',%s
           FROM football.external_source_versions WHERE source_code=%s
           RETURNING version""",
        (code, Jsonb(config), str(evidence.get("explanation", "")), code),
    ).fetchone()
    if row is None:
        raise ValueError("The repaired mapping was not saved")
    connection.execute(
        """UPDATE football.external_source_settings SET candidate_version=%s,
           lifecycle=CASE WHEN lifecycle IN ('DRAFT','CUSTOM_ADAPTER_REQUIRED')
                          THEN 'CONFIGURING' ELSE lifecycle END
           WHERE source_code=%s""",
        (row[0], code),
    )
    evidence["adopted"] = True
    return int(row[0])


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
