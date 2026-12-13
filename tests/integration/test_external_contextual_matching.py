"""Real-database contextual association, settlement, review and preservation."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from football.product.external_fixture_reconciliation import (
    apply_batch,
    dispositions,
    inventory,
    open_cases,
    pending_work,
    plan,
    verify_preservation,
)
from football.product.external_prediction_association import (
    accepted_fixture_agrees,
    refresh_contextual_association,
    review_contextual_association,
)
from football.product.external_prediction_recovery import (
    backfill_contextual_associations,
    expand_context_pending_days,
    settle_pending_predictions,
)
from football.product.external_predictions import ImportedPrediction, import_predictions
from football.product.fixture_schedule import record_fixture_mapping_decision
from football.product.resolution_cases import case_page
from psycopg.errors import RaiseException
from psycopg.rows import dict_row

from tests.integration.test_live_context import (
    AWAY,
    COMPETITION,
    FIXTURE,
    HOME,
    KICKOFF,
    PROVIDER,
    SEASON,
    SNAPSHOT,
    _seed_fixture,
)
from tests.integration.test_team_identity_correction import isolated_database

TWIN = UUID(int=8190)
REVIEWER = "owner:" + "a" * 16
PROTECTED = (
    "product_fixtures",
    "match_provider_mappings",
    "fixture_identity_resolutions",
    "product_team_aliases",
    "product_teams",
    "product_forecasts",
    "product_match_history_decisions",
    "external_prediction_bindings",
)


@pytest.fixture
def database():
    with isolated_database() as url:
        with psycopg.connect(url) as c:
            _seed_fixture(c)
            c.execute(
                "UPDATE football.product_fixtures SET identity_status='VERIFIED' "
                "WHERE fixture_id=%s",
                (FIXTURE,),
            )
        yield url


def pick(**changes) -> ImportedPrediction:
    values = {
        "source_page": "https://example.test/contextual",
        "prediction_date": KICKOFF.date(),
        "original_date_text": KICKOFF.strftime("%d %b %Y"),
        "competition": "Test League",
        "home_team": "Home",
        "away_team": "Away",
        "market": "RESULT_1X2",
        "selection": "HOME_WIN",
    }
    values.update(changes)
    return ImportedPrediction(**values)


def imported(url: str, row: ImportedPrediction, collected_at: datetime) -> UUID:
    with psycopg.connect(url) as c:
        import_predictions(c, (row,), collected_at=collected_at)
        return c.execute(
            "SELECT prediction_id FROM football.external_predictions WHERE home_team_text=%s "
            "AND prediction_date=%s AND collected_at=%s",
            (row.home_team, row.prediction_date, collected_at),
        ).fetchone()[0]


def settle(url: str) -> int:
    with psycopg.connect(url) as c:
        return settle_pending_predictions(c, datetime.now(UTC))


def finish(url: str, home: int, away: int) -> None:
    with psycopg.connect(url) as c:
        c.execute(
            "UPDATE football.product_fixtures SET status='FINISHED',home_score=%s,away_score=%s,"
            "result_score_basis='REGULATION_90' WHERE fixture_id=%s",
            (home, away, FIXTURE),
        )


def decisions(url: str, prediction: UUID) -> list[dict]:
    with psycopg.connect(url, row_factory=dict_row) as c:
        return c.execute(
            "SELECT * FROM football.external_prediction_context_matches WHERE prediction_id=%s "
            "ORDER BY decided_at,context_match_id",
            (prediction,),
        ).fetchall()


def results(url: str, prediction: UUID) -> list[dict]:
    with psycopg.connect(url, row_factory=dict_row) as c:
        return c.execute(
            "SELECT settlement_state,evidence FROM football.external_prediction_result_revisions "
            "WHERE prediction_id=%s ORDER BY revision_sequence",
            (prediction,),
        ).fetchall()


def protected(url: str) -> dict[str, str]:
    with psycopg.connect(url) as c:
        return {
            table: c.execute(
                f"SELECT md5(coalesce(string_agg(t::text,'|' ORDER BY t::text),'')) "  # noqa: S608
                f"FROM football.{table} t"
            ).fetchone()[0]
            for table in PROTECTED
        }


def add_twin(
    url: str, *, identity: str, kickoff: datetime = KICKOFF, fixture_id: UUID = TWIN
) -> None:
    with psycopg.connect(url) as c:
        c.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s,%s,%s)",
            (fixture_id, COMPETITION, SEASON),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
            away_team_id,kickoff_at,status,forecast_availability,updated_at,identity_status)
            VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp(),%s)""",
            (fixture_id, COMPETITION, HOME, AWAY, kickoff, identity),
        )


