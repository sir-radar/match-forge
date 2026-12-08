"""Start a command in its own process session, output appended to a log.

Used by ``make local-ci DETACH=1``: the run outlives the agent or terminal session
that started it. Prints the child's process ID and the log path.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: python -m scripts.detach <log> <command>...", file=sys.stderr)
        return 2
    log = Path(argv[0])
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as output:
        child = subprocess.Popen(
            argv[1:],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    print(f"detached pid {child.pid}; log {log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
