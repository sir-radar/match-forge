"""A result first seen by the dated fixture request must reach qualified history."""

import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from football.product.api_football import ApiResponse
from football.product.sync import ProductSync

from tests.integration.provider_control import fixture_attributions

DATABASE_URL = os.environ["DATABASE_URL"]


@pytest.fixture
def database() -> Iterator[str]:
    from tests.integration.test_team_identity_correction import isolated_database

    with isolated_database() as url:
        yield url


def _row(league: int, offset: int, status: str, home: int | None, away: int | None) -> dict:
    return {
        "fixture": {
            "id": league + 10 + offset,
            "date": f"2026-11-0{offset + 1}T15:00:00+00:00",
            "status": {"short": status},
            "venue": {},
        },
        "league": {"id": league, "name": f"Lane {league}", "country": "England", "season": 2026},
        "teams": {
            "home": {"id": league + 2, "name": f"Home {league}"},
            "away": {"id": league + 3, "name": f"Away {league}"},
        },
        "goals": {"home": home, "away": away},
    }


class _Client:
    def __init__(self, rows: tuple[dict, ...], fetched_at: datetime) -> None:
        self.rows, self.fetched_at = rows, fetched_at

    def fixtures_for_date(self, _requested: date) -> ApiResponse:
        raw = json.dumps({"response": list(self.rows), "at": self.fetched_at.isoformat()}).encode()
        return ApiResponse("/fixtures", self.fetched_at, raw, self.rows, None)


