"""Stable Resolution Center error codes shared with the Go API and the web client.

Each outcome carries the HTTP status the API returns, a stable machine code the
web client maps to plain language, and whether retrying the same request can
succeed. Domain owners keep raising ``ValueError`` for blocked decisions; this
module classifies those and unexpected failures at the bridge boundary.
"""

from __future__ import annotations

import sys
import traceback
import uuid
from typing import Any

import psycopg
from psycopg import errors as pg_errors


class ResolutionError(ValueError):
    """A classified failure; a ``ValueError`` so existing domain callers still catch it."""

    def __init__(self, code: str, message: str, status: int, retryable: bool = False) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.retryable = code, message, status, retryable


def invalid_request(message: str) -> ResolutionError:
    return ResolutionError("invalid_request", message, 400)


def case_not_found(message: str) -> ResolutionError:
    return ResolutionError("case_not_found", message, 404)


def unsupported_scope(message: str) -> ResolutionError:
    return ResolutionError("unsupported_scope", message, 422)


STALE_MARKERS = ("preview again", "fresh preview", "changed since", "obtain a fresh")


def classify(error: BaseException) -> tuple[dict[str, Any], str | None]:
    """Return the bridge response and, for unexpected failures, a log line."""
    if isinstance(error, ResolutionError):
        return outcome(error), None
    if isinstance(error, pg_errors.QueryCanceled):
        return outcome(
            ResolutionError(
                "timeout",
                "The database did not answer in time. Narrow the filters or retry.",
                504,
                True,
            )
        ), None
    if isinstance(
        error,
        pg_errors.LockNotAvailable
        | pg_errors.SerializationFailure
        | pg_errors.DeadlockDetected
        | pg_errors.TooManyConnections,
    ):
        return outcome(
            ResolutionError(
                "service_busy",
                "Another operation is using this data. Retry in a moment.",
                503,
                True,
            )
        ), None
    if isinstance(error, pg_errors.IntegrityError):
        return outcome(
            ResolutionError(
                "integrity_conflict",
                "The change conflicts with recorded data. Recheck the case before retrying.",
                409,
            )
        ), None
    if isinstance(error, psycopg.OperationalError):
        return outcome(
            ResolutionError(
                "database_unavailable",
                "The database is unavailable. Check the local database and retry.",
                503,
                True,
            )
        ), None
    if isinstance(error, ValueError):
        message = str(error)
        stale = any(marker in message for marker in STALE_MARKERS)
        return outcome(
            ResolutionError("stale_decision" if stale else "decision_blocked", message, 409)
        ), None
    if isinstance(error, OSError):
        return outcome(
            ResolutionError(
                "evidence_unavailable",
                "Retained evidence files could not be read. Check the data directory.",
                503,
            )
        ), None
    reference = uuid.uuid4().hex[:12]
    # Log the failure type and stack only; messages can contain source values.
    frames = "".join(traceback.format_tb(error.__traceback__))
    log = f"resolution server_error reference={reference} type={type(error).__name__}\n{frames}"
    failure = ResolutionError(
        "server_error",
        f"The Resolution Center failed unexpectedly. Reference {reference}.",
        500,
        True,
    )
    return {**outcome(failure), "reference": reference}, log


def outcome(error: ResolutionError) -> dict[str, Any]:
    return {
        "status_code": error.status,
        "error": error.message,
        "code": error.code,
        "retryable": error.retryable,
    }


def report(error: BaseException) -> dict[str, Any]:
    result, log = classify(error)
    if log:
        print(log, file=sys.stderr, flush=True)
    return result
