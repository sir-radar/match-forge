"""M10: bulk science access works for the evaluation role up to the boundary, never after."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pytest
from football.forecasting.science_data import match_window, qualified_facts_many

from tests.integration.test_v3_roles import _connect, provisioned

__all__ = ["provisioned"]
BOUNDARY = datetime(2025, 6, 30, 23, 59, 59, tzinfo=UTC)
TEAMS = (UUID(int=1), UUID(int=2))


def test_evaluation_reads_windows_and_history_only_up_to_the_boundary(
    provisioned: dict[str, str],
) -> None:
    with _connect("matchforge_evaluation", provisioned) as evaluation:
        assert match_window(evaluation, datetime(2024, 7, 1, tzinfo=UTC), BOUNDARY) == []
        facts = qualified_facts_many(
            evaluation,
            [(*TEAMS, datetime(2025, 1, 1, tzinfo=UTC), BOUNDARY)] * 2,
        )
        assert [f.facts for f in facts] == [(), ()]
        for call in (
            lambda: match_window(
                evaluation, datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 7, 2, tzinfo=UTC)
            ),
            lambda: qualified_facts_many(
                evaluation,
                [(*TEAMS, BOUNDARY, datetime(2999, 1, 1, tzinfo=UTC))],  # future knowledge
            ),
            lambda: qualified_facts_many(
                evaluation,
                [(*TEAMS, datetime(2025, 7, 2, tzinfo=UTC), datetime(2025, 7, 3, tzinfo=UTC))],
            ),
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                call()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            evaluation.execute("SELECT football.science_boundary_check(now(), now())")
