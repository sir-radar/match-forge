"""Install the delivery controller from an exact merged main commit on macOS."""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

from scripts.pr_assessment import REPOSITORY
from scripts.pr_controller_ops import (
    LABEL,
    ControllerJobs,
    Installation,
    OpsError,
    own_file,
    trusted_job,
)
from scripts.pr_delivery import github, run
from scripts.pr_main_sync import validate_primary
from scripts.pr_service_state import exclusive

SOURCE_FILES = (
    "scripts/__init__.py",
    ".github/scripts/classify_makefile.py",
    "scripts/ci_coverage.py",
    "scripts/ci_selection.py",
    "scripts/pr_assessment.py",
    "scripts/pr_ci_window.py",
    "scripts/pr_local_ci.py",
    "scripts/pr_controller.py",
    "scripts/pr_follow_ups.py",
    "scripts/pr_freshness.py",
    "scripts/pr_github.py",
    "scripts/actions_attempt.py",
    "scripts/pr_owner_auth.py",
    "scripts/pr_passkey.py",
    "scripts/pr_policy.py",
    "scripts/pr_main_sync.py",
    "scripts/pr_service_state.py",
    "scripts/pr_review.py",
    "scripts/pr_service.py",
    "scripts/release_operations.py",
    "scripts/release_risk.py",
    "scripts/release_sql.py",
    "infrastructure/release/undeclared-merges.json",
    "schemas/contracts/pr-self-review.schema.json",
)


def stage_source(directory: Path, sha: str) -> Path:
    deployments = directory / "deployments"
    deployments.mkdir(mode=0o700, exist_ok=True)
    source = deployments / sha
    with tempfile.TemporaryDirectory(dir=deployments) as temporary:
        staging = Path(temporary) / sha
        for relative in SOURCE_FILES:
            file = staging / relative
            file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            raw = subprocess.check_output(["git", "show", f"{sha}:{relative}"], timeout=30)
            file.write_bytes(raw)
            if source.exists():
                installed = source / relative
                if not own_file(installed, os.getuid()) or installed.read_bytes() != raw:
                    raise OpsError(
                        "Pinned source differs from GitHub main. Inspect installed files."
                    )
        if not source.exists():
            staging.rename(source)
    return source


def install(
    directory: Path,
    release_state: Path,
    python: Path,
    primary: Path,
    legacy_drained: bool,
    ci_window: Path | None = None,
    bootstrap: str | None = None,
) -> None:
    validate_primary(primary)
    if not (directory / "app.pem").is_file():
        raise ValueError("Finish the repository-scoped App installation first")
    sha = bootstrap or github(f"repos/{REPOSITORY}/git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Install from an exact commit")
    run("git", "fetch", "origin", "main" if bootstrap is None else sha)
    jobs = ControllerJobs(os.getuid())
    with exclusive(directory / "lifecycle.lock") as acquired:
        if not acquired:
            raise OpsError("Another controller lifecycle command is running.")
        source = stage_source(directory, sha)
        configure(
            jobs, directory, release_state, python, primary, source, legacy_drained, ci_window
        )


def configure(
    jobs: ControllerJobs,
    directory: Path,
    release_state: Path,
    python: Path,
    primary: Path,
    source: Path,
    legacy_drained: bool,
    ci_window: Path | None = None,
) -> None:
    log = directory / "service.log"
    arguments = [
        str(python),
        "-m",
        "scripts.pr_service",
        "--state",
        str(directory),
        "--release-state",
        str(release_state),
        "--primary",
        str(primary),
        *(["--ci-window", str(ci_window)] if ci_window else []),
    ]
    app = {
        "Label": LABEL,
        "ProgramArguments": arguments,
        "WorkingDirectory": str(source),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "EnvironmentVariables": {"PATH": controller_path(os.environ)},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "Umask": 0o077,
    }
    if not trusted_job(app, arguments, directory, source, primary, jobs.uid):
        raise OpsError("Refusing to install an untrusted delivery LaunchAgent configuration.")
    current = jobs.installation()
    if current is not None and current.state != directory:
        raise OpsError("Use the existing controller state directory for a pinned refresh.")
    loaded = jobs.job().loaded
    if loaded and current is None:
        raise OpsError("A delivery job is loaded without its trusted plist. Inspect launchd first.")
    disabled = jobs.disabled()
    previous = jobs.plist.read_bytes() if current is not None else None
    if current is not None:
        jobs.unload(current, persist=False, legacy_drained=legacy_drained)
    try:
        replace_plist(jobs.plist, plistlib.dumps(app))
        if not disabled:
            jobs.start()
    except (OpsError, OSError, subprocess.SubprocessError):
        restore_launch_agent(jobs, previous, restart=loaded and not disabled)
        raise
    print(f"Installed {LABEL} from main {source.name} ({'disabled' if disabled else 'loaded'}).")
    if not disabled:
        jobs.verify_running(Installation(directory, source.name, primary))


def controller_path(
    environ: Mapping[str, str], prefix: str = sys.prefix, base_prefix: str = sys.base_prefix
) -> str:
    """Return the installer's PATH without the active virtualenv's directories.

    `uv run` from a task worktree prepends `<worktree>/.venv/bin`, and the
    LaunchAgent must not depend on a temporary worktree.
    """
    roots = [Path(value) for value in (environ.get("VIRTUAL_ENV"),) if value]
    if prefix != base_prefix:
        roots.append(Path(prefix))
    resolved = [root.resolve() for root in roots]

    def inside_venv(entry: str) -> bool:
        path = Path(entry).resolve()
        return any(path == root or root in path.parents for root in resolved)

    entries = environ["PATH"].split(os.pathsep)
    return os.pathsep.join(entry for entry in entries if not (entry and inside_venv(entry)))


def restore_launch_agent(jobs: ControllerJobs, previous: bytes | None, *, restart: bool) -> None:
    if jobs.job().loaded:
        raise OpsError(
            "Refresh failed with a job loaded. Inspect its pin and status before retrying."
        )
    if previous is None:
        jobs.plist.unlink(missing_ok=True)
        return
    replace_plist(jobs.plist, previous)
    if restart:
        jobs.start()


def replace_plist(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        candidate = Path(temporary) / path.name
        candidate.write_bytes(data)
        candidate.replace(path)


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--release-state", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument(
        "--primary", type=Path, required=True, help="physical primary main worktree"
    )
    parser.add_argument(
        "--legacy-drained",
        action="store_true",
        help="confirm a paused legacy controller has settled all GitHub mutations",
    )
    parser.add_argument("--ci-window", type=Path)
    parser.add_argument(
        "--bootstrap-commit",
        help="Issue #393 bootstrap only: the locally verified PR head that adds local CI",
    )
    args = parser.parse_args()
    try:
        install(
            args.state.absolute(),
            args.release_state.absolute(),
            args.python.absolute(),
            args.primary.absolute(),
            args.legacy_drained,
            args.ci_window.absolute() if args.ci_window else None,
            args.bootstrap_commit,
        )
    except (OpsError, RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Install failed: {error}\n")


if __name__ == "__main__":
    main()
