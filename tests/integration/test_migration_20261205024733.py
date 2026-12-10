"""Provider control ledger: effective permission, scoped guards, transitions and rollout.

docs/architecture/provider-integrity-center.md, PR 4. Covers the previous build's writes
across the migration, scoped refusal, a new provider at STAGING_ONLY, stale decisions,
REPEATABLE READ serialization failures, decisions racing writers, and the raises that
stay refused until assessments, incidents and reinstatement exist.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.provider_admission import (
    ProviderDecision,
    ProviderDecisionError,
    ProviderSuspendedError,
    provider_permission,
    record_provider_decision,
    require_provider_admitted,
)
from psycopg import Connection
from psycopg.types.json import Jsonb

from tests.integration.provider_control import admit_provider
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261205024733"
PREVIOUS = "20261204072253"
NOW = datetime(2026, 12, 3, tzinfo=UTC)
LEGACY_CURRENT = (
    "SELECT reason FROM football.provider_admission_current "
    "WHERE provider_code = %s AND scope_kind = 'PROVIDER' AND state = 'SUSPENDED'"
)


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        # Apply the new-provider rule here: the suite's rollout baseline (see
        # provider_control.py) stays out of this module's transactions.
        c.execute("SET LOCAL matchforge.test_provider_onboarding = 'strict'")
        yield c


def _code() -> str:
    return f"pc_{uuid4().hex[:20]}"


def _seq(c: Connection[Any], code: str) -> int:
    row = c.execute("SELECT control_seq FROM football.providers WHERE code=%s", (code,)).fetchone()
    assert row is not None
    return int(row[0])


def _decide(c: Connection[Any], code: str, **fields: Any) -> dict[str, Any]:
    """Record a decision through the routine; fields override a provider-wide restriction."""
    payload: dict[str, Any] = {
        "provider_code": code,
        "kind": "TRUST",
        "state": "RESTRICTED",
        "canonical_level": "STAGING_ONLY",
        "model_input_level": "NONE",
        "cause": "OPERATIONAL",
        "origin": "OPERATION",
        "actor": "agent:test",
        "reason": "test decision",
        "evidence": {"test": True},
        "expected_control_seq": _seq(c, code),
    } | fields
    payload = {key: value for key, value in payload.items() if value is not None}
    with c.transaction():
        row = c.execute(
            "SELECT decision_id, control_seq, effective_after "
            "FROM football.record_provider_decision(%s)",
            (Jsonb(payload),),
        ).fetchone()
    assert row is not None
    return {"decision_id": row[0], "control_seq": row[1], "effective_after": row[2]}


def _refused(c: Connection[Any], code: str, sqlstate: str, **fields: Any) -> str:
    with pytest.raises(psycopg.Error) as caught:
        _decide(c, code, **fields)
    assert caught.value.sqlstate == sqlstate, caught.value
    return str(caught.value)


def _provider_id(c: Connection[Any], code: str) -> UUID:
    row = c.execute("SELECT id FROM football.providers WHERE code=%s", (code,)).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _snapshot(c: Connection[Any], code: str, revision: str = "r1") -> UUID:
    row = c.execute(
        "INSERT INTO football.source_snapshots(provider_id,source_identity,source_revision,"
        "acquired_at,manifest_path,manifest_sha256,status) "
        "SELECT id,%s,%s,%s,'manifest.json',%s,'validated' FROM football.providers "
        "WHERE code=%s RETURNING id",
        (f"src-{uuid4().hex}", revision, NOW, hashlib.sha256(uuid4().bytes).hexdigest(), code),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _world(c: Connection[Any]) -> dict[str, UUID]:
    """A competition, season, two teams and one match that history and mappings can name."""
    ids = {name: uuid4() for name in ("competition", "season", "home", "away", "match")}
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (ids["competition"],))
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
        (ids["season"], ids["competition"]),
    )
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,%s,'England','Europe','LEAGUE','2026','NOT_ENOUGH_HISTORY','{}',%s)""",
        (ids["competition"], f"League {ids['competition'].hex[:8]}", NOW),
    )
    for team in (ids["home"], ids["away"]):
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
            (team, f"Team {team.hex[:8]}", NOW),
        )
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (ids["match"], ids["competition"], ids["season"]),
    )
    return ids


