"""Change-aware deployment impact analysis between two Git commits."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

ALL_COMPONENTS = (
    "python_deps",
    "python_code",
    "go",
    "web_deps",
    "web",
    "migrations",
    "rust",
)

_NON_RUNTIME_EXACT = {
    ".gitignore",
    "infrastructure/release/undeclared-merges.json",
}
_WEB_TEST_PATTERN = re.compile(r"^web/.*\.test\.[a-z0-9]+$", re.IGNORECASE)


def _is_non_runtime_path(path: str) -> bool:
    if path in _NON_RUNTIME_EXACT:
        return True
    if path.startswith(("docs/", ".github/", "tests/")):
        return True
    if path.startswith("infrastructure/release/operations/") and path.endswith(".json"):
        return True
    return PurePosixPath(path).suffix.lower() == ".md"


def _is_web_test_path(path: str) -> bool:
    if path.startswith(("web/test-fixtures/", "web/test-utils/")):
        return True
    if path.startswith("web/playwright"):
        return True
    return bool(_WEB_TEST_PATTERN.match(path))


def _classify_path(path: str, affected: set[str]) -> str | None:
    """Classify one changed path into affected components; return unknown path if unclassified."""
    if _is_non_runtime_path(path):
        return None
    if path in {"web/package.json", "web/pnpm-lock.yaml", "web/.npmrc"}:
        affected.update({"web_deps", "web"})
        return None
    if path.startswith("web/"):
        if not _is_web_test_path(path):
            affected.add("web")
        return None
    if path.startswith("go/") or path == "Makefile":
        affected.add("go")
        return None
    if path in {"uv.lock", "pyproject.toml", "python/football/pyproject.toml"}:
        affected.update({"python_deps", "python_code"})
        return None
    if path.startswith(("python/", "scripts/", "config/")) or (
        path == "infrastructure/release/environment-contract.json"
    ):
        affected.add("python_code")
        return None
    if path.startswith("infrastructure/migrations/") or path.endswith(".sql"):
        affected.add("migrations")
        return None
    if path.startswith("rust/") or path in {"Cargo.toml", "Cargo.lock"}:
        affected.add("rust")
        return None
    return path


def analyze_impact(
    changed_paths: list[str],
    *,
    build_env_changed: bool = False,
    has_verified_baseline: bool = True,
) -> dict[str, Any]:
    """Determine affected subsystems, reusable artifacts, and services to restart."""
    normalized = [p for p in changed_paths if p]
    if not has_verified_baseline:
        return _build_result(
            affected={"python_deps", "python_code", "go", "web_deps", "web"},
            docs_only=False,
            fallback_full_build=True,
            fallback_reason="No verified running release available for artifact reuse.",
        )

    affected: set[str] = set()
    unknown_paths: list[str] = []
    docs_only = not build_env_changed

    if build_env_changed:
        affected.add("web")

    for path in normalized:
        if not _is_non_runtime_path(path):
            docs_only = False
        if unknown := _classify_path(path, affected):
            unknown_paths.append(unknown)

    if unknown_paths:
        affected.update({"go", "python_code", "web"})
        return _build_result(
            affected=affected,
            docs_only=False,
            fallback_full_build=True,
            fallback_reason=f"Unclassified path changed: {unknown_paths[0]}",
        )

    return _build_result(
        affected=affected,
        docs_only=docs_only and not affected,
        fallback_full_build=False,
        fallback_reason=None,
    )


def _build_result(
    *,
    affected: set[str],
    docs_only: bool,
    fallback_full_build: bool,
    fallback_reason: str | None,
) -> dict[str, Any]:
    affected_list = [c for c in ALL_COMPONENTS if c in affected]
    unaffected_list = [c for c in ALL_COMPONENTS if c not in affected]

    reusable: list[str] = []
    if not fallback_full_build:
        if "python_deps" not in affected:
            reusable.append("python_env")
        if "go" not in affected:
            reusable.append("go_bins")
        if "web" not in affected and "web_deps" not in affected:
            reusable.append("web_build")
        if "web_deps" not in affected:
            reusable.append("web_deps")

    services: list[str] = []
    if not docs_only:
        if affected & {"go", "python_code", "python_deps", "migrations"} or fallback_full_build:
            services.append("api")
        if affected & {"web", "web_deps"} or fallback_full_build:
            services.append("web")

    return {
        "docs_only": docs_only,
        "affected_components": affected_list,
        "unaffected_components": unaffected_list,
        "reusable_artifacts": reusable,
        "services_to_restart": services,
        "fallback_full_build": fallback_full_build,
        "fallback_reason": fallback_reason,
    }
