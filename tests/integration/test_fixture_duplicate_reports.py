"""Owner Mark as Duplicate (V3 F10/F11) on a disposable database.

Selection across dates and split team identities, cluster expansion, kickoff proof,
the evidence gate, consolidation through governed resolution rows, prediction lineage
and the cleanup ledger, replay, concurrency, interruption, recreation, blocked
submissions and governed reversal all run against real tables through the Resolution
Center bridge.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_duplicate_reports as duplicates
from football.product.fixture_same_event import MIN_CORROBORATING_KICKOFFS, resolve_new_fixtures
from football.product.resolution_center import execute
from football.product.resolution_errors import ResolutionError
from psycopg import Connection

from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    IPSWICH_B,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SNAPSHOTS,
    SPURS_A,
    SPURS_B,
    _earlier_schedule,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database

OWNER = "owner:0123456789abcdef"


@pytest.fixture
def database() -> Iterator[str]:
    with isolated_database() as url:
        with psycopg.connect(url) as c:
            _seed(c)
        yield url


@pytest.fixture
def connection(database: str) -> Iterator[Connection[Any]]:
    with psycopg.connect(database) as c:
        yield c


def _bridge(c: Connection[Any], operation: str, body: dict[str, Any], actor: str = "") -> Any:
    request: dict[str, Any] = {"operation": operation, "view": "", "body": body}
    if actor:
        request["actor"] = actor
    # Each bridge request runs in its own transaction, as handle() gives it.
    c.commit()
    try:
        result = execute(c, None, None, request)
    except BaseException:
        c.rollback()
        raise
    c.commit()
    return result


def _served(c: Connection[Any], *fixtures: UUID) -> set[UUID]:
    return {
        row[0]
        for row in c.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures "
            "WHERE fixture_id=ANY(%s::uuid[])",
            (list(fixtures),),
        )
    }


def _round(c: Connection[Any], *fixtures: UUID, name: str = "Round 13") -> None:
    c.execute(
        "UPDATE football.product_fixtures SET round_name=%s WHERE fixture_id=ANY(%s::uuid[])",
        (name, list(fixtures)),
    )


def _cleanup(c: Connection[Any], fixture: UUID) -> list[tuple[str, str]]:
    return [
        (row[0], row[1])
        for row in c.execute(
            """SELECT disposition,rule FROM football.resolution_case_dispositions
               WHERE case_key=%s ORDER BY recorded_at""",
            (f"fixture_record:{fixture}",),
        )
    ]


def _observe(
    c: Connection[Any], fixture: UUID, provider: UUID, native: str, kickoff: datetime,
    status: str = "SCHEDULED", score: tuple[int, int] | None = None,
) -> None:  # fmt: skip
    code = "same_event_a" if provider == PROVIDER_A else "same_event_b"
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (semantic_sha256,
               provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
               source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,
               result_score_basis,observed_at,stale_after,last_fetched_at)
           VALUES (md5(%s::text)||md5(%s::text),%s,%s,'league',%s,%s,%s,%s,%s,%s,%s,
                   %s,%s,%s)""",
        (
            uuid4(), uuid4(), code, native, fixture, SNAPSHOTS[provider], kickoff, status,
            *(score or (None, None)), "REGULATION_90" if score else "UNKNOWN",
            SATURDAY, SATURDAY, SATURDAY,
        ),
    )  # fmt: skip


def _submit(c: Connection[Any], fixtures: list[UUID], **extra: Any) -> dict[str, Any]:
    request = {"fixture_ids": [str(f) for f in fixtures]}
    if "preferred_fixture_id" in extra:
        request["preferred_fixture_id"] = extra["preferred_fixture_id"]
    preview = _bridge(c, "duplicate_preview", request)
    body = {
        "fixture_ids": [str(f) for f in fixtures],
        "reason": "Same match listed twice",
        "evidence_version": preview["evidence_version"],
        "request_id": str(uuid4()),
        "confirm_same_occurrence": True,
        **extra,
    }
    return {"preview": preview, "body": body, "result": _bridge(c, "duplicate_submit", body, OWNER)}


