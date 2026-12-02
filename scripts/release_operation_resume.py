"""Review exact serving dependencies and retain approvals outside Git."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from football.product.domain import sha256_json

from scripts import release_operations as operations
from scripts.release_agent import APPLIED_ONLY_PATH, Agent, Block, iso, owner_only, write_private
from scripts.release_risk import migration_blobs

REQUESTS = "operation-resume-requests"
SHA256 = re.compile(r"[0-9a-f]{64}")

# These observations can change on every worker cycle without changing the
# checkpoint the reviewer is authorizing.
OBSERVATIONS = {
    "updated_at",
    "failure",
    "reason",
    "status",
    "resume_review",
    "issue_reports",
    "issue_report_error",
    "resume_review_id",
}


def compare(
    agent: Agent, key: str, base: str, live: str, conflicts: set[str], progress: dict[str, Any]
) -> dict[str, Any]:
    """Report dependency deltas without granting compatibility."""
    path = f"infrastructure/release/operation-resumes/{key}.json"
    raw = agent.git.show(live, path)
    try:
        record = json.loads(raw, object_pairs_hook=operations.unique_object) if raw else {}
    except ValueError:
        record = {}
    if (
        not isinstance(record, dict)
        or record.get("declaration_sha256") != progress["declaration_sha256"]
    ):
        record = {}
    prior = record.get("paths")
    pins = prior if isinstance(prior, dict) else {}
    names = conflicts | pins.keys()
    paths = tree_paths(agent, live, names)
    previous = tree_paths(agent, base, conflicts - pins.keys()) | pins
    expected = set(migration_blobs(agent.git.mirror, live))
    applied = set(agent.database.applied())
    approved, retained = ledger_expectations(agent, live, record)
    changes = [
        {"path": name, "before": previous.get(name), "after": value}
        for name, value in paths.items()
        if name not in pins or previous.get(name) != value
    ]
    return {
        "state": "STALE_RESUME_RECORD",
        "serving_sha": live,
        "changes": changes,
        "missing_migrations": sorted((expected | retained) - applied),
        "unexpected_migrations": sorted(applied - expected - approved),
        "applied_migrations": sorted(applied),
        "declaration_sha256": progress["declaration_sha256"],
        "paths": paths,
    }


def tree_paths(agent: Agent, sha: str, names: set[str]) -> dict[str, str | None]:
    paths: dict[str, str | None] = dict.fromkeys(sorted(names))
    if not paths:
        return paths
    entries = agent.git.run(
        "--literal-pathspecs", "ls-tree", "--full-tree", "-z", sha, "--", *paths
    )
    for entry in entries.split("\0"):
        if entry:
            metadata, filename = entry.split("\t", 1)
            mode, _, blob = metadata.split()
            paths[filename] = f"{mode} {blob}"
    return paths


def ledger_expectations(
    agent: Agent, live: str, record: dict[str, Any]
) -> tuple[set[int], set[int]]:
    raw = agent.git.show(live, APPLIED_ONLY_PATH)
    approved = {int(item["version"]) for item in json.loads(raw)} if raw else set()
    retained = record.get("applied_only_migrations")
    versions = (
        set(retained)
        if isinstance(retained, list) and all(type(value) is int for value in retained)
        else set()
    )
    return approved | versions, versions


def authorize(
    directory: Path,
    key: str,
    review: dict[str, Any],
    progress: dict[str, Any],
    identity: dict[str, Any],
    now: datetime,
) -> bool:
    """Called under the operating-operation lock immediately before execution."""
    target = {
        field: review[field] for field in ("declaration_sha256", "paths", "applied_migrations")
    } | {"database": identity, "operation_id": key}
    target_hash = sha256_json(target)
    audit = directory / "operation-evidence" / key / "resume-reviews" / f"{target_hash}.json"
    checkpoint_evidence = checked_checkpoint(directory, key, progress)
    if audit.exists():
        existing = read_private_json(audit)
        if existing["target"] != target:
            raise Block("The saved resume review does not match the serving state.")
        progress["resume_review_id"] = existing["review_id"]
        return True
    checkpoint = {name: value for name, value in progress.items() if name not in OBSERVATIONS}
    checkpoint_hash = sha256_json({"progress": checkpoint, "evidence": checkpoint_evidence})
    proposal = sha256_json(
        {
            "target": target,
            "serving_sha": review["serving_sha"],
            "checkpoint": checkpoint_hash,
        }
    )
    review.update(state="REVIEW_REQUIRED", review_id=proposal)
    request = directory / REQUESTS / f"{key}-{proposal}.json"
    try:
        approval = read_private_json(request)
    except FileNotFoundError:
        return False
    if (
        not isinstance(approval, dict)
        or approval.get("operation_id") != key
        or approval.get("review_id") != proposal
        or not valid_reason(approval.get("reason"))
        or approval.get("approved_by") not in {"admin-owner", "operating-host-owner"}
    ):
        raise Block("The resume approval is invalid.")
    audit.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(
        audit,
        {
            "target": target,
            "review_id": proposal,
            "checkpoint_sha256": checkpoint_hash,
            "serving_sha": review["serving_sha"],
            "approval": approval,
            "accepted_at": iso(now),
            "changes": review["changes"],
        },
    )
    review["state"] = "READY_TO_RESUME"
    progress["resume_review_id"] = proposal
    return True


def read_private_json(path: Path) -> Any:
    return json.loads(owner_only(path).read_text(), object_pairs_hook=operations.unique_object)


def checked_checkpoint(directory: Path, key: str, progress: dict[str, Any]) -> Any:
    status = directory / "operation-status" / f"{key}.json"
    if status.exists():
        owner_only(status)
    checkpoint = progress.get("checkpoint")
    if checkpoint is None:
        return None
    if not isinstance(checkpoint, str):
        raise Block("The saved checkpoint reference is invalid.")
    path = Path(checkpoint)
    if len(path.parts) != 2 or path.parts[0] != key or path.suffix != ".json":
        raise Block("The saved checkpoint reference is invalid.")
    evidence = read_private_json(directory / "operation-evidence" / path)
    if not isinstance(evidence, dict):
        raise Block("The saved checkpoint evidence is invalid.")
    return evidence


def valid_reason(reason: Any) -> bool:
    return isinstance(reason, str) and bool(reason.strip()) and len(reason.encode()) <= 1000


def cli(directory: Path, key: str, approval: str | None, reason: str | None) -> None:
    if not operations.IDENTIFIER.fullmatch(key):
        raise SystemExit("Invalid operation ID.")
    status = operations.read_status(directory, key)
    review = status.get("resume_review", {})
    if not approval:
        print(json.dumps(review, indent=2, sort_keys=True))
        return
    if (
        status["status"] != "BLOCKED"
        or review.get("state") != "REVIEW_REQUIRED"
        or review.get("review_id") != approval
        or not SHA256.fullmatch(approval)
        or not valid_reason(reason)
    ):
        raise SystemExit("Approve the current review ID with a reason of at most 1000 bytes.")
    assert reason is not None
    destination = directory / REQUESTS
    destination.mkdir(mode=0o700, exist_ok=True)
    record = {
        "operation_id": key,
        "review_id": approval,
        "reason": reason.strip(),
        "approved_by": "operating-host-owner",
        "approved_at": iso(datetime.now().astimezone()),
    }
    with tempfile.TemporaryDirectory(dir=destination) as folder:
        temporary = Path(folder) / "request.json"
        write_private(temporary, record)
        path = destination / f"{key}-{approval}.json"
        try:
            os.link(temporary, path)
        except FileExistsError:
            existing = json.loads(owner_only(path).read_text())
            if existing.get("reason") != record["reason"]:
                raise SystemExit("This review already has a different approval.") from None
        descriptor = os.open(destination, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    print("Resume review approved. The worker will revalidate it on the next eligible cycle.")
