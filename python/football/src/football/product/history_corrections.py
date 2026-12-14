"""Carry a corroborated same-provider result correction into team history.

A history row keeps the provider that first qualified it. When that provider later
publishes a different final, the canonical fixture changes once another provider
independently agrees (API-Football's fixture upsert, or a second retained
observation) or the provider's ordered later final supersedes its earlier one
(``result_supersession``). History must then follow, or form, head-to-head and forecast inputs
keep the superseded score while the fixture shows the corrected one.

The row is replaced only when the history provider's own latest final equals the
canonical fixture's score, so provenance stays with that provider and its corrected
snapshot. A provider that may no longer write the fixture changes nothing. The history
trigger appends a new decision, so cutoffs before the correction still see the earlier
value.

A fixture with an open result review case (``football.result_review``), or one
approved for a different value than the served score, is skipped: its disputed
evidence waits for an independent owner decision and governed recovery.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from psycopg import Connection


def correct_stale_history(connection: Connection[Any], fixture_id: UUID) -> int:
    """Replace a history score its own provider has since corrected and another confirmed."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH corrected AS (
                SELECT history.fixture_id, fixture.home_score, fixture.away_score,
                       latest.source_snapshot_id
                  FROM football.product_team_match_history history
                  JOIN football.product_fixtures fixture ON fixture.fixture_id = history.fixture_id
                 CROSS JOIN LATERAL (
                       SELECT observation.home_score, observation.away_score,
                              observation.source_snapshot_id
                         FROM football.product_provider_fixture_observations observation
                        WHERE observation.canonical_fixture_id = history.fixture_id
                          AND observation.provider_code = history.source_provider_code
                          AND observation.canonical_status = 'FINISHED'
                          AND observation.result_score_basis = 'REGULATION_90'
                          AND observation.home_score IS NOT NULL
                          AND observation.away_score IS NOT NULL
                        ORDER BY observation.last_fetched_at DESC, observation.observed_at DESC,
                                 observation.observation_id DESC
                        LIMIT 1
                 ) latest
                 WHERE history.fixture_id = %s
                   AND fixture.status = 'FINISHED'
                   AND fixture.result_score_basis = 'REGULATION_90'
                   AND (history.home_goals, history.away_goals)
                       IS DISTINCT FROM (fixture.home_score, fixture.away_score)
                   AND (latest.home_score, latest.away_score)
                       = (fixture.home_score, fixture.away_score)
                   AND football.provider_may_write_fixture(
                       history.source_provider_code, history.fixture_id, latest.source_snapshot_id)
                   AND NOT EXISTS (
                       SELECT 1 FROM football.product_result_review_status review
                        WHERE review.fixture_id = history.fixture_id
                          AND review.holds_automatic_correction)
            )
            UPDATE football.product_team_match_history history
               SET home_goals = corrected.home_score, away_goals = corrected.away_score,
                   source_snapshot_id = corrected.source_snapshot_id
              FROM corrected
             WHERE history.fixture_id = corrected.fixture_id
            """,
            (fixture_id,),
        )
        return cursor.rowcount


def admit_survivor_history(
    connection: Connection[Any], survivor: UUID, hidden: Sequence[UUID]
) -> int:
    """Give a duplicate's verified survivor the history an unverified copy kept it from.

    The history guard admits one row per team and kickoff, so a copy stored first holds
    the survivor's back until a decision hides the copy; a finished match may never be
    observed again to retry it. The row comes from the survivor's own retained final,
    as the sync would have written it, and only from a provider that may still write.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO football.product_team_match_history (
                fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                home_goals, away_goals, source_provider_code, source_snapshot_id,
                source_kickoff_precision)
            SELECT fixture.fixture_id, fixture.competition_id, fixture.home_team_id,
                   fixture.away_team_id, fixture.kickoff_at, fixture.home_score,
                   fixture.away_score, latest.provider_code, latest.source_snapshot_id, 'EXACT'
              FROM football.product_effective_fixtures fixture
             CROSS JOIN LATERAL (
                   SELECT o.provider_code, o.source_snapshot_id
                     FROM football.product_provider_fixture_observations o
                    WHERE o.canonical_fixture_id = fixture.fixture_id
                      AND o.kickoff_at = fixture.kickoff_at
                      AND o.canonical_status = 'FINISHED'
                      AND o.result_score_basis = 'REGULATION_90'
                      AND (o.home_score, o.away_score) = (fixture.home_score, fixture.away_score)
                      AND football.provider_may_write_fixture(
                          o.provider_code, o.canonical_fixture_id, o.source_snapshot_id)
                    ORDER BY o.observed_at DESC, o.observation_id DESC LIMIT 1
             ) latest
             WHERE fixture.fixture_id = %(survivor)s
               AND fixture.identity_status = 'VERIFIED'
               AND fixture.status = 'FINISHED'
               AND fixture.result_score_basis = 'REGULATION_90'
               AND EXISTS (
                   SELECT 1 FROM football.product_team_match_history held
                     JOIN football.product_fixtures copy ON copy.fixture_id = held.fixture_id
                    WHERE held.fixture_id = ANY(%(hidden)s::uuid[])
                      AND copy.identity_status <> 'VERIFIED')
               AND NOT football.product_history_fixture_conflicts(
                   fixture.fixture_id, fixture.kickoff_at,
                   fixture.home_team_id, fixture.away_team_id)
            ON CONFLICT (fixture_id) DO NOTHING
            """,
            {"survivor": survivor, "hidden": list(hidden)},
        )
        return cursor.rowcount
