"""Classify a proposed release from two immutable Git commits and reviewed effects."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from scripts.release_sql import ORDER, Analysis, SQLSyntaxError, analyze, rank

SHA = re.compile(r"[0-9a-f]{40}")
MIGRATION = re.compile(r"infrastructure/migrations/([0-9]+)_[^/]+\.sql")
NO_TRANSACTION = "-- +goose NO TRANSACTION"
NO_TRANSACTION_PROBLEM = (
    "NO TRANSACTION migrations cannot be rehearsed on the restored release point, so the"
    " release agent blocks them. Writers are fenced while migrations run: build indexes"
    " without CONCURRENTLY inside the migration's transaction."
)
IDENTIFIER = r"[a-z_][a-z_0-9]*"
NULLABLE_COLUMN = re.compile(
    rf"ALTER\s+TABLE\s+{IDENTIFIER}\.{IDENTIFIER}\s+ADD\s+COLUMN\s+"
    rf"{IDENTIFIER}\s+(?:text|boolean|integer|bigint|uuid|date|timestamptz)\s*;",
    re.IGNORECASE,
)
# A Goose file may declare its release effect in a comment before "-- +goose Up":
# -- matchforge-release: {"effect": "...", "previous_build_compatible": true, "reason": "..."}
# The declaration is reviewed with the migration in its PR. It cannot be lower
# than the effect scripts/release_sql.py finds, and DESTRUCTIVE also needs
# "irreversible": true. CI (check-migrations) and the release agent apply the
# same rules.
DECLARATION = re.compile(r"--\s*matchforge-release:\s*(\{.*\})\s*")
MIGRATION_EFFECTS = set(ORDER)
# scripts/new_migration.py writes this placeholder; it never classifies a migration.
UNCLASSIFIED = "UNCLASSIFIED"
PLACEHOLDER_REASON = re.compile(r"\s*(?:TODO\b|<)", re.IGNORECASE)
EFFECTS = {
    "READ_ONLY": "LOW",
    "DISPOSABLE_CACHE": "LOW",
    "COMPATIBLE_OPERATION": "MODERATE",
    "ADDITIVE_MIGRATION": "MODERATE",
    "BEHAVIOR_CHANGE": "MODERATE",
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


def migration_blobs(root: Path, commit: str) -> dict[int, str]:
    """Read the version inventory from Git's tree without reading each SQL blob."""
    migrations: dict[int, str] = {}
    entries = git(root, "ls-tree", "-rz", commit, "infrastructure/migrations")
    for entry in entries.split(b"\0")[:-1]:
        metadata, path = entry.decode().split("\t", 1)
        if match := MIGRATION.fullmatch(path):
            version = int(match[1])
            _, kind, blob = metadata.split()
            if kind != "blob" or version <= 0 or version in migrations:
                raise ValueError(f"Duplicate or invalid Goose version {version} ({path}).")
            migrations[version] = blob
    return migrations


def migration_checksums(root: Path, commit: str) -> dict[int, str]:
    return {
        version: hashlib.sha256(git(root, "cat-file", "blob", blob)).hexdigest()
        for version, blob in migration_blobs(root, commit).items()
    }


def reviewed_effect(changes: dict[str, Any], path: str, *, migration: bool) -> tuple[str, str]:
    entry = changes.get(path)
    if not isinstance(entry, dict):
        return "UNKNOWN", "Runtime or filesystem effects have no review for these exact commits."
    effect, reason = entry.get("effect"), entry.get("reason")
    if not isinstance(effect, str) or effect not in EFFECTS:
        return "UNKNOWN", "Reviewed effect is unsupported or unresolved."
    if migration and effect not in MIGRATION_EFFECTS:
        return (
            "UNKNOWN",
            "Migration needs a matchforge-release declaration or an explicit SQL review.",
        )
    if not isinstance(reason, str) or not reason.strip():
        return "UNKNOWN", "Reviewed effect is missing a concrete reason."
    return EFFECTS[effect], reason