def test_reschedule_replays_the_original_pick_with_snapshot_provenance(database):
    observed = datetime.now(UTC) - timedelta(days=30)
    previous, kickoff = observed + timedelta(days=1), observed + timedelta(days=21)
    current_snapshot = UUID(int=8192)
    candidate = pick(
        prediction_date=previous.date(), original_date_text=previous.strftime("%d %b %Y")
    )
    prediction = imported(database, candidate, observed)
    settle(database)
    assert decisions(database, prediction)[-1]["classification"] == "UNMATCHED"

    with psycopg.connect(database) as c:
        before = inventory(c, [prediction])
        c.execute(
            "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
            (kickoff, FIXTURE),
        )
        c.execute(
            "UPDATE football.source_snapshots SET acquired_at=%s WHERE id=%s", (observed, SNAPSHOT)
        )
        c.execute(
            """INSERT INTO football.source_snapshots
               (id,provider_id,source_identity,source_revision,acquired_at,manifest_path,
                manifest_sha256,status)
               VALUES (%s,%s,'external-reschedule','v2',%s,'tests/reschedule.json',%s,
                       'validated')""",
            (current_snapshot, PROVIDER, kickoff, "a" * 64),
        )
        for snapshot, date, time, checksum in (
            (SNAPSHOT, previous, observed, "a" * 64),
            (current_snapshot, kickoff, kickoff, "b" * 64),
        ):
            c.execute(
                """INSERT INTO football.product_provider_fixture_observations
                   (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
                    canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,
                    provider_home_team_id,provider_away_team_id,observed_at,stale_after,last_fetched_at)
                   VALUES (%s,'live_context_test','moved','league',%s,%s,%s,
                           'SCHEDULED','home','away',%s,%s,%s)""",
                (checksum, FIXTURE, snapshot, date, time, time, time),
            )
        assert plan(c, [prediction])["cases"][0]["reason"] == "RESCHEDULED_KICKOFF"
        record_fixture_mapping_decision(
            c,
            "live_context_test",
            "moved",
            kickoff,
            current_snapshot,
            FIXTURE,
            "AUTO_ACCEPTED",
            "VERIFIED_TEST_FIXTURE",
            {},
        )
        assert plan(c, [prediction])["cases"][0]["reason"] == "UNIQUE_RESCHEDULED"
        c.execute(
            "UPDATE football.product_provider_fixture_observations "
            "SET provider_away_team_id='other' WHERE source_snapshot_id=%s",
            (current_snapshot,),
        )
        assert plan(c, [prediction])["cases"][0]["reason"] == "RESCHEDULED_KICKOFF"
        c.execute(
            "UPDATE football.product_provider_fixture_observations "
            "SET provider_away_team_id='away' WHERE source_snapshot_id=%s",
            (current_snapshot,),
        )
    with psycopg.connect(database) as c:
        assert c.execute(
            "SELECT 1 FROM football.external_context_pending_days WHERE kickoff_day=%s",
            (previous.date(),),
        ).fetchone() == (1,)
    finish(database, 2, 1)
    with psycopg.connect(database) as c:
        apply_batch(c, datetime.now(UTC), plan(c, [prediction]))
        verify_preservation(c, before)
        after = inventory(c, [prediction])
        assert dispositions(before, after, open_cases(c, datetime.now(UTC)))[0]["disposition"] == (
            "MOVED"
        )

    decision = decisions(database, prediction)[-1]
    proof = decision["evidence"]["candidates"][0]["schedule_change"]
    assert decision["evidence"]["source"]["prediction_date"] == previous.date().isoformat()
    assert (proof["previous_snapshot_id"], proof["current_snapshot_id"]) == (
        str(SNAPSHOT),
        str(current_snapshot),
    )
    assert results(database, prediction)[-1]["evidence"]["evaluation"] == "RETROSPECTIVE"


def test_moved_native_legacy_fixture_does_not_block_current_pick(database):
    """A closed binding and its retained observations can outlive the old schedule row."""
    original = KICKOFF + timedelta(days=1)
    add_twin(database, identity="PROVISIONAL", kickoff=original)
    current_snapshot = UUID(int=8192)
    observed = datetime.now(UTC) - timedelta(days=2)
    current = observed + timedelta(days=1)
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.source_snapshots SET acquired_at=%s WHERE id=%s", (observed, SNAPSHOT)
        )
        c.execute(
            """INSERT INTO football.source_snapshots
               (id,provider_id,source_identity,source_revision,acquired_at,manifest_path,
                manifest_sha256,status)
               VALUES (%s,%s,'rebound-native','v2',%s,'tests/reschedule.json',%s,
                       'validated')""",
            (current_snapshot, PROVIDER, current, "a" * 64),
        )
        for fixture, snapshot, kickoff, seen, valid_to, checksum in (
            (TWIN, SNAPSHOT, original, observed, current, "a" * 64),
            (FIXTURE, current_snapshot, KICKOFF, current, None, "b" * 64),
        ):
            c.execute(
                """INSERT INTO football.match_provider_mappings
                   (match_id,provider_id,provider_match_id,first_seen_at,last_seen_at,
                    valid_from,valid_to,mapping_method,mapping_confidence,source_snapshot_id)
                   VALUES (%s,%s,'rebound',%s,%s,%s,%s,'manual',1,%s)""",
                (fixture, PROVIDER, seen, seen, seen, valid_to, snapshot),
            )
            c.execute(
                """INSERT INTO football.product_provider_fixture_observations
                   (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
                    canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,
                    provider_home_team_id,provider_away_team_id,observed_at,stale_after,last_fetched_at)
                   VALUES (%s,'live_context_test','rebound','league',%s,%s,%s,
                           'SCHEDULED','home','away',%s,%s,%s)""",
                (checksum, fixture, snapshot, kickoff, seen, seen, seen),
            )
        assert c.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures ORDER BY fixture_id"
        ).fetchall() == [(FIXTURE,)]

    prediction = imported(database, pick(), datetime.now(UTC))
    settle(database)
    assert decisions(database, prediction)[-1]["reason"] == "MULTIPLE_CANDIDATES"

    with psycopg.connect(database) as c:
        record_fixture_mapping_decision(
            c,
            "live_context_test",
            "rebound",
            current,
            current_snapshot,
            FIXTURE,
            "AUTO_ACCEPTED",
            "VERIFIED_TEST_FIXTURE",
            {},
        )
    with psycopg.connect(database) as c:
        before = inventory(c, [prediction])
        c.execute(
            "UPDATE football.product_provider_fixture_observations "
            "SET provider_away_team_id='other' WHERE canonical_fixture_id=%s",
            (TWIN,),
        )
        assert plan(c, [prediction])["cases"][0]["reason"] == "MULTIPLE_CANDIDATES"
        c.execute(
            "UPDATE football.product_provider_fixture_observations "
            "SET provider_away_team_id='away' WHERE canonical_fixture_id=%s",
            (TWIN,),
        )
        preview = plan(c, [prediction])
        assert preview["cases"][0]["target"] == str(FIXTURE)
        assert apply_batch(c, datetime.now(UTC), preview)["duplicate_resolutions"] == 0
        verify_preservation(c, before)
        assert not plan(c, [prediction])["cases"][0]["action_required"]

    _, decision = decisions(database, prediction)
    assert (decision["reason"], decision["fixture_id"], decision["candidate_fixture_ids"]) == (
        "UNIQUE_SAME_DAY",
        FIXTURE,
        [FIXTURE],
    )


