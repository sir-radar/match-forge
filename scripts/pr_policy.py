"""Determine review equivalence and verify independently signed owner decisions."""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from scripts import release_operations, release_risk
from scripts.pr_assessment import REPOSITORY, Blocked

SIGNATURE = re.compile(
    r"-----BEGIN SSH SIGNATURE-----\n[A-Za-z0-9+/=\n]{1,2500}\n-----END SSH SIGNATURE-----"
)
PROTECTED = (
    ".github/",
    ".gitmodules",
    ".githooks/",
    ".codex/",
    "AGENTS.md",
    "CLAUDE.md",
    "Makefile",
    "compose",
    "pyproject.toml",
    "uv.lock",
    "scripts/pr_",
    "scripts/install_pr_delivery",
    "scripts/release_",
    "scripts/check_ci_plan",
    "scripts/ci_selection",
    "scripts/check_docs",
    "scripts/check_architecture_boundaries",
    "scripts/toolchain",
    "scripts/backup",
    "scripts/operating_",
    "scripts/storage",
    "infrastructure/",
    "docs/git-delivery.md",
    "docs/ci.md",
    "docs/project-status.json",
    "docs/operations/rollback-policy.md",
    "schemas/contracts/pr-self-review.schema.json",
)


class GitTree:
    def __init__(self, path: Path) -> None:
        self.path = path

    def git(self, *args: str) -> str:
        return release_risk.git(self.path, *args).decode().strip()

    def merge_base(self, head: str, base: str) -> str:
        rows = self.git("merge-base", "--all", head, base).splitlines()
        if len(rows) != 1:
            raise Blocked("REVIEW_REFRESH_REQUIRED: no unique merge base")
        return rows[0]

    def changes(self, base: str, head: str) -> bytes:
        return release_risk.git(
            self.path,
            "diff",
            "--raw",
            "-z",
            "--no-abbrev",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            base,
            head,
            "--",
        )

    def reviewed(self, review: dict[str, Any], head: str, base: str) -> str:
        old_head, old_base = review["head_sha"], review["base_sha"]
        try:
            if self.merge_base(old_head, base) != old_base:
                raise Blocked("REVIEW_REFRESH_REQUIRED: reviewed base disagrees with main ancestry")
            current_base = self.merge_base(head, base)
            if old_head != head:
                self.verify_integration_chain(old_head, head, base)
            if self.changes(old_base, old_head) != self.changes(current_base, head):
                raise Blocked("REVIEW_REFRESH_REQUIRED: changed file contents or modes")
        except subprocess.SubprocessError as error:
            raise Blocked(
                "REVIEW_REFRESH_REQUIRED: reviewed Git objects are unavailable"
            ) from error
        return current_base

    def verify_integration_chain(self, old_head: str, head: str, base: str) -> None:
        chain = self.git("rev-list", "--first-parent", "--parents", f"{old_head}..{head}")
        previous = head
        for line in chain.splitlines():
            commit, *parents = line.split()
            if commit != previous or len(parents) != 2:
                raise Blocked("REVIEW_REFRESH_REQUIRED: new implementation commits")
            previous, upstream = parents
            if self.merge_base(upstream, base) != upstream:
                raise Blocked("REVIEW_REFRESH_REQUIRED: a new merge includes non-main changes")
        if previous != old_head:
            raise Blocked("REVIEW_REFRESH_REQUIRED: reviewed head is outside first-parent history")

    def release_problems(self, base: str, head: str) -> list[dict[str, Any]]:
        """The release agent's migration rules for this exact diff, from Git objects only."""
        return list(release_risk.check_migrations(self.path, base, head)["problems"])

    def risk(self, base: str, head: str) -> str:
        try:
            manifests = release_operations.changed_manifests(self.git, base, head)
            migrations = release_operations.git_migrations(self.git, head)
            required = [
                operation
                for manifest in manifests
                for operation in release_operations.parse_manifest(
                    self.git("show", f"{head}:{manifest}"), migrations
                )
            ]
        except (ValueError, subprocess.SubprocessError) as error:
            raise Blocked(
                "RELEASE_DECLARATION_INVALID: add a valid operation declaration"
            ) from error
        changes = release_risk.changed_paths(self.path, base, head)
        if required or any(path.startswith(PROTECTED) for path in changes if path not in manifests):
            return "HIGH"
        modes = {"000000", "100644", "100755"}
        if any(
            set(metadata.removeprefix(":").split()[:2]) - modes for metadata in changes.values()
        ):
            return "HIGH"
        return "ROUTINE"

    def conflict_paths(self, base: str, head: str) -> tuple[str, ...]:
        process = subprocess.run(
            [
                "/usr/bin/git",
                "-C",
                str(self.path),
                "merge-tree",
                "--write-tree",
                "--name-only",
                "-z",
                "--no-messages",
                base,
                head,
            ],
            capture_output=True,
            timeout=30,
        )
        if process.returncode == 1:
            rows = process.stdout.decode("utf-8", "backslashreplace").split("\0")
            return tuple(path for path in rows[1:] if path) or ("See GitHub's conflict details.",)
        process.check_returncode()
        return ()

    def conflicts(self, base: str, head: str) -> str:
        return (
            ", ".join(map(repr, self.conflict_paths(base, head))) or "Inspect GitHub mergeability."
        )


def decision(kind: str, target: str, binding: str) -> str:
    return f"matchforge-delivery/v1\n{REPOSITORY}\n{kind}\n{target}\n{binding}\n"


class OwnerDecisions:
    def __init__(self, public_key: Path) -> None:
        self.public_key = public_key

    def verify(self, message: str, signature: str) -> bool:
        if not SIGNATURE.fullmatch(signature) or not self.public_key.is_file():
            return False
        key_parts = self.public_key.read_text().strip().split()
        if len(key_parts) < 2 or not key_parts[0].startswith(("ssh-", "sk-", "ecdsa-")):
            raise ValueError("Invalid local owner approval public key")
        with tempfile.TemporaryDirectory(prefix="matchforge-approval-") as directory:
            allowed = Path(directory) / "allowed_signers"
            signed = Path(directory) / "signature"
            allowed.write_text(f"owner {key_parts[0]} {key_parts[1]}\n")
            signed.write_text(signature + "\n")
            result = subprocess.run(
                [
                    "ssh-keygen",
                    "-Y",
                    "verify",
                    "-f",
                    str(allowed),
                    "-I",
                    "owner",
                    "-n",
                    "matchforge-delivery",
                    "-s",
                    str(signed),
                ],
                input=message.encode(),
                capture_output=True,
                timeout=10,
            )
        return result.returncode == 0


def obligation_fingerprint(key: str) -> str:
    return hashlib.sha256(f"{REPOSITORY}\n{key}".encode()).hexdigest()