def test_cross_date_split_copy_consolidates_keeps_predictions_and_reverses(
    connection: Connection[Any],
) -> None:
    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    # The provider's copy carries a wrong kickoff a day later and its own team IDs.
    copy = _fixture(c, 2, SPURS_B, IPSWICH_B, SATURDAY + timedelta(days=1), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    issued = forecast(c, copy, SATURDAY - timedelta(days=1))
    _round(c, final, copy)
    c.commit()
    assert _served(c, final, copy) == {final, copy}

    day = (SATURDAY + timedelta(days=1)).date().isoformat()
    found = _bridge(c, "duplicate_search", {"q": f"Team {SPURS_B.int}", "from": day, "to": day})[
        "items"
    ]
    assert [item["fixture_id"] for item in found] == [str(copy)]
    by_id = _bridge(c, "duplicate_search", {"q": str(final)})["items"]
    assert by_id[0]["served"] and by_id[0]["fixture_id"] == str(final)

    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_submit", {"fixture_ids": [str(final), str(copy)]})
    submitted = _submit(c, [final, copy])
    preview, result = submitted["preview"], submitted["result"]
    assert preview["status"] == "QUALIFIED" and preview["blockers"] == []
    assert {"DIFFERENT_KICKOFFS", "SPLIT_TEAM_IDENTITY"} <= set(preview["warnings"])
    assert preview["recommended_survivor_id"] == str(final)
    assert result["status"] == "CONSOLIDATED", result
    assert result["hidden_fixture_ids"] == [str(copy)]
    assert result["verification"] == {"status": "VERIFIED", "failures": []}
    assert result["preserved"]["forecasts"] == 1
    assert result["alias_candidates"] == []
    assert [entry["status"] for entry in result["cleanup"]] == ["TERMINAL_REJECTED"]
    # A published forecast refers to the copy, so cleanup keeps the record.
    assert result["cleanup"][0]["retention"] == "RETAINED_EVIDENCE"
    c.commit()
    assert _cleanup(c, copy) == [("TERMINAL_REJECTED", "CONSOLIDATED_DUPLICATE_V1")]

    assert _served(c, final, copy) == {final}
    lineage = c.execute(
        "SELECT forecast_id FROM football.product_prematch_forecasts WHERE fixture_id=%s",
        (final,),
    ).fetchall()
    assert issued in {row[0] for row in lineage}
    # The owner proved the reschedule, so accepted external predictions follow it too.
    assert c.execute("SELECT football.external_fixture_representative(%s)", (copy,)).fetchone() == (
        final,
    )
    aliases = c.execute(
        "SELECT team_id FROM football.product_team_aliases WHERE provider_code='owner_review'"
    ).fetchall()
    assert {row[0] for row in aliases} == {SPURS_A, IPSWICH_A}

    # A replay returns the recorded outcome; reusing the request ID differently is refused.
    replay = _bridge(c, "duplicate_submit", submitted["body"], OWNER)
    assert replay["replayed"] and replay["survivor_id"] == str(final)
    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_submit", {**submitted["body"], "reason": "changed"}, OWNER)
    again = _bridge(c, "duplicate_preview", {"fixture_ids": [str(final), str(copy)]})
    assert again["status"] == "ALREADY_RESOLVED"

    status = _bridge(c, "duplicate_status", {"fixture_id": str(copy)})["items"]
    assert status[0]["status"] == "CONSOLIDATED"
    assert status[0]["fixtures"][str(copy)]["served"] is False

    reversal = {
        "submission_request_id": submitted["body"]["request_id"],
        "reason": "Owner corrected the decision",
        "request_id": str(uuid4()),
    }
    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_reverse", reversal)
    undone = _bridge(c, "duplicate_reverse", reversal, OWNER)
    assert undone["status"] == "REVERSED" and undone["removed_aliases"] == 2
    assert undone["reopened_cleanup"] == [str(copy)]
    assert undone["verification"] == {"status": "VERIFIED", "failures": []}
    c.commit()
    assert _served(c, final, copy) == {final, copy}
    assert _cleanup(c, copy)[-1] == ("REOPENED", "NEW_EVIDENCE_REOPEN_V1")
    assert not c.execute(
        "SELECT 1 FROM football.product_fixture_successors WHERE member_fixture_id=%s", (copy,)
    ).fetchone()
    assert not c.execute(
        "SELECT 1 FROM football.product_team_aliases WHERE provider_code='owner_review'"
    ).fetchone()
    assert _bridge(c, "duplicate_status", {"fixture_id": str(copy)})["items"][1]["status"] == (
        "REVERSED"
    )
    with pytest.raises(ValueError, match="already reversed"):
        _bridge(c, "duplicate_reverse", {**reversal, "request_id": str(uuid4())}, OWNER)


def test_triplicate_consolidates_into_the_final_copy(connection: Connection[Any]) -> None:
    c = connection
    kickoff = SATURDAY
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, kickoff, score=(1, 1), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copies = [
        _fixture(
            c,
            n,
            SPURS_A,
            IPSWICH_A,
            kickoff + timedelta(hours=n),
            score=None,
            verified=False,
            provider=PROVIDER_B,
        )  # fmt: skip
        for n in (2, 3)
    ]
    _round(c, final, *copies)
    c.commit()
    result = _submit(c, [copies[1], final, copies[0]])["result"]
    assert result["status"] == "CONSOLIDATED", result
    assert result["survivor_id"] == str(final)
    assert sorted(result["hidden_fixture_ids"]) == sorted(str(f) for f in copies)
    c.commit()
    assert _served(c, final, *copies) == {final}


def test_unsafe_selections_are_blocked_recorded_and_change_nothing(
    connection: Connection[Any],
) -> None:
    c = connection
    first = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    conflicting = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=2), score=(0, 1),
                           verified=True, provider=PROVIDER_B)  # fmt: skip
    reverse_leg = _fixture(c, 3, IPSWICH_A, SPURS_A, SATURDAY + timedelta(days=3), score=None,
                           verified=True)  # fmt: skip
    next_season = _fixture(c, 4, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=200),
                           score=None, verified=True)  # fmt: skip
    scheduled = _fixture(c, 5, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=1), score=None,
                         verified=False, provider=PROVIDER_B)  # fmt: skip
    c.commit()

    def blockers(*fixtures: UUID, preferred: UUID | None = None) -> list[str]:
        body: dict[str, Any] = {"fixture_ids": [str(f) for f in fixtures]}
        if preferred:
            body["preferred_fixture_id"] = str(preferred)
        preview = _bridge(c, "duplicate_preview", body)
        assert preview["status"] == "BLOCKED"
        return list(preview["blockers"])

    assert "SCORE_CONFLICT" in blockers(first, conflicting)
    assert "REVERSED_PAIRING_IS_ANOTHER_MEETING" in blockers(first, reverse_leg)
    assert "KICKOFFS_MORE_THAN_150_DAYS_APART" in blockers(first, next_season)
    # The copy has the verified teams, so it may survive, but not without the final.
    held = blockers(first, scheduled, preferred=scheduled)
    assert "SURVIVOR_LACKS_FINAL_RESULT" in held and "SURVIVOR_NOT_VERIFIED" not in held
    # A day apart with nothing else in common is not one occurrence; nor is a round
    # name that can repeat an orientation. Only a numbered round ties them.
    assert "OCCURRENCE_UNPROVEN" in blockers(first, scheduled)
    _round(c, first, scheduled, name="Regular Season")
    c.commit()
    assert "OCCURRENCE_UNPROVEN" in blockers(first, scheduled)
    _round(c, first, scheduled, name="Regular Season - 14")
    c.commit()
    preview = _bridge(c, "duplicate_preview", {"fixture_ids": [str(first), str(scheduled)]})
    assert preview["status"] == "QUALIFIED", preview
    assert preview["kickoff_proof"] == ["SAME_ROUND"]

    outcome = _submit(c, [first, conflicting])["result"]
    assert outcome["status"] == "BLOCKED" and "SCORE_CONFLICT" in outcome["blockers"]
    c.commit()
    assert _served(c, first, conflicting) == {first, conflicting}
    recorded = c.execute(
        "SELECT action FROM football.resolution_review_events WHERE case_key=%s",
        (duplicates.case_key([first, conflicting]),),
    ).fetchall()
    assert recorded == [("REQUEST_EVIDENCE",)]

    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_preview", {"fixture_ids": [str(first)]})
    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_preview", {"fixture_ids": [str(first), str(uuid4())]})