def test_contextual_match_settles_without_native_id_or_internal_forecast(database):
    before = protected(database)
    # Captured now, before the seeded 2030 kickoff; future captures are never served.
    prediction = imported(database, pick(), datetime.now(UTC))
    finish(database, 2, 1)
    assert settle(database) == 1
    [decision] = decisions(database, prediction)
    assert (decision["classification"], decision["reason"], decision["fixture_id"]) == (
        "CONTEXTUAL_MATCH",
        "UNIQUE_SAME_DAY",
        FIXTURE,
    )
    assert decision["basis"] == "POLICY"
    [result] = results(database, prediction)
    assert result["settlement_state"] == "WON"
    assert result["evidence"]["fixture_association"] == "CONTEXTUAL_MATCH"
    assert result["evidence"]["association_basis"] == "CONTEXTUAL_POLICY"
    assert result["evidence"]["evaluation"] == "PROSPECTIVE"
    with psycopg.connect(database) as c:
        assert c.execute(
            "SELECT effective_match_status,effective_fixture_id FROM "
            "football.external_prediction_effective WHERE prediction_id=%s",
            (prediction,),
        ).fetchone() == ("CONTEXTUAL", FIXTURE)
        assert c.execute("SELECT count(*) FROM football.product_forecasts").fetchone() == (0,)
    after = protected(database)
    # The fixture row itself changed only because the test finished the match.
    assert {k: v for k, v in after.items() if k != "product_fixtures"} == {
        k: v for k, v in before.items() if k != "product_fixtures"
    }
    with psycopg.connect(database) as c:
        c.execute("SELECT football.enqueue_external_prediction_refresh(%s)", (prediction,))
    assert settle(database) == 0
    assert len(decisions(database, prediction)) == 1
    assert_go_context(database, "TestExternalContextualAssociationDatabase")


def assert_go_context(database: str, test_name: str) -> None:
    served = subprocess.run(
        ["go", "test", "./internal/app", "-run", f"^{test_name}$", "-count=1"],
        cwd="go/api",
        env={**os.environ, "TEST_DATABASE_URL": database},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert served.returncode == 0, served.stdout + served.stderr


def test_capture_after_kickoff_is_retrospective_and_unverified_correction_is_held(database):
    prediction = imported(database, pick(), KICKOFF + timedelta(hours=1))
    finish(database, 0, 1)
    settle(database)
    finish(database, 3, 1)
    settle(database)
    states = results(database, prediction)
    assert [r["settlement_state"] for r in states] == ["LOST"]
    assert {r["evidence"]["evaluation"] for r in states} == {"RETROSPECTIVE"}


def test_new_twin_fixture_keeps_accepted_settlement_visible(database):
    prediction = imported(database, pick(), datetime.now(UTC))
    finish(database, 2, 1)
    assert settle(database) == 1
    original = results(database, prediction)
    assert [row["settlement_state"] for row in original] == ["WON"]
    resolved = UUID(int=8189)
    add_twin(database, identity="VERIFIED", fixture_id=resolved)
    with psycopg.connect(database) as c:
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'Verified duplicate','{}',%s,
                       'test-duplicate',clock_timestamp())""",
            (FIXTURE, resolved, FIXTURE, COMPETITION, "b" * 64),
        )
    add_twin(database, identity="VERIFIED")
    assert settle(database) == 0
    history = decisions(database, prediction)
    assert [d["classification"] for d in history] == ["CONTEXTUAL_MATCH", "NEEDS_REVIEW"]
    assert history[1]["reason"] == "MULTIPLE_CANDIDATES"
    assert history[1]["previous_context_match_id"] == history[0]["context_match_id"]
    assert set(history[1]["candidate_fixture_ids"]) == {FIXTURE, TWIN, resolved}
    assert results(database, prediction) == original
    assert_go_context(database, "TestExternalDisputedContextResultDatabase")
    with psycopg.connect(database) as c:
        [case] = case_page(c, "external", {"status": "NEEDS_REVIEW"})["items"]
        assert case["candidates"] == 2


def test_provisional_copy_at_the_same_kickoff_keeps_the_verified_record(database):
    add_twin(database, identity="PROVISIONAL")
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))
    settle(database)
    [decision] = decisions(database, prediction)
    assert (decision["reason"], decision["fixture_id"]) == ("UNIQUE_VERIFIED_TWIN", FIXTURE)


def test_reviewed_equivalent_copies_count_as_one_provisional_fixture(database):
    add_twin(database, identity="PROVISIONAL")
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.product_fixtures SET identity_status='PROVISIONAL' "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        )
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'Reviewed equivalence','{}',%s,
                       'reviewed-fixture:test',clock_timestamp())""",
            (FIXTURE, TWIN, FIXTURE, COMPETITION, "b" * 64),
        )
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))
    settle(database)
    [decision] = decisions(database, prediction)
    assert (decision["reason"], decision["fixture_id"]) == ("UNIQUE_SAME_DAY", FIXTURE)