def refuse_placeholder(value: dict[str, Any]) -> None:
    """The generator's unclassified template is never a release declaration."""
    if value.get("effect") == UNCLASSIFIED:
        raise ValueError(
            "The generated placeholder is still UNCLASSIFIED. Classify the SQL by what it does"
            f" (constraints, triggers, defaults, backfills), choosing one of {', '.join(ORDER)}."
        )
    reason = value.get("reason")
    if isinstance(reason, str) and PLACEHOLDER_REASON.match(reason):
        raise ValueError("reason is still a placeholder; state what changes and why.")


def release_declaration(header: str) -> dict[str, Any] | None:
    declarations = [m[1] for line in header.splitlines() if (m := DECLARATION.fullmatch(line))]
    if not declarations:
        if "matchforge-release" in header:
            raise ValueError("A matchforge-release comment is present but is not one JSON line.")
        return None
    if len(declarations) > 1:
        raise ValueError("Migration has more than one release declaration.")
    value = json.loads(declarations[0])
    if not isinstance(value, dict):
        raise ValueError("The declaration must be a JSON object.")
    if unknown := value.keys() - {"effect", "previous_build_compatible", "reason", "irreversible"}:
        raise ValueError(f"Unknown declaration field(s): {', '.join(sorted(unknown))}.")
    refuse_placeholder(value)
    if value.get("effect") not in MIGRATION_EFFECTS:
        raise ValueError(f"effect must be one of {', '.join(ORDER)}.")
    if type(value.get("previous_build_compatible")) is not bool:
        raise ValueError("previous_build_compatible must be true or false.")
    if not isinstance(value.get("reason"), str) or not value["reason"].strip():
        raise ValueError("reason must state what the migration changes.")
    if (value["effect"] == "DESTRUCTIVE") != (value.get("irreversible") is True):
        raise ValueError('DESTRUCTIVE needs "irreversible": true, and only DESTRUCTIVE may set it.')
    return value


# Declaration-only corrections of migrations that merged to main but never
# reached the operating database. The pre-merge check normally rejects any edit
# to a migration already on main; it accepts exactly these reviewed blob pairs,
# and only when the files differ in the matchforge-release line alone. The
# corrected declaration must still satisfy every rule for an added migration.
# The release agent's classify() has no such exception: it compares against the
# deployed commit, where an unapplied migration is still an added file.
# Add an entry only with evidence that the operating Goose ledger never applied
# the version.
DECLARATION_CORRECTIONS: dict[int, tuple[str, str]] = {
    # Issue #441: PR #435 declared ADDITIVE_MIGRATION; the release agent detected
    # DATA_MUTATION at Assess for e3108fb5. On 22 November 2026 the operating
    # ledger head was 20261118231118 and the official_source tables were absent.
    20261121221522: (
        "bd3d2f34ccf6fce2c3626b1d653ae977b777730e",
        "b596010d9f06c0d5ecfe1d98d49081d6a9717562",
    ),
    # PR #790 declared ADDITIVE_MIGRATION; the release agent detected BEHAVIOR_CHANGE
    # at Assess for d8311f69. On 5 December 2026 the operating ledger head was
    # 20261205071015 and official_source_admin_admit_provider() was absent.
    20261205153000: (
        "1813b9bc373a22de69af2421ba58bc4f2cce3de1",
        "6dd9bfca93364e0ee0a0efdf5c41d3194bddac6a",
    ),
    # PR #806 declared ADDITIVE_MIGRATION; release_risk detects DATA_MUTATION (the DO
    # block that revokes the worker's EXECUTE). On 5 December 2026 the operating
    # ledger head was 20261205091210 and football.owner_confirmations was absent.
    20261205180000: (
        "7a234c7630fc212b8fa4d9b2da4f519fd230ca4a",
        "10453d5dc569a4c8b91e32ddf562dddc0b2d6fd8",
    ),
}


