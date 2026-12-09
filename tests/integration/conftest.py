"""Integration tests may only reach databases proven disposable for this run.

See ``database_isolation.py``. This runs before any integration test module is imported,
so a run pointed at the operating database stops before its first write.
"""

from __future__ import annotations

import os
import re
from collections.abc import Generator
from pathlib import Path

import pytest

from tests.integration.database_isolation import (
    DatabaseIsolationError,
    IsolationPolicy,
    child_environment,
    guard_urls,
    install,
)

if os.environ.get("MATCHFORGE_INTEGRATION_WORKER_DBS") == "1" and (
    _worker := os.environ.get("PYTEST_XDIST_WORKER")
):
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    for _var in ("TEST_DATABASE_URL", "DATABASE_URL"):
        if _url := os.environ.get(_var):
            _dbname = conninfo_to_dict(_url).get("dbname")
            if isinstance(_dbname, str) and _dbname:
                os.environ[_var] = make_conninfo(_url, dbname=f"{_dbname}_{_worker}")
    if _data_root := os.environ.get("FOOTBALL_DATA_ROOT"):
        _worker_root = Path(_data_root) / _worker
        _worker_root.mkdir(parents=True, exist_ok=True)
        os.environ["FOOTBALL_DATA_ROOT"] = str(_worker_root)

try:
    _POLICY = IsolationPolicy.from_environment()
    guard_urls(_POLICY)
except DatabaseIsolationError as error:
    raise pytest.UsageError(str(error)) from error

install(_POLICY)
os.environ.update(child_environment(_POLICY))


@pytest.fixture(scope="session", autouse=True)
def _provider_rollout_baseline() -> None:
    """Providers this run registers get the control rollout's baseline (provider_control.py)."""
    import psycopg

    from tests.integration.provider_control import install_rollout_baseline

    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        with psycopg.connect(url) as connection:
            install_rollout_baseline(connection)


_MIGRATION_TEST = re.compile(r"test_migration_[0-9]+[.]py")


def pytest_collection_finish(session: pytest.Session) -> None:
    """Reject an explicitly selected migration test module with no runnable cases."""
    selected = {
        Path(arg.split("::", 1)[0]).resolve()
        for arg in session.config.args
        if _MIGRATION_TEST.fullmatch(Path(arg.split("::", 1)[0]).name)
    }
    missing = selected - {item.path for item in session.items}
    if missing:
        names = ", ".join(sorted(path.name for path in missing))
        raise pytest.UsageError(f"Migration behavior tests collected no cases: {names}")


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if _MIGRATION_TEST.fullmatch(item.path.name) and (
        report.skipped or hasattr(report, "wasxfail")
    ):
        report.outcome = "failed"
        report.longrepr = f"Required migration behavior test did not pass: {report.longrepr}"
    return report
