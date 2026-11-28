"""V3 R09: one malformed resource family or fixture never undoes or blocks the others."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from football.product.operational_provider_sync import (
    FixtureObservation,
    OperationalProviderSync,
)
from football.product.operational_support import DetailCounts
from football.providers.fotmob import FotmobLiveScore, FotmobResponse


def _row(match_id: str) -> FotmobLiveScore:
    now = datetime.now(UTC)
    return FotmobLiveScore(
        provider_match_id=match_id,
        provider_competition_id="r09-league",
        provider_home_team_id="r09-home",
        provider_away_team_id="r09-away",
        home_team_name="Home",
        away_team_name="Away",
        kickoff_at=now - timedelta(minutes=40),
        status="LIVE",
        provider_status="LIVE",
        home_score=1,
        away_score=0,
        clock="40:00",
        minute=40,
        added_time=None,
        period=None,
        source_updated_at=None,
        cache_expires_at=None,
        observed_at=now,
    )


def _details(stat_title: str) -> dict[str, Any]:
    return {
        "content": {
            "lineup": {"homeTeam": {"name": "Home"}, "awayTeam": {"name": "Away"}},
            "matchFacts": {
                "events": {"events": [{"type": "Goal", "time": 12, "eventId": 7, "isHome": True}]}
            },
            "stats": {
                "Periods": {
                    "All": {
                        "stats": [
                            {
                                "stats": [
                                    {"key": "BallPossesion", "title": stat_title, "stats": [55, 45]}
                                ]
                            }
                        ]
                    }
                }
            },
        }
    }


def test_malformed_family_and_fixture_keep_other_work_and_retry_independently(
    tmp_path: Path,
) -> None:
    run = uuid4().hex[:8]
    partial, broken, healthy = (_row(f"r09-{run}-{name}") for name in ("p", "b", "h"))
    payloads = {
        # PostgreSQL JSONB rejects NUL, so only the statistics family is unstorable.
        partial.provider_match_id: _details("Possession\u0000"),
        healthy.provider_match_id: _details("Possession"),
    }
    names = [f"match-{row.provider_match_id}-details" for row in (partial, broken, healthy)]
    ids = [row.provider_match_id for row in (partial, broken, healthy)]

    class Client:
        def match_details(self, match_id: str) -> FotmobResponse:
            data = payloads[match_id]
            raw = json.dumps(data).encode()
            return FotmobResponse(
                f"test://{match_id}", datetime.now(UTC), hashlib.sha256(raw).hexdigest(), raw, data
            )

    def detail(row: FixtureObservation) -> DetailCounts:
        assert isinstance(row, FotmobLiveScore)
        if row.provider_match_id == broken.provider_match_id:
            raise ValueError("payload cannot be split into resource families")
        return sync._fotmob_details(Client(), row)

    def families(match_id: str) -> set[str]:
        rows = connection.execute(
            """SELECT resource_type FROM football.product_provider_resource_observations
               WHERE provider_code='fotmob' AND provider_match_id=%s""",
            (match_id,),
        ).fetchall()
        return {name for (name,) in rows}

    def state(name: str) -> tuple[Any, ...] | None:
        return connection.execute(
            """SELECT failed_requests, last_error, last_success_at IS NOT NULL
               FROM football.product_provider_refresh_state
               WHERE provider_code='fotmob' AND resource_name=%s""",
            (name,),
        ).fetchone()

    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as connection:
        sync = OperationalProviderSync(
            connection, tmp_path, provider_code="fotmob", minimum_interval_seconds=0
        )
        rows = tuple((row, None) for row in (partial, broken, healthy))
        try:
            counts, _, live = sync._fetch_prioritized_details(
                rows, detail, bulk_limit=0, live_limit=3
            )
            assert live == 3
            assert counts.failed_requests == 2  # partial's statistics + the broken fixture

            stored = {"MATCH_DETAILS", "LINEUPS", "EVENTS", "NORMALIZED_EVENTS"}
            assert families(partial.provider_match_id) == stored
            assert families(broken.provider_match_id) == set()
            assert families(healthy.provider_match_id) == stored | {
                "STATISTICS",
                "NORMALIZED_STATISTICS",
            }
            # A partly stored or failed fixture is never marked fresh; it retries on its own.
            assert state(names[0]) == (1, "DETAIL_REQUEST_FAILED", False)
            assert state(names[1]) == (1, "DETAIL_REQUEST_FAILED", False)
            assert state(names[2]) == (0, None, True)

            payloads[partial.provider_match_id] = _details("Possession")
            connection.execute(
                """UPDATE football.product_provider_refresh_state
                   SET next_attempt_at=clock_timestamp()-interval '1 second'
                   WHERE provider_code='fotmob' AND resource_name=%s""",
                (names[0],),
            )
            connection.commit()
            counts, _, live = sync._fetch_prioritized_details(
                rows, detail, bulk_limit=0, live_limit=3
            )
            # Only the due fixture is retried; the healthy one is not refetched.
            assert (live, counts.attempted_requests, counts.failed_requests) == (1, 1, 0)
            assert "NORMALIZED_STATISTICS" in families(partial.provider_match_id)
            assert state(names[0]) == (0, None, True)
            assert state(names[1]) == (1, "DETAIL_REQUEST_FAILED", False)
        finally:
            connection.rollback()
            connection.execute(
                """DELETE FROM football.product_provider_resource_observations
                   WHERE provider_code='fotmob' AND provider_match_id=ANY(%s)""",
                (ids,),
            )
            connection.execute(
                """DELETE FROM football.product_provider_refresh_state
                   WHERE provider_code='fotmob' AND resource_name=ANY(%s)""",
                (names,),
            )
            connection.commit()
