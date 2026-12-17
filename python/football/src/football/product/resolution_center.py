"""Qualified JSON bridge for the private-local Go Admin Resolution Center."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection

from football.product import fixture_duplicate_reports as duplicates
from football.product.resolution_actions import apply_one, preview
from football.product.resolution_batches import apply_batch, preview_batch, validate_batch
from football.product.resolution_cases import case_detail, case_page
from football.product.resolution_data import missing_page
from football.product.resolution_errors import invalid_request, report
from football.product.resolution_guidance import item_summary
from football.product.resolution_migration import migration_page
from football.product.resolution_overview import overview
from football.product.resolution_recovery import run_pending_recovery
from football.product.resolution_results import results_page

VIEWS = {
    "identity",
    "fixtures",
    "external",
    "missing",
    "results",
    "parity",
    "cutover",
    "history",
    "detail",
    "overview",
    "deletions",
}

ACTIONS = {
    "APPROVE",
    "REJECT",
    "CORRECT",
    "QUARANTINE",
    "REQUEST_EVIDENCE",
    "BLOCK",
    "REVALIDATE",
    "RESOLVE_DUPLICATE",
    "DEFER",
    "VERIFY",
    "RECOVER",
    "EXCLUDE",
    "RECHECK_PARITY",
    "REHEARSE_STAGE",
    "ROLLBACK_STAGE",
    "SWITCH_STAGE",
}
FIELDS = {"case_key", "action", "reason", "candidate", "evidence_version", "request_id", "approved"}


def validate_case(request: dict[str, Any], *, applying: bool = False) -> None:
    if not isinstance(request, dict) or set(request) - FIELDS:
        raise invalid_request("unsupported decision fields")
    key, action, reason = request.get("case_key"), request.get("action"), request.get("reason")
    if not isinstance(key, str) or not re.fullmatch(r"[a-z_]+:[A-Za-z0-9_.:-]{1,220}", key):
        raise invalid_request("invalid case key")
    if not isinstance(action, str) or action not in ACTIONS:
        raise invalid_request("unsupported decision action")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2000:
        raise invalid_request("a review reason is required (maximum 2000 characters)")
    candidate = request.get("candidate", {})
    if not isinstance(candidate, dict) or any(
        not isinstance(v, str) or len(v) > 256 for v in candidate.values()
    ):
        raise invalid_request("candidate fields must be strings")
    if set(candidate) - {
        "target_mapping_id",
        "original_decision_id",
        "fixture_registration_id",
        "orientation",
        "fixture_id",
        "source_snapshot_id",
        "target_path",
        "recovery_path",
        "exclusion_scope",
        "claim_id",
    }:
        raise invalid_request("unsupported candidate fields")
    if applying:
        validate_approval(request)


def validate_approval(request: dict[str, Any]) -> None:
    if request.get("approved") is not True:
        raise invalid_request("explicit operator approval is required")
    try:
        UUID(request["request_id"])
    except (KeyError, TypeError, ValueError) as error:
        raise invalid_request("a request ID is required") from error
    if not re.fullmatch(r"[a-f0-9]{64}", request.get("evidence_version", "")):
        raise invalid_request("preview evidence version is required")


def validate_query(query: dict[str, Any]) -> None:
    if not isinstance(query, dict) or set(query) - {
        "provider",
        "status",
        "kind",
        "q",
        "page",
        "page_size",
        "case_key",
    }:
        raise invalid_request("unsupported query fields")
    page, size = query.get("page", 1), query.get("page_size", 20)
    if (
        type(page) is not int
        or type(size) is not int
        or page < 1
        or size not in {20, 50, 100}
        or page > (2**63 - 1) // size
    ):
        raise invalid_request("invalid pagination; page_size must be 20, 50, or 100")
    for key in ("provider", "status", "kind", "q", "case_key"):
        if not isinstance(query.get(key, ""), str) or len(query.get(key, "")) > 256:
            raise invalid_request("invalid filter")


def read_view(
    connection: Connection[Any], repo: Path, root: Path, request: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(request, dict) or set(request) - {"operation", "view", "query"}:
        raise invalid_request("unsupported resolution request")
    view, query = request.get("view"), request.get("query", {})
    validate_query(query)
    if view not in VIEWS:
        raise invalid_request("unsupported resolution view")
    if view == "detail":
        return case_detail(connection, root, query.get("case_key", ""))
    if view == "deletions":
        from football.product.fixture_deletion import pending_manifests

        return {"items": pending_manifests(connection)}
    if view == "overview":
        url = os.environ["DATABASE_URL"]
        return overview(lambda: psycopg.connect(url, connect_timeout=5), repo, root)
    if view in {"identity", "fixtures", "external", "history"}:
        page = case_page(connection, view, query)
    elif view == "missing":
        page = missing_page(connection, root, query)
    elif view == "results":
        page = results_page(connection, query)
    else:
        page = migration_page(repo, view, query, connection)
    for item in page["items"]:
        item.update(item_summary(view, item))
    return page


def execute(
    connection: Connection[Any], repo: Path, root: Path, request: dict[str, Any]
) -> dict[str, Any]:
    operation = request.get("operation")
    if operation == "recover_work":
        return run_pending_recovery(connection, root)
    if operation == "run_backlog_remediation":
        from football.product.resolution_backlog_remediation import run_remediation

        budget = float(request.get("time_budget_seconds", 120.0))
        return run_remediation(connection, root, time_budget_seconds=min(max(budget, 5.0), 300.0))
    if operation == "read":
        if request.get("view") != "overview":
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return read_view(connection, repo, root, request)
    if operation == "preview":
        validate_case(request["request"])
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return preview(connection, root, request["request"])
    if operation in {"batch_preview", "batch_apply"}:
        return execute_batch(connection, root, request)
    if operation in DUPLICATE_OPERATIONS:
        return execute_duplicate(connection, request)
    if operation != "apply":
        raise invalid_request("unsupported operation")
    actor = request.get("actor")
    if not isinstance(actor, str) or not re.fullmatch(r"owner:[a-f0-9]{16}", actor):
        raise invalid_request("authenticated owner identity is required")
    validate_case(request["request"], applying=True)
    return apply_one(connection, root, request["request"], actor)


# Owner Mark as Duplicate (fixture_duplicate_reports); writes need the owner identity.
DUPLICATE_OPERATIONS = {
    "duplicate_search",
    "duplicate_preview",
    "duplicate_submit",
    "duplicate_reverse",
    "duplicate_status",
}


def execute_duplicate(connection: Connection[Any], request: dict[str, Any]) -> dict[str, Any]:
    if set(request) - {"operation", "view", "body", "actor"}:
        raise invalid_request("unsupported duplicate request")
    operation, body = request["operation"], request.get("body", {})
    if operation == "duplicate_search":
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return duplicates.search(connection, body)
    if operation == "duplicate_preview":
        return duplicates.preview(connection, body)
    if operation == "duplicate_status":
        return duplicates.submissions(connection, body)
    if operation == "duplicate_submit":
        return duplicates.submit(connection, body, str(request.get("actor", "")))
    return duplicates.reverse(connection, body, str(request.get("actor", "")))


def execute_batch(
    connection: Connection[Any], root: Path, request: dict[str, Any]
) -> dict[str, Any]:
    requests = request["requests"]
    validate_batch(requests)
    applying = request["operation"] == "batch_apply"
    for item in requests:
        validate_case(item, applying=applying)
    if not applying:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return preview_batch(connection, root, requests)
    actor = request.get("actor")
    if not isinstance(actor, str) or not re.fullmatch(r"owner:[a-f0-9]{16}", actor):
        raise invalid_request("authenticated owner identity is required")
    return apply_batch(connection, root, requests, actor)


def data_root(repo: Path) -> Path:
    root = Path(os.environ.get("FOOTBALL_DATA_ROOT", str(repo / ".local/football-data")))
    return root if root.is_absolute() else repo / root


def handle(repo: Path, root: Path, request: Any) -> dict[str, Any]:
    """Run one request on its own connection and return the bridge response."""
    try:
        if not isinstance(request, dict):
            raise invalid_request("one JSON object is required")
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as connection:
            connection.execute("SET statement_timeout='20s'")
            connection.commit()
            result = execute(connection, repo, root, request)
        return {"status_code": 200, "data": result}
    except Exception as error:  # noqa: BLE001 - every failure is classified for the API.
        return report(error)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument(
        "--serve",
        action="store_true",
        help="answer one JSON request per stdin line until stdin closes",
    )
    args = parser.parse_args()
    root = data_root(args.repo_root)
    if not args.serve:
        try:
            request = json.load(sys.stdin)
        except ValueError:
            request = None
        print(json.dumps(handle(args.repo_root, root, request), default=str))
        return 0
    # A long-lived worker avoids paying interpreter and import start-up per request.
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            request = None
        sys.stdout.write(json.dumps(handle(args.repo_root, root, request), default=str) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
