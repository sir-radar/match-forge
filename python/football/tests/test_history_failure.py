from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

import psycopg
import pytest
from football.product.api_football import ApiFootballError, CapabilityStatus
from football.product.football_data_org import FootballDataOrgError
from football.product.history_work import classify_history_failure
from football.work.contracts import RetryClassification


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (psycopg.errors.SerializationFailure(), "RETRYABLE"),
        (psycopg.errors.DeadlockDetected(), "RETRYABLE"),
        (psycopg.errors.ConnectionFailure(), "RETRYABLE"),
        (psycopg.OperationalError("connection lost"), "RETRYABLE"),
        (TimeoutError(), "RETRYABLE"),
        (
            ApiFootballError("API-Football quota or cooldown active; request suppressed"),
            "RETRYABLE",
        ),
        (ApiFootballError("unclassified provider failure"), "NON_RETRYABLE"),
        (ApiFootballError("API-Football quota reservation is missing"), "NON_RETRYABLE"),
        (ApiFootballError("API_FOOTBALL_API_KEY is required"), "BLOCKED_EXTERNAL"),
        (
            FootballDataOrgError("FOOTBALL_DATA_DOT_ORG_API_TOKEN is required"),
            "BLOCKED_EXTERNAL",
        ),
        (
            FootballDataOrgError("football-data.org transport returned non-bytes data"),
            "NON_RETRYABLE",
        ),
        (
            psycopg.errors.RaiseException(
                "unresolved canonical fixture identity conflict at team/timestamp"
            ),
            "BLOCKED_EXTERNAL",
        ),
        (
            ApiFootballError(
                "plan restricted", capability_status=CapabilityStatus.PLAN_RESTRICTION
            ),
            "BLOCKED_EXTERNAL",
        ),
        (psycopg.errors.RaiseException("unknown integrity guard"), "NON_RETRYABLE"),
        (psycopg.errors.RaiseException(), "NON_RETRYABLE"),
        (psycopg.errors.UniqueViolation(), "NON_RETRYABLE"),
        (psycopg.errors.UndefinedFunction(), "NON_RETRYABLE"),
        (psycopg.errors.ProtocolViolation(), "NON_RETRYABLE"),
        (ApiFootballError("API-Football returned invalid JSON"), "NON_RETRYABLE"),
        (ApiFootballError("API-Football response must contain a list"), "NON_RETRYABLE"),
        (FileNotFoundError(), "NON_RETRYABLE"),
        (PermissionError(), "NON_RETRYABLE"),
        (ValueError(), "NON_RETRYABLE"),
    ],
)
def test_history_failure_classification(error: Exception, expected: str) -> None:
    assert classify_history_failure(error) == RetryClassification(expected)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(403, "BLOCKED_EXTERNAL"), (429, "RETRYABLE"), (503, "RETRYABLE"), (404, "NON_RETRYABLE")],
)
def test_provider_http_cause_controls_retry(status: int, expected: str) -> None:
    error = ApiFootballError("API-Football request failed for /fixtures")
    error.__cause__ = HTTPError("https://example.invalid", status, "failed", Message(), None)
    assert classify_history_failure(error) == RetryClassification(expected)


@pytest.mark.parametrize("error_type", [ApiFootballError, FootballDataOrgError])
def test_provider_network_cause_remains_retryable(
    error_type: type[ApiFootballError | FootballDataOrgError],
) -> None:
    error = error_type("provider request failed")
    error.__cause__ = TimeoutError("network timed out")
    assert classify_history_failure(error) == RetryClassification.RETRYABLE


def test_quota_body_rejection_remains_retryable_with_a_deadline() -> None:
    from football.product.api_football import ApiFootballClient

    client = ApiFootballClient(
        "test", transport=lambda _url, _headers: b'{"errors":{"rateLimit":"reached"},"response":[]}'
    )
    with pytest.raises(ApiFootballError) as caught:
        client.competitions()
    assert caught.value.retry_after is not None
    assert classify_history_failure(caught.value) == RetryClassification.RETRYABLE


def test_history_worker_claim_and_guards(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product import history_worker as hw
    from football.work.contracts import WorkContractError
    from football.work.storage import WorkLeaseLost

    conn = MagicMock()
    worker = hw.HistorySyncWorker(conn, MagicMock(), tmp_path, tmp_path / "artifacts")
    with pytest.raises(WorkLeaseLost):
        worker._owned()

    cursor = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    cursor.execute.return_value.fetchone.return_value = (None,)
    with pytest.raises(WorkContractError, match="migration 202611020200"):
        worker._claim_history_job(datetime(2026, 10, 10, tzinfo=UTC))

    job_id = uuid4()
    work_id = uuid4()
    claim = SimpleNamespace(work_id=work_id, attempt_count=1)
    cursor.fetchone.side_effect = [("ok",), (39, 2026, 0)]
    cursor.fetchall.return_value = [(job_id,)]
    cursor.execute.return_value = cursor
    monkeypatch.setattr(hw, "provider_work_claimable", lambda _c, _p: True)
    monkeypatch.setattr(hw, "claim_history_request", lambda *_a, **_k: claim)
    monkeypatch.setattr(hw, "heartbeat_history_request", lambda _c, c, *_a, **_k: c)
    claimed = worker._claim_history_job(datetime(2026, 10, 10, tzinfo=UTC))
    assert claimed == (job_id, 39, 2026, 1)

    with pytest.raises(WorkContractError, match="already owns"):
        worker._claim_history_job(datetime(2026, 10, 10, tzinfo=UTC))

    worker._inside_step = True
    with pytest.raises(WorkContractError, match="cannot run inside publication"):
        worker._before_io()
