from uuid import UUID

from football.product.sync_progress import no_progress, sync_run_progress


def test_progress_is_disabled_without_an_admin_run() -> None:
    assert sync_run_progress("postgresql://unused", None) is no_progress
    assert sync_run_progress("", UUID("10000000-0000-4000-8000-000000000003")) is no_progress


def test_progress_failure_never_interrupts_the_sync() -> None:
    report = sync_run_progress(
        "postgresql://matchforge@127.0.0.1:1/unreachable",
        UUID("10000000-0000-4000-8000-000000000004"),
    )

    report("Fetching fixtures for 2026-11-16")
