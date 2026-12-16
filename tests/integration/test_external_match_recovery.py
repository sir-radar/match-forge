"""Self-healing recovery of external predictions with several fixtures or none (#1207).

Several candidates run the Duplicate Resolver for those fixtures only and are matched
again; what the evidence cannot join stays open with its cause and a retry time. A
missing fixture is admitted only from a provider observation the matcher itself pairs
with the prediction; everything else is diagnosed, never guessed.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import competition_redirects
from football.product import external_match_recovery as recovery
from football.product import fixture_matchday_duplicates as matchday
from football.product.external_prediction_recovery import settle_pending_predictions
from football.product.external_predictions import ImportedPrediction, import_predictions
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.resolution_external import external_case_evidence, external_detail
from psycopg import Connection
from psycopg.rows import dict_row

from tests.integration.test_competition_split_stage_admission import retain
from tests.integration.test_fixture_duplicate_reports import OWNER, _bridge, _served
from tests.integration.test_fixture_matchday_duplicates import (
    OTHER_LEAGUE,
    OTHER_SEASON,
    _file_under_another_competition,
    _pair,
)
from tests.integration.test_fixture_matchday_duplicates import (
    connection as seeded,  # noqa: F401 - pytest fixture
)
from tests.integration.test_fixture_same_event import (
    BODO,
    IPSWICH_A,
    LEAGUE,
    LUDOGORETS,
    MIN_CORROBORATING_KICKOFFS,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SPURS_A,
    _earlier_schedule,
    _fixture,
)

DAY = SATURDAY.date()


@pytest.fixture
def c(seeded: Connection[Any]) -> Iterator[Connection[Any]]:  # noqa: F811
    yield seeded


def _pick(c: Connection[Any], **changes: Any) -> UUID:
    values: dict[str, Any] = {
        "source_page": f"https://example.test/{uuid4()}", "prediction_date": DAY,
        "competition": "England Premier League", "home_team": "Tottenham",
        "away_team": "Ipswich", "market": "RESULT_1X2", "selection": "HOME_WIN",
    } | changes  # fmt: skip
    values["original_date_text"] = values["prediction_date"].isoformat()
    row = ImportedPrediction(**values)
    import_predictions(c, (row,), collected_at=SATURDAY - timedelta(hours=1))
    c.commit()
    found = c.execute(
        "SELECT prediction_id FROM football.external_predictions WHERE source_page=%s",
        (row.source_page,),
    ).fetchone()
    c.commit()
    assert found is not None
    return UUID(str(found[0]))


def _run(c: Connection[Any], root: Path = Path("."), **options: Any) -> dict[str, Any]:
    """Queued settlement, then recovery: what the settlement worker does."""
    settle_pending_predictions(c, datetime.now(UTC))
    return recovery.recover(c, root, **options)


def _case(c: Connection[Any], prediction: UUID) -> dict[str, Any]:
    with c.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            "SELECT * FROM football.external_match_recovery WHERE prediction_id=%s", (prediction,)
        ).fetchone()
    c.commit()
    assert row is not None
    return row


def _decision(c: Connection[Any], prediction: UUID) -> tuple[Any, ...]:
    row = c.execute(
        """SELECT classification,reason,fixture_id
           FROM football.external_prediction_context_current WHERE prediction_id=%s""",
        (prediction,),
    ).fetchone()
    c.commit()
    assert row is not None
    return tuple(row)


def _due(c: Connection[Any]) -> None:
    c.execute("UPDATE football.external_match_recovery SET next_attempt_at='-infinity'")
    c.commit()


def test_several_candidates_run_the_resolver_and_match(c: Connection[Any]) -> None:
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    first, second = _pick(c), _pick(c, market="OVER_UNDER_2_5", selection="OVER_2_5")
    settle_pending_predictions(c, datetime.now(UTC))
    assert _decision(c, first)[:2] == ("NEEDS_REVIEW", "MULTIPLE_CANDIDATES")

    kept = """SELECT (SELECT count(*) FROM football.product_fixtures WHERE fixture_id=%(f)s),
                     (SELECT count(*) FROM football.match_provider_mappings WHERE match_id=%(f)s),
                     (SELECT count(*) FROM football.product_provider_fixture_observations
                      WHERE canonical_fixture_id=%(f)s)"""
    dependents = c.execute(kept, {"f": copy}).fetchone()
    c.commit()
    result = recovery.recover(c, Path("."))
    # The copy is hidden behind the survivor, never deleted: its mappings and provider
    # observations stay with it.
    assert c.execute(kept, {"f": copy}).fetchone() == dependents
    # Both picks of one match share one repair.
    assert (result["cases"], result["repaired"], result["matched"]) == (1, 1, 2), result
    assert _served(c, final, copy) == {final}
    for prediction in (first, second):
        assert _decision(c, prediction)[0] == "CONTEXTUAL_MATCH"
        assert _decision(c, prediction)[2] == final
        assert _case(c, prediction)["state"] == "RESOLVED"

    history = c.execute("SELECT count(*) FROM football.external_prediction_context_matches")
    before = history.fetchone()
    for _ in range(2):
        assert _run(c)["cases"] == 0
    assert (
        c.execute("SELECT count(*) FROM football.external_prediction_context_matches").fetchone()
        == before
    )


def test_unproven_candidates_stay_open_with_cause_and_backoff_until_evidence_arrives(
    c: Connection[Any],
) -> None:
    final, copy = _pair(c)  # similar names only
    prediction = _pick(c)
    assert _run(c)["matched"] == 0
    case = _case(c, prediction)
    assert (case["category"], case["state"], case["cause"], case["attempts"]) == (
        "AMBIGUOUS", "WAITING", "DUPLICATE_AWAITING_EVIDENCE", 1
    )  # fmt: skip
    [cluster] = case["detail"]["clusters"]
    assert set(cluster["fixture_ids"]) == {str(final), str(copy)}
    assert cluster["blockers"] or cluster["refusal"]
    assert case["next_attempt_at"] > datetime.now(UTC) + timedelta(minutes=20)
    assert _served(c, final, copy) == {final, copy}
    assert _decision(c, prediction)[1] == "MULTIPLE_CANDIDATES"

    # Not due: nothing is assessed again. Due and unchanged: a longer wait, no new facts.
    assert _run(c)["cases"] == 0
    _due(c)
    assert _run(c)["cases"] == 1
    again = _case(c, prediction)
    assert again["attempts"] == 2
    assert again["next_attempt_at"] > datetime.now(UTC) + timedelta(minutes=50)
    # The Resolution Center shows the state without making an open review stale.
    detail = external_detail(c, f"external_prediction:{prediction}")
    c.commit()
    assert detail["recovery"]["cause"] == "DUPLICATE_AWAITING_EVIDENCE"
    assert "recovery" not in external_case_evidence(detail)

    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    c.commit()
    _due(c)
    assert _run(c)["matched"] == 1
    assert _decision(c, prediction)[2] == final


def test_a_split_the_owner_reversed_is_left_to_the_owner(c: Connection[Any]) -> None:
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    c.commit()
    assert matchday.resolve_matchday(c, DAY)["resolved"] == 1
    [submission] = _bridge(c, "duplicate_status", {"fixture_id": str(copy)})["items"]
    _bridge(c, "duplicate_reverse", {"submission_request_id": submission["request_id"],
                                     "reason": "Two matches", "request_id": str(uuid4())},
            OWNER)  # fmt: skip
    c.commit()
    prediction = _pick(c)
    assert _run(c)["matched"] == 0
    case = _case(c, prediction)
    assert (case["state"], case["cause"]) == ("NEEDS_REVIEW", "DUPLICATE_NEEDS_OWNER")
    assert _served(c, final, copy) == {final, copy}


def _split_competition(c: Connection[Any], root: str, copy: str, fixture: UUID) -> None:
    _file_under_another_competition(c, fixture, copy)
    c.execute(
        "UPDATE football.product_competitions SET name=%s,metadata_status='VERIFIED' "
        "WHERE competition_id=%s",
        (root, LEAGUE),
    )
    c.execute(
        "UPDATE football.product_competitions SET metadata_status='PROVISIONAL' "
        "WHERE competition_id=%s",
        (OTHER_LEAGUE,),
    )


def test_a_provider_copy_of_the_competition_is_joined_before_the_fixtures(
    c: Connection[Any],
) -> None:
    """As Soccerway's "LaLiga" beside "La Liga": one match, two competition identities and
    two kickoffs, which the duplicate rules keep apart until the competitions agree."""
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(hours=30), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    # An earlier match both identities list.
    _fixture(c, 3, BODO, LUDOGORETS, SATURDAY - timedelta(days=90), score=(1, 1),
             verified=True)  # fmt: skip
    shared = _fixture(c, 4, BODO, LUDOGORETS, SATURDAY - timedelta(days=90), score=None,
                      verified=False)  # fmt: skip
    _split_competition(c, "Premier League", "Premier League - Play Offs", copy)
    c.execute("UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
              (OTHER_LEAGUE, shared))  # fmt: skip
    c.execute("UPDATE football.matches SET competition_id=%s,season_id=%s WHERE id=%s",
              (OTHER_LEAGUE, OTHER_SEASON, shared))  # fmt: skip
    c.commit()
    result = matchday.resolve_fixtures(c, [final, copy])
    assert result["competition_redirects"] == 1, result
    assert c.execute(
        "SELECT competition_id,root_competition_id FROM football.competition_identity_redirects"
    ).fetchall() == [(OTHER_LEAGUE, LEAGUE)]
    blockers = {code for item in result["remaining"] for code in item["blockers"]}
    assert "DIFFERENT_COMPETITION_ROOTS" not in blockers
    c.commit()
    assert matchday.resolve_fixtures(c, [final, copy])["competition_redirects"] == 0


def test_proven_competition_copies_are_redirected_without_r08(c: Connection[Any]) -> None:
    """The nightly repair records a proven copy's redirect itself, once."""
    _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
             provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(hours=30), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _fixture(c, 3, BODO, LUDOGORETS, SATURDAY - timedelta(days=90), score=(1, 1),
             verified=True)  # fmt: skip
    shared = _fixture(c, 4, BODO, LUDOGORETS, SATURDAY - timedelta(days=90), score=None,
                      verified=False)  # fmt: skip
    _split_competition(c, "Premier League", "Premier League - Play Offs", copy)
    c.execute("UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
              (OTHER_LEAGUE, shared))  # fmt: skip
    c.execute("UPDATE football.matches SET competition_id=%s,season_id=%s WHERE id=%s",
              (OTHER_LEAGUE, OTHER_SEASON, shared))  # fmt: skip
    c.commit()
    first = competition_redirects.record_proven_copies(c)
    assert (first["recorded"], first["refused"]) == (1, []), first
    assert competition_redirects.record_proven_copies(c)["recorded"] == 0
    assert c.execute(
        "SELECT competition_id,root_competition_id FROM football.competition_identity_redirects"
    ).fetchall() == [(OTHER_LEAGUE, LEAGUE)]


