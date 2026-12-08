"""Replace a final that its own provider has since superseded.

A provider sometimes publishes a final and replaces it minutes later, for
example a premature FotMob ``FT`` followed by the real full-time score. The
canonical fixture keeps the first final it accepted, so the later one is a
disagreement and the fixture stays quarantined although nobody disagrees.

The later final replaces the earlier one only when all of these hold:

* both come from the same provider and the same provider match, and that
  provider last reported the earlier final before it first reported the later
  one (and, when both carry a provider clock, the later one is newer);
* the later final is the provider's latest scored regulation-time final for the fixture;
* no independent provider's latest final differs from it, so cross-provider
  disagreements stay quarantined for review;
* no result review decision or registered evidence holds the fixture, and no
  verified official result is in force (``keep_official_fixture_result`` would
  refuse it anyway).

The fixture update releases the quarantine through ``detect_result_dispute``,
history follows through ``correct_stale_history`` and each replacement is kept
as an ``AUTO_ACCEPTED`` mapping decision. Accepted settlements are not rewritten
here; their correction rules stay with the settlement worker.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.fixture_attribution import fixture_attribution
from football.product.fixture_schedule import record_fixture_mapping_decision
from football.product.history_corrections import correct_stale_history
from football.product.live_resources import SAME_FEED
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

SUPERSEDED = "SAME_PROVIDER_FINAL_SUPERSEDED"

_CANDIDATES = """
SELECT fixture.fixture_id, fixture.home_score, fixture.away_score,
       latest.home_score, latest.away_score, latest.provider_match_id,
       latest.observation_id, latest.source_snapshot_id, latest.observed_at,
       coalesce(latest.source_updated_at, latest.observed_at)
  FROM football.product_fixtures fixture
 CROSS JOIN LATERAL (
       SELECT DISTINCT ON (o.provider_code) o.*
         FROM football.product_provider_fixture_observations o
        WHERE o.canonical_fixture_id = fixture.fixture_id AND o.provider_code = %(provider)s
          AND o.canonical_status = 'FINISHED' AND o.result_score_basis = 'REGULATION_90'
          AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
        ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC,
                 o.observation_id DESC
 ) latest
 WHERE (fixture.fixture_id = ANY(%(fixtures)s::uuid[]) OR (%(fixtures)s::uuid[] IS NULL AND EXISTS (
            SELECT 1 FROM football.product_result_quarantines q
             WHERE q.fixture_id = fixture.fixture_id
               AND q.reason = 'PROVIDER_FINAL_DISAGREEMENT' AND q.released_at IS NULL)))
   AND fixture.status = 'FINISHED' AND fixture.result_score_basis = 'REGULATION_90'
   AND (latest.home_score, latest.away_score)
       IS DISTINCT FROM (fixture.home_score, fixture.away_score)
   -- The provider published the current final for this same match ...
   AND EXISTS (
       SELECT 1 FROM football.product_provider_fixture_observations earlier
        WHERE earlier.canonical_fixture_id = fixture.fixture_id
          AND earlier.provider_code = latest.provider_code
          AND earlier.provider_match_id = latest.provider_match_id
          AND earlier.canonical_status = 'FINISHED'
          AND (earlier.home_score, earlier.away_score)
              = (fixture.home_score, fixture.away_score))
   -- ... and stopped reporting it before the later final first appeared.
   AND NOT EXISTS (
       SELECT 1 FROM football.product_provider_fixture_observations earlier
        WHERE earlier.canonical_fixture_id = fixture.fixture_id
          AND earlier.provider_code = latest.provider_code
          AND earlier.canonical_status = 'FINISHED'
          AND (earlier.home_score, earlier.away_score)
              = (fixture.home_score, fixture.away_score)
          AND (earlier.provider_match_id <> latest.provider_match_id
               OR earlier.last_fetched_at >= latest.observed_at
               OR earlier.source_updated_at >= latest.source_updated_at))
   AND NOT EXISTS (
       SELECT 1 FROM (
           SELECT DISTINCT ON (o.provider_code) o.home_score, o.away_score
             FROM football.product_provider_fixture_observations o
            WHERE o.canonical_fixture_id = fixture.fixture_id
              AND o.canonical_status = 'FINISHED' AND o.provider_code <> ALL(%(family)s)
              AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
            ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC,
                     o.observation_id DESC
       ) independent
        WHERE (independent.home_score, independent.away_score)
              IS DISTINCT FROM (latest.home_score, latest.away_score))
   -- A review holds the fixture once someone decided it or registered evidence;
   -- a case the detector opened for this very disagreement closes with it.
   AND NOT EXISTS (
       SELECT 1 FROM football.product_result_review_status review
        WHERE review.fixture_id = fixture.fixture_id AND review.holds_automatic_correction
          AND (review.decision_event_id IS NOT NULL OR EXISTS (
                   SELECT 1 FROM football.product_result_review_revisions registered
                    WHERE registered.case_id = review.case_id
                      AND registered.origin = 'REGISTERED')))
   AND NOT EXISTS (SELECT 1 FROM football.official_result_in_force(fixture.fixture_id))
 ORDER BY fixture.fixture_id
 FOR UPDATE OF fixture
"""


def supersede_provider_finals(
    connection: Connection[Any], provider: str, fixtures: list[UUID] | None = None
) -> int:
    """Apply every eligible same-provider supersession; idempotent.

    ``fixtures`` limits the pass to those fixtures; ``None`` covers every fixture
    with an open provider-final quarantine. Returns the fixtures changed.
    """
    family = sorted(SAME_FEED) if provider in SAME_FEED else [provider]
    acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
    candidates = connection.execute(
        _CANDIDATES, {"provider": provider, "fixtures": fixtures, "family": family}
    ).fetchall()
    changed = 0
    for (
        fixture_id,
        old_home,
        old_away,
        home,
        away,
        match_id,
        observation_id,
        snapshot_id,
        observed_at,
        known_at,
    ) in candidates:
        with fixture_attribution(connection, snapshot_id):
            updated = connection.execute(
                """UPDATE football.product_fixtures
                      SET home_score = %s, away_score = %s, updated_at = greatest(updated_at, %s)
                    WHERE fixture_id = %s AND status = 'FINISHED'
                      AND (home_score, away_score) = (%s, %s)""",
                (home, away, known_at, fixture_id, old_home, old_away),
            ).rowcount
        if not updated:
            continue
        changed += 1
        correct_stale_history(connection, fixture_id)
        record_fixture_mapping_decision(
            connection,
            provider,
            match_id,
            observed_at,
            snapshot_id,
            fixture_id,
            "AUTO_ACCEPTED",
            SUPERSEDED,
            {
                "superseded": [old_home, old_away],
                "final": [home, away],
                "observation_id": str(observation_id),
            },
        )
    return changed
