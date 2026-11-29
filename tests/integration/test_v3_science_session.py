"""V3 M15: scientific jobs run budgeted, isolated, one per host slot, and crash-safe."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest
from football.forecasting.science_session import (
    ScienceBudget,
    ScienceIsolationError,
    heavy_slot,
    science_session,
)
from psycopg.conninfo import make_conninfo

from tests.integration.test_v3_roles import URL, _role, provisioned

__all__ = ["provisioned"]


def _evaluation_url(passwords: dict[str, str]) -> str:
    return make_conninfo(
        URL, user=_role("matchforge_evaluation"), password=passwords["matchforge_evaluation"]
    )


def test_only_the_evaluation_role_runs_science_and_its_budgets_apply(
    provisioned: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MATCHFORGE_STATE_ROOT", str(tmp_path))
    with (
        pytest.raises(ScienceIsolationError, match="only as matchforge_evaluation"),
        science_session(URL, label="bootstrap"),
    ):
        pass
    with science_session(_evaluation_url(provisioned), label="m15-test") as connection:
        assert connection.execute("SHOW statement_timeout").fetchone() == ("15min",)
        assert connection.execute("SHOW work_mem").fetchone() == ("128MB",)
        assert connection.execute("SHOW application_name").fetchone() == (
            "matchforge-science:m15-test",
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("SELECT 1 FROM football.product_fixtures LIMIT 1")


def test_a_full_host_refuses_a_second_job_and_a_crash_frees_its_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MATCHFORGE_STATE_ROOT", str(tmp_path))
    monkeypatch.setenv("MATCHFORGE_HEAVY_SLOTS", "1")
    monkeypatch.delenv("MATCHFORGE_HEAVY_SLOT", raising=False)
    no_wait = ScienceBudget(slot_wait_seconds=0)
    with (
        heavy_slot(no_wait),
        pytest.raises(ScienceIsolationError, match="no heavy-job slot"),
        heavy_slot(no_wait),
    ):
        pass
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time\n"
            "from football.forecasting.science_session import ScienceBudget, heavy_slot\n"
            "with heavy_slot(ScienceBudget()):\n    print('held', flush=True); time.sleep(60)",
        ],
        env={**os.environ},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        with pytest.raises(ScienceIsolationError), heavy_slot(no_wait):
            pass
        holder.send_signal(signal.SIGKILL)
        holder.wait(timeout=10)
        time.sleep(0.1)
        with heavy_slot(no_wait):  # the kernel released the killed job's lock
            pass
    finally:
        if holder.poll() is None:
            holder.kill()
