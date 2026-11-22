"""Bounded, resumable Wikidata lookups for official-source discovery.

Two permitted Wikidata (CC0) paths read the same facts:

* the SPARQL query service, one request per batch of competition names, and
* the MediaWiki Action API (``wbsearchentities`` then ``wbgetentities``), a
  few requests per name, used when the query service times out or refuses.

Every raw response is kept immutably as evidence. Each name's outcome is
checkpointed in ``football.official_source_discovery_lookups``: a name found or
confirmed absent is not queried again until the cache expires, and a failed
name waits for its backoff. A run therefore resumes where the last one
stopped, never retries in a hot loop and stays within its request and time
budget. ``Retry-After`` is honoured up to a cap; beyond it the run stops and
records when to come back.
"""

from __future__ import annotations

import email.utils
import hashlib
import json
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg import Connection

from football.storage.raw import ImmutableFileStore

SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"
ACTION_ENDPOINT = "https://www.wikidata.org/w/api.php"
USER_AGENT = "MatchForge/1.0 (official source discovery)"
MAX_RESPONSE_BYTES = 5_000_000
SPARQL = "WIKIDATA_SPARQL"
ACTION_API = "WIKIDATA_ACTION_API"

BATCH_SIZE = 25
MAX_REQUESTS = 60
TIME_BUDGET_SECONDS = 900.0
MAX_ATTEMPTS = 3
BASE_BACKOFF_SECONDS = 2.0
MAX_BACKOFF_SECONDS = 60.0
MAX_RETRY_AFTER_SECONDS = 90.0
ACTION_API_MAX_NAMES = 20
CACHE_TTL = timedelta(days=30)
NAME_RETRY_BASE = timedelta(minutes=15)
NAME_RETRY_MAX = timedelta(days=7)
QUERY_LOG_LIMIT = 50

# Reasons a request may succeed later; anything else stops that path for the run.
_TRANSIENT = {"QUERY_TIMEOUT", "TIMEOUT", "NETWORK_ERROR", "UPSTREAM_ERROR", "UNAVAILABLE"}


class LookupRequestError(OSError):
    """A classified failed request. Subclasses OSError for older callers."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.code, self.http_status, self.retry_after = code, http_status, retry_after


def _retry_after(value: str | None, now: float) -> float | None:
    if not value:
        return None
    if value.strip().isdigit():
        return float(value.strip())
    try:
        moment = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, moment.timestamp() - now)


def classify(error: BaseException) -> LookupRequestError:
    if isinstance(error, LookupRequestError):
        return error
    if isinstance(error, urllib.error.HTTPError):
        headers = error.headers
        wait = _retry_after(headers.get("Retry-After") if headers else None, time.time())
        code = {
            429: "RATE_LIMITED",
            503: "UNAVAILABLE",
            504: "QUERY_TIMEOUT",
            500: "UPSTREAM_ERROR",
            502: "UPSTREAM_ERROR",
        }.get(error.code, "REFUSED")
        return LookupRequestError(
            code, f"HTTP {error.code}: {error.reason}", http_status=error.code, retry_after=wait
        )
    if isinstance(error, (TimeoutError, socket.timeout)):
        return LookupRequestError("TIMEOUT", "Request timed out")
    if isinstance(error, ValueError):
        return LookupRequestError("RESPONSE_INVALID", str(error))
    # Includes URLError and an injected fetch's OSError.
    return LookupRequestError("NETWORK_ERROR", str(error))


def _get(url: str, timeout: float, accept: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload: bytes = response.read(MAX_RESPONSE_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise classify(error) from error
    if len(payload) > MAX_RESPONSE_BYTES:
        raise LookupRequestError("RESPONSE_LIMIT", "Wikidata response exceeds the discovery limit")
    return payload


def fetch_sparql(query: str, timeout: float = 60.0) -> bytes:
    """One query-service request. Retries are the caller's decision."""
    url = SPARQL_ENDPOINT + "?" + urllib.parse.urlencode({"query": query})
    return _get(url, timeout, "application/sparql-results+json")