def _history(connection: psycopg.Connection[Any], league: int) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT m.provider_match_id,h.home_goals,h.away_goals,h.source_provider_code,
                  (SELECT count(*) FROM football.product_match_history_decisions d
                   WHERE d.fixture_id=h.fixture_id)
           FROM football.product_team_match_history h
           JOIN football.match_provider_mappings m ON m.match_id=h.fixture_id
           WHERE m.provider_match_id::bigint BETWEEN %s AND %s ORDER BY 1""",
        (league + 10, league + 19),
    ).fetchall()


def test_dated_fixture_request_qualifies_finished_regulation_results(
    database: str, tmp_path: Path
) -> None:
    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    rows = (
        _row(league, 0, "FT", 2, 1),
        _row(league, 1, "NS", None, None),
        _row(league, 2, "AET", 1, 1),
        _row(league, 3, "AWD", 3, 0),
    )
    for offset, row in enumerate(rows):
        row["fixture"]["date"] = f"2026-11-01T{15 + offset}:00:00+00:00"
    with psycopg.connect(database) as connection:
        sync = ProductSync(
            connection,
            cast(Any, _Client(rows, datetime(2026, 11, 5, tzinfo=UTC))),
            tmp_path,
            tmp_path / "unused",
        )
        stored, leagues = sync._store_requested_fixtures(date(2026, 11, 1))
        connection.commit()
        assert stored == 4 and leagues == [(league, 2026)]
        # Only the regulation-time result is model-eligible played history. The
        # extra-time and awarded rows stay canonical fixtures without a history row.
        assert _history(connection, league) == [(str(league + 10), 2, 1, "api_football", 1)]

        # Replaying the same source rows converges.
        sync._store_requested_fixtures(date(2026, 11, 1))
        assert _history(connection, league) == [(str(league + 10), 2, 1, "api_football", 1)]


def test_dated_fixture_listing_cannot_withdraw_a_qualified_final(
    database: str, tmp_path: Path
) -> None:
    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    day = date(2026, 11, 1)
    result_at = datetime(2026, 11, 2, tzinfo=UTC)
    result = _row(league, 0, "FT", 2, 1)
    stale_listing = _row(league, 0, "NS", None, None)
    with psycopg.connect(database) as connection:
        client = _Client((result,), result_at)
        sync = ProductSync(connection, cast(Any, client), tmp_path, tmp_path / "unused")
        assert sync._store_requested_fixtures(day) == (1, [(league, 2026)])
        fixture = sync._mapped_match_id("api_football", str(league + 10))
        assert fixture is not None
        client.rows = (stale_listing,)
        client.fetched_at = result_at + timedelta(hours=5)
        assert sync._store_requested_fixtures(day) == (1, [(league, 2026)])
        assert connection.execute(
            """SELECT status,home_score,away_score,result_score_basis
               FROM football.product_fixtures WHERE fixture_id=%s""",
            (fixture,),
        ).fetchone() == ("FINISHED", 2, 1, "REGULATION_90")
        assert _history(connection, league) == [(str(league + 10), 2, 1, "api_football", 1)]


def test_dated_fixture_request_matches_the_league_history_request(
    database: str, tmp_path: Path
) -> None:
    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    finished = _row(league, 0, "FT", 0, 3)
    fetched_at = datetime(2026, 11, 5, tzinfo=UTC)
    with psycopg.connect(database) as connection:
        sync = ProductSync(
            connection, cast(Any, _Client((finished,), fetched_at)), tmp_path, tmp_path / "unused"
        )
        with connection.transaction(force_rollback=True):
            snapshot = sync._record_response(
                f"history-{league}-2026",
                ApiResponse("/fixtures", fetched_at, b'{"response":["h"]}', (finished,), None),
            )
            sync._store_history((finished,), snapshot, fetched_at)
            expected = [row[:4] for row in _history(connection, league)]
        assert expected == [(str(league + 10), 0, 3, "api_football")]
        sync._store_requested_fixtures(date(2026, 11, 1))
        assert [row[:4] for row in _history(connection, league)] == expected


def test_same_provider_score_correction_reaches_history_without_rewriting_the_past(
    database: str, tmp_path: Path
) -> None:
    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    with psycopg.connect(database) as connection:
        first = ProductSync(
            connection,
            cast(Any, _Client((_row(league, 0, "FT", 1, 0),), datetime(2026, 11, 2, tzinfo=UTC))),
            tmp_path,
            tmp_path / "unused",
        )
        first._store_requested_fixtures(date(2026, 11, 1))
        connection.commit()
        before = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        corrected = ProductSync(
            connection,
            cast(Any, _Client((_row(league, 0, "FT", 1, 1),), datetime(2026, 11, 3, tzinfo=UTC))),
            tmp_path,
            tmp_path / "unused",
        )
        corrected._store_requested_fixtures(date(2026, 11, 1))
        connection.commit()
        assert _history(connection, league) == [(str(league + 10), 1, 1, "api_football", 2)]
        decisions = connection.execute(
            """SELECT d.home_goals,d.away_goals,d.decided_at<=%s
               FROM football.product_match_history_decisions d
               JOIN football.match_provider_mappings m ON m.match_id=d.fixture_id
               WHERE m.provider_match_id=%s ORDER BY d.decided_at,d.decision_id""",
            (before, str(league + 10)),
        ).fetchall()
        assert decisions == [(1, 0, True), (1, 1, False)]


def test_requalification_replays_retained_responses_once_and_never_old_scores(
    database: str, tmp_path: Path
) -> None:
    from football.product.history_requalification import run

    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    with psycopg.connect(database) as connection:
        sync = ProductSync(connection, cast(Any, None), tmp_path, tmp_path / "unused")
        # Simulate the pre-fix fixture lane: fixtures stored, history never offered.
        for day, home_goals in ((2, 1), (3, 2)):
            response = _Client(
                (_row(league, 0, "FT", home_goals, 0),), datetime(2026, 11, day, tzinfo=UTC)
            ).fixtures_for_date(date(2026, 11, 1))
            snapshot = sync._record_response(f"fixtures-2026-11-0{day}-{league}", response)
            sync._store_fixtures(response.rows, snapshot, response.fetched_at)
        response = _Client(
            (_row(league, 1, "FT", 0, 0),), datetime(2026, 11, 4, tzinfo=UTC)
        ).fixtures_for_date(date(2026, 11, 2))
        snapshot = sync._record_response(f"fixtures-2026-11-04-{league}", response)
        sync._store_fixtures(response.rows, snapshot, response.fetched_at)
        connection.commit()
        assert _history(connection, league) == []

    checkpoint = tmp_path / "requalify.json"
    dry = run(database, tmp_path, tmp_path / "dry.json", dry_run=True, time_limit=60)
    assert dry["complete"] and dry["qualified"] >= 2
    with psycopg.connect(database) as connection:
        assert _history(connection, league) == []

    first = run(database, tmp_path, checkpoint, dry_run=False, time_limit=60)
    assert first["complete"] and not first["missing_files"]
    with psycopg.connect(database) as connection:
        # The 2-0 correction is cited; the older 1-0 response never re-qualifies it.
        assert _history(connection, league) == [
            (str(league + 10), 2, 0, "api_football", 1),
            (str(league + 11), 0, 0, "api_football", 1),
        ]
    checkpoint.unlink()
    run(database, tmp_path, checkpoint, dry_run=False, time_limit=60)
    with psycopg.connect(database) as connection:
        assert [row[4] for row in _history(connection, league)] == [1, 1]


def test_scheduled_report_job_detects_and_repairs_missed_qualification(
    database: str, tmp_path: Path
) -> None:
    from datetime import timedelta

    from football.product.public_reports import run_pending_public_reports

    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    fetched = datetime.now(UTC) - timedelta(hours=1)
    with psycopg.connect(database) as connection:
        sync = ProductSync(connection, cast(Any, None), tmp_path, tmp_path / "unused")
        response = _Client((_row(league, 0, "FT", 3, 1),), fetched).fixtures_for_date(
            date(2026, 11, 1)
        )
        snapshot = sync._record_response(f"fixtures-recent-{league}", response)
        sync._store_fixtures(response.rows, snapshot, response.fetched_at)
        connection.commit()
        result = run_pending_public_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
            data_root=tmp_path,
        )
        integrity = result["integrity"]
        assert integrity["before"]["finished_without_history"] >= 1
        assert integrity["repaired"] >= 1
        assert integrity["after"]["finished_without_history"] == 0
        assert _history(connection, league) == [(str(league + 10), 3, 1, "api_football", 1)]
        connection.commit()
        again = run_pending_public_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
            data_root=tmp_path,
        )
        assert again["integrity"]["repaired"] == 0 and "after" not in again["integrity"]


def test_identity_collision_skips_one_row_and_is_handed_to_review(
    database: str, tmp_path: Path
) -> None:
    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    first = _row(league, 0, "FT", 1, 0)
    clash = _row(league, 0, "FT", 2, 2)
    clash["fixture"] = {**clash["fixture"], "id": league + 19}
    clash["teams"] = {**clash["teams"], "away": {"id": league + 4, "name": f"Other {league}"}}
    other = _row(league, 1, "FT", 0, 1)
    other["fixture"]["date"] = "2026-11-01T18:00:00Z"
    with psycopg.connect(database) as connection:
        sync = ProductSync(
            connection,
            cast(Any, _Client((first, clash, other), datetime(2026, 11, 5, tzinfo=UTC))),
            tmp_path,
            tmp_path / "unused",
        )
        sync._store_requested_fixtures(date(2026, 11, 1))
        connection.commit()
        assert [row[0] for row in _history(connection, league)] == [
            str(league + 10),
            str(league + 11),
        ]
        assert sync.history_identity_conflicts == 1
        conflict = connection.execute(
            """SELECT conflict_reason, provider_match_id, incoming_facts->>'stage'
               FROM football.fixture_identity_ingestion_conflicts WHERE provider_match_id=%s""",
            (str(league + 19),),
        ).fetchall()
        assert conflict == [("TEAM_TIMESTAMP_CONFLICT", str(league + 19), "HISTORY_QUALIFICATION")]


def _states(connection: psycopg.Connection[Any], league: int) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT m.provider_match_id,f.status,f.home_score,f.away_score,
                  h.fixture_id IS NOT NULL
           FROM football.product_fixtures f
           JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id
           LEFT JOIN football.product_team_match_history h USING (fixture_id)
           WHERE m.provider_match_id::bigint BETWEEN %s AND %s ORDER BY 1""",
        (league + 10, league + 19),
    ).fetchall()