# Reviewed SQL replacements of a migration on main that the operating Goose ledger
# never applied and the release agent cannot release as written. Same evidence rule
# as DECLARATION_CORRECTIONS, and the replacement must leave the schema of any
# database that ran the original unchanged. The corrected file must still satisfy
# every rule for an added migration.
UNRELEASED_SQL_CORRECTIONS: dict[int, tuple[str, str]] = {
    # Issue #883: PR #902 built four indexes CONCURRENTLY under NO TRANSACTION, which
    # the release rehearsal refuses (BLOCKED r20261206T200203-765c23dd). On 6 December
    # 2026 the operating ledger head was 20261206120007. The replacement builds the
    # same four index definitions inside the migration's transaction.
    20261206150001: (
        "4a3cf441bc97560d840d7fd7c108f13256d59955",
        "839faab575b0a319816998d81a8fc9d6371da60b",
    ),
    # PR #1401 (5add6802) failed migration rehearsal at 20261216165329 because
    # external_prediction_sources CHECK constraints reject 'ALLOWED_RESEARCH'
    # and 'IMPLEMENTED'; 20261216165908 had the same invalid values. The
    # operating Goose ledger head is 20261216133751 (f4b8d6be), so neither
    # migration ever ran on the operating database. Both replacements use
    # ('ALLOWED', 'ENABLED').
    20261216165329: (
        "dbc2f43670ca88564ef64d4819a3411ffdb386e6",
        "6b910a34a65118f219b1753b10cff41f0362890b",
    ),
    20261216165908: (
        "c6318caecddab24f82681e5af29018e2c651753a",
        "b40919b8f0d66c0b765da4ce1fa08dbb0b7be5ac",
    ),
    # PR #1403 (f064683c) and PR #1413 (969716fb) failed migration rehearsal at
    # 20261216174604: first source_type='http_html', then product_sync_runs_sync_type_check
    # omitted EXTERNAL_MATCH_RECOVERY and HIGH_PROBABILITY_SETTLEMENT (and
    # sync_run_lanes(text) omitted them and regressed MANUAL_BACKUP). The
    # migration never ran on the operating database.
    20261216174604: (
        "6aaff7bc998bab1afa23db8be5f2c7fd344b156d",
        "6ecffc329f5b429a94eaa1286940c8203c9ed412",
    ),
    # PR #1504 (417c65b7) could not deploy because football.odds_provider_request_usage
    # and the four recommendation_odds_quotes columns already exist in the operating
    # database (created out-of-band as the bootstrap role) while the operating Goose
    # ledger head is 20261217114849. Adding IF NOT EXISTS lets Goose apply and record
    # 20261217131504 cleanly once ownership is repaired, leaving the schema unchanged.
    20261217131504: (
        "ce4f6a16a527f56630e1242a2d5f00958a996a9f",
        "055c09c80f652e66f519514246888c2cd48bcbe3",
    ),
}


# Reviewed removals of an unapplied, out-of-order migration on main that never
# reached the operating Goose ledger and is re-timestamped in the same PR.
# Same evidence rule as DECLARATION_CORRECTIONS; classify() has no such exception
# because it compares against the deployed commit where the file was never present.
UNRELEASED_MIGRATION_REMOVALS: dict[int, str] = {
    # PR #1386 (f4e03ef2) merged 20261216133227_register_eaglepredict.sql after
    # 20261216133751 was already deployed on f4b8d6be. Both f4e03ef2 and ce24c7f7
    # failed at Assess before Migrate, so 20261216133227 never ran on the
    # operating database.
    20261216133227: "dbc2f43670ca88564ef64d4819a3411ffdb386e6",
}


def unreleased_removal(root: Path, base: str, path: str, metadata: str) -> bool:
    """True only for a reviewed removal listed in UNRELEASED_MIGRATION_REMOVALS."""
    match = MIGRATION.fullmatch(path)
    before_mode, after_mode, _, _, status = metadata.removeprefix(":").split()
    pinned = UNRELEASED_MIGRATION_REMOVALS.get(int(match[1])) if match else None
    if pinned is None or status != "D" or before_mode != "100644" or after_mode != "000000":
        return False
    try:
        blob = git(root, "rev-parse", f"{base}:{path}").decode().strip()
    except subprocess.CalledProcessError:
        return False
    return blob == pinned