def scoped_alias(url: str, competition: UUID | None) -> None:
    with psycopg.connect(url) as c:
        if competition is not None and competition != COMPETITION:
            c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
        c.execute(
            """INSERT INTO football.canonical_team_aliases (team_id,alias_name,normalized_name,
                   alias_kind,competition_id,confidence,provenance,recorded_by)
               VALUES (%s,'Hometown','hometown','HISTORICAL_NAME',%s,'CONFIRMED','test','test')""",
            (HOME, competition),
        )


@pytest.mark.parametrize(
    ("competition", "reason"),
    [
        (COMPETITION, "UNIQUE_SAME_DAY"),
        (UUID(int=8191), "OPPONENT_UNCONFIRMED"),  # verified for another competition
        (None, "OPPONENT_UNCONFIRMED"),  # no scope recorded: kept, never applied
    ],
)
def test_team_alias_applies_only_in_the_competition_it_was_verified_for(
    database, competition, reason
):
    scoped_alias(database, competition)
    prediction = imported(database, pick(home_team="Hometown"), KICKOFF - timedelta(hours=5))
    settle(database)
    [decision] = decisions(database, prediction)
    assert decision["reason"] == reason
    assert decision["fixture_id"] == (FIXTURE if reason == "UNIQUE_SAME_DAY" else None)
    if decision["fixture_id"]:
        (candidate,) = decision["evidence"]["candidates"]
        assert candidate["home_alias_provenance"].startswith("COMPETITION:")


@pytest.mark.parametrize("legacy_version", ["V1", "V2"])
def test_identity_only_resolution_wakes_legacy_prediction_without_candidates(
    database, legacy_version
):
    assert_identity_resolution_wakes_prediction(database, legacy_version)