def test_a_stale_preview_is_refused(connection: Connection[Any]) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    c.commit()
    preview = _bridge(c, "duplicate_preview", {"fixture_ids": [str(final), str(copy)]})
    c.execute(
        "UPDATE football.product_fixtures SET status='LIVE',home_score=1,away_score=0 "
        "WHERE fixture_id=%s",
        (copy,),
    )
    c.commit()
    body = {
        "fixture_ids": [str(final), str(copy)],
        "reason": "Same match",
        "evidence_version": preview["evidence_version"],
        "request_id": str(uuid4()),
        "confirm_same_occurrence": True,
    }
    with pytest.raises(ValueError, match="preview again"):
        _bridge(c, "duplicate_submit", body, OWNER)
    c.rollback()
    assert _served(c, final, copy) == {final, copy}


def test_uncorroborated_split_names_are_review_candidates_not_aliases(
    connection: Connection[Any],
) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    # Same slot and round: one occurrence, though the split teams are uncorroborated.
    copy = _fixture(c, 2, SPURS_B, IPSWICH_B, SATURDAY, score=None, verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    _round(c, final, copy)
    c.commit()
    result = _submit(c, [final, copy])["result"]
    assert result["status"] == "CONSOLIDATED", result
    assert result["aliases"] == []
    assert {entry["side"] for entry in result["alias_candidates"]} == {"home", "away"}
    c.commit()
    assert not c.execute("SELECT 1 FROM football.product_team_aliases").fetchone()


def test_the_backend_completes_a_partial_selection(connection: Connection[Any]) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    later = SATURDAY + timedelta(days=1)
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, later, score=None, verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    twin = _fixture(c, 3, SPURS_A, IPSWICH_A, later, score=None, verified=False)
    _round(c, final, copy, twin)
    c.commit()
    # Two of three copies selected: the third shares the second's teams and kickoff.
    submitted = _submit(c, [final, copy])
    preview, result = submitted["preview"], submitted["result"]
    assert preview["added_fixtures"] == [
        {"fixture_id": str(twin), "reason": "SAME_TEAMS_AND_KICKOFF"}
    ]
    assert result["status"] == "CONSOLIDATED", result
    assert sorted(result["hidden_fixture_ids"]) == sorted([str(copy), str(twin)])
    c.commit()
    assert _served(c, final, copy, twin) == {final}


def test_a_long_reschedule_needs_and_accepts_proof_that_the_match_moved(
    connection: Connection[Any],
) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(3, 1), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    moved = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=90), score=None,
                     verified=False, provider=PROVIDER_B)  # fmt: skip
    c.commit()
    body = {"fixture_ids": [str(final), str(moved)]}
    assert _bridge(c, "duplicate_preview", body)["blockers"] == ["KICKOFF_DIFFERENCE_UNPROVEN"]
    # The copy's own provider listed it at the played kickoff before moving it.
    _observe(c, moved, PROVIDER_B, "2", SATURDAY)
    c.commit()
    preview = _bridge(c, "duplicate_preview", body)
    assert preview["status"] == "QUALIFIED", preview
    assert preview["kickoff_proof"] == ["PROVIDER_MOVED_THE_MATCH"]
    assert _submit(c, [final, moved])["result"]["status"] == "CONSOLIDATED"


