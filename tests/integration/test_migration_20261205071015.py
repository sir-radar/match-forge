"""Provider observation guards and product_fixtures attribution.

docs/architecture/provider-integrity-center.md, PR 6. Observation, statistic, lineup and
StatsBomb or Football-Data.co.uk match and event rows need the snapshot provider's FETCH
permission for their scope; product_fixtures writes may name provider and snapshot, a
forged attribution is refused, and the effect journal records what was verified.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.fixture_attribution import fixture_attribution
from psycopg import Connection

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import (
    NOW,
    _code,
    _decide,
    _goose,
    _provider_id,
    _snapshot,
    _world,
    _write_refused,
)
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261205071015"
PREVIOUS = "20261205024733"
SUSPEND = {"state": "SUSPENDED", "canonical_level": "NONE", "model_input_level": "NONE"}


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        c.execute("SET LOCAL matchforge.test_provider_onboarding = 'strict'")
        yield c


def _sha() -> str:
    return hashlib.sha256(uuid4().bytes).hexdigest()


def _fixture(c: Connection[Any], world: dict[str, UUID]) -> None:
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,forecast_availability,updated_at)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s)""",
        (world["match"], world["competition"], world["home"], world["away"], NOW, NOW),
    )


def _fixture_observation(
    c: Connection[Any],
    code: str,
    world: dict[str, UUID],
    snapshot: UUID,
    status: str = "SCHEDULED",
    score: tuple[int, int] | None = None,
) -> None:
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (semantic_sha256,
               provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
               source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,
               observed_at,stale_after,last_fetched_at)
           VALUES (%s,%s,'m1','c1',%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            _sha(),
            code,
            world["match"],
            snapshot,
            NOW,
            status,
            score[0] if score else None,
            score[1] if score else None,
            NOW,
            NOW + timedelta(hours=1),
            NOW,
        ),
    )


def _resource_observation(
    c: Connection[Any], code: str, world: dict[str, UUID], snapshot: UUID, kind: str
) -> None:
    c.execute(
        """INSERT INTO football.product_provider_resource_observations (semantic_sha256,
               provider_code,provider_match_id,canonical_fixture_id,resource_type,
               availability_status,source_snapshot_id,source_checksum,observed_at,
               point_in_time_eligibility,payload,last_fetched_at)
           VALUES (%s,%s,'m1',%s,%s,'AVAILABLE',%s,%s,%s,'ELIGIBLE','{}',%s)""",
        (_sha(), code, world["match"], kind, snapshot, _sha(), NOW, NOW),
    )


def _statistic(c: Connection[Any], code: str, world: dict[str, UUID], snapshot: UUID) -> None:
    resource = _source_resource(c, snapshot)
    c.execute(
        """INSERT INTO football.fixture_statistic_observations (semantic_sha256,fixture_id,
               provider_code,provider_match_id,metric,period,capture_state,definition,
               home_value,away_value,original,source_snapshot_id,source_resource_id,known_at,
               parser_version)
           VALUES (%s,%s,%s,'m1','corners','FULL_MATCH','FINAL','total',3,4,'{}',%s,%s,%s,'v1')""",
        (_sha(), world["match"], code, snapshot, resource, NOW),
    )


def _lineup(c: Connection[Any], code: str, world: dict[str, UUID], snapshot: UUID) -> None:
    c.execute(
        """INSERT INTO football.product_lineup_observations (lineup_observation_id,
               fixture_id,team_id,kickoff_at,lineup_mode,observed_at,known_at,provider,
               source_snapshot_id,source_checksum)
           VALUES (%s,%s,%s,%s,'CONFIRMED',%s,%s,%s,%s,%s)""",
        (uuid4(), world["match"], world["home"], NOW, NOW, NOW, code, snapshot, _sha()),
    )