def test_a_cup_is_never_joined_to_the_league_it_is_named_after(c: Connection[Any]) -> None:
    left = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True,
                    provider=PROVIDER_A)  # fmt: skip
    right = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(hours=48), score=None,
                     verified=False, provider=PROVIDER_B)  # fmt: skip
    _split_competition(c, "QSL League", "QSL Cup", right)
    c.commit()
    assert matchday.resolve_fixtures(c, [left, right])["competition_redirects"] == 0
    assert _served(c, left, right) == {left, right}


def test_an_interrupted_repair_is_counted_and_resumed(
    c: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, _ = _pair(c)
    prediction = _pick(c)

    def interrupted(*_args: Any, **_kwargs: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(matchday, "resolve_fixtures", interrupted)
        with pytest.raises(KeyboardInterrupt):
            _run(c)
    case = _case(c, prediction)
    assert (case["state"], case["attempts"]) == ("PENDING", 1)
    # The attempt is behind its backoff, so a crash cannot loop; the lock was released.
    assert _run(c) | {"due": 0} == {
        "status": "COMPLETED", "cases": 0, "repaired": 0, "matched": 0, "open": {}, "failed": 0,
        "due": 0,
    }  # fmt: skip
    _due(c)
    assert _run(c)["matched"] == 1
    assert _decision(c, prediction)[2] == final


def test_a_temporary_database_failure_keeps_the_case_and_the_run(
    c: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, _ = _pair(c)
    prediction = _pick(c)

    def busy(connection: Connection[Any], *_args: Any, **_kwargs: Any) -> None:
        connection.execute("DO $$ BEGIN RAISE lock_not_available; END $$")

    with monkeypatch.context() as patch:
        patch.setattr(matchday, "resolve_fixtures", busy)
        assert _run(c)["failed"] == 1
    case = _case(c, prediction)
    assert (case["state"], case["cause"]) == ("WAITING", "RECOVERY_DATABASE_REJECTED")
    assert case["detail"]["retryable"] is True
    _due(c)
    assert _run(c)["matched"] == 1
    assert _decision(c, prediction)[2] == final


def test_one_recovery_runs_at_a_time(c: Connection[Any]) -> None:
    with psycopg.connect(c.info.dsn, password=c.info.password) as other:
        other.execute("SELECT pg_advisory_lock(hashtext(%s))", (recovery._LOCK,))
        assert recovery.recover(c, Path("."))["status"] == "BUSY"
    assert recovery.recover(c, Path("."))["status"] == "COMPLETED"


# Missing fixtures ---------------------------------------------------------------

KICKOFF = datetime.combine(DAY, time(15), UTC)


@pytest.fixture
def held(c: Connection[Any], tmp_path: Path) -> OperationalProviderSync:
    """FotMob, whose retained but unadmitted observations the tests add."""
    c.commit()
    return OperationalProviderSync(c, tmp_path, provider_code="fotmob")


def _hold(
    sync: OperationalProviderSync, number: int, home: str, away: str, kickoff: datetime = KICKOFF
) -> None:
    retain(sync, number, "Division Profesional", "Round 4", kickoff,
           (number * 10, home), (number * 10 + 1, away))  # fmt: skip
    sync.connection.commit()


def _fixtures(c: Connection[Any]) -> int:
    row = c.execute("SELECT count(*) FROM football.product_fixtures").fetchone()
    c.commit()
    assert row is not None
    return int(row[0])


def test_a_held_observation_is_admitted_and_matched(
    c: Connection[Any], held: OperationalProviderSync, tmp_path: Path
) -> None:
    _hold(held, 700, "Test Aurora", "Test Oriente")
    prediction = _pick(c, competition="Paraguay Division Profesional", home_team="Test Aurora",
                       away_team="Test Oriente")  # fmt: skip
    result = _run(c, tmp_path)
    assert (result["cases"], result["repaired"], result["matched"]) == (1, 1, 1), (
        result, _case(c, prediction)
    )  # fmt: skip
    assert _decision(c, prediction)[0] == "CONTEXTUAL_MATCH"
    count = _fixtures(c)
    _due(c)
    assert _run(c, tmp_path)["cases"] == 0
    assert _fixtures(c) == count


@pytest.mark.parametrize(
    ("competition", "away", "kickoff"),
    [
        ("England Premier League", "Test Oriente", KICKOFF),  # another country's competition
        ("Paraguay Division Profesional", "Test Sol", KICKOFF),  # another opponent
        ("Paraguay Division Profesional", "Test Oriente", KICKOFF + timedelta(days=2)),
        ("Paraguay Division Profesional 2019/2020", "Test Oriente", KICKOFF),  # season
    ],
)
def test_an_observation_the_matcher_rejects_is_never_admitted(
    c: Connection[Any],
    held: OperationalProviderSync,
    tmp_path: Path,
    competition: str,
    away: str,
    kickoff: datetime,
) -> None:
    _hold(held, 700, "Test Aurora", "Test Oriente", kickoff)
    before = _fixtures(c)
    prediction = _pick(c, competition=competition, home_team="Test Aurora", away_team=away)
    result = _run(c, tmp_path)
    assert (result["cases"], result["repaired"], result["matched"]) == (1, 0, 0), result
    assert _fixtures(c) == before
    assert _case(c, prediction)["cause"] in {
        "DATE_NOT_ACQUIRED", "TEAM_NAME_UNKNOWN", "NOT_LISTED_BY_PROVIDERS"
    }  # fmt: skip


def test_missing_fixtures_are_told_apart_by_cause(
    c: Connection[Any], held: OperationalProviderSync, tmp_path: Path
) -> None:
    _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=4), score=None, verified=True)
    _hold(held, 701, "Test Sol", "Test Luna")
    before = _fixtures(c)
    causes = {
        # The source printed the wrong day: the same two clubs meet four days later.
        "SOURCE_DATE_MISMATCH": _pick(c),
        # No provider delivered anything for the day.
        "DATE_NOT_ACQUIRED": _pick(c, prediction_date=DAY + timedelta(days=60)),
        # The day was delivered; no provider or catalogue record knows the clubs.
        "TEAM_NAME_UNKNOWN": _pick(c, home_team="Nowhere United", away_team="Elsewhere Town"),
        # Both clubs are known and the day was delivered without their match.
        "NOT_LISTED_BY_PROVIDERS": _pick(c, home_team="Bodø/Glimt", away_team="Ludogorets"),
    }
    _run(c, tmp_path)
    assert {cause: _case(c, row)["cause"] for cause, row in causes.items()} == {
        cause: cause for cause in causes
    }
    [elsewhere] = _case(c, causes["SOURCE_DATE_MISMATCH"])["detail"]["fixtures"]
    assert date.fromisoformat(elsewhere["kickoff_at"][:10]) == DAY + timedelta(days=4)
    assert _fixtures(c) == before


def test_an_opponent_under_another_name_is_reported_not_admitted_twice(
    c: Connection[Any], held: OperationalProviderSync, tmp_path: Path
) -> None:
    """One exact club already plays that day: a held copy naming the opponent as the source
    does is the same match, so admitting it would create the duplicate recovery removes."""
    _fixture(c, 1, SPURS_A, IPSWICH_A, KICKOFF, score=None, verified=True)
    _hold(held, 702, "Tottenham", "Tractor Boys")
    before = _fixtures(c)
    prediction = _pick(c, competition="Premier League", away_team="Tractor Boys")
    _run(c, tmp_path)
    case = _case(c, prediction)
    assert (case["cause"], case["detail"]["unmatched_side"]) == ("TEAM_NAME_UNVERIFIED", "away")
    assert _fixtures(c) == before
    assert not c.execute("SELECT 1 FROM football.canonical_team_aliases WHERE active AND "
                         "normalized_name='tractor boys'").fetchone()  # fmt: skip


def test_a_lost_provider_permission_waits_and_its_return_retries_at_once(
    c: Connection[Any], held: OperationalProviderSync, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    _hold(held, 700, "Test Aurora", "Test Oriente")
    prediction = _pick(c, competition="Paraguay Division Profesional", home_team="Test Aurora",
                       away_team="Test Oriente")  # fmt: skip
    granted = recovery.provider_permission

    class Refused:
        def allows(self, _level: str) -> bool:
            return False

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "provider_permission", lambda *_args: Refused())
        _run(c, tmp_path)
    assert _case(c, prediction)["cause"] == "PROVIDER_ACCESS_UNAVAILABLE"
    assert recovery.provider_permission is granted
    # The permission is part of the case's facts, so its backoff does not apply.
    c.execute("UPDATE football.external_match_recovery SET last_attempt_at='-infinity'")
    c.commit()
    assert _run(c, tmp_path)["matched"] == 1


def test_an_accepted_mapping_is_never_tracked_or_changed(
    c: Connection[Any], tmp_path: Path
) -> None:
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    _, copy = _pair(c)
    prediction = _pick(c, provider_code="same_event_b", provider_fixture_id="2",
                       kickoff_at=SATURDAY + timedelta(hours=2),
                       home_team="Tottenham Hotspur FC", away_team="Ipswich Town")  # fmt: skip
    c.execute(
        "UPDATE football.product_fixtures SET identity_status='VERIFIED' WHERE fixture_id=%s",
        (copy,),
    )
    c.commit()
    rows = "SELECT prediction_id,fixture_id,match_status FROM football.external_predictions"
    before = c.execute(rows).fetchall()
    c.commit()
    _run(c, tmp_path)
    assert c.execute(rows).fetchall() == before
    state = c.execute(
        "SELECT state FROM football.external_match_recovery WHERE prediction_id=%s", (prediction,)
    ).fetchone()
    effective = c.execute(
        "SELECT effective_match_status FROM football.external_prediction_effective"
    ).fetchone()
    assert effective == ("MATCHED",) and state is None


def test_a_redirect_another_worker_recorded_first_is_contained(
    c: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R08 and recovery may prove the same competition copy at once. The unique active
    redirect refuses the second write; the cluster waits and nothing is half written."""
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(hours=30), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    _fixture(c, 3, BODO, LUDOGORETS, SATURDAY - timedelta(days=90), score=(1, 1),
             verified=True)  # fmt: skip
    shared = _fixture(c, 4, BODO, LUDOGORETS, SATURDAY - timedelta(days=90), score=None,
                      verified=False)  # fmt: skip
    _split_competition(c, "Premier League", "Premier League - Play Offs", copy)
    c.execute("UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
              (OTHER_LEAGUE, shared))  # fmt: skip
    c.execute("UPDATE football.matches SET competition_id=%s,season_id=%s WHERE id=%s",
              (OTHER_LEAGUE, OTHER_SEASON, shared))  # fmt: skip
    c.commit()
    plan = competition_redirects.provisional_canonical_candidates
    other = psycopg.connect(c.info.dsn, password=c.info.password)

    def racing(*args: Any) -> Any:
        planned = plan(*args)
        competition_redirects.record(other, planned)  # the other worker, just after planning
        return planned

    monkeypatch.setattr(competition_redirects, "provisional_canonical_candidates", racing)
    result = matchday.resolve_fixtures(c, [final, copy])
    assert result["competition_redirects"] == 0
    assert [item["class"] for item in result["failures"]], result
    assert c.execute(
        "SELECT count(*) FROM football.competition_identity_redirects WHERE reversed_at IS NULL"
    ).fetchone() == (1,)
    c.commit()
    other.close()
    monkeypatch.undo()
    # The next attempt sees the recorded redirect and assesses the fixtures as one.
    again = matchday.resolve_fixtures(c, [final, copy])
    assert not again["failures"], again
    blockers = {code for item in again["remaining"] for code in item["blockers"]}
    assert "DIFFERENT_COMPETITION_ROOTS" not in blockers


def test_auto_matches_single_awaiting_review_and_preserves_contradictions(
    c: Connection[Any], tmp_path: Path
) -> None:
    from football.product.external_match_investigation import auto_associate_single_recommendation

    # 1) Single eligible recommendation (DATE_OFFSET) -> auto-matched
    single_pick = _pick(
        c, prediction_date=DAY - timedelta(days=1), competition="England Premier League"
    )
    settle_pending_predictions(c, SATURDAY)
    c.commit()

    before = c.execute(
        "SELECT classification, reason FROM football.external_prediction_context_current "
        "WHERE prediction_id=%s",
        (single_pick,),
    ).fetchone()
    assert before is not None and before[0] == "NEEDS_REVIEW"

    # 2) Owner-reviewed prediction must remain protected
    owner_pick = _pick(
        c, prediction_date=DAY - timedelta(days=1), competition="England Premier League"
    )
    settle_pending_predictions(c, SATURDAY)
    c.commit()
    with c.transaction(), c.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT football.authorize_worker_publication()")
        cur.execute(
            """UPDATE football.external_prediction_context_matches
               SET basis='REVIEW', review_reason='owner check', reviewer='owner'
               WHERE prediction_id=%s""",
            (owner_pick,),
        )

    summary = recovery.recover_awaiting_fixture_reviews(
        c, tmp_path, skip_alias_refresh=True
    )
    assert summary["status"] == "COMPLETED"
    assert summary["auto_matched_single_recommendation"] >= 1
    assert summary["skipped_owner_protected"] >= 1

    after_single = c.execute(
        "SELECT classification, reason, fixture_id "
        "FROM football.external_prediction_context_current WHERE prediction_id=%s",
        (single_pick,),
    ).fetchone()
    assert after_single is not None
    assert after_single[0] == "CONTEXTUAL_MATCH"
    assert after_single[1] == "AUTO_MATCHED_SINGLE_RECOMMENDATION"
    assert after_single[2] is not None

    # Idempotent on repeat run
    again = recovery.recover_awaiting_fixture_reviews(c, tmp_path, skip_alias_refresh=True)
    assert again["auto_matched_single_recommendation"] == 0

    # Contradictory candidate is not force-matched
    assert auto_associate_single_recommendation(c, owner_pick)[0] is False
