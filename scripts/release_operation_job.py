"""Run one detached post-deployment command and record how it ended.

The operation worker starts this in its own session so a long command (a
comprehensive recovery can take many hours) outlives the bounded worker run,
a cutover and a supervisor restart. The exit file is written atomically when
the command ends; a job that disappears without one crashed (or the host
restarted), and the worker resumes it from the run ledger.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType


def write_exit(path: Path, code: int) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(
            {"exit_code": code, "finished_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
        )
    )
    temporary.chmod(0o600)
    os.replace(temporary, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exit-file", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required")
    child = subprocess.Popen(command)

    def forward(signum: int, _frame: FrameType | None) -> None:
        child.send_signal(signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    code = child.wait()
    write_exit(args.exit_file, code)
    return code


if __name__ == "__main__":
    sys.exit(main())
