"""Provider model-input level and the history read fence.

docs/architecture/provider-integrity-center.md, PR 7. record_product_history_decisions()
applies each provider's MODEL_INPUT level; product_eligible_history_at() and the team and
fixture readers fence rows decided before a lower level until requalification re-decides
them, and earlier knowledge times read what they read before.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.provider_requalification import requalify_provider_history
from psycopg import Connection

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import (
    NOW,
    _code,
    _decide,
    _goose,
    _history,
    _provider_id,
    _snapshot,
    _world,
)
from tests.integration.test_migration_20261205071015 import _fixture, _fixture_observation
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261205091210"
PREVIOUS = "20261205071015"
# Identity trust has its own tests; here every mapping is trusted.
TRUST_ALL = """CREATE OR REPLACE FUNCTION football.product_mapping_trusted(
    kind text, mapping_key uuid, canonical_key uuid)
    RETURNS boolean LANGUAGE sql STABLE AS 'SELECT true'"""


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with isolated_database() as database:
        yield database


@pytest.fixture
def connection(url: str) -> Iterator[Connection[Any]]:
    with psycopg.connect(url) as c, c.transaction(force_rollback=True):
        c.execute("SET LOCAL matchforge.test_provider_onboarding = 'strict'")
        c.execute(TRUST_ALL)
        yield c


def _trusted_mappings(
    c: Connection[Any], code: str, world: dict[str, UUID], snapshot: UUID
) -> None:
    provider = _provider_id(c, code)
    c.execute(
        """INSERT INTO football.competition_provider_mappings (competition_id,provider_id,
               provider_competition_id,provider_competition_scope,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,'',%s,%s,'explicit_crosswalk',1,%s)""",
        (world["competition"], provider, uuid4().hex, NOW, NOW, snapshot),
    )
    for side in ("home", "away"):
        c.execute(
            """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,
                   source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (world[side], provider, uuid4().hex, NOW, NOW, snapshot),
        )


def _eligible_history(
    c: Connection[Any], code: str, world: dict[str, UUID], revision: str = "r1"
) -> UUID:
    """A 1-0 history row of ``code`` on the world's match, decided eligible."""
    snapshot = _snapshot(c, code, revision)
    _trusted_mappings(c, code, world, snapshot)
    _history(c, code, world, snapshot)
    _record(c, world)
    assert _latest(c, world) == (True, "ProductIdentityTrustV1")
    return snapshot


def _record(c: Connection[Any], world: dict[str, UUID]) -> None:
    c.execute("SELECT football.record_product_history_decisions(%s::uuid[])", ([world["match"]],))


def _latest(c: Connection[Any], world: dict[str, UUID]) -> tuple[bool, str]:
    row = c.execute(
        """SELECT eligible, reason FROM football.product_match_history_decisions
           WHERE fixture_id=%s ORDER BY decided_at DESC, decision_id DESC LIMIT 1""",
        (world["match"],),
    ).fetchone()
    assert row is not None
    return bool(row[0]), str(row[1])


