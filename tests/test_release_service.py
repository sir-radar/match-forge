"""release_service.sh survives launchd's asynchronous bootout (#486)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_service.sh"

# A launchctl whose job stays "loaded" for a few prints after bootout and whose
# bootstrap fails while launchd is still removing it, as on macOS.
FAKE = """#!/bin/sh
state="$FAKE_STATE"
echo "$*" >> "$state/calls"
count() { cat "$state/$1" 2>/dev/null || echo 0; }
bump() { echo $(( $(count "$1") + 1 )) > "$state/$1"; }
case "$1" in
  print)
    if [ -f "$state/removing" ]; then
      bump prints
      [ "$(count prints)" -ge 3 ] && rm "$state/removing" && rm -f "$state/loaded"
      exit 0
    fi
    [ -f "$state/loaded" ] ;;
  bootout) touch "$state/removing" ;;
  bootstrap)
    bump bootstraps
    if [ "$(count bootstraps)" -le "${FAKE_FAILURES:-0}" ]; then
      echo "Input/output error" >&2; exit 5
    fi
    touch "$state/loaded" ;;
  kickstart) [ -f "$state/loaded" ] ;;
esac
"""


def _run(tmp_path: Path, action: str, failures: int = 0) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "launchctl"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    (bin_dir / "sleep").write_text("#!/bin/sh\n")
    (bin_dir / "sleep").chmod(0o755)
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_STATE": str(tmp_path),
        "FAKE_FAILURES": str(failures),
    }
    return subprocess.run(
        ["/bin/sh", str(SCRIPT), action, "com.example.api", "/tmp/example.plist"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_stop_waits_until_launchd_has_removed_the_job(tmp_path: Path) -> None:
    (tmp_path / "loaded").touch()
    assert _run(tmp_path, "stop").returncode == 0
    assert not (tmp_path / "loaded").exists() and not (tmp_path / "removing").exists()


def test_restart_retries_a_bootstrap_refused_during_removal(tmp_path: Path) -> None:
    result = _run(tmp_path, "restart", failures=2)
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text().split("\n")
    assert sum(line.startswith("bootstrap") for line in calls) == 3
    assert any(line.startswith("kickstart -k") for line in calls)


def test_restart_gives_up_with_launchds_error(tmp_path: Path) -> None:
    result = _run(tmp_path, "restart", failures=100)
    assert result.returncode != 0 and "Input/output error" in result.stderr
