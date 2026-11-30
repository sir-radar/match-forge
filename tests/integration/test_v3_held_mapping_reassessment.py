"""V3 R08_ID: held natives are reassessed from retained evidence through trusted crosswalks."""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.schedule_corroboration import (
    TRUSTED_CROSSWALK_RULE,
    corroborate_trusted,
    repair_trusted_mappings,
)
from football.product.soccerway_recovery import recover_soccerway_results
from football.providers.soccerway import normalize_soccerway_matches
from psycopg.conninfo import make_conninfo

from tests.integration.test_soccerway_recovery import (
    FakeClient,
    _feed,
    _response,
    _schedule,
    _seed,
    connection,  # noqa: F401 - pytest fixture
    isolate_score_backfill,  # noqa: F401 - pytest fixture
)


def _hold(
    sync: OperationalProviderSync, name: str, row: tuple[Any, ...], *, home_id: bool = True
) -> str:
    """Retain one Soccerway match and record the resolver's REVIEW_REQUIRED hold."""
    response = _response(name, _feed([row]))
    snapshot = sync._record_response(name, response)
    observation = normalize_soccerway_matches(response)[0]
    if not home_id:
        # Some provider listings carry no team ID; such a native can never pair.
        observation = replace(observation, provider_home_team_id=None)
    sync._store_observation(observation, snapshot, None)
    sync._record_mapping_decision(
        observation, snapshot, None, "REVIEW_REQUIRED", "no exact canonical candidate", {}
    )
    sync.connection.commit()
    return observation.provider_match_id


def _state(db: psycopg.Connection[Any], native: str) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT state,candidate_fixture_id FROM football.native_identity_states
           WHERE provider_code='soccerway' AND provider_match_id=%s""",
        (native,),
    ).fetchone()


def _bindings(db: psycopg.Connection[Any], native: str) -> list[tuple[Any, ...]]:
    return db.execute(
        """SELECT m.match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.provider_match_id=%s AND m.valid_to IS NULL""",
        (native,),
    ).fetchall()


def test_held_natives_bind_once_through_trusted_crosswalks_only(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    # Schedule corroboration admits the teams and competition and binds all but the last.
    recover_soccerway_results(sync, FakeClient(now, rows[:-1]), limit=8)
    connection.execute(
        "DELETE FROM football.product_provider_fixture_observations WHERE provider_code='soccerway'"
    )
    connection.commit()
    target = _hold(sync, "held-final", rows[-1])
    # The provider reissued an already bound match under a new ID: never a second binding.
    reissued = _hold(sync, "reissue", ("SwREISSUE", *rows[-2][1:]))
    # A genuine rematch of the same pairing days later matches no held fixture.
    home, away, kickoff, x, y = rows[-1][1:]
    rematch = _hold(sync, "rematch", ("SwREMATCH", home, away, kickoff + timedelta(days=3), y, x))
    unnamed = _hold(sync, "no-team-id", ("SwNOTEAM", *rows[-1][1:]), home_id=False)
    assert _state(connection, target) == ("REVIEW_REQUIRED", None)

    counts = SyncCounts()
    result = repair_trusted_mappings(sync, counts)
    assert counts.attempted_requests == 0
    assert result["checked"] == 1
    assert result["applied"] == 1
    assert result["refused"] == 1
    assert _state(connection, target) == ("ACCEPTED", fixtures[-1])
    assert _bindings(connection, target) == [(fixtures[-1],)]
    assert connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixtures[-1],),
    ).fetchone() == ("FINISHED", rows[-1][4], rows[-1][5])
    assert connection.execute(
        """SELECT evidence->>'rule' FROM football.product_provider_mapping_decisions
           WHERE provider_code='soccerway' AND provider_match_id=%s
             AND disposition='AUTO_ACCEPTED'""",
        (target,),
    ).fetchall() == [(TRUSTED_CROSSWALK_RULE,)]
    for native in (reissued, rematch, unnamed):
        assert _state(connection, native) == ("REVIEW_REQUIRED", None)
        assert _bindings(connection, native) == []
    assert connection.execute(
        """SELECT status,reason FROM football.product_provider_competition_alignments
           WHERE provider_code='soccerway'"""
    ).fetchall() == [("ALIGNED", "TRUSTED_CROSSWALK")]

    # Unchanged replay: nothing is due, and forcing the competition changes nothing.
    decisions = connection.execute(
        "SELECT count(*) FROM football.product_provider_mapping_decisions"
    ).fetchone()
    assert repair_trusted_mappings(sync, SyncCounts())["checked"] == 0
    forced = corroborate_trusted(sync, "TstLg001", SyncCounts())
    assert forced["applied"] == 0
    assert (
        connection.execute(
            "SELECT count(*) FROM football.product_provider_mapping_decisions"
        ).fetchone()
        == decisions
    )


def test_concurrent_reassessment_binds_a_held_native_once(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, FakeClient(now, rows[:-1]), limit=8)
    target = _hold(sync, "held-final", rows[-1])
    url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=connection.info.dbname)
    barrier = threading.Barrier(2)
    applied: list[int] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            with psycopg.connect(url) as other:
                barrier.wait()
                outcome = corroborate_trusted(
                    OperationalProviderSync(
                        other, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
                    ),
                    "TstLg001",
                    SyncCounts(),
                )
                applied.append(int(outcome.get("applied") or 0))
        except BaseException as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sum(applied) == 1
    assert _bindings(connection, target) == [(fixtures[-1],)]
    assert _state(connection, target) == ("ACCEPTED", fixtures[-1])
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s",
        (fixtures[-1],),
    ).fetchone() == (1,)