def unreleased_correction(root: Path, base: str, head: str, path: str, metadata: str) -> bool:
    """True only for a reviewed SQL replacement listed in UNRELEASED_SQL_CORRECTIONS."""
    match = MIGRATION.fullmatch(path)
    before_mode, after_mode, _, _, status = metadata.removeprefix(":").split()
    pinned = UNRELEASED_SQL_CORRECTIONS.get(int(match[1])) if match else None
    if pinned is None or status != "M" or {before_mode, after_mode} != {"100644"}:
        return False
    try:
        blobs = tuple(
            git(root, "rev-parse", f"{sha}:{path}").decode().strip() for sha in (base, head)
        )
    except subprocess.CalledProcessError:
        return False
    return blobs == pinned


def without_declaration(sql: str) -> list[str]:
    return [line for line in sql.splitlines() if not DECLARATION.fullmatch(line)]


def declaration_correction(root: Path, base: str, head: str, path: str, metadata: str) -> bool:
    """True only for a reviewed, declaration-only edit listed in DECLARATION_CORRECTIONS."""
    match = MIGRATION.fullmatch(path)
    before_mode, after_mode, before, after, status = metadata.removeprefix(":").split()
    pinned = DECLARATION_CORRECTIONS.get(int(match[1])) if match else None
    if pinned is None or status != "M" or {before_mode, after_mode} != {"100644"}:
        return False
    try:
        blobs = tuple(
            git(root, "rev-parse", f"{sha}:{path}").decode().strip() for sha in (base, head)
        )
        if blobs != pinned:
            return False
        texts = [git(root, "cat-file", "blob", blob).decode() for blob in blobs]
    except (subprocess.CalledProcessError, UnicodeDecodeError):
        return False
    return before != after and without_declaration(texts[0]) == without_declaration(texts[1])


def correction(detected: str) -> str:
    example = {
        "effect": detected,
        "previous_build_compatible": True,
        "reason": "<what changes and why the previous build still works>",
    }
    if detected == "DESTRUCTIVE":
        example["irreversible"] = True
    return (
        "Add before '-- +goose Up': -- matchforge-release: "
        + json.dumps(example)
        + " (set previous_build_compatible to false if the running build cannot use the"
        " new schema)."
    )


def migration_risk(  # noqa: C901 - one ordered sequence of fail-closed checks
    root: Path, candidate: str, path: str, status: str, reviews: dict[str, Any]
) -> tuple[str, str, dict[str, Any] | None, Analysis | None]:
    if status != "A":
        return (
            "UNKNOWN",
            "Existing migration history changed; never edit an applied migration."
            " Restore it and add a new forward migration.",
            None,
            None,
        )
    sql = git(root, "show", f"{candidate}:{path}").decode()
    up, marker, body = sql.partition("-- +goose Up\n")
    if not marker or any(line.strip() and not line.startswith("--") for line in up.splitlines()):
        return "UNKNOWN", "Goose Up statements could not be isolated.", None, None
    try:
        declared = release_declaration(up)
    except (ValueError, json.JSONDecodeError) as error:
        return "UNKNOWN", f"Invalid matchforge-release declaration: {error}", None, None
    forward = body.split("\n-- +goose Down\n", 1)[0]
    try:
        analysis = analyze(forward, up.count("\n") + 2)
    except SQLSyntaxError as error:
        return "UNKNOWN", f"Goose Up SQL could not be parsed: {error}", declared, None
    if analysis.unsupported:
        first = analysis.unsupported[0]
        return "UNKNOWN", f"Line {first.line}: {first.reason}", declared, analysis
    detected = analysis.effect
    strongest = next((f for f in analysis.findings if f.effect == detected), None)
    evidence = f" (line {strongest.line}: {strongest.reason})" if strongest else ""
    if declared is not None:
        if rank(declared["effect"]) < rank(detected):
            return (
                "UNKNOWN",
                f"Declared {declared['effect']} understates detected {detected}{evidence}."
                f" Declare at least {detected}.",
                None,
                analysis,
            )
        return EFFECTS[declared["effect"]], declared["reason"], declared, analysis
    if NULLABLE_COLUMN.fullmatch(forward.strip()):
        automatic: dict[str, Any] = {
            "effect": "ADDITIVE_MIGRATION",
            "previous_build_compatible": True,
            "reason": "Adds one nullable column without a default or backfill.",
        }
        return "MODERATE", str(automatic["reason"]), automatic, analysis
    entry = reviews.get(path)
    if isinstance(entry, dict) and entry.get("effect") in MIGRATION_EFFECTS:
        if rank(entry["effect"]) < rank(detected):
            return (
                "UNKNOWN",
                f"Reviewed {entry['effect']} understates detected {detected}{evidence}.",
                None,
                analysis,
            )
        risk, reason = reviewed_effect(reviews, path, migration=True)
        return risk, reason, None, analysis
    return (
        "UNKNOWN",
        f"Migration has no matchforge-release declaration; detected {detected}{evidence}. "
        + correction(detected),
        None,
        analysis,
    )


