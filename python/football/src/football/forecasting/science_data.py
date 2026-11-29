"""Qualified facts for scientific evaluation, read only through boundary-checked routines (V3 M10).

The evaluation role cannot read outcome tables. It reads the qualified match window
(labels) and point-in-time history (features) through owner-defined routines that
refuse any cutoff after the latest recorded science access boundary. The fact sets
have the same shape and hashes as football.forecasting.family_views, so the M03
feature views and the M04/M05 candidates work on them unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from football.forecasting.family_views import QualifiedFact, QualifiedFacts


def match_window(
    connection: Any, window_from: datetime, window_until: datetime
) -> list[QualifiedFact]:
    """Qualified finished matches kicked off in [from, until), with their results."""
    rows = connection.execute(
        "SELECT * FROM football.science_match_window(%s, %s)", (window_from, window_until)
    ).fetchall()
    return [
        QualifiedFact(
            fixture_id=fixture,
            kickoff_at=kickoff,
            known_at=known,
            home_team_id=home,
            away_team_id=away,
            home_goals=home_goals,
            away_goals=away_goals,
            competition_id=competition,
        )
        for fixture, competition, kickoff, known, home, away, home_goals, away_goals in rows
    ]


def qualified_facts_many(
    connection: Any, requests: Sequence[tuple[UUID, UUID, datetime, datetime]]
) -> list[QualifiedFacts]:
    """Point-in-time fact sets for (home, away, football cutoff, knowledge cutoff) requests,
    one boundary-checked eligibility pass per distinct knowledge cutoff."""
    groups: dict[datetime, list[int]] = {}
    for index, request in enumerate(requests):
        groups.setdefault(request[3], []).append(index)
    rows_by_request: dict[int, list[QualifiedFact]] = {i: [] for i in range(len(requests))}
    for knowledge, indexes in groups.items():
        rows = connection.execute(
            "SELECT * FROM football.science_qualified_history_many(%s, %s, %s, %s, %s)",
            (
                indexes,
                [str(requests[i][0]) for i in indexes],
                [str(requests[i][1]) for i in indexes],
                [requests[i][2] for i in indexes],
                knowledge,
            ),
        ).fetchall()
        for index, fixture, kickoff, known, home, away, home_goals, away_goals, competition in rows:
            rows_by_request[index].append(
                QualifiedFact(
                    fixture_id=fixture,
                    kickoff_at=kickoff,
                    known_at=known,
                    home_team_id=home,
                    away_team_id=away,
                    home_goals=home_goals,
                    away_goals=away_goals,
                    competition_id=competition,
                )
            )
    return [
        QualifiedFacts(home, away, football, knowledge, tuple(rows_by_request[index]))
        for index, (home, away, football, knowledge) in enumerate(requests)
    ]
