"""Classify a proposed release from two immutable Git commits and reviewed effects."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

SHA = re.compile(r"[0-9a-f]{40}")
MIGRATION = re.compile(r"infrastructure/migrations/([0-9]+)_[^/]+\.sql")
IDENTIFIER = r"[a-z_][a-z_0-9]*"
NULLABLE_COLUMN = re.compile(
    rf"ALTER\s+TABLE\s+{IDENTIFIER}\.{IDENTIFIER}\s+ADD\s+COLUMN\s+"
    rf"{IDENTIFIER}\s+(?:text|boolean|integer|bigint|uuid|date|timestamptz)\s*;",
    re.IGNORECASE,
)
DANGEROUS_SQL = re.compile(
    r"\b(?:DROP|TRUNCATE|UPDATE|DELETE|INSERT|COPY|MERGE|CALL|REINDEX|VACUUM)\b"
    r"|\bALTER\s+(?:TYPE|SYSTEM|DATABASE|ROLE)\b"
    r"|\bALTER\s+COLUMN\b|\bSET\s+NOT\s+NULL\b",
    re.IGNORECASE,
)
# A Goose file may declare its release effect in a comment before "-- +goose Up":
# -- matchforge-release: {"effect": "...", "previous_build_compatible": true, "reason": "..."}
# The declaration is reviewed with the migration in its PR. It cannot lower the
# risk the SQL inspection finds, and DESTRUCTIVE also needs "irreversible": true.
DECLARATION = re.compile(r"--\s*matchforge-release:\s*(\{.*\})\s*")
MIGRATION_EFFECTS = {"ADDITIVE_MIGRATION", "DATA_MUTATION", "DESTRUCTIVE"}
EFFECTS = {
    "READ_ONLY": "LOW",
    "DISPOSABLE_CACHE": "LOW",
    "COMPATIBLE_OPERATION": "MODERATE",
    "ADDITIVE_MIGRATION": "MODERATE",
    "DATA_MUTATION": "HIGH",
    "DESTRUCTIVE": "HIGH",
}


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(root), *args],
        timeout=30,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"},
    )


def migration_checksums(root: Path, commit: str) -> dict[int, str]:
    migrations: dict[int, str] = {}
    for name in git(
        root, "ls-tree", "-rz", "--name-only", commit, "infrastructure/migrations"
    ).split(b"\0"):
        path = name.decode()
        if match := MIGRATION.fullmatch(path):
            version = int(match[1])
            if version <= 0 or version in migrations:
                raise ValueError("Duplicate or invalid Goose version.")
            migrations[version] = hashlib.sha256(git(root, "show", f"{commit}:{path}")).hexdigest()
    return migrations


def reviewed_effect(changes: dict[str, Any], path: str, *, migration: bool) -> tuple[str, str]:
    entry = changes.get(path)
    if not isinstance(entry, dict):
        return "UNKNOWN", "Runtime or filesystem effects have no review for these exact commits."
    effect, reason = entry.get("effect"), entry.get("reason")
    if not isinstance(effect, str) or effect not in EFFECTS:
        return "UNKNOWN", "Reviewed effect is unsupported or unresolved."
    if migration and effect not in {"ADDITIVE_MIGRATION", "DATA_MUTATION", "DESTRUCTIVE"}:
        return (
            "UNKNOWN",
            "Migration needs a matchforge-release declaration or an explicit SQL review.",
        )
    if not isinstance(reason, str) or not reason.strip():
        return "UNKNOWN", "Reviewed effect is missing a concrete reason."
    return EFFECTS[effect], reason


def release_declaration(header: str) -> dict[str, Any] | None:
    declarations = [m[1] for line in header.splitlines() if (m := DECLARATION.fullmatch(line))]
    if not declarations:
        return None
    if len(declarations) > 1:
        raise ValueError("Migration has more than one release declaration.")
    value = json.loads(declarations[0])
    if (
        not isinstance(value, dict)
        or value.keys() - {"effect", "previous_build_compatible", "reason", "irreversible"}
        or value.get("effect") not in MIGRATION_EFFECTS
        or type(value.get("previous_build_compatible")) is not bool
        or not isinstance(value.get("reason"), str)
        or not value["reason"].strip()
        or (value["effect"] == "DESTRUCTIVE") != (value.get("irreversible") is True)
    ):
        raise ValueError("Migration release declaration is incomplete or inconsistent.")
    return value


def migration_risk(
    root: Path, candidate: str, path: str, status: str, reviews: dict[str, Any]
) -> tuple[str, str, dict[str, Any] | None]:
    if status != "A":
        return "UNKNOWN", "Existing migration history changed; reconcile it before release.", None
    sql = git(root, "show", f"{candidate}:{path}").decode()
    up, marker, body = sql.partition("-- +goose Up\n")
    if not marker or any(line.strip() and not line.startswith("--") for line in up.splitlines()):
        return "UNKNOWN", "Goose Up statements could not be isolated.", None
    try:
        declared = release_declaration(up)
    except ValueError as error:
        return "UNKNOWN", str(error), None
    forward = body.split("\n-- +goose Down\n", 1)[0].strip()
    if DANGEROUS_SQL.search(forward):
        if declared is not None and declared["effect"] == "ADDITIVE_MIGRATION":
            return "UNKNOWN", "Declared additive migration contains data-changing SQL.", None
        return (
            "HIGH",
            "Goose Up contains a potentially destructive or data-changing operation.",
            declared,
        )
    if NULLABLE_COLUMN.fullmatch(forward):
        automatic: dict[str, Any] = {
            "effect": "ADDITIVE_MIGRATION",
            "previous_build_compatible": True,
            "reason": "Adds one nullable column without a default or backfill.",
        }
        return "MODERATE", str(automatic["reason"]), declared or automatic
    if declared is not None:
        return EFFECTS[declared["effect"]], declared["reason"], declared
    risk, reason = reviewed_effect(reviews, path, migration=True)
    return risk, reason, None


def path_risk(
    root: Path, candidate: str, path: str, metadata: str, reviews: dict[str, Any]
) -> tuple[str, str, dict[str, Any] | None]:
    before, after, _, _, status = metadata.removeprefix(":").split()
    if {before, after} - {"000000", "100644", "100755"}:
        return "UNKNOWN", "Symlink, submodule or unsupported file type changed.", None
    if MIGRATION.fullmatch(path):
        return migration_risk(root, candidate, path, status, reviews)
    if path.startswith("infrastructure/migrations/") or path.endswith(".sql"):
        return (
            "UNKNOWN",
            "SQL outside the current Goose migration set needs reconciliation.",
            None,
        )
    if path.startswith("docs/") and path.endswith(".md") and "100755" not in {before, after}:
        return "LOW", "Prose documentation.", None
    return (*reviewed_effect(reviews, path, migration=False), None)


def exact_reviews(
    deployed: str, candidate: str, review: dict[str, Any] | None
) -> tuple[str | None, dict[str, Any]]:
    if review is None:
        return None, {}
    if (review.get("deployed_sha"), review.get("candidate_sha")) != (deployed, candidate):
        raise ValueError("Effect review does not match the deployed and candidate commits.")
    reference, changes = review.get("reference"), review.get("changes")
    if not isinstance(reference, str) or not reference.strip() or not isinstance(changes, dict):
        raise ValueError("Effect review needs an evidence reference and per-path findings.")
    return reference, changes


def changed_paths(root: Path, deployed: str, candidate: str) -> dict[str, str]:
    records = (
        git(root, "diff", "--raw", "-z", "--no-renames", "--no-ext-diff", deployed, candidate, "--")
        .decode()
        .split("\0")
    )
    return dict(zip(records[1:-1:2], records[:-1:2], strict=True))


def classify(
    root: Path, deployed: str, candidate: str, review: dict[str, Any] | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "deployed_sha": deployed,
        "candidate_sha": candidate,
        "risk": "UNKNOWN",
        "changes": [],
    }
    try:
        commits = (deployed, candidate)
        if any(
            not SHA.fullmatch(sha) or git(root, "cat-file", "-t", sha) != b"commit\n"
            for sha in commits
        ):
            raise ValueError("Both revisions must be full, available Git commit SHAs.")
        git(root, "merge-base", "--is-ancestor", deployed, candidate)
        reference, reviews = exact_reviews(deployed, candidate, review)
        paths = changed_paths(root, deployed, candidate)
        if reviews.keys() - paths.keys():
            raise ValueError("Effect review covers paths outside the release diff.")
        before, after = (migration_checksums(root, sha) for sha in commits)
        added = sorted(after.keys() - before.keys())
        if added and added[0] <= max(before, default=0):
            raise ValueError("New migrations are ordered before the deployed migration head.")
        findings, declarations = [], {}
        for path, metadata in paths.items():
            risk, reason, declared = path_risk(root, candidate, path, metadata, reviews)
            findings.append({"path": path, "risk": risk, "reason": reason})
            if (match := MIGRATION.fullmatch(path)) and declared is not None:
                declarations[int(match[1])] = declared
        result.update(
            changes=findings,
            added_migrations=added,
            migration_effects={str(version): declarations.get(version) for version in added},
            review_reference=reference,
        )
        risks = {finding["risk"] for finding in findings}
        result["risk"] = next(
            risk
            for risk in ("UNKNOWN", "HIGH", "MODERATE", "LOW")
            if risk == "LOW" or risk in risks
        )
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        result["reason"] = (
            str(error)
            if type(error) is ValueError
            else "Git comparison failed; verify both commits and deployed ancestry."
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployed", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--review", type=Path)
    args = parser.parse_args()
    try:
        review = json.loads(args.review.read_bytes()) if args.review else None
        if args.review and not isinstance(review, dict):
            raise ValueError("Expected an effect review object.")
        result = classify(
            Path(__file__).resolve().parents[1], args.deployed, args.candidate, review
        )
    except (OSError, ValueError):
        result = {"risk": "UNKNOWN", "reason": "Effect review could not be read."}
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(2 if result["risk"] == "UNKNOWN" else 0)


if __name__ == "__main__":
    main()