def path_risk(
    root: Path, candidate: str, path: str, metadata: str, reviews: dict[str, Any]
) -> tuple[str, str, dict[str, Any] | None, Analysis | None]:
    before, after, _, _, status = metadata.removeprefix(":").split()
    if {before, after} - {"000000", "100644", "100755"}:
        return "UNKNOWN", "Symlink, submodule or unsupported file type changed.", None, None
    if MIGRATION.fullmatch(path):
        return migration_risk(root, candidate, path, status, reviews)
    if path.startswith("infrastructure/migrations/") or path.endswith(".sql"):
        return (
            "UNKNOWN",
            "SQL outside the current Goose migration set needs reconciliation.",
            None,
            None,
        )
    if path.startswith("docs/") and path.endswith(".md") and "100755" not in {before, after}:
        return "LOW", "Prose documentation.", None, None
    return (*reviewed_effect(reviews, path, migration=False), None, None)


def merge_review(deployed: str, candidate: str, paths: list[str], reference: str) -> dict[str, Any]:
    """The review a merge into main provides: code paths, never SQL or migrations."""
    return {
        "deployed_sha": deployed,
        "candidate_sha": candidate,
        "reference": reference,
        "changes": {
            path: {
                "effect": "COMPATIBLE_OPERATION",
                "reason": f"Reviewed and merged in {reference}; required CI passed.",
            }
            for path in paths
            if path
            and not path.startswith("infrastructure/migrations/")
            and not path.endswith(".sql")
        },
    }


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
        before, after = (migration_blobs(root, sha) for sha in commits)
        added = sorted(after.keys() - before.keys())
        if problem := ordering_problem(before, added):
            raise ValueError(problem)
        findings, declarations = [], {}
        for path, metadata in paths.items():
            risk, reason, declared, analysis = path_risk(root, candidate, path, metadata, reviews)
            finding: dict[str, Any] = {"path": path, "risk": risk, "reason": reason}
            if analysis is not None:
                finding["analysis"] = analysis.describe()
            findings.append(finding)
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


# New migrations take a UTC creation timestamp (YYYYMMDDHHMMSS) from
# `make migration-new`, never a hand-picked slot. Hand-picked YYYYMMDDNNNN
# slots let parallel branches choose the same "next" number. Versions up to
# LEGACY_MIGRATION_HEAD keep their old 12-digit names; every 14-digit version
# sorts after them.
LEGACY_MIGRATION_HEAD = 202611200700
TIMESTAMP_VERSION = re.compile(r"[0-9]{14}")
MIGRATION_NAME = re.compile(r"infrastructure/migrations/[0-9]+_[a-z][a-z0-9_]*\.sql")
FUTURE_SKEW = dt.timedelta(hours=1)
REGENERATE = "Run `make migration-new NAME=<name>` and move the SQL into the new file."