def test_concurrent_submissions_consolidate_once(
    database: str, connection: Connection[Any]
) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(hours=2), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _round(c, final, copy)
    c.commit()
    preview = _bridge(c, "duplicate_preview", {"fixture_ids": [str(final), str(copy)]})
    barrier = threading.Barrier(2)
    outcomes: list[Any] = []

    def run() -> None:
        with psycopg.connect(database) as own:
            body = {
                "fixture_ids": [str(final), str(copy)],
                "reason": "Same match",
                "evidence_version": preview["evidence_version"],
                "request_id": str(uuid4()),
                "confirm_same_occurrence": True,
            }
            barrier.wait()
            try:
                outcomes.append(_bridge(own, "duplicate_submit", body, OWNER)["status"])
            except ValueError as error:
                outcomes.append(str(error))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("CONSOLIDATED") == 1, outcomes
    assert any("preview again" in str(item) for item in outcomes), outcomes
    c.commit()
    assert _served(c, final, copy) == {final}
    assert c.execute(
        """SELECT count(DISTINCT resolution_version) FROM football.fixture_identity_resolutions
           WHERE active AND resolution_version LIKE 'OwnerFixtureDuplicateV1:%%'"""
    ).fetchone() == (1,)


def test_an_interrupted_consolidation_changes_nothing(
    connection: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(hours=2), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _round(c, final, copy)
    c.commit()
    monkeypatch.setattr(
        duplicates, "verify", lambda *_: {"status": "FAILED", "failures": ["INTERRUPTED"]}
    )
    with pytest.raises(ValueError, match="did not verify"):
        _submit(c, [final, copy])
    c.rollback()
    assert _served(c, final, copy) == {final, copy}
    for table, column in (
        ("fixture_identity_resolutions", "resolution_version LIKE 'OwnerFixtureDuplicateV1:%%'"),
        ("resolution_case_dispositions", "true"),
        ("resolution_review_events", "case_key LIKE 'fixture_duplicate:%%'"),
        ("product_team_aliases", "true"),
    ):
        assert c.execute(f"SELECT count(*) FROM football.{table} WHERE {column}").fetchone() == (
            0,
        ), table


def test_sync_and_resolvers_cannot_recreate_a_consolidated_duplicate(
    connection: Connection[Any],
) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=1), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _round(c, final, copy)
    c.commit()
    assert _submit(c, [final, copy])["result"]["status"] == "CONSOLIDATED"
    c.commit()
    # The copy's provider keeps updating it, and the automatic resolvers run again.
    _observe(c, copy, PROVIDER_B, "2", SATURDAY + timedelta(days=1), "FINISHED", (2, 0))
    c.execute(
        """UPDATE football.product_fixtures SET status='FINISHED',home_score=2,away_score=0,
                  result_score_basis='REGULATION_90' WHERE fixture_id=%s""",
        (copy,),
    )
    with c.transaction():
        resolve_new_fixtures(c, [copy, final])
    c.commit()
    assert _served(c, final, copy) == {final}
    version = c.execute(
        """SELECT resolution_version FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND active""",
        (copy,),
    ).fetchone()
    assert version is not None and version[0].startswith("OwnerFixtureDuplicateV1:")
    again = _bridge(c, "duplicate_preview", {"fixture_ids": [str(final), str(copy)]})
    assert again["status"] == "ALREADY_RESOLVED"