def _store_not_started(sync: ProductSync, league: int, count: int) -> None:
    rows = tuple(_row(league, offset, "NS", None, None) for offset in range(count))
    response = _Client(rows, datetime(2026, 11, 1, tzinfo=UTC)).fixtures_for_date(date(2026, 11, 1))
    snapshot = sync._record_response(f"fixtures-2026-11-01-{league}", response)
    sync._store_fixtures(response.rows, snapshot, response.fetched_at)


def test_requalification_reconciles_overdue_fixtures_only_from_later_terminal_evidence(
    database: str, tmp_path: Path
) -> None:
    from football.product.history_requalification import run

    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    with psycopg.connect(database) as connection:
        sync = ProductSync(connection, cast(Any, None), tmp_path, tmp_path / "unused")
        _store_not_started(sync, league, 4)
        # An ad hoc request retained the outcomes after every kickoff but was
        # never stored: the defect the replay closes.
        recovery = (
            _row(league, 0, "FT", 2, 0),
            _row(league, 1, "AWD", 3, 0),
            _row(league, 2, "NS", None, None),
            _row(league, 3, "FT", 1, 1),
        )
        response = _Client(recovery, datetime(2026, 11, 6, tzinfo=UTC)).fixtures_for_date(
            date(2026, 11, 1)
        )
        sync._record_response(f"recovery-{league}", response)
        # Fixture 3 was written by another path after that evidence was retained.
        connection.execute(
            """UPDATE football.product_fixtures SET updated_at=%s WHERE fixture_id=(
                   SELECT match_id FROM football.match_provider_mappings
                   WHERE provider_match_id=%s AND valid_to IS NULL)""",
            (datetime(2026, 11, 7, tzinfo=UTC), str(league + 13)),
        )
        connection.commit()
        before = _states(connection, league)

    dry = run(database, tmp_path, tmp_path / "dry.json", dry_run=True, time_limit=60)
    assert dry["reconciliation"]["outcome"]["APPLIED_FROM_RETAINED_TERMINAL_RESPONSE"] == 2
    with psycopg.connect(database) as connection:
        assert _states(connection, league) == before

    state = run(database, tmp_path, tmp_path / "real.json", dry_run=False, time_limit=60)
    outcome = state["reconciliation"]["outcome"]
    assert state["complete"]
    assert outcome["APPLIED_FROM_RETAINED_TERMINAL_RESPONSE"] == 2
    assert outcome["PROVIDER_NOT_TERMINAL_AT_LAST_RETAINED_OBSERVATION"] == 1
    assert outcome["STORED_ROW_NEWER_THAN_RETAINED_EVIDENCE"] == 1
    assert state["reconciliation"]["applied_by_snapshot_kind"] == {"recovery": 2}
    assert state["qualified_by_snapshot_kind"].get("recovery") == 1
    # Each dry-run step is rolled back on its own (it must not hold the identity
    # lock for the whole run), so a step does not see what earlier ones would
    # have written: the fixture the reconciliation finishes is not yet qualified.
    assert dry["reconciliation"]["outcome"] == outcome
    assert dry["qualified"] == state["qualified"] - 1
    with psycopg.connect(database) as connection:
        assert _states(connection, league) == [
            (str(league + 10), "FINISHED", 2, 0, True),
            (str(league + 11), "AWARDED", 3, 0, False),
            (str(league + 12), "SCHEDULED", None, None, False),
            (str(league + 13), "SCHEDULED", None, None, False),
        ]
    # A second run changes nothing.
    again = run(database, tmp_path, tmp_path / "again.json", dry_run=False, time_limit=60)
    assert "APPLIED_FROM_RETAINED_TERMINAL_RESPONSE" not in again["reconciliation"]["outcome"]
    assert again["qualified"] == 0


