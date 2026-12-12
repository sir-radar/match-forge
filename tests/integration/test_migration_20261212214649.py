"""A duplicate copy's final status is a claim of the fixture that serves it (#1163).

On 12 December 2026 a team merge resolved a FINISHED 3-0 copy (football-data.co.uk) into
the served AWARDED 3-0 copy (FotMob). Both copies kept their rows, but nothing recorded
the FINISHED claim against the served fixture, so the after-merge check counted the
result as hidden. The migration lists such claims in the served fixture's result review
case, records those of copies already resolved, and keeps them current as resolutions
start and stop serving a copy. No served result changes.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from tests.integration.test_migration_20261205024733 import _goose
from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_team_merge import (
    SNAPSHOT,
    _fixture_id,
    _qualify_seeded_pairs,
    _record_history,
    _resolve_into,
    _seed,
)

PREVIOUS = "20261212165546"


def _case(c: psycopg.Connection[Any], fixture: UUID) -> tuple[Any, ...] | None:
    return c.execute(
        """SELECT s.status, d.evidence->'conflicts' FROM football.product_result_review_status s
           CROSS JOIN LATERAL (
               SELECT evidence FROM football.product_result_review_revisions r
               WHERE r.case_id=s.case_id AND r.origin='DETECTED'
               ORDER BY recorded_at DESC, revision_id DESC LIMIT 1) d
           WHERE s.fixture_id=%s""",
        (fixture,),
    ).fetchone()


def test_resolved_copies_raise_their_final_status_on_the_served_fixture() -> None:
    absorbed, served = _fixture_id("historical", 0), _fixture_id("operational", 0)
    # The head template admits test providers; the previous build's schema then writes.
    with isolated_database() as url:
        assert _goose(url, "down-to", PREVIOUS).returncode == 0
        with psycopg.connect(url) as c:
            _seed(c)
            _qualify_seeded_pairs(c)
            _record_history(c)
            # A previous build's write: the AWARDED copy serves the FINISHED one.
            c.execute(
                "UPDATE football.product_fixtures SET status='AWARDED' WHERE fixture_id=%s",
                (served,),
            )
            _resolve_into(c, absorbed, served)
            c.commit()
            assert _case(c, served) is None
        assert _goose(url, "up").returncode == 0
        with psycopg.connect(url) as c:
            status, claims = _case(c, served) or (None, [])
            assert status == "NEEDS_ADMIN_REVIEW"
            assert [
                (i["fixture_id"], i["status"], i["provider"], i["snapshot_id"]) for i in claims
            ] == [(str(absorbed), "FINISHED", "hist_test", str(SNAPSHOT))]
            # The served result is unchanged.
            assert c.execute(
                "SELECT status,home_score,away_score FROM football.product_fixtures "
                "WHERE fixture_id=%s",
                (served,),
            ).fetchone() == ("AWARDED", 2, 0)
            # Running the backfill again records nothing new.
            revisions = "SELECT count(*) FROM football.product_result_review_revisions"
            count = c.execute(revisions).fetchone()
            assert c.execute("SELECT football.refresh_result_review(%s)", (served,)).fetchone() == (
                "UNCHANGED",
            )
            assert c.execute(revisions).fetchone() == count
            # A copy change reaches the served fixture's case.
            c.execute(
                "UPDATE football.product_fixtures SET home_score=3 WHERE fixture_id=%s",
                (absorbed,),
            )
            assert (_case(c, served) or (None, []))[1][0]["home"] == 3
            # A resolution that stops serving the copy clears its claim.
            c.execute(
                "UPDATE football.fixture_identity_resolutions SET active=false "
                "WHERE member_fixture_id=%s",
                (absorbed,),
            )
            assert _case(c, served) == ("NO_LONGER_CONFLICTING", [])
            # Other teams' fixtures are untouched.
            assert c.execute(
                "SELECT count(*) FROM football.product_result_review_cases WHERE fixture_id<>%s",
                (served,),
            ).fetchone() == (0,)
            c.commit()
        assert _goose(url, "down-to", PREVIOUS).returncode == 0