def _mapping(c: Connection[Any], code: str, world: dict[str, UUID], snapshot: UUID) -> None:
    c.execute(
        """INSERT INTO football.match_provider_mappings (match_id,provider_id,provider_match_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
        (world["match"], _provider_id(c, code), uuid4().hex, NOW, NOW, snapshot),
    )


def _history(c: Connection[Any], code: str, world: dict[str, UUID], snapshot: UUID) -> None:
    c.execute(
        """INSERT INTO football.product_team_match_history (fixture_id,competition_id,
               home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
               source_provider_code,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,1,0,%s,%s)""",
        (world["match"], world["competition"], world["home"], world["away"], NOW, code, snapshot),
    )


def _write_refused(c: Connection[Any], write: Any, *args: Any) -> str:
    with pytest.raises(psycopg.errors.CheckViolation) as caught, c.transaction():
        write(c, *args)
    return str(caught.value)


def _current(c: Connection[Any], code: str, kind: str = "TRUST") -> tuple[Any, ...]:
    row = c.execute(
        "SELECT state, canonical_level, model_input_level, cause, origin "
        "FROM football.provider_admission_current "
        "WHERE provider_code=%s AND kind=%s AND scope_kind='PROVIDER'",
        (code, kind),
    ).fetchone()
    assert row is not None
    return tuple(row)


# --- A new provider ---------------------------------------------------------------


@pytest.mark.parametrize("prefix", ["pc", "official"])
def test_new_provider_starts_at_staging_only(connection: Connection[Any], prefix: str) -> None:
    code = _code() if prefix == "pc" else f"official_{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO football.providers(code,name,source_type) VALUES (%s,%s,'http_api')",
        (code, code),
    )
    assert _current(connection, code) == (
        "RESTRICTED",
        "STAGING_ONLY",
        "NONE",
        "NEW_PROVIDER",
        "MIGRATION",
    )
    assert _seq(connection, code) > 0
    levels = {
        op: provider_permission(connection, code, op).level
        for op in ("FETCH", "CANONICAL", "MODEL_INPUT")
    }
    assert levels == {"FETCH": "FULL", "CANONICAL": "STAGING_ONLY", "MODEL_INPUT": "NONE"}
    # Raw evidence is kept; nothing canonical is written.
    snapshot = _snapshot(connection, code)
    require_provider_admitted(connection, code)
    world = _world(connection)
    assert "may not write match_provider_mappings" in _write_refused(
        connection, _mapping, code, world, snapshot
    )
    assert "STAGING_ONLY" in _write_refused(connection, _history, code, world, snapshot)
    # The registration published a committed control event for the provider.
    event = connection.execute(
        "SELECT entity_type, scope, payload->>'provider' FROM football.product_events "
        "WHERE entity_type='provider' AND entity_id=%s",
        (_provider_id(connection, code),),
    ).fetchone()
    assert event == ("provider", "admin:providers", code)


def test_new_provider_raise_is_refused_except_owner_official_activation(
    connection: Connection[Any],
) -> None:
    plain = _code()
    connection.execute(
        "INSERT INTO football.providers(code,name,source_type) VALUES (%s,%s,'http_api')",
        (plain, plain),
    )
    admitted = {"state": "CONDITIONAL", "canonical_level": "FULL", "model_input_level": "FULL"}
    assert "new provider" in _refused(connection, plain, "MFP03", **admitted)
    # A lowering keeps the onboarding hold; it cannot be laundered through another cause.
    assert "keeps cause NEW_PROVIDER" in _refused(
        connection, plain, "MFP03", state="SUSPENDED", canonical_level="NONE"
    )
    _decide(connection, plain, state="SUSPENDED", canonical_level="NONE", cause="NEW_PROVIDER")
    assert "new provider" in _refused(connection, plain, "MFP03", **admitted)

    publisher = f"p{uuid4().hex[:12]}"
    official = f"official_{publisher}"
    connection.execute(
        "INSERT INTO football.providers(code,name,source_type) VALUES (%s,%s,'http_api')",
        (official, official),
    )
    event = connection.execute(
        """INSERT INTO football.official_source_events
               (publisher_code, scope_code, action, from_status, to_status, actor, reason)
           VALUES (%s,'league','ENABLE','ADMITTED','ENABLED',%s,'owner activation')
           RETURNING event_id""",
        (publisher, "ADMIN_CLI"),
    ).fetchone()
    assert event is not None
    # Without the owner, or without the event, the activation does not admit.
    evidence = {"official_source_event_id": str(event[0])}
    _refused(connection, official, "MFP03", evidence=evidence, **admitted)
    owner_event = connection.execute(
        """INSERT INTO football.official_source_events
               (publisher_code, scope_code, action, from_status, to_status, actor, reason)
           VALUES (%s,'league','ENABLE','ADMITTED','ENABLED','OWNER','owner activation')
           RETURNING event_id""",
        (publisher,),
    ).fetchone()
    assert owner_event is not None
    _decide(
        connection, official, evidence={"official_source_event_id": str(owner_event[0])}, **admitted
    )
    assert _current(connection, official)[:3] == ("CONDITIONAL", "FULL", "FULL")
    world = _world(connection)
    _mapping(connection, official, world, _snapshot(connection, official))


# --- Scoped refusal ----------------------------------------------------------------


def test_scoped_restrictions_refuse_only_their_scope(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    inside, outside = _world(connection), _world(connection)
    snapshot = _snapshot(connection, code)
    _decide(
        connection,
        code,
        scope_kind="COMPETITION",
        scope_value=str(inside["competition"]),
    )
    assert "at COMPETITION" in _write_refused(connection, _mapping, code, inside, snapshot)
    _write_refused(connection, _history, code, inside, snapshot)
    _mapping(connection, code, outside, snapshot)
    _history(connection, code, outside, snapshot)
    # Fetching is not scoped by competition: raw evidence is still kept.
    _snapshot(connection, code)

    seasonal = _world(connection)
    _decide(connection, code, scope_kind="SEASON", scope_value=str(seasonal["season"]))
    _write_refused(connection, _mapping, code, seasonal, snapshot)

    typed = _world(connection)
    _decide(connection, code, scope_kind="DATA_TYPE", scope_value="RESULT")
    _write_refused(connection, _history, code, typed, snapshot)
    _mapping(connection, code, typed, snapshot)  # IDENTITY is not restricted.

    reasons = provider_permission(
        connection,
        code,
        "CANONICAL",
        scope={"competition_id": str(inside["competition"]), "data_types": ["RESULT"]},
    ).reasons
    assert {r["scope_kind"] for r in reasons} == {"COMPETITION", "DATA_TYPE"}


def test_unknown_scope_value_takes_the_lowest_narrower_level(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world(connection)
    snapshot = _snapshot(connection, code)
    # No competition maps to an ISO country yet, so a COUNTRY restriction is unknown
    # for every record and applies to all of them (rule 5).
    _decide(connection, code, scope_kind="COUNTRY", scope_value="GB")
    _write_refused(connection, _mapping, code, world, snapshot)
    assert provider_permission(connection, code, "CANONICAL", scope={}).level == "FULL"
    assert (
        provider_permission(connection, code, "CANONICAL", scope={"country": None}).level
        == "STAGING_ONLY"
    )
    assert (
        provider_permission(connection, code, "CANONICAL", scope={"country": "FR"}).level == "FULL"
    )


def test_narrower_decisions_never_widen_a_provider_suspension(
    connection: Connection[Any],
) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world(connection)
    snapshot = _snapshot(connection, code)
    _decide(
        connection,
        code,
        scope_kind="COMPETITION",
        scope_value=str(world["competition"]),
        state="CONDITIONAL",
        canonical_level="FULL",
        model_input_level="FULL",
    )
    _decide(connection, code, state="SUSPENDED", canonical_level="NONE")
    _write_refused(connection, _mapping, code, world, snapshot)
    _write_refused(connection, _snapshot, code)
    with pytest.raises(ProviderSuspendedError):
        require_provider_admitted(connection, code)


def test_approved_revision_caps_other_revisions_at_staging(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    world = _world(connection)
    _decide(
        connection,
        code,
        state="CONDITIONAL",
        canonical_level="FULL",
        model_input_level="FULL",
        approved_revision="approved",
    )
    _mapping(connection, code, world, _snapshot(connection, code, "approved"))
    other = _snapshot(connection, code, "other")  # Staging is still allowed.
    assert "UNAPPROVED_REVISION" in _write_refused(connection, _mapping, code, world, other)
    # Changing or clearing the pin needs a TRIAL assessment.
    _refused(
        connection,
        code,
        "MFP03",
        state="CONDITIONAL",
        canonical_level="FULL",
        model_input_level="FULL",
        approved_revision="other",
    )


def test_intent_disables_fetching_per_channel_and_never_changes_trust(
    connection: Connection[Any],
) -> None:
    code = _code()
    admit_provider(connection, code)
    scheduled = connection.execute(
        """INSERT INTO football.product_sync_runs
           (sync_type,status,parameters,worker_id,heartbeat_at)
           VALUES ('OFFICIAL_SOURCES','RUNNING','{"initiator": "OFFICIAL_SOURCE_SCHEDULE"}',
                   'test-worker',clock_timestamp())
           RETURNING run_id""",
    ).fetchone()
    assert scheduled is not None
    _decide(
        connection,
        code,
        kind="INTENT",
        channel="SCHEDULED",
        state="DISABLED",
        canonical_level=None,
        model_input_level=None,
    )
    _snapshot(connection, code)  # No run: MANUAL.
    # The run owns publication as a claimed worker does, so only the channel refuses.
    connection.execute(
        """SELECT set_config('matchforge.sync_run_id', %s, true),
                  set_config('matchforge.sync_worker_id', 'test-worker', true)""",
        (str(scheduled[0]),),
    )
    assert "disabled (OPERATIONAL)" in _write_refused(connection, _snapshot, code)
    connection.execute(
        """SELECT set_config('matchforge.sync_run_id', '', true),
                  set_config('matchforge.sync_worker_id', '', true)"""
    )
    assert provider_permission(connection, code, "FETCH", channel="SCHEDULED").level == "NONE"
    assert provider_permission(connection, code, "FETCH", channel="MANUAL").level == "FULL"
    assert provider_permission(connection, code, "FETCH").level == "NONE"  # unknown channel
    assert provider_permission(connection, code, "CANONICAL").level == "FULL"
    assert _current(connection, code)[:3] == ("CONDITIONAL", "FULL", "FULL")


def test_permission_fails_closed(connection: Connection[Any]) -> None:
    unknown = provider_permission(connection, _code(), "CANONICAL")
    assert unknown.level == "NONE"
    assert unknown.reasons[0]["rule"] == "UNKNOWN_PROVIDER"
    code = _code()
    admit_provider(connection, code)
    row = connection.execute(
        "SELECT level, reasons->0->>'rule' FROM football.provider_permission(%s,'FETCH',NULL,%s)",
        (code, Jsonb({"invented": 1})),
    ).fetchone()
    assert row == ("NONE", "ERROR")
    world = _world(connection)
    # History names its provider by code, so an unregistered code is refused.
    snapshot = _snapshot(connection, code)
    assert "UNKNOWN_PROVIDER" in _write_refused(connection, _history, _code(), world, snapshot)


# --- Transitions -------------------------------------------------------------------


def test_stale_decisions_are_refused(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    seen = _seq(connection, code)
    first = _decide(connection, code, expected_control_seq=seen)
    assert "stale" in _refused(connection, code, "MFP09", expected_control_seq=seen)
    assert _seq(connection, code) == first["control_seq"]
    _refused(connection, code, "MFP09", previous_decision_id=str(uuid4()))
    decision = ProviderDecision(
        provider_code=code,
        kind="TRUST",
        state="SUSPENDED",
        cause="OPERATIONAL",
        actor="agent:test",
        reason="test",
        evidence={"test": True},
        expected_control_seq=seen,
        canonical_level="NONE",
        model_input_level="NONE",
    )
    with pytest.raises(ProviderDecisionError) as caught:
        record_provider_decision(connection, decision)
    assert caught.value.stale


def test_raises_needing_later_evidence_are_refused(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    trusted = {"state": "TRUSTED", "canonical_level": "FULL", "model_input_level": "FULL"}
    conditional = {"state": "CONDITIONAL", "canonical_level": "FULL", "model_input_level": "FULL"}
    assert "TRUSTED" in _refused(connection, code, "MFP03", **trusted)
    # References to assessments, incidents and owner confirmations cannot be verified yet.
    for field in ("assessment_id", "incident_id", "owner_confirmation_id"):
        _refused(connection, code, "MFP03", **{field: str(uuid4())}, **trusted)
    _refused(connection, code, "MFP03", origin="AUTOMATED", policy_version="v1")
    _refused(connection, code, "MFP03", cause="BASELINE")
    _refused(connection, code, "22023", origin="MIGRATION")

    # An operational restriction is lifted with a reason and evidence.
    _decide(connection, code)
    _decide(connection, code, **conditional)

    # An integrity hold is lifted only by reinstatement, which is not available yet.
    _decide(connection, code, state="SUSPENDED", canonical_level="NONE", cause="INTEGRITY")
    assert "reinstatement" in _refused(connection, code, "MFP03", **conditional)
    assert "reinstatement" in _refused(
        connection, code, "MFP03", state="SUSPENDED", canonical_level="NONE",
        model_input_level="FULL", cause="INTEGRITY",
    )  # fmt: skip
    assert "keeps cause INTEGRITY" in _refused(
        connection, code, "MFP03", state="SUSPENDED", canonical_level="NONE"
    )
    _decide(connection, code, state="SUSPENDED", canonical_level="NONE", cause="INTEGRITY")
    # The bootstrap login is bound by the same trigger.
    with pytest.raises(psycopg.Error) as caught, connection.transaction():
        connection.execute(
            """INSERT INTO football.provider_admission_decisions (provider_code, state,
                   canonical_level, model_input_level, cause, origin, actor, reason, evidence,
                   expected_control_seq)
               VALUES (%s,'CONDITIONAL','FULL','FULL','OPERATIONAL','MANUAL','owner','lift',
                       '{"x": 1}', %s)""",
            (code, _seq(connection, code)),
        )
    assert caught.value.sqlstate == "MFP03"


def test_ledger_and_control_seq_are_guarded(connection: Connection[Any]) -> None:
    code = _code()
    admit_provider(connection, code)
    recorded = _decide(connection, code)
    assert recorded["effective_after"]["canonical"] == "STAGING_ONLY"
    for statement in (
        "UPDATE football.provider_admission_decisions SET state='TRUSTED' WHERE provider_code=%s",
        "DELETE FROM football.provider_admission_decisions WHERE provider_code=%s",
        "UPDATE football.providers SET control_seq = control_seq + 1000 WHERE code=%s",
    ):
        with pytest.raises(psycopg.Error), connection.transaction():
            connection.execute(statement, (code,))
    row = connection.execute(
        """SELECT previous_decision_id IS NOT NULL, effective_before->>'canonical',
                  effective_after->>'canonical'
           FROM football.provider_admission_decisions WHERE decision_id=%s""",
        (recorded["decision_id"],),
    ).fetchone()
    assert row == (True, "FULL", "STAGING_ONLY")
    definer = connection.execute(
        "SELECT prosecdef FROM pg_proc WHERE oid = 'football.record_provider_decision(jsonb)'"
        "::regprocedure"
    ).fetchone()
    assert definer == (True,)


# --- Concurrency (committed data) --------------------------------------------------


def _committed_provider(url: str) -> tuple[str, dict[str, UUID], UUID]:
    code = _code()
    with psycopg.connect(url) as c:
        admit_provider(c, code)
        world = _world(c)
        snapshot = _snapshot(c, code)
    return code, world, snapshot


def test_repeatable_read_writer_gets_a_serialization_failure() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    code, world, snapshot = _committed_provider(url)
    with psycopg.connect(url) as writer:
        writer.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        writer.execute("SELECT 1 FROM football.providers WHERE code=%s", (code,))  # snapshot
        with psycopg.connect(url) as decider:
            _decide(decider, code, scope_kind="SEASON", scope_value=str(uuid4()))
            decider.commit()
        with pytest.raises(psycopg.errors.SerializationFailure):
            _mapping(writer, code, world, snapshot)
        writer.rollback()
        _mapping(writer, code, world, snapshot)  # The retry sees the new decision.
        writer.rollback()


def test_a_decision_waits_for_writers_and_writers_wait_for_a_decision() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    code, world, snapshot = _committed_provider(url)
    finished: dict[str, float] = {}

    # A writer holding the provider row FOR SHARE commits before the suspension.
    with psycopg.connect(url) as writer:
        _mapping(writer, code, world, snapshot)

        def suspend() -> None:
            with psycopg.connect(url) as decider:
                _decide(decider, code, state="SUSPENDED", canonical_level="NONE")
                decider.commit()
            finished["decision"] = time.monotonic()

        thread = threading.Thread(target=suspend)
        thread.start()
        thread.join(timeout=1)
        assert thread.is_alive(), "the decision must wait for the writer"
        finished["writer"] = time.monotonic()
        writer.commit()
        thread.join(timeout=30)
    assert finished["decision"] > finished["writer"]

    # Lift the operational suspension, then suspend again without committing: a writer
    # that would be admitted now waits for the decision and then sees it.
    with psycopg.connect(url) as decider:
        _decide(
            decider, code, state="CONDITIONAL", canonical_level="FULL", model_input_level="FULL"
        )
    with psycopg.connect(url) as decider:
        _decide(decider, code, state="SUSPENDED", canonical_level="NONE")
        outcome: dict[str, BaseException | None] = {}

        def write() -> None:
            with psycopg.connect(url) as late:
                try:
                    _mapping(late, code, world, snapshot)
                    late.commit()
                    outcome["error"] = None
                except psycopg.Error as error:
                    outcome["error"] = error

        thread = threading.Thread(target=write)
        thread.start()
        thread.join(timeout=1)
        assert thread.is_alive(), "the writer must wait for the decision"
        decider.commit()
        thread.join(timeout=30)
    assert isinstance(outcome["error"], psycopg.errors.CheckViolation)


# --- Rollout across the migration --------------------------------------------------


def _previous_build_writes(c: Connection[Any], code: str, world: dict[str, UUID]) -> None:
    """The previous build's registration, snapshot, mapping and history SQL."""
    c.execute(
        "INSERT INTO football.providers (code, name, source_type) VALUES (%s, %s, 'http_api') "
        "ON CONFLICT (code) DO NOTHING",
        (code, code),
    )
    snapshot = _snapshot(c, code)
    _mapping(c, code, world, snapshot)
    _history(c, code, world, snapshot)


def _goose(url: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_rollout_keeps_previous_build_writes_and_openfootball_suspended() -> None:
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as c:
            for code in ("openfootball", "api_football", "fotmob"):
                c.execute(
                    "INSERT INTO football.providers(code,name,source_type) "
                    "VALUES (%s,%s,'http_api')",
                    (code, code),
                )
            c.execute(
                """INSERT INTO football.provider_admission_decisions
                       (provider_code,scope_kind,scope_value,state,actor,reason,evidence)
                   VALUES ('openfootball','PROVIDER','*','SUSPENDED','owner','directive',
                           '{"d": 1}'),
                          ('fotmob','SEASON','s1','RESTRICTED','owner','narrow','{"d": 1}')""",
            )
            _previous_build_writes(c, "api_football", _world(c))
            legacy = c.execute(
                "SELECT to_jsonb(d) FROM football.provider_admission_decisions d "
                "ORDER BY d.decision_id"
            ).fetchall()

        # A previous-build writer keeps trying OpenFootball while the migration runs.
        stop = threading.Event()
        attempts: list[str] = []

        def openfootball_writer() -> None:
            while not stop.is_set():
                with psycopg.connect(url, autocommit=True) as w:
                    try:
                        _snapshot(w, "openfootball")
                        attempts.append("ADMITTED")
                    except psycopg.errors.CheckViolation:
                        attempts.append("REFUSED")
                    suspended = w.execute(LEGACY_CURRENT, ("openfootball",)).fetchone()
                    attempts.append("SUSPENDED" if suspended else "NOT_SUSPENDED")
                stop.wait(0.02)

        thread = threading.Thread(target=openfootball_writer)
        thread.start()
        try:
            result = _goose(url, "up-to", VERSION)
        finally:
            stop.set()
            thread.join(timeout=30)
        assert result.returncode == 0, result.stderr
        assert attempts and set(attempts) <= {"REFUSED", "SUSPENDED"}, set(attempts)

        with psycopg.connect(url) as c:
            # Rows written before the migration are unchanged.
            before = {row[0]["decision_id"]: row[0] for row in legacy}
            for decision_id, old in before.items():
                now = c.execute(
                    "SELECT to_jsonb(d) FROM football.provider_admission_decisions d "
                    "WHERE decision_id=%s",
                    (decision_id,),
                ).fetchone()
                assert now is not None
                assert {k: now[0][k] for k in old} == old
            assert _current(c, "api_football") == (
                "CONDITIONAL", "FULL", "FULL", "BASELINE", "MIGRATION",
            )  # fmt: skip
            assert _current(c, "api_football", "INTENT")[0] == "ENABLED"
            assert _current(c, "openfootball") == (
                "SUSPENDED", "NONE", "CONFIRMED_ONLY", "INTEGRITY", "MIGRATION",
            )  # fmt: skip
            restated = c.execute(
                """SELECT c.previous_decision_id::text, c.evidence->>'restates'
                   FROM football.provider_admission_current c
                   WHERE provider_code='openfootball' AND kind='TRUST'""",
            ).fetchone()
            legacy_id = next(
                str(k) for k, v in before.items() if v["provider_code"] == "openfootball"
            )
            assert restated == (legacy_id, legacy_id)
            narrow = c.execute(
                """SELECT state, canonical_level, model_input_level, cause
                   FROM football.provider_admission_current
                   WHERE provider_code='fotmob' AND scope_kind='SEASON'""",
            ).fetchone()
            assert narrow == ("RESTRICTED", "STAGING_ONLY", "NONE", "INTEGRITY")
            versions = c.execute(
                """SELECT p.code, p.control_seq = max(d.control_seq)
                   FROM football.providers p JOIN football.provider_admission_decisions d
                     ON d.provider_code = p.code GROUP BY p.code, p.control_seq""",
            ).fetchall()
            assert all(ok for _, ok in versions) and len(versions) == 3

            # The previous build's writes work for a baseline provider and its reads
            # still see OpenFootball suspended.
            world = _world(c)
            _previous_build_writes(c, "api_football", world)
            assert c.execute(LEGACY_CURRENT, ("openfootball",)).fetchone() is not None
            assert c.execute(LEGACY_CURRENT, ("api_football",)).fetchone() is None
            _write_refused(c, _snapshot, "openfootball")
            other = _world(c)
            snapshot = c.execute(
                "SELECT s.id FROM football.source_snapshots s JOIN football.providers p "
                "ON p.id = s.provider_id WHERE p.code='api_football' LIMIT 1"
            ).fetchone()
            assert snapshot is not None
            _write_refused(c, _history, "openfootball", other, UUID(str(snapshot[0])))
            # A provider the previous build registers now is new: snapshots only.
            fresh = _code()
            c.execute(
                "INSERT INTO football.providers (code, name, source_type) "
                "VALUES (%s, %s, 'http_api') ON CONFLICT (code) DO NOTHING",
                (fresh, fresh),
            )
            fresh_snapshot = _snapshot(c, fresh)
            _write_refused(c, _mapping, fresh, other, fresh_snapshot)
            c.commit()

        # Down is refused once governed decisions exist: roll forward.
        assert _goose(url, "down-to", PREVIOUS).returncode != 0


def test_down_reverses_an_empty_rollout() -> None:
    with isolated_database(VERSION) as url:
        result = _goose(url, "down-to", PREVIOUS)
        assert result.returncode == 0, result.stderr
        with psycopg.connect(url) as c:
            columns = c.execute(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema='football' "
                "AND table_name='provider_admission_decisions' AND column_name='kind'"
            ).fetchone()
            assert columns == (0,)
        assert _goose(url, "up-to", VERSION).returncode == 0