def test_scheduled_report_job_reconciles_overdue_results_from_recent_responses(
    database: str, tmp_path: Path
) -> None:
    from datetime import timedelta

    from football.product.public_reports import run_pending_public_reports

    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    with psycopg.connect(database) as connection:
        sync = ProductSync(connection, cast(Any, None), tmp_path, tmp_path / "unused")
        _store_not_started(sync, league, 1)
        response = _Client(
            (_row(league, 0, "FT", 0, 2),), datetime.now(UTC) - timedelta(hours=1)
        ).fixtures_for_date(date(2026, 11, 1))
        sync._record_response(f"stale-fixture-{league}", response)
        connection.commit()
        result = run_pending_public_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
            data_root=tmp_path,
        )
        integrity = result["integrity"]
        assert integrity["before"]["overdue_api_football"] >= 1
        assert integrity["reconciled"] == 1 and integrity["repaired"] == 1
        assert integrity["after"]["finished_without_history"] == 0
        assert _states(connection, league) == [(str(league + 10), "FINISHED", 0, 2, True)]


def test_dated_fixture_request_quarantines_out_of_scope_and_unzoned_rows(
    database: str,
    tmp_path: Path,
) -> None:
    day = date(2026, 11, 25)
    fixtures = [
        ("2026-11-25T00:30:00+01:00", False),
        ("2026-11-25T00:30:00-03:00", True),
        ("2026-11-26T00:00:00Z", False),
        ("2025-11-25T16:00:00Z", False),
        ("2026-11-25T16:00:00", False),
        ("not a timestamp", False),
        (None, False),
    ]
    league = uuid4().int % 1_000_000_000 + 1_000_000_000
    rows = []
    for offset, (value, _) in enumerate(fixtures):
        row = _row(league, 0, "NS", None, None)
        row["fixture"].update(id=league + 10 + offset, date=value)
        rows.append(row)
    for offset, extra in enumerate(({"status": {"short": "TBD"}}, {"timestamp": 0})):
        row = _row(league, 0, "NS", None, None)
        row["fixture"].update(
            id=league + 10 + len(fixtures) + offset, date="2026-11-25T16:00:00Z", **extra
        )
        rows.append(row)
    with psycopg.connect(database) as connection:
        sync = ProductSync(
            connection,
            cast(Any, _Client(tuple(rows), datetime(2026, 11, 25, 3, tzinfo=UTC))),
            tmp_path,
            tmp_path / "unused",
        )
        assert sync._store_requested_fixtures(day) == (1, [(league, 2026)])
        rejected = connection.execute(
            """SELECT provider_match_id, reason FROM football.product_provider_mapping_decisions
               WHERE provider_match_id::bigint BETWEEN %s AND %s ORDER BY provider_match_id""",
            (league + 10, league + 9 + len(rows)),
        ).fetchall()
        assert {native for native, _ in rejected} == {
            str(league + 10 + offset)
            for offset, (_, in_scope) in enumerate(fixtures)
            if not in_scope
        } | {str(league + 10 + len(fixtures) + offset) for offset in range(2)}
        reasons = [reason for _, reason in rejected]
        assert "provider kickoff is to be defined" in reasons
        assert "provider kickoff timestamp fields disagree" in reasons
        assert reasons.count("fixture kickoff outside requested UTC date") == 3


