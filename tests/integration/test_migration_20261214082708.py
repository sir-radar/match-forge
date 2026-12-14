"""Enforced attribution of product_fixtures writes, and protected history evidence.

docs/architecture/provider-integrity-center.md, PR 11 (bypass paths 12-18). A fixture write
names a provider snapshot, a recorded kickoff correction or the journaled change it undoes,
and the database refuses any other. A history row's score, kickoff and snapshot need its
provider's permission, and provider observations are never edited or removed.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_kickoff_authority as authority
from football.product.fixture_attribution import (
    correction_attribution,
    fixture_attribution,
    undo_attribution,
)
from football.product.history_corrections import correct_stale_history
from football.product.sync import ProductSync
from psycopg import Connection

from tests.integration.provider_control import (
    admit_provider,
    enforced,
    fixture_attributions,
    install_test_seeds,
)
from tests.integration.test_migration_20261205024733 import (
    NOW,
    _code,
    _decide,
    _goose,
    _history,
    _snapshot,
    _world,
    _write_refused,
)
from tests.integration.test_migration_20261205071015 import (
    SUSPEND,
    _finish,
    _fixture,
    _fixture_observation,
)
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261214082708"
PREVIOUS = "20261214001000"
LATER = NOW + timedelta(hours=1)


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        c.execute("SET LOCAL matchforge.test_provider_onboarding = 'strict'")
        yield c


def _provider(c: Connection[Any]) -> tuple[str, UUID]:
    code = _code()
    admit_provider(c, code)
    return code, _snapshot(c, code)


def _served(c: Connection[Any]) -> dict[str, UUID]:
    world = _world(c)
    _fixture(c, world)
    return world


def _kickoff(c: Connection[Any], world: dict[str, UUID], kickoff: datetime) -> None:
    c.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (kickoff, world["match"]),
    )


def _set_history(c: Connection[Any], world: dict[str, UUID], column: str, value: Any) -> None:
    c.execute(
        f"UPDATE football.product_team_match_history SET {column}=%s WHERE fixture_id=%s",
        (value, world["match"]),
    )


def _record(
    c: Connection[Any], world: dict[str, UUID], status: str, kickoff: datetime | None
) -> UUID:
    return authority.record_correction(
        c,
        {"authority": "TEST", "rejected_kickoffs": []},
        world["match"],
        str(uuid4()),
        "test-v1",
        "test",
        status,
        NOW,
        kickoff,
    )


# --- History values (pathway 15) ----------------------------------------------------


def test_history_values_need_the_providers_permission(connection: Connection[Any]) -> None:
    code, snapshot = _provider(connection)
    world = _served(connection)
    _history(connection, code, world, snapshot)
    newer = _snapshot(connection, code)
    _set_history(connection, world, "home_goals", 2)  # Permitted.
    _decide(connection, code, **SUSPEND)

    for column, value in (
        ("home_goals", 3),
        ("away_goals", 3),
        ("kickoff_at", LATER),
        ("source_snapshot_id", newer),
    ):
        message = _write_refused(connection, _set_history, world, column, value)
        assert "may not write product_team_match_history" in message
    _set_history(connection, world, "home_goals", 2)  # Unchanged values skip the guard.
    # Taking the canonical fixture's corrected kickoff admits no provider data.
    _kickoff(connection, world, LATER)
    _set_history(connection, world, "kickoff_at", LATER)


def test_stale_history_of_a_held_provider_stays(connection: Connection[Any]) -> None:
    code, snapshot = _provider(connection)
    world = _served(connection)
    _history(connection, code, world, snapshot)  # 1-0
    corrected = _snapshot(connection, code)
    _fixture_observation(connection, code, world, corrected, "FINISHED", (2, 0))
    connection.execute(
        "UPDATE football.product_provider_fixture_observations SET result_score_basis="
        "'REGULATION_90' WHERE canonical_fixture_id=%s",
        (world["match"],),
    )
    with fixture_attribution(connection, corrected):
        connection.execute(
            """UPDATE football.product_fixtures SET status='FINISHED',home_score=2,away_score=0,
                   result_score_basis='REGULATION_90' WHERE fixture_id=%s""",
            (world["match"],),
        )
    with connection.transaction(force_rollback=True):
        _decide(connection, code, **SUSPEND)
        assert correct_stale_history(connection, world["match"]) == 0
    assert correct_stale_history(connection, world["match"]) == 1


# --- Correction attribution ---------------------------------------------------------


def test_a_correction_covers_only_the_change_it_records(connection: Connection[Any]) -> None:
    world, other = _served(connection), _served(connection)
    correction = _record(connection, world, "APPLIED", LATER)

    def move(c: Connection[Any], target: dict[str, UUID], kickoff: datetime) -> None:
        with correction_attribution(c, correction):
            _kickoff(c, target, kickoff)

    def finish(c: Connection[Any]) -> None:
        with correction_attribution(c, correction):
            _finish(c, world, 2, 1)

    def insert(c: Connection[Any]) -> None:
        with correction_attribution(c, correction):
            _fixture(c, _world(c))

    for write, arguments in (
        (move, (world, LATER + timedelta(hours=1))),
        (move, (other, LATER)),
        (finish, ()),
        (insert, ()),
    ):
        assert "does not record this change" in _write_refused(connection, write, *arguments)

    def both(c: Connection[Any]) -> None:
        with fixture_attribution(c, _provider(c)[1]), correction_attribution(c, correction):
            _kickoff(c, world, LATER)

    assert "names more than one source" in _write_refused(connection, both)
    move(connection, world, LATER)
    # The block cleared the setting.
    with enforced():
        message = _write_refused(connection, _kickoff, world, LATER + timedelta(hours=2))
    assert "names no source" in message
    assert fixture_attributions(connection, world["match"])[1:] == ["CORRECTION"]
    assert connection.execute(
        """SELECT source_correction_id FROM football.product_fixture_effects
           WHERE fixture_id=%s ORDER BY effect_id DESC LIMIT 1""",
        (world["match"],),
    ).fetchone() == (correction,)


def test_kickoff_correction_and_reversal_name_their_ledger_row(
    connection: Connection[Any],
) -> None:
    code, snapshot = _provider(connection)
    world = _served(connection)
    _history(connection, code, world, snapshot)
    _decide(connection, code, **SUSPEND)  # A correction still reaches a held provider's row.
    request = str(uuid4())
    decision = {
        "status": authority.ACCEPTED,
        "authority": "TEST",
        "survivor_kickoff_at": NOW.isoformat(),
        "recommended_kickoff_at": LATER.isoformat(),
        "rejected_kickoffs": [NOW.isoformat()],
        "differs": True,
    }
    authority.apply(
        connection, decision, world["match"], request, "v1", "test", precision="DATE_ONLY"
    )
    stored = """SELECT f.kickoff_at,h.kickoff_at,h.source_kickoff_precision
                FROM football.product_fixtures f
                JOIN football.product_team_match_history h USING (fixture_id)
                WHERE f.fixture_id=%s"""
    assert connection.execute(stored, (world["match"],)).fetchone() == (LATER, LATER, "DATE_ONLY")
    undone = authority.reverse(connection, request, str(uuid4()))
    assert undone is not None and undone["restored_kickoff_at"] == NOW.isoformat()
    row = connection.execute(stored, (world["match"],)).fetchone()
    assert row is not None and row[:2] == (NOW, NOW)
    assert fixture_attributions(connection, world["match"])[1:] == ["CORRECTION", "CORRECTION"]


def test_an_unresolved_case_only_postpones(connection: Connection[Any]) -> None:
    world, untracked = _served(connection), _served(connection)
    case = _record(connection, world, "UNRESOLVED", None)

    def move(c: Connection[Any]) -> None:
        with correction_attribution(c, case):
            _kickoff(c, world, LATER)

    assert "does not record this change" in _write_refused(connection, move)
    assert not authority.postpone_unresolved(connection, untracked["match"], NOW)
    assert not authority.postpone_unresolved(connection, world["match"], LATER)
    assert authority.postpone_unresolved(connection, world["match"], NOW)
    assert connection.execute(
        "SELECT status FROM football.product_fixtures WHERE fixture_id=%s", (world["match"],)
    ).fetchone() == ("POSTPONED",)
    assert fixture_attributions(connection, world["match"])[1:] == ["CORRECTION"]


# --- History-derived fixtures (pathway 16) ------------------------------------------


@pytest.mark.parametrize("held", [False, True])
def test_history_fills_a_fixture_only_for_a_permitted_provider(
    connection: Connection[Any], tmp_path: Path, held: bool
) -> None:
    code, snapshot = _provider(connection)
    world = _served(connection)
    # Eligibility needs trusted mappings, which have their own tests.
    connection.execute("""CREATE OR REPLACE FUNCTION football.product_mapping_trusted(
        kind text, mapping_key uuid, canonical_key uuid)
        RETURNS boolean LANGUAGE sql STABLE AS 'SELECT true'""")
    for table, column, entity in (
        ("competition_provider_mappings", "competition", "competition"),
        ("team_provider_mappings", "team", "home"),
        ("team_provider_mappings", "team", "away"),
    ):
        connection.execute(
            f"""INSERT INTO football.{table} ({column}_id,provider_id,provider_{column}_id,
                    first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
                SELECT %s,id,%s,%s,%s,'deterministic',1,%s FROM football.providers WHERE code=%s""",
            (world[entity], uuid4().hex, NOW, NOW, snapshot, code),
        )
    _history(connection, code, world, snapshot)
    eligible = connection.execute(
        "SELECT count(*) FROM football.product_eligible_match_history WHERE fixture_id=%s",
        (world["match"],),
    ).fetchone()
    if held:
        # Restricted, not suspended: the retired predicate only knew SUSPENDED.
        _decide(connection, code, model_input_level="CONFIRMED_ONLY",
                canonical_level="CONFIRMED_ONLY")  # fmt: skip
    sync = ProductSync(connection, None, tmp_path, tmp_path / "unused")  # type: ignore[arg-type]
    day = date(NOW.year, NOW.month, NOW.day)
    changed = sync.backfill_fixtures_from_history(day, day, datetime.now(UTC))
    assert eligible == (1,)
    assert changed == (0 if held else 1)
    assert fixture_attributions(connection, world["match"])[1:] == ([] if held else ["OBSERVED"])


# --- Refusal, retry and undo --------------------------------------------------------


def test_a_write_without_a_source_is_refused(connection: Connection[Any]) -> None:
    code, snapshot = _provider(connection)
    world, bare = _served(connection), _world(connection)
    _fixture_observation(connection, code, world, snapshot, "FINISHED", (2, 1))

    def contradict(c: Connection[Any]) -> None:
        with fixture_attribution(c, snapshot):
            _finish(c, world, 3, 3)

    def unstored(c: Connection[Any]) -> None:
        with fixture_attribution(c, uuid4()):
            _finish(c, world, 2, 1)

    with enforced():
        for write, arguments in (
            (_fixture, (bare,)),
            (_kickoff, (world, LATER)),
            (_finish, (world, 2, 1)),
            (unstored, ()),
        ):
            assert "names no source" in _write_refused(connection, write, *arguments)
        assert "reports other values" in _write_refused(connection, contradict)
        # Columns no provider supplies, and unchanged values, need no source.
        connection.execute(
            "UPDATE football.product_fixtures SET forecast_availability='SOURCE_DATA_INCOMPLETE',"
            "status=status,kickoff_at=kickoff_at WHERE fixture_id=%s",
            (world["match"],),
        )
        with fixture_attribution(connection, snapshot):
            _fixture(connection, bare)
            _finish(connection, world, 2, 1)
            _finish(connection, world, 2, 1)  # A retry changes and journals nothing more.
    assert fixture_attributions(connection, bare["match"]) == ["SNAPSHOT"]
    assert fixture_attributions(connection, world["match"])[1:] == ["OBSERVED"]


def test_an_undo_restores_only_what_the_named_change_replaced(
    connection: Connection[Any],
) -> None:
    _, snapshot = _provider(connection)
    world, other = _served(connection), _served(connection)
    for target in (world, other):
        with fixture_attribution(connection, snapshot):
            _finish(connection, target, 2, 1)
    effect = connection.execute(
        "SELECT max(effect_id) FROM football.product_fixture_effects WHERE fixture_id=%s",
        (world["match"],),
    ).fetchone()
    assert effect is not None

    def undo(c: Connection[Any], target: dict[str, UUID], status: str = "SCHEDULED") -> None:
        with undo_attribution(c, effect[0]):
            c.execute(
                """UPDATE football.product_fixtures SET status=%s,home_score=NULL,away_score=NULL
                   WHERE fixture_id=%s""",
                (status, target["match"]),
            )

    with enforced():
        assert "is not undone" in _write_refused(connection, undo, other)
        assert "is not undone" in _write_refused(connection, undo, world, "POSTPONED")
        undo(connection, world)
        with fixture_attribution(connection, snapshot):
            _finish(connection, world, 4, 4)
        # Once another change replaced it, the first one can no longer be undone.
        assert "is not undone" in _write_refused(connection, undo, world)
    assert fixture_attributions(connection, world["match"])[1:] == ["SNAPSHOT", "UNDO", "SNAPSHOT"]


# --- Kept evidence ------------------------------------------------------------------


def test_provider_evidence_is_kept(connection: Connection[Any]) -> None:
    code, snapshot = _provider(connection)
    world = _served(connection)
    _fixture_observation(connection, code, world, snapshot, "FINISHED", (2, 1))
    _history(connection, code, world, snapshot)

    def run(c: Connection[Any], statement: str) -> None:
        c.execute(statement, (world["match"],) if "%s" in statement else None)

    observation = "football.product_provider_fixture_observations"
    with enforced():
        for change in ("home_score=3", "kickoff_at=now()", "canonical_status='SCHEDULED'",
                       "provider_code='other'", "semantic_sha256=repeat('0',64)"):  # fmt: skip
            assert "cannot change" in _write_refused(
                connection, run, f"UPDATE {observation} SET {change} WHERE canonical_fixture_id=%s"
            )
        for refusal, statement in (
            ("are kept", f"DELETE FROM {observation} WHERE canonical_fixture_id=%s"),
            (
                "no deletion tombstone",
                "DELETE FROM football.product_team_match_history WHERE fixture_id=%s",
            ),
            ("no deletion tombstone", "DELETE FROM football.product_fixtures WHERE fixture_id=%s"),
            ("cannot be truncated", f"TRUNCATE {observation} CASCADE"),
            ("cannot be truncated", "TRUNCATE football.product_team_match_history CASCADE"),
        ):
            assert refusal in _write_refused(connection, run, statement)
        run(
            connection,
            f"UPDATE {observation} SET last_fetched_at=now(),stale_after=now(),"
            "provider_home_team_name='Home' WHERE canonical_fixture_id=%s",
        )


def test_a_history_correction_keeps_the_replaced_decision_and_names_its_writer(
    connection: Connection[Any],
) -> None:
    code, snapshot = _provider(connection)
    world = _served(connection)
    _history(connection, code, world, snapshot)
    corrected = _snapshot(connection, code)
    connection.execute("SET LOCAL application_name = 'attribution-test'")
    with enforced():
        connection.execute(
            """UPDATE football.product_team_match_history
               SET home_goals=2,source_snapshot_id=%s WHERE fixture_id=%s""",
            (corrected, world["match"]),
        )
    decisions = connection.execute(
        """SELECT home_goals,source_snapshot_id FROM football.product_match_history_decisions
           WHERE fixture_id=%s ORDER BY decided_at,decision_id""",
        (world["match"],),
    ).fetchall()
    assert decisions[0] == (1, snapshot) and decisions[-1] == (2, corrected)
    writes = connection.execute(
        """SELECT operation,writer_application,writer_role=session_user,
                  (old_row->>'home_goals')::int,(new_row->>'home_goals')::int
           FROM football.product_history_writes WHERE fixture_id=%s ORDER BY write_id""",
        (world["match"],),
    ).fetchall()
    assert writes[-1] == ("UPDATE", "attribution-test", True, 1, 2)
    # An update that changes nothing journals nothing.
    journaled = "SELECT count(*) FROM football.product_history_writes WHERE fixture_id=%s"
    before_writes = connection.execute(journaled, (world["match"],)).fetchone()
    connection.execute(
        "UPDATE football.product_team_match_history SET home_goals=home_goals WHERE fixture_id=%s",
        (world["match"],),
    )
    assert connection.execute(journaled, (world["match"],)).fetchone() == before_writes
    # Recomputing an unchanged decision appends nothing.
    count = "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id=%s"
    before = connection.execute(count, (world["match"],)).fetchone()
    connection.execute("SELECT football.record_product_history_decisions(%s)", ([world["match"]],))
    assert connection.execute(count, (world["match"],)).fetchone() == before
    with (
        enforced(),
        pytest.raises(psycopg.errors.RaiseException, match="append-only"),
        connection.transaction(),
    ):
        connection.execute("DELETE FROM football.product_history_writes")


# --- Interruption and concurrency ---------------------------------------------------


def test_an_interrupted_correction_leaves_nothing_and_a_concurrent_retry_applies_once() -> None:
    with isolated_database() as url:
        with psycopg.connect(url) as c:
            admit_provider(c, "api_football")
            world = _served(c)
            snapshot = _snapshot(c, "api_football")
            _history(c, "api_football", world, snapshot)
        decision = {
            "status": authority.ACCEPTED,
            "authority": "TEST",
            "survivor_kickoff_at": NOW.isoformat(),
            "recommended_kickoff_at": LATER.isoformat(),
            "rejected_kickoffs": [NOW.isoformat()],
            "differs": True,
        }
        state = """SELECT f.kickoff_at,h.kickoff_at,
                       (SELECT count(*) FROM football.fixture_kickoff_corrections),
                       (SELECT count(*) FROM football.product_fixture_effects
                        WHERE fixture_id=f.fixture_id AND attribution='CORRECTION')
                   FROM football.product_fixtures f
                   JOIN football.product_team_match_history h USING (fixture_id)"""
        with psycopg.connect(url) as c:
            authority.apply(c, decision, world["match"], str(uuid4()), "v1", "test")
            c.rollback()  # The process dies before its commit.
            assert c.execute(state).fetchone() == (NOW, NOW, 0, 0)
            assert c.execute(
                "SELECT NULLIF(current_setting('matchforge.source_correction_id',true),'')"
            ).fetchone() == (None,)

        start = threading.Barrier(2)
        moved: list[int] = []

        def retry() -> None:
            with psycopg.connect(url) as c:
                start.wait(timeout=30)
                with fixture_attribution(c, snapshot):
                    moved.append(
                        c.execute(
                            """UPDATE football.product_fixtures
                               SET status='FINISHED',home_score=1,away_score=0
                               WHERE fixture_id=%s AND status='SCHEDULED'""",
                            (world["match"],),
                        ).rowcount
                    )

        with enforced():
            workers = [threading.Thread(target=retry) for _ in range(2)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=60)
        assert sorted(moved) == [0, 1]
        with psycopg.connect(url) as c:
            assert fixture_attributions(c, world["match"])[1:] == ["OBSERVED"]


# --- Rollout ------------------------------------------------------------------------


def test_upgrade_keeps_rows_and_refuses_the_previous_builds_bare_writes() -> None:
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as c:
            admit_provider(c, "api_football")
            world = _served(c)
            snapshot = _snapshot(c, "api_football")
            _history(c, "api_football", world, snapshot)
            _kickoff(c, world, LATER)  # Accepted and journaled as unattributed until now.
            kept = fixture_attributions(c, world["match"])
        assert kept == ["UNATTRIBUTED"]
        assert _goose(url, "up-to", VERSION).returncode == 0
        with psycopg.connect(url) as c:
            assert fixture_attributions(c, world["match"]) == kept
            assert "names no source" in _write_refused(c, _kickoff, world, NOW)
            # Without the test seed shim, as in production, the test marker excuses nothing.
            c.execute("SET matchforge.test_seed = 'on'")
            assert "names no source" in _write_refused(c, _kickoff, world, NOW)
            c.execute("RESET matchforge.test_seed")
            with fixture_attribution(c, snapshot):
                _finish(c, world, 1, 0)
            assert fixture_attributions(c, world["match"]) == [*kept, "OBSERVED"]
        result = _goose(url, "down-to", PREVIOUS)
        assert result.returncode == 0, result.stderr
        assert _goose(url, "up-to", VERSION).returncode == 0
        with psycopg.connect(url) as c:
            install_test_seeds(c)
            moved = _served(c)
            with correction_attribution(c, _record(c, moved, "APPLIED", LATER)):
                _kickoff(c, moved, LATER)
        result = _goose(url, "down-to", PREVIOUS)
        assert result.returncode != 0
        assert "roll forward" in result.stderr


def test_the_seed_exemption_installs_only_on_a_proven_disposable_database() -> None:
    def install(url: str, environment: dict[str, str]) -> int:
        return subprocess.run(
            [sys.executable, "-m", "tests.integration.provider_control", url],
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        ).returncode

    harness = dict(os.environ)
    unguarded = {
        key: value
        for key, value in harness.items()
        if not key.startswith("MATCHFORGE_") and key != "PYTHONPATH"
    }
    with isolated_database() as url:
        assert install(url, unguarded) != 0  # No proof the database is disposable.
        # The operating database is a protected identity for the harness.
        with psycopg.connect(url) as c:
            identity = c.execute(
                "SELECT (SELECT system_identifier::text FROM pg_control_system()) || ':' || "
                "oid::text FROM pg_database WHERE datname = current_database()"
            ).fetchone()
        assert identity is not None
        protected = {**harness, "MATCHFORGE_PROTECTED_DATABASE_IDENTITIES": identity[0]}
        assert install(url, protected) != 0
        assert install(url, harness) == 0
