"""The bridge classifies every failure with a stable code and accurate status."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from football.product.resolution_center import validate_query
from football.product.resolution_errors import (
    ResolutionError,
    case_not_found,
    classify,
    invalid_request,
)
from psycopg import errors as pg_errors


@pytest.mark.parametrize(
    ("error", "status", "code", "retryable"),
    [
        (invalid_request("invalid filter"), 400, "invalid_request", False),
        (case_not_found("current mapping not found"), 404, "case_not_found", False),
        (pg_errors.QueryCanceled("statement timeout"), 504, "timeout", True),
        (pg_errors.LockNotAvailable("locked"), 503, "service_busy", True),
        (pg_errors.UniqueViolation("duplicate"), 409, "integrity_conflict", False),
        (
            ValueError("evidence or review changed; preview again before approval"),
            409,
            "stale_decision",
            False,
        ),
        (ValueError("backend qualification blocked this action"), 409, "decision_blocked", False),
        (FileNotFoundError("missing"), 503, "evidence_unavailable", False),
    ],
)
def test_known_failures_keep_their_meaning(error, status, code, retryable):
    result, log = classify(error)
    assert (result["status_code"], result["code"], result["retryable"]) == (status, code, retryable)
    assert result["error"] and log is None


def test_unexpected_failures_are_server_errors_with_a_logged_reference():
    try:
        {}["missing"]
    except KeyError as error:
        result, log = classify(error)
    assert result["status_code"] == 500 and result["code"] == "server_error"
    assert result["reference"] in result["error"] and log is not None
    assert result["reference"] in log and "missing" not in log.splitlines()[0]


def test_validation_errors_remain_value_errors_for_domain_callers():
    with pytest.raises(ResolutionError) as raised:
        validate_query({"page_size": 25})
    assert isinstance(raised.value, ValueError) and raised.value.status == 400


def test_serve_mode_answers_each_line_without_restarting(tmp_path):
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "football.product.resolution_center",
            "--repo-root",
            str(Path.cwd()),
            "--serve",
        ],
        input="not json\n" + json.dumps({"operation": "read", "view": "bogus"}) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": "",
            "DATABASE_URL": "postgresql://127.0.0.1:1/none",
            "FOOTBALL_DATA_ROOT": str(tmp_path),
        },
        check=True,
    )
    answers = [json.loads(line) for line in process.stdout.splitlines()]
    assert [answer["code"] for answer in answers] == ["invalid_request", "database_unavailable"]
    assert answers[1]["status_code"] == 503 and answers[1]["retryable"] is True