def assert_identity_resolution_wakes_prediction(database, legacy_version, *, finalized_held=True):
    """A finalized pick keeps its settlement; only a legacy decision is also held as is."""
    finish(database, 2, 1)
    captured = KICKOFF - timedelta(hours=5)
    finalized = imported(
        database,
        pick(source_page="https://example.test/contextual-finalized"),
        captured - timedelta(seconds=1),
    )
    assert settle(database) == 1
    final_results = results(database, finalized)
    add_twin(database, identity="VERIFIED")
    affected = imported(database, pick(), captured)
    distant_day = KICKOFF.date() + timedelta(days=10)
    distant = imported(
        database,
        pick(
            source_page="https://example.test/contextual-distant",
            prediction_date=distant_day,
            original_date_text=distant_day.strftime("%d %b %Y"),
        ),
        captured,
    )
    assert len({affected, distant, finalized}) == 3
    with psycopg.connect(database) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        for prediction in (affected, distant, finalized):
            c.execute(
                """INSERT INTO football.external_prediction_context_matches (
                    prediction_id,policy_version,basis,classification,reason,
                    candidate_fixture_ids,evidence,evidence_sha256,previous_context_match_id)
                   VALUES (%s,%s,'POLICY','UNMATCHED','NO_CORRESPONDING_FIXTURE',
                           '{}','{}',%s,
                           (SELECT context_match_id
                            FROM football.external_prediction_context_current
                            WHERE prediction_id=%s))""",
                (
                    prediction,
                    f"EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_{legacy_version}",
                    "a" * 64,
                    prediction,
                ),
            )
        expand_context_pending_days(c)
        # The older worker already evaluated these predictions; only new identity
        # evidence should wake them from the completed generation.
        c.execute(
            """UPDATE football.external_prediction_refresh_work
               SET completed_generation=generation,completed_at=clock_timestamp()"""
        )
    with psycopg.connect(database) as c:
        c.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'Verified duplicate','{}',%s,
                       'test-duplicate',clock_timestamp())""",
            (FIXTURE, TWIN, FIXTURE, COMPETITION, "b" * 64),
        )

    assert settle(database) == 1
    assert [d["classification"] for d in decisions(database, affected)] == [
        "UNMATCHED",
        "CONTEXTUAL_MATCH",
    ]
    assert [r["settlement_state"] for r in results(database, affected)] == ["WON"]
    assert len(decisions(database, distant)) == 1
    assert results(database, distant) == []
    assert len(decisions(database, finalized)) == (2 if finalized_held else 3)
    assert results(database, finalized) == final_results
    assert settle(database) == 0


def test_owner_review_is_durable_and_retry_reapplies_policy(database):
    add_twin(database, identity="VERIFIED", kickoff=KICKOFF + timedelta(hours=2))
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))
    finish(database, 1, 1)
    settle(database)
    assert decisions(database, prediction)[-1]["classification"] == "NEEDS_REVIEW"
    with psycopg.connect(database, row_factory=dict_row) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        with pytest.raises(ValueError, match="retained candidate"):
            review_contextual_association(
                c, prediction, UUID(int=1), reason="not a candidate", reviewer=REVIEWER
            )
        assert review_contextual_association(
            c, prediction, FIXTURE, reason="kickoff confirmed on source page", reviewer=REVIEWER
        )
    settle(database)
    latest = decisions(database, prediction)[-1]
    assert (latest["basis"], latest["fixture_id"]) == ("REVIEW", FIXTURE)
    settled = results(database, prediction)
    [*_, result] = settled
    assert result["settlement_state"] == "LOST"
    assert result["evidence"]["association_basis"] == "CONTEXTUAL_REVIEW"
    # The review was recorded before this fixture's kickoff, so it stays prospective.
    assert result["evidence"]["evaluation"] == "PROSPECTIVE"
    with psycopg.connect(database, row_factory=dict_row) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        assert not refresh_contextual_association(c, prediction)
        assert review_contextual_association(
            c, prediction, None, reason="wrong fixture", reviewer=REVIEWER
        )
    assert settle(database) == 0
    rejected = decisions(database, prediction)[-1]
    assert (rejected["basis"], rejected["classification"], rejected["reason"]) == (
        "REVIEW",
        "UNMATCHED",
        "REVIEWED_REJECTION",
    )
    assert results(database, prediction) == settled
    with psycopg.connect(database, row_factory=dict_row) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        assert refresh_contextual_association(c, prediction, retry=True)
    assert decisions(database, prediction)[-1]["basis"] == "POLICY"


@pytest.mark.parametrize(
    ("classification", "reason", "fixture"),
    [
        ("UNMATCHED", "NO_CORRESPONDING_FIXTURE", None),
        ("CONTEXTUAL_MATCH", "UNIQUE_SAME_DAY", FIXTURE),
    ],
)
def test_verified_binding_is_never_replaced(database, classification, reason, fixture):
    with psycopg.connect(database) as c:
        c.execute(
            """INSERT INTO football.external_predictions
            (prediction_id,revision_sha256,source_code,source_page,prediction_date,
             original_date_text,collected_at,fixture_id,competition_text,home_team_text,
             away_team_text,market,selection,match_status)
            VALUES(%s,%s,'manual_import','x',%s,'x',%s,%s,'Test League','Home','Away',
             'RESULT_1X2','HOME_WIN','MATCHED')""",
            (UUID(int=8191), "c" * 64, KICKOFF.date(), KICKOFF - timedelta(days=1), FIXTURE),
        )
    with psycopg.connect(database, row_factory=dict_row) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        assert not refresh_contextual_association(c, UUID(int=8191))
    assert decisions(database, UUID(int=8191)) == []

    # A stale diagnostic can precede a verified binding in production. Retain
    # its history while keeping it off the current resolution list.
    prediction = UUID(int=8191)
    with psycopg.connect(database) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        c.execute(
            """INSERT INTO football.external_prediction_context_matches
            (prediction_id,policy_version,basis,classification,reason,fixture_id,
             candidate_fixture_ids,evidence,evidence_sha256)
            VALUES(%s,'V','POLICY',%s,%s,%s,'{}','{}',%s)""",
            (prediction, classification, reason, fixture, "d" * 64),
        )
    with psycopg.connect(database) as c:
        assert case_page(c, "external", {"status": classification})["total"] == 0
        c.execute("SELECT football.enqueue_external_prediction_refresh(%s)", (prediction,))
        _, queued = pending_work(c, KICKOFF, [])
        assert [row["prediction_id"] for row in queued] == [str(prediction)]
    assert decisions(database, prediction)[0]["classification"] == classification


def test_contextual_match_cannot_name_a_quarantined_fixture(database):
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))
    with psycopg.connect(database) as c:
        c.execute("UPDATE football.product_fixtures SET identity_status='QUARANTINED'")
        c.execute("SELECT football.authorize_worker_publication()")
        with pytest.raises(RaiseException, match="unquarantined representative"):
            c.execute(
                """INSERT INTO football.external_prediction_context_matches
                (prediction_id,policy_version,basis,classification,reason,fixture_id,
                 candidate_fixture_ids,evidence,evidence_sha256)
                VALUES(%s,'V','POLICY','CONTEXTUAL_MATCH','X',%s,'{}','{}',%s)""",
                (prediction, FIXTURE, "d" * 64),
            )


def test_decisions_are_append_only(database):
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))
    settle(database)
    with psycopg.connect(database) as c, pytest.raises(psycopg.Error):
        c.execute("UPDATE football.external_prediction_context_matches SET reason='X'")
    assert len(decisions(database, prediction)) == 1


def test_concurrent_runs_publish_one_decision_chain(database):
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))

    def run(_: int) -> dict:
        with psycopg.connect(database) as c:
            return backfill_contextual_associations(c, datetime.now(UTC), limit=10)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(run, range(3)))
    assert len(decisions(database, prediction)) == 1
    with psycopg.connect(database) as c:
        again = backfill_contextual_associations(c, datetime.now(UTC), limit=10)
    assert (again["processed"], again["remaining"]) == (0, 0)


def test_unmatched_prediction_records_its_reason(database):
    prediction = imported(
        database,
        pick(home_team="Nobody", away_team="Elsewhere", prediction_date=date(2030, 1, 1)),
        KICKOFF - timedelta(hours=5),
    )
    settle(database)
    [decision] = decisions(database, prediction)
    assert (decision["classification"], decision["reason"]) == (
        "UNMATCHED",
        "NO_CORRESPONDING_FIXTURE",
    )
    assert results(database, prediction)[-1]["evidence"]["fixture_association"] == (
        "FIXTURE_IDENTITY"
    )


def test_resolution_center_reviews_external_association(database, tmp_path):
    from pathlib import Path

    from football.product.resolution_center import execute

    add_twin(database, identity="VERIFIED", kickoff=KICKOFF + timedelta(hours=2))
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))
    settle(database)
    before = protected(database)
    key = f"external_prediction:{prediction}"
    repo = Path(__file__).resolve().parents[2]
    with psycopg.connect(database) as c:
        page = execute(
            c,
            repo,
            tmp_path,
            {"operation": "read", "view": "external", "query": {"status": "NEEDS_REVIEW"}},
        )
        c.rollback()
        assert [item["case_key"] for item in page["items"]] == [key]
        request = {
            "case_key": key,
            "action": "APPROVE",
            "reason": "source page lists the earlier kickoff",
            "candidate": {"fixture_id": str(FIXTURE)},
        }
        preview = execute(c, repo, tmp_path, {"operation": "preview", "request": request})
        c.rollback()
        assert preview["allowed"] and preview["qualification"]["canonical_identity"] == "UNCHANGED"
        blocked = execute(
            c,
            repo,
            tmp_path,
            {
                "operation": "preview",
                "request": {**request, "candidate": {"fixture_id": str(UUID(int=5))}},
            },
        )
        c.rollback()
        assert not blocked["allowed"]
        applied = execute(
            c,
            repo,
            tmp_path,
            {
                "operation": "apply",
                "actor": REVIEWER,
                "request": {
                    **request,
                    "approved": True,
                    "request_id": "00000000-0000-4000-8000-000000000001",
                    "evidence_version": preview["evidence_version"],
                },
            },
        )
        c.commit()
    assert applied["case_key"] == key
    latest = decisions(database, prediction)[-1]
    assert (latest["basis"], latest["fixture_id"], latest["reviewer"]) == (
        "REVIEW",
        FIXTURE,
        REVIEWER,
    )
    assert protected(database) == before


def refresh_generation(url: str, prediction: UUID) -> int:
    with psycopg.connect(url) as c:
        row = c.execute(
            "SELECT generation FROM football.external_prediction_refresh_work "
            "WHERE prediction_id=%s",
            (prediction,),
        ).fetchone()
        return row[0] if row else 0


def test_catalogue_statements_that_change_nothing_do_not_requeue(database):
    prediction = imported(
        database, pick(home_team="Nobody", away_team="Nowhere"), KICKOFF - timedelta(hours=5)
    )
    before = refresh_generation(database, prediction)
    with psycopg.connect(database) as c:
        # The operational upsert of an existing alias inserts no row.
        c.execute(
            "INSERT INTO football.product_team_aliases (provider_code,provider_team_id,"
            "normalized_name,team_id) VALUES ('api_football','1','home',%s) "
            "ON CONFLICT (provider_code,provider_team_id) DO UPDATE "
            "SET normalized_name=EXCLUDED.normalized_name",
            (HOME,),
        )
        c.execute(
            "INSERT INTO football.product_team_aliases (provider_code,provider_team_id,"
            "normalized_name,team_id) VALUES ('api_football','2','away',%s) "
            "ON CONFLICT DO NOTHING",
            (AWAY,),
        )
        c.execute(
            "UPDATE football.product_competitions SET updated_at=clock_timestamp() "
            "WHERE competition_id=%s",
            (COMPETITION,),
        )
    assert refresh_generation(database, prediction) == before
    with psycopg.connect(database) as c:
        # A genuinely new trusted spelling still reopens the dates the team plays.
        c.execute(
            "INSERT INTO football.product_team_aliases (provider_code,provider_team_id,"
            "normalized_name,team_id) VALUES ('fotmob','9','home side',%s)",
            (HOME,),
        )
    assert refresh_generation(database, prediction) > before


def test_identical_fixture_rewrite_does_not_requeue_its_predictions(database):
    """API-Football's upsert reassigns unchanged columns when a snapshot is replayed."""
    prediction = imported(database, pick(), KICKOFF - timedelta(hours=5))
    finish(database, 2, 1)
    settle(database)
    with psycopg.connect(database) as c:
        assert c.execute(
            "SELECT effective_fixture_id FROM football.external_prediction_effective "
            "WHERE prediction_id=%s",
            (prediction,),
        ).fetchone() == (FIXTURE,)
    before = refresh_generation(database, prediction)
    with psycopg.connect(database) as c:
        for _ in range(3):
            c.execute(
                "UPDATE football.product_fixtures SET status=status,home_score=home_score,"
                "away_score=away_score,result_score_basis=result_score_basis,"
                "identity_status=identity_status,kickoff_at=kickoff_at,updated_at=updated_at "
                "WHERE fixture_id=%s",
                (FIXTURE,),
            )
    assert refresh_generation(database, prediction) == before
    # A real score correction still reaches the prediction's settlement.
    finish(database, 2, 2)
    assert refresh_generation(database, prediction) > before