def version_problem(version: int, path: str, now: dt.datetime) -> str | None:
    if version <= LEGACY_MIGRATION_HEAD:
        return None  # replaying history from before timestamp versions
    if not MIGRATION_NAME.fullmatch(path):
        return f"Migration file names are <version>_<snake_case_name>.sql. {REGENERATE}"
    if not TIMESTAMP_VERSION.fullmatch(str(version)):
        return (
            f"New migration {version} is not a UTC timestamp version (YYYYMMDDHHMMSS). {REGENERATE}"
        )
    try:
        created = dt.datetime.strptime(str(version), "%Y%m%d%H%M%S").replace(tzinfo=dt.UTC)
    except ValueError:
        return f"New migration {version} is not a valid UTC timestamp. {REGENERATE}"
    if created > now + FUTURE_SKEW:
        return f"New migration {version} is dated in the future. {REGENERATE}"
    return None


def future_successor(newest: int, version: int, now: dt.datetime) -> bool:
    """A version one second after an already merged future-dated head.

    `make migration-new` yields exactly this when the head is ahead of the clock, and
    the head's own date was checked when it was added. Any other future date, including
    one further ahead, is still refused.
    """
    if not (TIMESTAMP_VERSION.fullmatch(str(newest)) and TIMESTAMP_VERSION.fullmatch(str(version))):
        return False
    try:
        head = dt.datetime.strptime(str(newest), "%Y%m%d%H%M%S").replace(tzinfo=dt.UTC)
    except ValueError:
        return False
    successor = int((head + dt.timedelta(seconds=1)).strftime("%Y%m%d%H%M%S"))
    return head > now and version == successor


def ordering_problem(before: dict[int, str], added: list[int]) -> str | None:
    head = max(before, default=0)
    if added and added[0] <= head:
        return (
            f"New migration {added[0]} sorts before the existing migration head {head},"
            " which merged first; Goose refuses out-of-order versions on databases"
            f" that already applied {head}. {REGENERATE}"
        )
    return None


def added_version_problems(
    before: dict[int, str], added: list[int], paths: dict[str, str], now: dt.datetime
) -> list[dict[str, Any]]:
    added_paths = {
        int(m[1]): p for p in paths if (m := MIGRATION.fullmatch(p)) and int(m[1]) in added
    }
    problems = []
    newest = max(before, default=0)
    for version in added:
        problem = version_problem(version, added_paths[version], now)
        if problem and not future_successor(newest, version, now):
            problems.append({"path": added_paths[version], "line": 1, "message": problem})
        newest = max(newest, version)
    if problem := ordering_problem(before, added):
        problems.append({"path": added_paths[added[0]], "line": 1, "message": problem})
    return problems


def behavior_test_problem(
    root: Path, head: str, path: str, effect: str, analysis: Analysis | None
) -> str | None:
    if effect != "BEHAVIOR_CHANGE" and not (analysis and analysis.runtime_behavior_change):
        return None
    version = Path(path).name.split("_", 1)[0]
    test = f"tests/integration/test_migration_{version}.py"
    manifest = "scripts/storage-integration-tests.txt"
    entry = git(root, "ls-tree", head, "--", test)
    if entry.startswith((b"100644 blob ", b"100755 blob ")):
        with contextlib.suppress(subprocess.CalledProcessError):
            entries = git(root, "show", f"{head}:{manifest}").decode().splitlines()
            rows = (line.split() for line in entries)
            registrations = [row for row in rows if row[1:2] == [test]]
            if registrations in ([["critical", test]], [["storage", test]]):
                return None
    return f"Add {test} and register it once as 'critical {test}' in {manifest}."


def migration_problem(path: str, reason: str, analysis: Analysis | None) -> dict[str, Any]:
    line = 1
    if analysis is not None and "line " in reason:
        with contextlib.suppress(ValueError):
            line = int(reason.split("line ", 1)[1].split(":", 1)[0])
    return {"path": path, "line": line, "message": reason}


