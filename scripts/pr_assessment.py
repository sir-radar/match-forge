"""Read and validate the versioned PR self-review record."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

REPOSITORY = "sir-radar/match-forge"
OWNER_ID = 32741303
MAIN = "main"
GATE = "MatchForge Follow-Up Gate"
MARKER = "<!-- matchforge-self-review:v1 -->"
RECORD = re.compile(re.escape(MARKER) + r"\r?\n```json\r?\n(.*)\r?\n```", re.DOTALL)
MAX_BYTES = 40_000
SCHEMA = Path(__file__).resolve().parents[1] / "schemas/contracts/pr-self-review.schema.json"
COMPLETE = {"COMPLETE_NO_FOLLOWUPS", "COMPLETE_WITH_FOLLOWUPS"}


class Blocked(ValueError):
    """An actionable delivery gate failure."""


def clock(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise Blocked("SELF_REVIEW_INVALID: duplicate JSON key")
    return record


def read_assessment(raw: str) -> dict[str, Any]:
    if len(raw.encode()) > MAX_BYTES:
        raise Blocked("SELF_REVIEW_INVALID: record exceeds 40 KB")
    try:
        record = json.loads(raw, object_pairs_hook=unique_object)
    except (json.JSONDecodeError, RecursionError) as error:
        raise Blocked("SELF_REVIEW_INVALID: expected a JSON object with unique keys") from error
    validator = Draft202012Validator(json.loads(SCHEMA.read_text()), format_checker=FormatChecker())
    if problem := next(validator.iter_errors(record), None):
        field = ".".join(map(str, problem.absolute_path)) or "root"
        raise Blocked(f"SELF_REVIEW_INVALID: {field} violates {problem.validator}")
    try:
        if clock(record["reviewed_at"]).tzinfo is None:
            raise ValueError("time zone required")
    except ValueError as error:
        raise Blocked("SELF_REVIEW_INVALID: review timestamp requires a time zone") from error
    keys = [item["key"] for item in record["follow_ups"]]
    if len(set(keys)) != len(keys):
        raise Blocked("SELF_REVIEW_INVALID: duplicate follow-up key")
    return dict(record)


def require_complete(record: dict[str, Any]) -> None:
    if record["status"] not in COMPLETE or record["blocking_issues"]:
        raise Blocked(
            "SELF_REVIEW_BLOCKED: finish the outstanding work and submit a new assessment"
        )
    if bool(record["follow_ups"]) != (record["status"] == "COMPLETE_WITH_FOLLOWUPS"):
        raise Blocked("SELF_REVIEW_INVALID: completion status disagrees with the follow-up list")
    if not any(entry["outcome"] == "PASS" for entry in record["verification"]):
        raise Blocked("SELF_REVIEW_BLOCKED: no passing verification is recorded")


def comment_body(record: dict[str, Any]) -> str:
    # Compact JSON keeps user strings on one line and inside the code fence.
    return f"{MARKER}\n```json\n{json.dumps(record, ensure_ascii=True)}\n```"


def submitted_assessment(
    pull: dict[str, Any], comments: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    author_id = pull["user"]["id"]
    submissions = [
        note
        for note in comments
        if note["user"]["id"] == author_id and note["body"].startswith(MARKER)
    ]
    if not submissions:
        raise Blocked("SELF_REVIEW_NOT_SUBMITTED: publish the prepared, head-specific assessment")
    latest = max(submissions, key=lambda note: note["id"])
    record = parse_submission(pull, latest)
    # Preserve the original review when a PR later needs a revised assessment.
    if clock(record["reviewed_at"]) > clock(pull["created_at"]) and not any(
        preopening_review(pull, note) for note in submissions if note != latest
    ):
        raise Blocked("SELF_REVIEW_NOT_SUBMITTED: the original pre-opening assessment is absent")
    return record, latest


def preopening_review(pull: dict[str, Any], note: dict[str, Any]) -> bool:
    try:
        record = parse_submission(pull, note)
        require_complete(record)
        return clock(record["reviewed_at"]) <= clock(pull["created_at"])
    except Blocked:
        return False


def parse_submission(pull: dict[str, Any], note: dict[str, Any]) -> dict[str, Any]:
    match = RECORD.fullmatch(note["body"].strip())
    if not match or note["created_at"] != note["updated_at"]:
        raise Blocked("SELF_REVIEW_INVALID: publish a new comment containing the unedited record")
    record = read_assessment(match[1])
    if record["agent"]["github_login"].lower() != pull["user"]["login"].lower():
        raise Blocked("SELF_REVIEW_INVALID: agent login does not match the PR author")
    if record["branch"] != pull["head"]["ref"]:
        raise Blocked("SELF_REVIEW_INVALID: reviewed branch does not match this PR")
    if clock(record["reviewed_at"]) > clock(note["created_at"]):
        raise Blocked("SELF_REVIEW_INVALID: review timestamp is later than publication")
    return record