@pytest.mark.parametrize(
    (
        "source_name",
        "canonical_name",
        "country",
        "home",
        "away",
        "canonical_home",
        "canonical_away",
    ),
    [
        (
            "Premier League Cup",
            "Premier League Cup",
            "England",
            "Nottingham Forest..",
            "Newcastle United..",
            "Nottingham Forest U21",
            "Newcastle United U21",
        ),
        (
            "International CONCACAF Nations League",
            "CONCACAF Nations League",
            "World",
            "French Guiana",
            "Saint Vincent",
            "French Guyana",
            "St. Vincent / Grenadines",
        ),
    ],
)
def test_v4_backfill_recovers_legacy_picks_in_bounded_batches(
    database, source_name, canonical_name, country, home, away, canonical_home, canonical_away
):
    kickoff = datetime(2026, 10, 17, 19, tzinfo=UTC)
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.product_competitions SET name=%s,country=%s,competition_type='CUP'",
            (canonical_name, country),
        )
        c.execute(
            "UPDATE football.product_teams SET name=%s WHERE team_id=%s", (canonical_home, HOME)
        )
        c.execute(
            "UPDATE football.product_teams SET name=%s WHERE team_id=%s", (canonical_away, AWAY)
        )
        c.execute("UPDATE football.product_fixtures SET kickoff_at=%s", (kickoff,))

    predictions = [
        imported(
            database,
            pick(
                source_page=f"https://example.test/contextual/{index}",
                prediction_date=kickoff.date(),
                original_date_text=kickoff.strftime("%d %b %Y"),
                competition=source_name,
                home_team=home,
                away_team=away,
            ),
            kickoff - timedelta(hours=index + 1),
        )
        for index in range(2)
    ]
    with psycopg.connect(database) as c:
        c.execute("SELECT football.authorize_worker_publication()")
        for prediction in predictions:
            c.execute(
                """INSERT INTO football.external_prediction_context_matches (
                   prediction_id,policy_version,basis,classification,reason,
                   candidate_fixture_ids,evidence,evidence_sha256)
                   VALUES (%s,'EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V3','POLICY',
                           'UNMATCHED','NO_CORRESPONDING_FIXTURE','{}','{}',%s)""",
                (prediction, "a" * 64),
            )
    finish(database, 2, 1)
    before = protected(database)
    for remaining in (1, 0, 0):
        with psycopg.connect(database) as c:
            batch = backfill_contextual_associations(c, datetime.now(UTC), limit=1)
        assert batch["remaining"] == remaining
    assert batch["processed"] == 0
    for prediction in predictions:
        old, new = decisions(database, prediction)
        assert (new["classification"], new["fixture_id"]) == ("CONTEXTUAL_MATCH", FIXTURE)
        assert new["previous_context_match_id"] == old["context_match_id"]
        assert new["evidence"]["historical_recovery"] is True
        [settlement] = results(database, prediction)
        assert settlement["settlement_state"] == "WON"
        assert settlement["evidence"]["evaluation"] == "RETROSPECTIVE"
    settle(database)
    assert all(len(decisions(database, prediction)) == 2 for prediction in predictions)
    assert protected(database) == before