def fetch_action(params: dict[str, str], timeout: float = 30.0) -> bytes:
    url = ACTION_ENDPOINT + "?" + urllib.parse.urlencode(params | {"format": "json"})
    payload = _get(url, timeout, "application/json")
    body = json.loads(payload)
    if isinstance(body, dict) and "error" in body:
        error = body["error"]
        code = "RATE_LIMITED" if error.get("code") in {"ratelimited", "maxlag"} else "REFUSED"
        raise LookupRequestError(code, f"Wikidata API error {error.get('code')}")
    return payload


@dataclass
class QueryRecord:
    path: str
    names: int
    attempts: int = 0
    outcome: str = "PENDING"
    http_status: int | None = None
    latency_ms: int = 0
    results: int = 0
    retry_after: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class LookupReport:
    """What a run did, for the sync summary and the Admin page."""

    requests: int = 0
    cache_hits: int = 0
    deferred: int = 0
    found: int = 0
    no_match: int = 0
    failed: int = 0
    action_api_names: int = 0
    batch_size_final: int = BATCH_SIZE
    budget_exhausted: bool = False
    stopped_reason: str | None = None
    resume_at: str | None = None
    reasons: dict[str, int] = field(default_factory=dict)
    queries: list[QueryRecord] = field(default_factory=list)

    def reason(self, code: str) -> None:
        self.reasons[code] = self.reasons.get(code, 0) + 1

    def as_dict(self) -> dict[str, Any]:
        values = dict(self.__dict__)
        values["queries"] = [item.as_dict() for item in self.queries[:QUERY_LOG_LIMIT]]
        values["queries_truncated"] = max(0, len(self.queries) - QUERY_LOG_LIMIT)
        return values


@dataclass(frozen=True)
class Evidence:
    """A kept raw response and the names it answers."""

    path: str
    form: str
    payload: bytes


@dataclass
class Clock:
    """Injectable time, sleep and jitter, so tests never wait."""

    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    jitter: Callable[[], float] = random.random


def backoff(attempt: int, clock: Clock) -> float:
    """Full-jitter exponential backoff, at most MAX_BACKOFF_SECONDS."""
    ceiling = min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (1 << max(0, attempt - 1)))
    return ceiling / 2 + clock.jitter() * ceiling / 2


def _name_retry(attempts: int, minimum: float, clock: Clock) -> timedelta:
    wait = min(NAME_RETRY_MAX, NAME_RETRY_BASE * (1 << min(20, max(0, attempts - 1))))
    wait = max(wait, timedelta(seconds=minimum))
    return wait + timedelta(seconds=clock.jitter() * 60)


