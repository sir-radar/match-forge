"""Install the delivery controller from an exact merged main commit on macOS."""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
from pathlib import Path

from scripts.pr_assessment import REPOSITORY
from scripts.pr_delivery import github, run

LABEL = "com.matchforge.pr-delivery"
SOURCE_FILES = (
    "scripts/__init__.py",
    ".github/scripts/classify_makefile.py",
    "scripts/ci_selection.py",
    "scripts/pr_approval_ceremony.css",
    "scripts/pr_approval_ceremony.js",
    "scripts/pr_approval_html.py",
    "scripts/pr_approval_http.py",
    "scripts/pr_approval_runtime.py",
    "scripts/pr_approval_view.py",
    "scripts/pr_assessment.py",
    "scripts/pr_ci_window.py",
    "scripts/pr_local_ci.py",
    "scripts/pr_controller.py",
    "scripts/pr_follow_ups.py",
    "scripts/pr_github.py",
    "scripts/actions_attempt.py",
    "scripts/pr_passkey.py",
    "scripts/pr_policy.py",
    "scripts/pr_review.py",
    "scripts/pr_service.py",
    "scripts/release_operations.py",
    "scripts/release_risk.py",
    "scripts/release_sql.py",
    "schemas/contracts/pr-self-review.schema.json",
)


def install(
    directory: Path,
    release_state: Path,
    python: Path,
    ci_window: Path | None = None,
    bootstrap: str | None = None,
) -> None:
    if not (directory / "app.pem").is_file():
        raise ValueError("Finish the repository-scoped App installation first")
    sha = bootstrap or github(f"repos/{REPOSITORY}/git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Install from an exact commit")
    run("git", "fetch", "origin", "main" if bootstrap is None else sha)
    source = directory / "deployments" / sha
    for relative in SOURCE_FILES:
        file = source / relative
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        raw = subprocess.check_output(["git", "show", f"{sha}:{relative}"], timeout=30)
        file.write_bytes(raw)
    log = directory / "service.log"
    app = {
        "Label": LABEL,
        "ProgramArguments": [
            str(python),
            "-m",
            "scripts.pr_service",
            "--state",
            str(directory),
            "--release-state",
            str(release_state),
            *(["--ci-window", str(ci_window)] if ci_window else []),
        ],
        "WorkingDirectory": str(source),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "EnvironmentVariables": {"PATH": os.environ["PATH"]},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "Umask": 0o077,
    }
    launch = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    launch.parent.mkdir(parents=True, exist_ok=True)
    launch.write_bytes(plistlib.dumps(app))
    target = f"gui/{os.getuid()}"
    present = subprocess.run(["launchctl", "print", f"{target}/{LABEL}"], capture_output=True)
    if present.returncode == 0:
        run("launchctl", "bootout", f"{target}/{LABEL}")
    run("launchctl", "bootstrap", target, str(launch))
    print(f"Installed {LABEL} from main {sha}.")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--release-state", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--ci-window", type=Path)
    parser.add_argument(
        "--bootstrap-commit",
        help="Issue #393 bootstrap only: the locally verified PR head that adds local CI",
    )
    args = parser.parse_args()
    install(
        args.state.absolute(),
        args.release_state.absolute(),
        args.python.absolute(),
        args.ci_window.absolute() if args.ci_window else None,
        args.bootstrap_commit,
    )


if __name__ == "__main__":
    main()