def _decisions(c: Connection[Any], world: dict[str, UUID]) -> int:
    row = c.execute(
        "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id=%s",
        (world["match"],),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _now(c: Connection[Any]) -> datetime:
    row = c.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    now: datetime = row[0]
    return now


def _visible(c: Connection[Any], world: dict[str, UUID], at: datetime) -> tuple[bool, ...]:
    """Whether each model-input reader returns the world's match at ``at``."""
    match = world["match"]
    reads = (
        ("SELECT 1 FROM football.product_eligible_history_at(%s) WHERE fixture_id=%s", match),
        (
            "SELECT 1 FROM football.product_eligible_team_history_at(%s,ARRAY[%s]::uuid[]) "
            "WHERE fixture_id=%s",
            world["home"],
        ),
        ("SELECT 1 FROM football.product_eligible_fixture_history_at(%s,ARRAY[%s]::uuid[])", match),
    )
    seen = []
    for sql, key in reads:
        arguments = (at, key, match) if sql.count("%s") == 3 else (at, key)
        seen.append(c.execute(sql, arguments).fetchone() is not None)
    return tuple(seen)


def _work(c: Connection[Any], code: str) -> list[tuple[Any, ...]]:
    return c.execute(
        """SELECT control_seq, cursor_fixture_id, completed_at IS NOT NULL
           FROM football.provider_history_requalification WHERE provider_code=%s
           ORDER BY work_id""",
        (code,),
    ).fetchall()


def _requalify(c: Connection[Any], **limits: Any) -> dict[str, int]:
    open_work = c.execute(
        "SELECT count(DISTINCT provider_code) FROM football.provider_history_requalification "
        "WHERE completed_at IS NULL"
    ).fetchone()
    assert open_work is not None
    return requalify_provider_history(c, **({"batches": 4 * int(open_work[0]) + 4} | limits))


ALL = (True, True, True)
NONE = (False, False, False)


def test_full_level_leaves_decisions_and_reads_unchanged(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world(connection)
    _eligible_history(connection, code, world)
    assert _visible(connection, world, _now(connection)) == ALL
    assert not _work(connection, code)
    _record(connection, world)
    assert _decisions(connection, world) == 1


def test_none_is_fenced_at_once_and_excluded_on_requalification(
    connection: Connection[Any],
) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world(connection)
    _eligible_history(connection, code, world)
    before = _now(connection)
    seq = _decide(connection, code)["control_seq"]  # model input NONE

    # The fence applies before requalification; the earlier knowledge time is unchanged.
    assert _visible(connection, world, _now(connection)) == NONE
    assert _visible(connection, world, before) == ALL
    assert _work(connection, code) == [(seq, None, False)]

    _requalify(connection)
    assert _work(connection, code)[0][2]
    assert _latest(connection, world) == (
        False,
        f"ProductIdentityTrustV1; excluded: provider model input NONE (control_seq {seq})",
    )
    decided = _decisions(connection, world)
    _record(connection, world)
    assert _decisions(connection, world) == decided
    assert _visible(connection, world, _now(connection)) == NONE
    assert _visible(connection, world, before) == ALL


def test_confirmed_only_keeps_only_independently_confirmed_results(
    connection: Connection[Any],
) -> None:
    code, limited, independent = _code(), _code(), _code()
    for provider in (code, limited, independent):
        admit_provider(connection, provider)
    world = _world(connection)
    _eligible_history(connection, code, world)
    seq = _decide(connection, code, model_input_level="CONFIRMED_ONLY")["control_seq"]
    assert _visible(connection, world, _now(connection)) == NONE

    _requalify(connection)
    label = f"provider model input CONFIRMED_ONLY (control_seq {seq})"
    assert _latest(connection, world) == (False, f"ProductIdentityTrustV1; unconfirmed: {label}")

    # A different score, or the same score from a provider that is not FULL, confirms nothing.
    _fixture(connection, world)
    _fixture_observation(
        connection, independent, world, _snapshot(connection, independent), "FINISHED", (2, 0)
    )
    _decide(
        connection,
        limited,
        state="CONDITIONAL",
        canonical_level="FULL",
        model_input_level="CONFIRMED_ONLY",
    )
    _fixture_observation(
        connection, limited, world, _snapshot(connection, limited), "FINISHED", (1, 0)
    )
    _record(connection, world)
    assert _latest(connection, world)[0] is False

    _fixture_observation(
        connection, independent, world, _snapshot(connection, independent), "FINISHED", (1, 0)
    )
    _record(connection, world)
    assert _latest(connection, world) == (True, f"ProductIdentityTrustV1; confirmed: {label}")
    assert _visible(connection, world, _now(connection)) == ALL


def test_scoped_decisions_fence_only_their_scope(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    inside, outside, typed = _world(connection), _world(connection), _world(connection)
    for world in (inside, outside):
        _eligible_history(connection, code, world)
    _decide(connection, code, scope_kind="COMPETITION", scope_value=str(inside["competition"]))
    now = _now(connection)
    assert _visible(connection, inside, now) == NONE
    assert _visible(connection, outside, now) == ALL

    _decide(connection, code, scope_kind="DATA_TYPE", scope_value="RESULT")
    _eligible_history(connection, _code_admitted(connection), typed)
    assert _visible(connection, outside, _now(connection)) == NONE
    assert _visible(connection, typed, _now(connection)) == ALL


def _code_admitted(c: Connection[Any]) -> str:
    code = _code()
    admit_provider(c, code)
    return code


def test_approved_revision_fences_other_revisions(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    approved, other = _world(connection), _world(connection)
    _eligible_history(connection, code, approved, "approved")
    _eligible_history(connection, code, other, "other")
    _decide(
        connection,
        code,
        state="CONDITIONAL",
        canonical_level="FULL",
        model_input_level="FULL",
        approved_revision="approved",
    )
    now = _now(connection)
    assert _visible(connection, approved, now) == ALL
    assert _visible(connection, other, now) == NONE
    _requalify(connection)
    assert _latest(connection, approved) == (True, "ProductIdentityTrustV1")
    assert _latest(connection, other)[1].startswith("ProductIdentityTrustV1; excluded:")


def test_reads_before_activation_are_unchanged(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world(connection)
    _eligible_history(connection, code, world)
    _decide(connection, code)
    assert _visible(connection, world, _now(connection)) == NONE
    connection.execute(
        "UPDATE football.provider_model_input_fence SET activated_at = clock_timestamp() + %s",
        (timedelta(days=1),),
    )
    assert _visible(connection, world, _now(connection)) == ALL


def test_one_open_item_per_provider_restarts_and_runs_in_batches(
    connection: Connection[Any],
) -> None:
    code = _code()
    admit_provider(connection, code)
    worlds = [_world(connection) for _ in range(3)]
    for world in worlds:
        _eligible_history(connection, code, world)
    _requalify(connection)
    first = _decide(connection, code, model_input_level="CONFIRMED_ONLY")["control_seq"]
    assert _work(connection, code) == [(first, None, False)]
    requalify_provider_history(connection, batches=1, batch_size=2)
    assert _work(connection, code)[0][1] is not None

    second = _decide(connection, code)["control_seq"]
    assert _work(connection, code) == [(second, None, False)]
    _requalify(connection, batch_size=2)
    assert _work(connection, code) == [(second, max(w["match"] for w in worlds), True)]
    for world in worlds:
        assert _latest(connection, world)[1].endswith(f"(control_seq {second})")


def test_rollout_queues_restricted_providers_and_rolls_back() -> None:
    with isolated_database(PREVIOUS) as database:
        restricted, full = _code(), _code()
        with psycopg.connect(database) as c:
            for code in (restricted, full):
                admit_provider(c, code)
                world = _world(c)
                _history(c, code, world, _snapshot(c, code))
            _decide(c, restricted, model_input_level="CONFIRMED_ONLY")
            c.commit()

        result = _goose(database, "up-to", VERSION)
        assert result.returncode == 0, result.stderr
        with psycopg.connect(database) as c:
            queued = c.execute(
                "SELECT provider_code FROM football.provider_history_requalification "
                "WHERE completed_at IS NULL"
            ).fetchall()
            assert queued == [(restricted,)]

        result = _goose(database, "down-to", PREVIOUS)
        assert result.returncode == 0, result.stderr
        result = _goose(database, "up-to", VERSION)
        assert result.returncode == 0, result.stderr


def test_permission_at_ignores_later_decisions(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    before = _now(connection)
    _decide(connection, code)
    rows = connection.execute(
        """SELECT (SELECT level FROM football.evaluate_provider_permission_at(
                       %s,'MODEL_INPUT',NULL,'{}',NULL,%s)),
                  (SELECT level FROM football.evaluate_provider_permission(
                       %s,'MODEL_INPUT',NULL,'{}'))""",
        (code, before, code),
    ).fetchone()
    assert rows == ("FULL", "NONE")