@pytest.mark.parametrize("provider", ["api_football", "fotmob"])
def test_reviewed_incident_kickoff_preserves_identity_and_rejects_stale_native_schedule(
    database: str,
    tmp_path: Path,
    provider: str,
) -> None:
    from hashlib import sha256

    from football.product.operational_provider_sync import OperationalProviderSync
    from football.providers.fotmob import FotmobResponse, normalize_daily_matches

    from scripts.reviewed_fixture_kickoffs import correct_kickoffs, preview_kickoffs, verify_kickoff

    evidence_path = (
        Path(__file__).resolve().parents[2] / "docs/evidence/fixture-kickoff-review-2026-11-25.json"
    )
    review = next(
        case
        for case in json.loads(evidence_path.read_text())["cases"]
        if case["provider"] == provider
    )
    wrong = datetime.fromisoformat(review["prior_kickoff_at"])
    corrected = datetime.fromisoformat(review["kickoff_at"])
    observed = wrong - timedelta(days=3)
    league = 321 if provider == "api_football" else 199
    row = _row(league, 0, "NS", None, None)
    row["league"].update(country=review["country"], round=review["round_name"])
    row["fixture"].update(id=int(review["native_id"]), date=review["prior_kickoff_at"])
    row["teams"]["home"]["name"], row["teams"]["away"]["name"] = review["home"], review["away"]
    with psycopg.connect(database) as connection:
        client = cast(Any, _Client((row,), observed))
        sync = ProductSync(connection, client, tmp_path, tmp_path / "unused")
        assert sync._store_requested_fixtures(wrong.date())[0] == 1
        fixture, competition, season, home, away, api_snapshot = connection.execute(
            """SELECT f.fixture_id,f.competition_id,m.season_id,f.home_team_id,f.away_team_id,
                      b.source_snapshot_id
               FROM football.product_fixtures f JOIN football.matches m ON m.id=f.fixture_id
               JOIN football.match_provider_mappings b ON b.match_id=m.id
               WHERE b.provider_match_id=%s""",
            (review["native_id"],),
        ).fetchone()
        snapshot = api_snapshot
        if provider == "fotmob":
            fotmob = OperationalProviderSync(connection, tmp_path, provider_code=provider)
            payload = {
                "leagues": [
                    {
                        "id": 1000001212,
                        "name": "Division Profesional",
                        "matches": [
                            {
                                "id": int(review["native_id"]),
                                "tournamentStage": review["round_name"],
                                "home": {"id": 6295, "name": review["home"], "score": 0},
                                "away": {"id": 1893, "name": review["away"], "score": 0},
                                "status": {
                                    "utcTime": review["prior_kickoff_at"],
                                    "started": False,
                                    "cancelled": False,
                                    "finished": False,
                                },
                            }
                        ],
                    }
                ]
            }
            raw = json.dumps(payload).encode()
            response = FotmobResponse("/matches", observed, sha256(raw).hexdigest(), raw, payload)
            snapshot = fotmob._record_response(f"fixtures-{wrong.date()}", response)
            # The FotMob placeholder 0-0 no longer reaches a scheduled fixture:
            # product_fixtures_unplayed_score_check refuses it (#521).
            sync._ensure_provider_match_mapping(
                connection.cursor(), fixture, review["native_id"], snapshot, observed, provider
            )
        digest = connection.execute(
            "SELECT manifest_sha256 FROM football.source_snapshots WHERE id=%s", (snapshot,)
        ).fetchone()[0]
        case = (
            review
            | dict(
                zip(
                    (
                        "fixture_id",
                        "competition_id",
                        "season_id",
                        "home_team_id",
                        "away_team_id",
                        "snapshot_id",
                    ),
                    map(str, (fixture, competition, season, home, away, snapshot)),
                    strict=True,
                )
            )
            | {"snapshot_sha256": digest}
        )

        connection.commit()
        assert correct_kickoffs(connection, [case], apply=False)[0]["status"] == "READY"
        invalid = case | {"fixture_id": str(uuid4())}
        preview = preview_kickoffs(connection, [case, invalid])
        assert [result["status"] for result in preview] == ["READY", "BLOCKED"]
        assert verify_kickoff(connection, case) == {"decision": False}
        connection.commit()
        with pytest.raises(ValueError, match="reviewed fixture identity"):
            correct_kickoffs(connection, [case, case | {"fixture_id": str(uuid4())}], apply=True)
        if provider == "api_football":
            started = Event()

            def replay_stale() -> int:
                with psycopg.connect(database) as ingestion:
                    stale_client = cast(
                        Any, _Client((row,), datetime.now(UTC) + timedelta(seconds=1))
                    )
                    stale_sync = ProductSync(ingestion, stale_client, tmp_path, tmp_path / "unused")
                    started.set()
                    return stale_sync._store_requested_fixtures(wrong.date())[0]

            with ThreadPoolExecutor(max_workers=1) as pool:
                with connection.transaction():
                    assert (
                        correct_kickoffs(connection, [case], apply=True)[0]["status"] == "APPLIED"
                    )
                    stale_write = pool.submit(replay_stale)
                    assert started.wait(timeout=10)
                    assert not stale_write.done()
                assert stale_write.result(timeout=15) == 0
        else:
            assert correct_kickoffs(connection, [case], apply=True)[0]["status"] == "APPLIED"
            stale = normalize_daily_matches(response)[0]
            assert fotmob._resolve_fixture(stale, snapshot) is None
            assert fotmob._create_provider_scoped_fixture(stale, snapshot) is None
            connection.commit()
        assert correct_kickoffs(connection, [case], apply=True)[0]["status"] == "ALREADY_APPLIED"
        verification = verify_kickoff(connection, case)
        assert verification["decision"] and verification["date_events"]
        assert verification["serving_kickoff"] and verification["provider_binding"]
        lagos = ZoneInfo("Africa/Lagos")
        assert set(
            connection.execute(
                """SELECT scope FROM football.product_events WHERE entity_id=%s
                 AND changes @> ARRAY['kickoff'] AND published_at IS NOT NULL""",
                (fixture,),
            ).fetchall()
        ) == {(f"fixtures:{kickoff.astimezone(lagos).date()}",) for kickoff in (wrong, corrected)}
        assert connection.execute(
            "SELECT kickoff_at,status,home_score,away_score "
            "FROM football.product_fixtures WHERE fixture_id=%s",
            (fixture,),
        ).fetchone() == (corrected, "SCHEDULED", None, None)
        assert fixture_attributions(connection, fixture)[-1] == "CORRECTION"
        assert connection.execute(
            "SELECT count(*) FROM football.product_fixtures WHERE competition_id=%s", (competition,)
        ).fetchone() == (1,)
