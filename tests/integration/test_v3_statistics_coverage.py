"""R09_STATS: coverage over verified fixtures keeps missing, disputed and corroborated apart."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import psycopg
from football.product.fixture_statistic_reconciliation import project_live_observations, reconcile
from football.product.fixture_statistics import publish_football_data_statistics
from football.product.statistics_coverage import statistics_coverage

from tests.integration.test_migration_20261129022904 import scoped
from tests.integration.test_migration_20261129071415 import _seed_live_providers

__all__ = ["scoped"]


def test_coverage_counts_each_fixture_resource_once(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, _ = scoped
    _seed_live_providers(url)
    with psycopg.connect(worker) as c:
        publish_football_data_statistics(c, root)
        project_live_observations(c)
        reconcile(c)
    with psycopg.connect(worker) as c:
        c.read_only = True
        report = statistics_coverage(c, root)
    verified = report["verified"]
    assert verified["verified_fixtures"] == 3
    corners = verified["totals"]["corners"]
    # One disputed (FD, FotMob and PitchAPI disagree), one Football-Data only, one half-missing.
    assert (corners["disputed"], corners["single_source"], corners["no_final_evidence"]) == (
        1,
        1,
        1,
    )
    assert corners["with_value"] == 1 and corners["share_with_value"] == round(1 / 3, 4)
    yellow = verified["totals"]["yellow_cards"]
    assert (yellow["accepted"], yellow["single_source"], yellow["no_final_evidence"]) == (1, 1, 1)
    # No official schedule is registered: the official denominator is unknown, not zero.
    assert report["official"]["scope_seasons"] == []
    assert report["official"]["competitions_with_unknown_denominator"] >= 1
