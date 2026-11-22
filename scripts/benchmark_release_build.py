"""Time release preparation for a sequence of commits, as the release agent builds them.

Each run gets its own empty releases root, so the first commit is a cold build
(empty uv, Go and Next.js caches; the pnpm store is shared with the machine)
and later commits show what a warm release machine does. Compare two
``prepare_release.sh`` versions by running this once per script:

    uv run python -m scripts.benchmark_release_build --source /path/to/repo \\
        --script scripts/prepare_release.sh --output .local/tmp/new.json SHA1 SHA2 ...

It never touches the operating releases, services or database. Everything it
creates is removed on exit, including after failures and interrupts.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from scripts.release_agent import terminate

ROOT = Path(__file__).resolve().parents[1]


def prepare(
    script: Path, source: Path, releases: Path, workspace: Path, commit: str
) -> dict[str, Any]:
    log = releases.parent / f"{commit[:12]}.log"
    started = time.monotonic()
    with log.open("wb") as output:
        status = subprocess.run(
            [str(script), commit, str(releases), str(workspace)],
            stdout=output,
            stderr=subprocess.STDOUT,
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith("NEXT_PUBLIC_")},
                "MATCHFORGE_RELEASE_SOURCE": str(source),
                "MATCHFORGE_RELEASE_TOOLS": str(ROOT / ".tools"),
            },
            check=False,
        ).returncode
    seconds = round(time.monotonic() - started, 1)
    if status != 0:
        tail = log.read_text(errors="replace").splitlines()[-30:]
        raise SystemExit(f"prepare {commit} exited {status}:\n" + "\n".join(tail))
    build = releases / commit / ".build"
    stages = {
        stage: int(value)
        for stage, value in (
            line.split("\t") for line in (build / "preparation.tsv").read_text().splitlines()
        )
    }
    cache = build / "web-build-cache"
    return {
        "commit": commit,
        "wall_seconds": seconds,
        "stages_seconds": stages,
        "web_build_cache": cache.read_text().strip() if cache.exists() else None,
        "next_phases": next_phases(log.read_text(errors="replace")),
    }


def next_phases(log: str) -> dict[str, str]:
    """Next.js's own phase times, as printed."""
    phases = {}
    for line in log.splitlines():
        for marker, name in (
            ("Compiled successfully in ", "compile"),
            ("Finished TypeScript in ", "typescript"),
        ):
            if marker in line:
                phases[name] = line.split(marker)[1].split()[0]
    return phases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, required=True, help="Repository with the commits")
    parser.add_argument("--script", type=Path, required=True, help="prepare_release.sh to time")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--scratch-root", type=Path, default=ROOT / ".local")
    parser.add_argument("commits", nargs="+")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, terminate)
    scratch = Path(tempfile.mkdtemp(prefix="release-build-benchmark-", dir=args.scratch_root))
    try:
        releases, workspace = scratch / "releases", scratch / "workspace"
        releases.mkdir()
        (workspace / ".local").mkdir(parents=True)
        runs = [
            prepare(args.script.resolve(), args.source.resolve(), releases, workspace, commit)
            for commit in args.commits
        ]
        result: dict[str, Any] = {
            "script": str(args.script),
            "runs": runs,
            "host": {"platform": platform.platform(), "cpus": os.cpu_count()},
        }
        text = json.dumps(result, indent=2)
        print(text)
        if args.output:
            args.output.write_text(text + "\n")
    finally:
        # Go's module cache is read-only; make it removable first.
        subprocess.run(["chmod", "-R", "u+w", str(scratch)], check=False)
        shutil.rmtree(scratch, ignore_errors=True)
        if scratch.exists():
            print(f"Could not remove {scratch}", file=sys.stderr)


if __name__ == "__main__":
    main()