def _source_resource(c: Connection[Any], snapshot: UUID) -> UUID:
    row = c.execute(
        """INSERT INTO football.source_resources (source_snapshot_id,provider_path,sha256,
               size_bytes,media_type,parse_status,validation_status,acquired_at)
           VALUES (%s,%s,%s,1,'application/json','parsed','valid',%s) RETURNING id""",
        (snapshot, f"r/{uuid4().hex}.json", hashlib.sha256(uuid4().bytes).hexdigest(), NOW),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _match_observation(
    c: Connection[Any],
    code: str,
    world: dict[str, UUID],
    snapshot: UUID,
    score: tuple[int, int] = (2, 1),
) -> None:
    c.execute(
        """INSERT INTO football.match_observations (match_id,provider_id,provider_match_id,
               kickoff_at,kickoff_timezone,home_score,away_score,known_from,
               source_snapshot_id,source_resource_id,acquired_at)
           VALUES (%s,%s,%s,%s,'UTC',%s,%s,%s,%s,%s,%s)""",
        (
            world["match"],
            _provider_id(c, code),
            uuid4().hex,
            NOW,
            *score,
            NOW,
            snapshot,
            _source_resource(c, snapshot),
            NOW,
        ),
    )


def _event(c: Connection[Any], code: str, world: dict[str, UUID], snapshot: UUID) -> None:
    event = c.execute(
        "INSERT INTO football.event_catalog (match_id) VALUES (%s) RETURNING id",
        (world["match"],),
    ).fetchone()
    assert event is not None
    c.execute(
        """INSERT INTO football.event_observations (event_id,match_id,provider_id,
               provider_match_id,provider_event_id,event_index,provider_event_type,period,
               event_clock,known_from,source_snapshot_id,source_resource_id,acquired_at)
           VALUES (%s,%s,%s,%s,%s,1,'Pass',1,'00:01:00',%s,%s,%s,%s)""",
        (
            event[0],
            world["match"],
            _provider_id(c, code),
            uuid4().hex,
            _sha(),
            NOW,
            snapshot,
            _source_resource(c, snapshot),
            NOW,
        ),
    )


OBSERVATIONS = (
    _fixture_observation,
    _statistic,
    _lineup,
    _match_observation,
    _event,
)


def _world_with_fixture(c: Connection[Any]) -> dict[str, UUID]:
    world = _world(c)
    _fixture(c, world)
    return world


# --- Observation guards -------------------------------------------------------------


@pytest.mark.parametrize("write", OBSERVATIONS, ids=lambda w: w.__name__)
def test_competition_suspension_refuses_observations_only_in_scope(
    connection: Connection[Any], write: Any
) -> None:
    code = _code()
    admit_provider(connection, code)
    inside, outside = _world_with_fixture(connection), _world_with_fixture(connection)
    snapshot = _snapshot(connection, code)
    _decide(connection, code, scope_kind="COMPETITION", scope_value=str(inside["competition"]))
    write(connection, code, inside, snapshot)  # RESTRICTED keeps evidence.
    _decide(
        connection,
        code,
        scope_kind="COMPETITION",
        scope_value=str(inside["competition"]),
        **SUSPEND,
    )
    message = _write_refused(connection, write, code, inside, snapshot)
    assert "FETCH permission is NONE" in message and "at COMPETITION" in message
    write(connection, code, outside, snapshot)


def test_data_type_suspension_refuses_only_that_type(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world_with_fixture(connection)
    snapshot = _snapshot(connection, code)
    _decide(connection, code, scope_kind="DATA_TYPE", scope_value="STATISTICS", **SUSPEND)
    _write_refused(connection, _statistic, code, world, snapshot)
    _write_refused(connection, _resource_observation, code, world, snapshot, "STATISTICS")
    _write_refused(connection, _resource_observation, code, world, snapshot, "PLAYER_RATINGS")
    _resource_observation(connection, code, world, snapshot, "LINEUPS")
    _fixture_observation(connection, code, world, snapshot)
    _lineup(connection, code, world, snapshot)

    _decide(connection, code, scope_kind="DATA_TYPE", scope_value="EVENTS", **SUSPEND)
    _write_refused(connection, _event, code, world, snapshot)
    _write_refused(connection, _resource_observation, code, world, snapshot, "SHOTS")
    _match_observation(connection, code, world, snapshot)


def test_unresolved_observation_takes_every_competition_decision(
    connection: Connection[Any],
) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world_with_fixture(connection)
    snapshot = _snapshot(connection, code)
    _decide(
        connection,
        code,
        scope_kind="COMPETITION",
        scope_value=str(_world(connection)["competition"]),
        **SUSPEND,
    )
    # No canonical fixture: competition unknown (rule 5), so every competition decision applies.
    _write_refused(connection, _unresolved_resource, code, snapshot)
    _resource_observation(connection, code, world, snapshot, "LINEUPS")


def test_new_provider_keeps_evidence(connection: Connection[Any]) -> None:
    code = _code()
    connection.execute(
        "INSERT INTO football.providers (code,name,source_type) VALUES (%s,%s,'http_api')",
        (code, code),
    )
    world = _world_with_fixture(connection)
    snapshot = _snapshot(connection, code)
    for write in OBSERVATIONS:
        write(connection, code, world, snapshot)  # RESTRICTED, STAGING_ONLY: evidence only.


def _unresolved_resource(c: Connection[Any], code: str, snapshot: UUID) -> None:
    c.execute(
        """INSERT INTO football.product_provider_resource_observations (semantic_sha256,
               provider_code,provider_match_id,resource_type,availability_status,
               source_snapshot_id,source_checksum,observed_at,point_in_time_eligibility,
               payload,last_fetched_at)
           VALUES (%s,%s,'m1','LINEUPS','AVAILABLE',%s,%s,%s,'ELIGIBLE','{}',%s)""",
        (_sha(), code, snapshot, _sha(), NOW, NOW),
    )


def test_disabled_channel_refuses_observations(connection: Connection[Any]) -> None:
    # Sync-run control comes before any other write in the transaction.
    scheduled = connection.execute(
        """INSERT INTO football.product_sync_runs (sync_type,status,parameters,worker_id,
               heartbeat_at)
           VALUES ('OFFICIAL_SOURCES','RUNNING','{"initiator": "OFFICIAL_SOURCE_SCHEDULE"}',
                   'test-worker',clock_timestamp()) RETURNING run_id""",
    ).fetchone()
    assert scheduled is not None
    code = _code()
    admit_provider(connection, code)
    evidence = _snapshot(connection, code)
    _decide(
        connection,
        code,
        kind="INTENT",
        channel="SCHEDULED",
        state="DISABLED",
        canonical_level=None,
        model_input_level=None,
    )
    connection.execute(
        """SELECT set_config('matchforge.sync_run_id', %s, true),
                  set_config('matchforge.sync_worker_id', 'test-worker', true)""",
        (str(scheduled[0]),),
    )
    assert "disabled (OPERATIONAL)" in _write_refused(
        connection, _unresolved_resource, code, evidence
    )
    connection.execute(
        """SELECT set_config('matchforge.sync_run_id', '', true),
                  set_config('matchforge.sync_worker_id', '', true)"""
    )
    _unresolved_resource(connection, code, evidence)  # No run: MANUAL.


def test_a_row_naming_another_registered_provider_is_checked_for_both(
    connection: Connection[Any],
) -> None:
    allowed, suspended = _code(), _code()
    admit_provider(connection, allowed)
    admit_provider(connection, suspended)
    world = _world_with_fixture(connection)
    snapshot = _snapshot(connection, allowed)
    _decide(connection, suspended, **SUSPEND, cause="INTEGRITY")
    # Evidence of the permitted provider cannot be relabelled as the suspended one's.
    with pytest.raises(psycopg.errors.CheckViolation) as caught, connection.transaction():
        _lineup(connection, suspended, world, snapshot)
    assert suspended in str(caught.value)
    _lineup(connection, allowed, world, snapshot)


# --- product_fixtures attribution ---------------------------------------------------


def _effects(c: Connection[Any], world: dict[str, UUID]) -> list[tuple[Any, ...]]:
    """The changes made to the fixture after the test created it."""
    return c.execute(
        """SELECT source_provider, source_snapshot_id, attribution
           FROM football.product_fixture_effects
           WHERE fixture_id=%s AND old_status IS NOT NULL ORDER BY effect_id""",
        (world["match"],),
    ).fetchall()


def _finish(c: Connection[Any], world: dict[str, UUID], home: int, away: int) -> None:
    c.execute(
        """UPDATE football.product_fixtures SET status='FINISHED', home_score=%s,
               away_score=%s, updated_at=updated_at + interval '1 minute'
           WHERE fixture_id=%s""",
        (home, away, world["match"]),
    )


def _attribute(c: Connection[Any], provider: str, snapshot: str) -> None:
    c.execute(
        """SELECT set_config('matchforge.source_provider', %s, true),
                  set_config('matchforge.source_snapshot_id', %s, true)""",
        (provider, snapshot),
    )


def test_attributed_writes_are_verified_and_journaled(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    observed, unmatched, raw, unattributed = (_world_with_fixture(connection) for _ in range(4))
    snapshot = _snapshot(connection, code)
    _fixture_observation(connection, code, observed, snapshot, "FINISHED", (2, 1))
    _fixture_observation(connection, code, unmatched, snapshot, "FINISHED", (0, 0))

    with fixture_attribution(connection, snapshot):
        _finish(connection, observed, 2, 1)
        _finish(connection, unmatched, 3, 3)
        _finish(connection, raw, 1, 0)
    _finish(connection, unattributed, 4, 0)  # The block cleared the settings.

    assert _effects(connection, observed) == [(code, snapshot, "OBSERVED")]
    assert _effects(connection, unmatched) == [(code, snapshot, "UNMATCHED")]
    assert _effects(connection, raw) == [(code, snapshot, "SNAPSHOT")]
    assert _effects(connection, unattributed) == [(None, None, "UNATTRIBUTED")]

    history = _world_with_fixture(connection)
    connection.execute(
        """INSERT INTO football.product_team_match_history (fixture_id,competition_id,
               home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
               source_provider_code,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,1,1,%s,%s)""",
        (
            history["match"],
            history["competition"],
            history["home"],
            history["away"],
            NOW,
            code,
            snapshot,
        ),
    )
    statsbomb = _world_with_fixture(connection)
    _match_observation(connection, code, statsbomb, snapshot, (5, 2))
    with fixture_attribution(connection, snapshot):
        _finish(connection, history, 1, 1)
        _finish(connection, statsbomb, 5, 2)
    assert _effects(connection, history)[-1][2] == "OBSERVED"
    assert _effects(connection, statsbomb)[-1][2] == "OBSERVED"


def test_forged_and_incomplete_attributions_are_refused(connection: Connection[Any]) -> None:
    honest, forger = _code(), _code()
    admit_provider(connection, honest)
    admit_provider(connection, forger)
    world = _world_with_fixture(connection)
    theirs = _snapshot(connection, honest)
    _fixture_observation(connection, honest, world, theirs, "FINISHED", (2, 1))

    def write(c: Connection[Any], provider: str, snapshot: str) -> None:
        _attribute(c, provider, snapshot)
        _finish(c, world, 2, 1)

    # Naming another provider's snapshot, even one that reports the written values.
    assert "forged product_fixtures attribution" in _write_refused(
        connection, write, forger, str(theirs)
    )
    assert "forged" in _write_refused(connection, write, honest, str(uuid4()))
    assert "incomplete" in _write_refused(connection, write, honest, "")
    assert "incomplete" in _write_refused(connection, write, "", str(theirs))
    assert "incomplete" in _write_refused(connection, write, honest, "not-a-uuid")
    _attribute(connection, "", "")
    assert _effects(connection, world) == []


def test_attributed_writes_need_canonical_full(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world_with_fixture(connection)
    snapshot = _snapshot(connection, code)
    _decide(connection, code, scope_kind="DATA_TYPE", scope_value="RESULT")

    def finish(c: Connection[Any]) -> None:
        with fixture_attribution(c, snapshot):
            _finish(c, world, 1, 0)

    def reschedule(c: Connection[Any]) -> None:
        with fixture_attribution(c, snapshot):
            c.execute(
                "UPDATE football.product_fixtures SET kickoff_at=kickoff_at + interval '1 day' "
                "WHERE fixture_id=%s",
                (world["match"],),
            )

    message = _write_refused(connection, finish)
    assert "CANONICAL permission is STAGING_ONLY" in message and "at DATA_TYPE RESULT" in message
    reschedule(connection)  # SCHEDULE is not restricted.
    assert _effects(connection, world)[-1][:2] == (code, snapshot)

    # A new provider stays at STAGING_ONLY: its attributed fixture writes are refused.
    newcomer = _code()
    connection.execute(
        "INSERT INTO football.providers (code,name,source_type) VALUES (%s,%s,'http_api')",
        (newcomer, newcomer),
    )
    fresh = _snapshot(connection, newcomer)

    def newcomer_write(c: Connection[Any]) -> None:
        with fixture_attribution(c, fresh):
            _finish(c, world, 2, 2)

    assert "NEW_PROVIDER" in _write_refused(connection, newcomer_write)


def test_unchanged_values_skip_the_guard(connection: Connection[Any]) -> None:
    world = _world_with_fixture(connection)
    _attribute(connection, "nobody", str(uuid4()))
    connection.execute(
        "UPDATE football.product_fixtures SET venue='Ground' WHERE fixture_id=%s",
        (world["match"],),
    )
    connection.execute(
        "UPDATE football.product_fixtures SET status=status WHERE fixture_id=%s",
        (world["match"],),
    )
    _attribute(connection, "", "")
    assert _effects(connection, world) == []


# --- Rollout ------------------------------------------------------------------------


def test_previous_build_writes_continue_and_down_refuses_attributed_journal() -> None:
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as c:
            code = "api_football"
            admit_provider(c, code)
            world = _world_with_fixture(c)
            snapshot = _snapshot(c, code)
            c.commit()
        assert _goose(url, "up-to", VERSION).returncode == 0
        with psycopg.connect(url) as c:
            # The previous build writes evidence and unattributed fixture changes.
            _fixture_observation(c, code, world, snapshot, "FINISHED", (1, 0))
            _lineup(c, code, world, snapshot)
            _finish(c, world, 1, 0)
            assert _effects(c, world) == [(None, None, "UNATTRIBUTED")]
            c.commit()
        result = _goose(url, "down-to", PREVIOUS)
        assert result.returncode == 0, result.stderr
        assert _goose(url, "up-to", VERSION).returncode == 0
        with psycopg.connect(url) as c:
            with fixture_attribution(c, snapshot):
                c.execute(
                    "UPDATE football.product_fixtures SET kickoff_at=kickoff_at + "
                    "interval '1 hour' WHERE fixture_id=%s",
                    (world["match"],),
                )
            c.commit()
        result = _goose(url, "down-to", PREVIOUS)
        assert result.returncode != 0
        assert "roll forward" in result.stderr + result.stdout


def test_journal_constraint_ties_attribution_to_its_source(connection: Connection[Any]) -> None:
    world = _world_with_fixture(connection)
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        connection.execute(
            """INSERT INTO football.product_fixture_effects (fixture_id, attribution)
               VALUES (%s, 'OBSERVED')""",
            (world["match"],),
        )