def test_new_fixture_arrival_rechecks_a_completed_unmatched_pick(database):
    day = KICKOFF.date() + timedelta(days=10)
    prediction = imported(
        database,
        pick(prediction_date=day, original_date_text=day.strftime("%d %b %Y")),
        KICKOFF - timedelta(hours=1),
    )
    settle(database)
    assert decisions(database, prediction)[-1]["classification"] == "UNMATCHED"
    add_twin(database, identity="VERIFIED", kickoff=KICKOFF + timedelta(days=10))
    settle(database)
    assert decisions(database, prediction)[-1]["fixture_id"] == TWIN


def test_source_kickoff_selects_the_verified_fixture_over_wrong_time_candidate(database):
    add_twin(database, identity="VERIFIED", kickoff=KICKOFF + timedelta(hours=2))
    prediction = imported(database, pick(kickoff_at=KICKOFF), datetime.now(UTC))
    settle(database)
    [decision] = decisions(database, prediction)
    assert decision["fixture_id"] == FIXTURE
    assert decision["reason"] == "UNIQUE_EXACT_KICKOFF"
    assert set(decision["candidate_fixture_ids"]) == {FIXTURE, TWIN}


def test_pending_replay_applies_duplicate_once_and_preserves_the_original_pick(database):
    add_twin(database, identity="VERIFIED")
    prediction = imported(database, pick(), datetime.now(UTC))
    settle(database)
    [before_decision] = decisions(database, prediction)
    assert before_decision["classification"] == "NEEDS_REVIEW"
    with psycopg.connect(database) as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cohort = open_cases(db, datetime.now(UTC))
        assert cohort == [prediction]
        before = inventory(db, cohort)
        preview = plan(db, cohort)
        assert len(preview["duplicates"]) == 1
        assert preview["duplicates"][0]["classification"] == "AUTO_ELIGIBLE"

    def replay(_: int) -> int:
        with psycopg.connect(database) as db:
            return int(apply_batch(db, datetime.now(UTC), preview)["duplicate_resolutions"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(replay, range(2))) == [0, 1]

    with psycopg.connect(database) as db:
        assert open_cases(db, datetime.now(UTC)) == []
        verify_preservation(db, before)
    first, last = decisions(database, prediction)
    assert last["previous_context_match_id"] == first["context_match_id"]
    assert last["fixture_id"] == FIXTURE


def test_pending_work_reads_unsettled_generations_through_the_effective_view(database):
    prediction = imported(database, pick(), datetime.now(UTC))
    with psycopg.connect(database) as db:
        _, queued = pending_work(db, datetime.now(UTC), [prediction])
        assert [row["prediction_id"] for row in queued] == [str(prediction)]
    settle(database)
    with psycopg.connect(database) as db:
        assert pending_work(db, datetime.now(UTC), [prediction])[1] == []


def test_cross_kickoff_duplicate_cannot_redirect_an_accepted_prediction(database):
    prediction = imported(database, pick(), datetime.now(UTC))
    finish(database, 2, 1)
    assert settle(database) == 1
    original = results(database, prediction)
    # Another day: same-day copies are one match (ProductFixtureSameDayV1, 20261206120003).
    add_twin(database, identity="VERIFIED", kickoff=KICKOFF + timedelta(days=1))
    with psycopg.connect(database) as db:
        # The twin carries the same final, so hiding the fixture strands no result
        # (20261206120002); only the kickoff differs.
        db.execute(
            "UPDATE football.product_fixtures SET status='FINISHED',home_score=2,away_score=1,"
            "result_score_basis='REGULATION_90' WHERE fixture_id=%s",
            (TWIN,),
        )
        db.execute("SELECT football.authorize_worker_publication()")
        db.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,created_at)
               VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'Legacy stale schedule','{}',%s,
                       'RealFixtureIdentityV1',clock_timestamp())""",
            (TWIN, FIXTURE, TWIN, COMPETITION, "a" * 64),
        )
        assert db.execute(
            "SELECT football.external_fixture_representative(%s)", (FIXTURE,)
        ).fetchone() == (None,)
        with db.cursor(row_factory=dict_row) as cursor:
            assert accepted_fixture_agrees(cursor, prediction, FIXTURE)
            assert not accepted_fixture_agrees(cursor, prediction, TWIN)
        assert db.execute(
            "SELECT effective_fixture_id FROM football.external_prediction_effective "
            "WHERE prediction_id=%s",
            (prediction,),
        ).fetchone() == (FIXTURE,)
    assert settle(database) == 0
    assert results(database, prediction) == original


def test_competition_identity_correction_wakes_the_completed_external_case(database):
    copy = UUID(int=8200)
    with psycopg.connect(database) as db:
        db.execute(
            "UPDATE football.product_competitions SET metadata_status='VERIFIED',country='England' "
            "WHERE competition_id=%s",
            (COMPETITION,),
        )
        db.execute("INSERT INTO football.competitions (id) VALUES(%s)", (copy,))
        db.execute(
            """INSERT INTO football.product_competitions (
                   competition_id,name,country,continent,competition_type,season_label,
                   availability_status,source_roles,updated_at)
               VALUES (%s,'Earlier Competition','Portugal','Europe','CUP','2030',
                       'NOT_ENOUGH_HISTORY','{}',clock_timestamp())""",
            (copy,),
        )
        db.execute(
            "UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
            (copy, FIXTURE),
        )
    prediction = imported(database, pick(competition="England Test League"), datetime.now(UTC))
    settle(database)
    [held] = decisions(database, prediction)
    assert held["classification"] == "NEEDS_REVIEW"
    with psycopg.connect(database) as db:
        db.execute("SELECT football.authorize_worker_publication()")
        db.execute(
            """SELECT football.record_competition_redirect(%s,%s,
                      'crosswalk_successor_v1','{}',repeat('a',64))""",
            (copy, COMPETITION),
        )
    settle(database)
    old, new = decisions(database, prediction)
    assert new["previous_context_match_id"] == old["context_match_id"]
    assert new["classification"] == "CONTEXTUAL_MATCH"
    assert new["fixture_id"] == FIXTURE