def _check_migration_path(
    root: Path,
    base: str,
    head: str,
    path: str,
    metadata: str,
    review: Any,
    problems: list[dict[str, Any]],
    accepted: list[dict[str, Any]],
) -> None:
    """One changed path's problems or accepted migration, for ``check_migrations``."""
    if not (path.startswith("infrastructure/migrations/") or path.endswith(".sql")):
        return
    status = metadata.removeprefix(":").split()[-1]
    if status == "D" and not MIGRATION.fullmatch(path):
        return  # removing SQL that Goose never runs cannot change the database
    if unreleased_removal(root, base, path, metadata):
        return
    if (
        status != "D"
        and MIGRATION.fullmatch(path)
        and NO_TRANSACTION
        in git(root, "show", f"{head}:{path}").decode().split("-- +goose Down", 1)[0]
    ):
        problems.append({"path": path, "line": 1, "message": NO_TRANSACTION_PROBLEM})
        return
    if declaration_correction(root, base, head, path, metadata) or unreleased_correction(
        root, base, head, path, metadata
    ):
        risk, reason, declared, analysis = migration_risk(root, head, path, "A", review)
    else:
        risk, reason, declared, analysis = path_risk(root, head, path, metadata, review)
    if risk == "UNKNOWN":
        problems.append(migration_problem(path, reason, analysis))
    elif declared is not None:
        if problem := behavior_test_problem(root, head, path, declared["effect"], analysis):
            problems.append({"path": path, "line": 1, "message": problem})
            return
        accepted.append(
            {
                "path": path,
                "effect": declared["effect"],
                "detected_effect": analysis.effect if analysis else None,
                "previous_build_compatible": declared["previous_build_compatible"],
                "backup": "VERIFIED_RESTORE"
                if declared["effect"] in {"DATA_MUTATION", "DESTRUCTIVE"}
                else "VERIFIED_CHECKSUM",
            }
        )


def check_migrations(
    root: Path, base: str, head: str, now: dt.datetime | None = None
) -> dict[str, Any]:
    """Pre-merge check of a change's migrations with the release agent's own rules.

    Needs only Git objects for both commits: no database, network or secrets.
    """
    now = now or dt.datetime.now(dt.UTC)
    problems: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    try:
        before = migration_blobs(root, base)
        after = migration_blobs(root, head)
        paths = changed_paths(root, base, head)
    except ValueError as error:
        problems.append({"path": "infrastructure/migrations", "line": 1, "message": str(error)})
        return {"problems": problems, "accepted": accepted}
    except (OSError, subprocess.SubprocessError):
        problems.append(
            {"path": ".", "line": 1, "message": "Git could not compare the two commits."}
        )
        return {"problems": problems, "accepted": accepted}
    added = sorted(after.keys() - before.keys())
    problems.extend(added_version_problems(before, added, paths, now))
    review = merge_review(base, head, list(paths), "the pull request")["changes"]
    for path, metadata in sorted(paths.items()):
        _check_migration_path(root, base, head, path, metadata, review, problems, accepted)
    return {"problems": problems, "accepted": accepted, "added_migrations": added}


def annotate(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main_check(base: str, head: str) -> None:
    root = Path(__file__).resolve().parents[1]
    result = check_migrations(root, base, head)
    for item in result["accepted"]:
        print(
            f"{item['path']}: {item['effect']} (detected {item['detected_effect']});"
            f" previous build compatible: {item['previous_build_compatible']};"
            f" release backup {item['backup']}."
        )
    for problem in result["problems"]:
        print(
            f"::error file={problem['path']},line={problem['line']},"
            f"title=Migration release safety::{annotate(problem['message'])}"
        )
    if not result["problems"]:
        print(f"Migration release safety passed ({len(result['accepted'])} new migration(s)).")
    raise SystemExit(1 if result["problems"] else 0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployed")
    parser.add_argument("--candidate")
    parser.add_argument("--review", type=Path)
    parser.add_argument("--check-base", help="CI: target-branch commit to compare against")
    parser.add_argument("--check-head", default="HEAD", help="CI: commit under review")
    args = parser.parse_args()
    if args.check_base:
        main_check(args.check_base, args.check_head)
    if not (args.deployed and args.candidate):
        parser.error("--deployed and --candidate are required")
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