def test_reversal_restores_a_carried_final(connection: Connection[Any]) -> None:
    c = connection
    verified = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True,
                        provider=PROVIDER_A)  # fmt: skip
    played = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 1), verified=False,
                      provider=PROVIDER_B)  # fmt: skip
    _observe(c, played, PROVIDER_B, "2", SATURDAY, "FINISHED", (1, 1))
    c.commit()
    submitted = _submit(c, [verified, played], preferred_fixture_id=str(verified))
    result = submitted["result"]
    assert result["status"] == "CONSOLIDATED", result
    assert [item["applied"] for item in result["finals"]] == [True]
    c.commit()
    row = c.execute(
        "SELECT status,home_score FROM football.product_fixtures WHERE fixture_id=%s",
        (verified,),
    ).fetchone()
    assert row == ("FINISHED", 1)
    undone = _bridge(
        c,
        "duplicate_reverse",
        {"submission_request_id": submitted["body"]["request_id"], "reason": "Wrong merge",
         "request_id": str(uuid4())},
        OWNER,
    )  # fmt: skip
    assert undone["restored_result"] == ["SCHEDULED", None, None, "UNKNOWN"]
    c.commit()
    assert _served(c, verified, played) == {verified, played}
    assert c.execute(
        "SELECT status,home_score FROM football.product_fixtures WHERE fixture_id=%s",
        (verified,),
    ).fetchone() == ("SCHEDULED", None)


def test_a_reschedule_beyond_150_days_needs_the_provider_own_move(
    connection: Connection[Any],
) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(0, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    moved = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=200), score=None,
                     verified=False, provider=PROVIDER_B)  # fmt: skip
    _round(c, final, moved)
    c.commit()
    body = {"fixture_ids": [str(final), str(moved)]}
    # A shared round is not enough across that span.
    assert _bridge(c, "duplicate_preview", body)["blockers"] == [
        "KICKOFFS_MORE_THAN_150_DAYS_APART"
    ]
    _observe(c, moved, PROVIDER_B, "2", SATURDAY)
    c.commit()
    preview = _bridge(c, "duplicate_preview", body)
    assert preview["status"] == "QUALIFIED", preview
    assert "PROVIDER_MOVED_THE_MATCH" in preview["kickoff_proof"]
    result = _submit(c, [final, moved])["result"]
    assert result["status"] == "CONSOLIDATED", result
    assert result["cleanup"][0]["retention"] in {
        "DELETION_ELIGIBLE", "RETAINED_EVIDENCE", "RETAINED_UNVERIFIED_REFERENCES"
    }  # fmt: skip
    c.commit()
    retained = duplicates.retention(c, moved)
    # Its provider observation and mapping stay; nothing published refers to it.
    assert "product_provider_fixture_observations.canonical_fixture_id" in retained["mutable"]
    assert "match_provider_mappings.match_id" in retained["mutable"]
    assert retained["evidence"] == []