class Checkpoints:
    """Per-name outcomes that make discovery resumable and cached."""

    def __init__(self, connection: Connection[Any], clock: Clock) -> None:
        self.connection, self.clock = connection, clock

    def load(self, keys: Iterable[str]) -> dict[str, dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT name_key, status, attempts, evidence_path, evidence_form,
                      looked_up_at, next_attempt_at
               FROM football.official_source_discovery_lookups WHERE name_key = ANY(%s)""",
            (list(keys),),
        ).fetchall()
        return {
            row[0]: dict(
                zip(
                    (
                        "status",
                        "attempts",
                        "evidence_path",
                        "evidence_form",
                        "looked_up_at",
                        "next_attempt_at",
                    ),
                    row[1:],
                    strict=True,
                )
            )
            for row in rows
        }

    def answered(self, key: str, name: str, found: bool, evidence: Evidence) -> None:
        self.connection.execute(
            """INSERT INTO football.official_source_discovery_lookups
               (name_key, name, status, attempts, reason_code, http_status, evidence_path,
                evidence_form, looked_up_at, next_attempt_at, updated_at)
               VALUES (%s,%s,%s,0,NULL,NULL,%s,%s,%s,NULL,%s)
               ON CONFLICT (name_key) DO UPDATE SET
                 name=EXCLUDED.name, status=EXCLUDED.status, attempts=0, reason_code=NULL,
                 http_status=NULL, evidence_path=EXCLUDED.evidence_path,
                 evidence_form=EXCLUDED.evidence_form, looked_up_at=EXCLUDED.looked_up_at,
                 next_attempt_at=NULL, updated_at=EXCLUDED.updated_at""",
            (
                key,
                name,
                "FOUND" if found else "NO_MATCH",
                evidence.path,
                evidence.form,
                self.clock.now(),
                self.clock.now(),
            ),
        )

    def failed(
        self, key: str, name: str, error: LookupRequestError, minimum_wait: float = 0.0
    ) -> datetime:
        row = self.connection.execute(
            """SELECT attempts FROM football.official_source_discovery_lookups
               WHERE name_key=%s""",
            (key,),
        ).fetchone()
        attempts = (int(row[0]) if row else 0) + 1
        retry = self.clock.now() + _name_retry(attempts, minimum_wait, self.clock)
        # A failure never erases an earlier answer; it only delays the next try.
        self.connection.execute(
            """INSERT INTO football.official_source_discovery_lookups
               (name_key, name, status, attempts, reason_code, http_status, next_attempt_at,
                updated_at)
               VALUES (%s,%s,'FAILED',%s,%s,%s,%s,%s)
               ON CONFLICT (name_key) DO UPDATE SET
                 status=CASE WHEN official_source_discovery_lookups.evidence_path IS NULL
                             THEN 'FAILED' ELSE official_source_discovery_lookups.status END,
                 attempts=EXCLUDED.attempts, reason_code=EXCLUDED.reason_code,
                 http_status=EXCLUDED.http_status, next_attempt_at=EXCLUDED.next_attempt_at,
                 updated_at=EXCLUDED.updated_at""",
            (key, name, attempts, error.code, error.http_status, retry, self.clock.now()),
        )
        return retry


class Budget:
    def __init__(self, clock: Clock, report: LookupReport) -> None:
        self.clock, self.report = clock, report
        self.started = clock.monotonic()

    def left(self) -> bool:
        if self.report.requests >= MAX_REQUESTS:
            self.report.budget_exhausted = True
            return False
        if self.clock.monotonic() - self.started >= TIME_BUDGET_SECONDS:
            self.report.budget_exhausted = True
            return False
        return True


def keep(data_root: Path, form: str, payload: bytes) -> Evidence:
    digest = hashlib.sha256(payload).hexdigest()
    suffix = "json"
    prefix = "wikidata" if form == SPARQL else "wikidata-api"
    relative = f"raw/official-sources/discovery/{prefix}-{digest}.{suffix}"
    ImmutableFileStore(data_root).publish(relative, payload)
    return Evidence(relative, form, payload)


def attempt(
    request: Callable[[], bytes],
    record: QueryRecord,
    budget: Budget,
    clock: Clock,
    *,
    split_on_timeout: bool,
) -> bytes:
    """Run one logical request with jittered retries; raise its final classified error.

    A query-service timeout on a batch is raised at once when the caller can
    split the batch, because a smaller query is likelier to finish.
    """
    while True:
        if not budget.left():
            raise LookupRequestError("BUDGET_EXHAUSTED", "Discovery request budget reached")
        record.attempts += 1
        budget.report.requests += 1
        started = clock.monotonic()
        try:
            payload = request()
        except (OSError, ValueError) as raw:
            error = classify(raw)
            record.latency_ms += int((clock.monotonic() - started) * 1000)
            record.outcome, record.http_status = error.code, error.http_status
            record.retry_after = error.retry_after
            budget.report.reason(error.code)
            if split_on_timeout and error.code in {"QUERY_TIMEOUT", "TIMEOUT"}:
                raise error from raw
            limited = error.code in {"RATE_LIMITED", "UNAVAILABLE"}
            if limited and error.retry_after is not None:
                if error.retry_after > MAX_RETRY_AFTER_SECONDS:
                    raise error from raw
                wait = error.retry_after + clock.jitter()
            elif error.code in _TRANSIENT or limited:
                wait = backoff(record.attempts, clock)
            else:
                raise error from raw
            if record.attempts >= MAX_ATTEMPTS:
                raise error from raw
            clock.sleep(wait)
            continue
        record.latency_ms += int((clock.monotonic() - started) * 1000)
        record.outcome = "OK"
        return payload
