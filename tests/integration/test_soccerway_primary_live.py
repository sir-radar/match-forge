"""Soccerway as a primary live provider, the cross-provider resolver and backfill (#505).

Disposable-database tests: overlapping and disagreeing providers, stale and
out-of-order states, true and false finals, session recovery, concurrency, the
continuous backfill and the mapping repair's Resolution Center cases.
"""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.soccerway_live import run_soccerway_live
from football.providers.base import ProviderFetchError
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccerway import SoccerwayResponse
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks
from psycopg.conninfo import make_conninfo

from tests.integration.test_soccerway_recovery import (
    ROUTE,
    FakeClient,
    FakeClock,
    LiveClient,
    _response,
    connection,
    live_fixture,
)

__all__ = ["connection"]


def _fotmob(
    connection: psycopg.Connection[Any],
    tmp_path: Path,
    fixture_id: UUID,
    kickoff: datetime,
    *,
    at: datetime,
    status: str = "LIVE",
    score: tuple[int, int] = (1, 0),
    minute: int | None = 25,
    apply: bool = True,
) -> int:
    """A FotMob observation bound to the fixture, offered to the canonical writer."""
    snapshot = connection.execute(
        "SELECT source_snapshot_id FROM football.product_provider_fixture_observations "
        "WHERE canonical_fixture_id=%s LIMIT 1",
        (fixture_id,),
    ).fetchone()[0]
    row = PitchApiFixture(
        provider_match_id="fm_live_1",
        provider_competition_id="47",
        provider_home_team_id="1",
        provider_away_team_id="2",
        home_team_name="Alpha Town",
        away_team_name="Bravo City",
        kickoff_at=kickoff,
        status=status,
        provider_status="FT" if status == "FINISHED" else "1st half",
        home_score=score[0],
        away_score=score[1],
        minute=minute,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=at,
        result_score_basis="REGULATION_90" if status == "FINISHED" else "UNKNOWN",
    )
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    with connection.transaction():
        # The production ingest order: identity admission lock, then the writes.
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        fotmob._store_observation(row, snapshot, fixture_id)
        updated = fotmob._update_canonical_fixture(row, fixture_id, snapshot) if apply else 0
    return updated


def _canonical(connection: psycopg.Connection[Any], fixture_id: UUID) -> tuple[Any, ...]:
    return connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone()


def _discrepancies(connection: psycopg.Connection[Any], fixture_id: UUID) -> list[tuple[Any, ...]]:
    return connection.execute(
        """SELECT kind,incoming_provider_code,incoming_home_score,incoming_away_score,
                  resolved_at IS NOT NULL
           FROM football.product_live_score_discrepancies WHERE fixture_id=%s
           ORDER BY detected_at""",
        (fixture_id,),
    ).fetchall()


def _change(match: str, at: datetime, **facts: str) -> str:
    cells = "".join(f"¬{key}÷{value}" for key, value in facts.items())
    return f"AA÷{match}{cells}¬AR÷{int(at.timestamp())}¬~"


def test_soccerway_updates_a_fixture_fotmob_covers_and_a_lagging_fotmob_cannot_take_it_back(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    # FotMob covers the fixture and is fresh: 1-0, fetched a minute ago.
    assert _fotmob(connection, tmp_path, target, kickoff, at=now - timedelta(minutes=1)) == 1
    assert _canonical(connection, target) == ("LIVE", 1, 0)

    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    client.changes = [_change(match, now - timedelta(seconds=8), AG="2", AH="0")]
    clock = FakeClock(now)
    summary = run_soccerway_live(sync, client, seconds=20, clock=clock, sleep=clock.sleep)

    # Primary: polled although FotMob is fresh, and its clocked goal is applied.
    assert summary["polled_targets"] == 1 and summary["fallback_reasons"] == {}
    assert _canonical(connection, target) == ("LIVE", 2, 0)

    # FotMob, still showing 1-0 at a later minute, never takes the goal back.
    later = now + timedelta(minutes=1)
    assert _fotmob(connection, tmp_path, target, kickoff, at=later, minute=33) == 0
    assert _canonical(connection, target) == ("LIVE", 2, 0)
    assert _discrepancies(connection, target) == [("SCORE_CONFLICT", "fotmob", 1, 0, False)]
    # The same disagreement is recorded once, however often FotMob repeats it.
    assert (
        _fotmob(connection, tmp_path, target, kickoff, at=later + timedelta(minutes=1), minute=34)
        == 0
    )
    assert len(_discrepancies(connection, target)) == 1

    # FotMob catching up with a third goal is newer and settles the disagreement.
    assert (
        _fotmob(
            connection,
            tmp_path,
            target,
            kickoff,
            at=later + timedelta(minutes=2),
            score=(3, 0),
            minute=40,
        )
        == 1
    )
    assert _canonical(connection, target) == ("LIVE", 3, 0)
    assert _discrepancies(connection, target)[0][-1] is True
    # Both providers' evidence is retained with its provenance.
    providers = connection.execute(
        """SELECT provider_code,count(*) FROM football.product_provider_fixture_observations
           WHERE canonical_fixture_id=%s AND observed_at>=%s GROUP BY 1 ORDER BY 1""",
        (target, now - timedelta(minutes=5)),
    ).fetchall()
    assert [code for code, _ in providers] == ["fotmob", "soccerway"]


def test_a_final_contradicted_by_a_newer_soccerway_clock_is_held_until_soccerway_finishes(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    assert _fotmob(connection, tmp_path, target, kickoff, at=now - timedelta(minutes=6)) == 1
    listed = [(match, rows[0][1], rows[0][2], kickoff, 0, 0)]
    # Soccerway's own clock says the second half was still being played 10 s ago.
    client = LiveClient(now, listed)
    client.changes = [_change(match, now - timedelta(seconds=10), AG="1", AH="0", AC="13")]
    clock = FakeClock(now)
    run_soccerway_live(sync, client, seconds=20, clock=clock, sleep=clock.sleep)
    assert _canonical(connection, target) == ("LIVE", 1, 0)

    # FotMob's final, first seen five minutes ago, is contradicted and held.
    false_final = _fotmob(
        connection,
        tmp_path,
        target,
        kickoff,
        at=now - timedelta(minutes=5),
        status="FINISHED",
        minute=None,
    )
    assert false_final == 0
    assert _canonical(connection, target) == ("LIVE", 1, 0)
    assert _discrepancies(connection, target) == [("FINAL_CONTRADICTED", "fotmob", 1, 0, False)]
    history = "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s"
    assert connection.execute(history, (target,)).fetchone()[0] == 0

    # Soccerway's own final, with its stated score, finishes the fixture once.
    client = LiveClient(now, listed)
    client.changes = [
        _change(match, now - timedelta(seconds=5), AC="3", AG="1", AH="0", AT="1", AU="0")
    ]
    clock = FakeClock(now)
    run_soccerway_live(sync, client, seconds=20, clock=clock, sleep=clock.sleep)
    assert _canonical(connection, target) == ("FINISHED", 1, 0)
    assert _discrepancies(connection, target)[0][-1] is True


def test_a_stale_soccerway_replay_and_an_unclocked_listing_row_do_not_regress_newer_state(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    client.changes = [
        _change(match, now - timedelta(seconds=10), AG="2", AH="1"),
        # Out of order: an older change arrives later; the merge keeps the newer one.
        _change(match, now - timedelta(seconds=40), AG="1", AH="1"),
    ]
    clock = FakeClock(now)
    run_soccerway_live(sync, client, seconds=40, clock=clock, sleep=clock.sleep)
    assert _canonical(connection, target) == ("LIVE", 2, 1)
    # FotMob's body MatchForge first saw before Soccerway's change is stale.
    assert (
        _fotmob(connection, tmp_path, target, kickoff, at=now - timedelta(minutes=3), score=(1, 1))
        == 0
    )
    assert _canonical(connection, target) == ("LIVE", 2, 1)


def test_session_rereads_the_listing_after_a_feed_gap_and_ends_after_repeated_failures(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)

    class FlakyFeed(LiveClient):
        def __init__(self) -> None:
            super().__init__(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
            self.outcomes = ["ok"] + ["fail"] * 5 + ["ok"] + ["fail"] * 20

        def live_changes(self) -> SoccerwayResponse:
            if self.outcomes.pop(0) == "fail":
                raise ProviderFetchError("Source feed returned HTTP 503")
            return super().live_changes()

    client = FlakyFeed()
    clock = FakeClock(now)
    summary = run_soccerway_live(sync, client, seconds=3000, clock=clock, sleep=clock.sleep)

    # Five failures back off past the feed's retention, so the listing is read again.
    assert summary["listing_rereads"] >= 1
    assert summary["listing_requests"] == 1 + summary["listing_rereads"]
    assert summary["change_requests"] == 2 and summary["failed_requests"] == 13
    assert summary["ended"] == "SOCCERWAY_LIVE_FAILING"
    assert _canonical(connection, target) == ("LIVE", 0, 0)


def test_failed_soccerway_listing_preserves_the_transport_error(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, _, _, _, _ = live_fixture(connection, tmp_path, now)

    class Unavailable(LiveClient):
        def matches_by_date(self, day: date) -> SoccerwayResponse:
            raise ProviderFetchError("provider response body deadline exceeded")

    clock = FakeClock(now)
    summary = run_soccerway_live(sync, Unavailable(now, []), clock=clock, sleep=clock.sleep)

    assert summary["ended"] == "LISTING_UNAVAILABLE"
    assert summary["errors"] == {"listing": "provider response body deadline exceeded"}
    assert summary["change_requests"] == 0
    assert summary["remaining_fixtures"] == 1


def test_soccerway_change_feed_cannot_confirm_a_score_after_failed_listing_refresh(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    clock = FakeClock(now)

    class InterruptedFeed(LiveClient):
        def matches_by_date(self, day: date) -> SoccerwayResponse:
            if self.listing_requests:
                raise ProviderFetchError("listing unavailable")
            return super().matches_by_date(day)

        def live_changes(self) -> SoccerwayResponse:
            if now < clock() <= now + timedelta(minutes=4):
                raise ProviderFetchError("change feed unavailable")
            return replace(super().live_changes(), fetched_at=clock())

    client = InterruptedFeed(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    summary = run_soccerway_live(
        sync,
        client,
        seconds=360,
        poll_interval=60,
        retarget_every=timedelta(hours=1),
        clock=clock,
        sleep=clock.sleep,
    )

    assert summary["listing_rereads"] == 1 and summary["change_requests"] == 3
    assert summary["confirmed_states"] == 0
    assert summary["remaining_fixtures"] == 1
    assert _canonical(connection, target) == ("LIVE", 0, 0)


def test_blank_change_response_does_not_renew_fixture_freshness(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    clock = FakeClock(now)

    class BlankFeed(LiveClient):
        def matches_by_date(self, day: date) -> SoccerwayResponse:
            return replace(super().matches_by_date(day), fetched_at=clock())

        def live_changes(self) -> SoccerwayResponse:
            return replace(_response("changes", ""), fetched_at=clock())

    client = BlankFeed(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    summary = run_soccerway_live(sync, client, seconds=30, clock=clock, sleep=clock.sleep)

    assert summary["change_requests"] == 3 and summary["failed_requests"] == 0
    assert summary["confirmed_states"] == 0
    assert _canonical(connection, target) == ("LIVE", 0, 0)
    assert connection.execute(
        """SELECT max(last_fetched_at) FROM football.product_provider_fixture_observations
           WHERE provider_code='soccerway' AND canonical_fixture_id=%s
             AND canonical_status='LIVE'""",
        (target,),
    ).fetchone() == (now,)


def test_unclocked_score_waits_for_complete_evidence(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    clock = FakeClock(now)

    class TimedFeed(LiveClient):
        def live_changes(self) -> SoccerwayResponse:
            return replace(super().live_changes(), fetched_at=clock())

    client = TimedFeed(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    client.changes = [
        _change(match, now - timedelta(seconds=2), AG="0", AH="0", AT="0", AU="0"),
        f"AA÷{match}¬AG÷1¬AT÷1¬~",
        _change(match, now + timedelta(seconds=26), AC="12"),
        _change(match, now + timedelta(seconds=40), AG="1", AH="0", AT="1", AU="0"),
    ]
    summary = run_soccerway_live(sync, client, seconds=45, clock=clock, sleep=clock.sleep)

    assert summary["change_requests"] == 4 and summary["confirmed_states"] == 0
    assert summary["remaining_fixtures"] == 0
    assert _canonical(connection, target) == ("LIVE", 1, 0)
    assert connection.execute(
        """SELECT last_fetched_at FROM football.product_provider_fixture_observations
           WHERE provider_code='soccerway' AND canonical_fixture_id=%s AND canonical_status='LIVE'
           ORDER BY observed_at""",
        (target,),
    ).fetchall() == [(now,), (now + timedelta(seconds=45),)]


@pytest.mark.parametrize("final", [False, True])
def test_unclocked_change_respects_canonical_rules_on_listing_refresh(
    connection: psycopg.Connection[Any], tmp_path: Path, final: bool
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    clock = FakeClock(now)
    reread_at = now + timedelta(minutes=6)

    class RecoveringListing(LiveClient):
        def matches_by_date(self, day: date) -> SoccerwayResponse:
            listing = super().matches_by_date(day)
            if clock() >= reread_at:
                updated = listing.feeds[0].replace("¬AG÷0", "¬AG÷1").replace("¬AT÷0", "¬AT÷1")
                if final:
                    updated = updated.replace("¬AB÷2", "¬AB÷3").replace("¬AC÷12", "¬AC÷3")
                listing = _response(listing.resource_url, updated)
            return replace(listing, fetched_at=clock())

        def live_changes(self) -> SoccerwayResponse:
            return replace(super().live_changes(), fetched_at=clock())

    client = RecoveringListing(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    client.changes = [
        _change(match, now - timedelta(seconds=2), AG="0", AH="0", AT="0", AU="0"),
        f"AA÷{match}¬AG÷1¬AT÷1¬~",
    ]
    summary = run_soccerway_live(sync, client, seconds=360, clock=clock, sleep=clock.sleep)

    assert summary["listing_requests"] == 4
    assert summary["confirmed_states"] == 0
    assert summary["remaining_fixtures"] == (0 if final else 1)
    assert _canonical(connection, target) == (("FINISHED", 1, 0) if final else ("LIVE", 0, 0))


def test_valid_change_recovers_after_a_malformed_response(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    clock = FakeClock(now)
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    valid = _change(match, now - timedelta(seconds=5), AG="1", AH="0", AT="1", AU="0")
    client.changes = [valid + f"AA÷{match}¬AG÷2¬AG÷3¬AR÷0¬~", valid]

    summary = run_soccerway_live(sync, client, seconds=45, clock=clock, sleep=clock.sleep)

    assert summary["failed_requests"] == 1 and summary["change_requests"] == 2
    assert _canonical(connection, target) == ("LIVE", 1, 0)
    assert connection.execute(
        """SELECT s.status,r.parse_status,r.validation_status
           FROM football.source_snapshots s
           JOIN football.source_resources r ON r.source_snapshot_id=s.id
           WHERE s.source_identity='live-changes-invalid'"""
    ).fetchall() == [("quarantined", "failed", "quarantined")]


def test_failed_live_ingestion_retries_the_original_observation(
    connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: Any
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    original = sync._ingest_observations
    attempts = []

    def transient_failure(*args: Any, **kwargs: Any) -> Any:
        attempts.append(args[1])
        if len(attempts) == 1:
            raise psycopg.OperationalError("interrupted before ingestion")
        return original(*args, **kwargs)

    monkeypatch.setattr(sync, "_ingest_observations", transient_failure)
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    client.changes = [_change(match, now - timedelta(seconds=5), AC="12", AG="1", AH="0")]
    clock = FakeClock(now)
    summary = run_soccerway_live(sync, client, seconds=45, clock=clock, sleep=clock.sleep)

    assert attempts[0] == attempts[1]
    assert _canonical(connection, target) == ("LIVE", 1, 0)
    assert summary["remaining_fixtures"] == 0


def test_missing_renewed_listing_cannot_confirm_the_cached_fixture(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    clock = FakeClock(now)

    class PartialListing(LiveClient):
        def matches_by_date(self, day: date) -> SoccerwayResponse:
            listing = super().matches_by_date(day)
            return listing if len(self.listing_requests) == 1 else _response("listing", "SA÷1¬~")

        def live_changes(self) -> SoccerwayResponse:
            return replace(super().live_changes(), fetched_at=clock())

    client = PartialListing(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    summary = run_soccerway_live(sync, client, seconds=150, clock=clock, sleep=clock.sleep)
    observed = connection.execute(
        """SELECT max(last_fetched_at) FROM football.product_provider_fixture_observations
           WHERE provider_code='soccerway' AND canonical_fixture_id=%s""",
        (target,),
    ).fetchone()

    assert len(client.listing_requests) == 2
    assert observed == (now + timedelta(seconds=105),)
    assert summary["remaining_fixtures"] == 1


def test_session_ends_when_its_last_fixture_finishes(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    client.changes = [
        _change(match, now - timedelta(seconds=5), AC="3", AG="0", AH="0", AT="0", AU="0")
    ]
    clock = FakeClock(now)
    summary = run_soccerway_live(sync, client, seconds=3000, clock=clock, sleep=clock.sleep)
    assert _canonical(connection, target) == ("FINISHED", 0, 0)
    # The next retarget finds no open fixture and the session stops on its own.
    assert summary["ended"] == "NO_TARGETS" and summary["retargets"] == 2
    assert summary["session_seconds"] <= 75


def test_concurrent_providers_leave_one_canonical_state_and_one_final(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    _, target, _, kickoff, _ = live_fixture(connection, tmp_path, now)
    url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=connection.info.dbname)
    errors: list[BaseException] = []
    start = threading.Barrier(2)

    def offer(provider: str, at: datetime) -> None:
        try:
            with psycopg.connect(url) as other:
                start.wait()
                for second in range(5):
                    _fotmob_like(
                        other, tmp_path, provider, target, kickoff, at + timedelta(seconds=second)
                    )
        except BaseException as error:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(error)

    threads = [
        threading.Thread(target=offer, args=("fotmob", now)),
        threading.Thread(target=offer, args=("pitchapi", now)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert errors == []
    assert _canonical(connection, target) == ("FINISHED", 2, 1)
    history = connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s", (target,)
    ).fetchone()[0]
    assert history <= 1


def _fotmob_like(
    connection: psycopg.Connection[Any],
    tmp_path: Path,
    provider: str,
    fixture_id: UUID,
    kickoff: datetime,
    at: datetime,
) -> None:
    """One provider's final offered to the canonical writer from its own connection."""
    snapshot = connection.execute(
        "SELECT source_snapshot_id FROM football.product_provider_fixture_observations "
        "WHERE canonical_fixture_id=%s LIMIT 1",
        (fixture_id,),
    ).fetchone()[0]
    row = PitchApiFixture(
        provider_match_id=f"{provider}_final",
        provider_competition_id="47",
        provider_home_team_id="1",
        provider_away_team_id="2",
        home_team_name="Alpha Town",
        away_team_name="Bravo City",
        kickoff_at=kickoff,
        status="FINISHED",
        provider_status="FT",
        home_score=2,
        away_score=1,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=at,
        result_score_basis="REGULATION_90",
    )
    sync = OperationalProviderSync(connection, tmp_path, provider_code=provider)
    with connection.transaction():
        # The production ingest order: identity admission lock, then the writes.
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        sync._store_observation(row, snapshot, fixture_id)
        sync._update_canonical_fixture(row, fixture_id, snapshot)


class ArchiveClient(FakeClient):
    """A current season plus two archived ones; pages can be throttled."""

    def __init__(self, now: datetime, rows: list[tuple[str, str, str, datetime, int, int]]):
        super().__init__(now, rows)
        self.throttle: set[str] = set()

    def competition_results(self, route: str) -> list[SoccerwayResponse]:
        self.competition_requests.append(route)
        if route in self.throttle:
            raise ProviderFetchError("Source feed returned HTTP 429")
        if route == ROUTE:
            return [_response(route, _feed_rows(self.rows))]
        return [_response(route, _feed_rows([]))]

    def archive_routes(self, route: str) -> dict[str, str]:
        year = self.today.year
        return {f"{year - 1}/{year}": f"{ROUTE}-old-a", f"{year - 2}/{year - 1}": f"{ROUTE}-old-b"}


def _feed_rows(rows: list[tuple[str, str, str, datetime, int, int]]) -> str:
    from tests.integration.test_soccerway_recovery import _feed

    return _feed(rows)


@pytest.fixture
def score_only_backfill(monkeypatch: pytest.MonkeyPatch) -> None:
    # These score-route fakes have no detail transport. Rich recovery has its
    # own database test with a match page, all feed families and request limits.
    monkeypatch.setattr(
        "football.product.soccerway_recovery._read_rich_details",
        lambda *_args, **_kwargs: None,
    )


def test_backfill_reads_archives_continuously_paces_itself_and_stops_on_throttling(
    connection: psycopg.Connection[Any], tmp_path: Path, score_only_backfill: None
) -> None:
    from football.product.soccerway_recovery import archive_refresh, backfill_soccerway_history

    from tests.integration.test_soccerway_recovery import _schedule, _seed

    now = datetime.now(UTC)
    _seed(connection, tmp_path, now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_client = FakeClient(now, rows)
    from football.product.soccerway_recovery import recover_soccerway_results

    recover_soccerway_results(sync, recover_client, limit=8)
    # A missing final older than every retained Soccerway match reaches the archives.
    connection.execute(
        """UPDATE football.product_fixtures SET status='SCHEDULED',home_score=NULL,away_score=NULL,
               kickoff_at=kickoff_at-interval '400 days'
           WHERE fixture_id=(SELECT fixture_id FROM football.product_fixtures
                             ORDER BY kickoff_at LIMIT 1)"""
    )
    connection.execute(
        """DELETE FROM football.product_team_match_history WHERE fixture_id NOT IN (
               SELECT fixture_id FROM football.product_fixtures WHERE status='FINISHED')"""
    )
    connection.commit()
    client = ArchiveClient(now, rows)
    sleeps: list[float] = []
    ticks = iter(range(0, 10_000, 1))

    summary = backfill_soccerway_history(
        sync,
        client,
        requests_per_hour=1800,
        seconds=3000,
        clock=lambda: float(next(ticks)),
        sleep=sleeps.append,
    )
    assert summary["ended"] == "NO_DUE_RESULT_ROUTES"
    assert f"{ROUTE}-old-a" in client.competition_requests
    assert f"{ROUTE}-old-b" in client.competition_requests
    assert summary["passes"] >= 2 and summary["request_budget"] == 1500
    # Archives are checkpointed: a second run requests nothing.
    again = backfill_soccerway_history(
        sync, client, clock=lambda: float(next(ticks)), sleep=sleeps.append
    )
    assert again["acquisition"]["attempted_requests"] == 0
    # Adaptive freshness: unchanged archives double, changed ones come back in a day.
    assert archive_refresh(None, unchanged=False) == timedelta(days=7)
    assert archive_refresh(timedelta(days=7), unchanged=True) == timedelta(days=14)
    assert archive_refresh(timedelta(days=60), unchanged=True) == timedelta(days=90)
    assert archive_refresh(timedelta(days=60), unchanged=False) == timedelta(days=1)

    # Throttling pauses the run and, repeated, ends it as an explicit blocker.
    connection.execute(
        """UPDATE football.product_provider_refresh_state SET next_attempt_at=clock_timestamp()
           WHERE provider_code='soccerway' AND resource_name LIKE 'competition-results:%%'"""
    )
    connection.commit()
    client.throttle = {ROUTE, f"{ROUTE}-old-a", f"{ROUTE}-old-b"}
    throttled = backfill_soccerway_history(
        sync, client, clock=lambda: float(next(ticks)), sleep=sleeps.append
    )
    assert throttled["ended"] == "SOCCERWAY_HTTP_429"
    assert throttled["pacing"]["rate_limited"] == 3 and sleeps[-2:] == [60.0, 240.0]
    # A throttled page keeps its checkpoint and backs off; nothing was reset.
    state = connection.execute(
        """SELECT failed_requests FROM football.product_provider_refresh_state
           WHERE provider_code='soccerway' AND resource_name=%s""",
        (f"competition-results:{ROUTE}",),
    ).fetchone()
    assert state == (1,)


def test_mapping_repair_records_an_unproven_competition_as_a_resolution_case(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.operational_support import SyncCounts
    from football.product.resolution_cases import case_detail, case_page
    from football.product.soccerway_recovery import _retain, _Run, repair_soccerway_mappings

    from tests.integration.test_soccerway_recovery import TEAMS, _feed, _seed

    now = datetime.now(UTC)
    _seed(connection, tmp_path, now)
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    # Two team names cannot satisfy the old route-discovery name requirement.
    old = now - timedelta(days=30)
    seed = [
        ("Few00001", TEAMS[1], TEAMS[2], old, 1, 0),
        ("Few00002", TEAMS[2], TEAMS[1], old + timedelta(days=3), 0, 0),
    ]
    _retain(
        _Run(sync, FakeClient(now, []), SyncCounts(), {}, set(), {}, {}),
        "fixtures-few",
        _response("few", _feed(seed)),
    )
    connection.commit()

    summary = repair_soccerway_mappings(sync, SyncCounts())

    assert summary["checked"] == 1 and summary["applied"] == 0
    page = case_page(connection, "identity", {"kind": "provider_competition"})
    keys = [item["case_key"] for item in page["items"]]
    assert keys == ["provider_competition:soccerway:TstLg001"]
    detail = case_detail(connection, tmp_path, keys[0])
    assert detail["status"] == "UNRESOLVED" and detail["unbound_observations"] == 2
    assert detail["guidance"]["owner"] == "Schedule corroboration"
    assert connection.execute(
        "SELECT count(*) FROM football.competition_provider_mappings m "
        "JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'"
    ).fetchone() == (0,)


def test_listing_day_outside_the_window_is_never_requested(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    sync, _, match, kickoff, rows = live_fixture(connection, tmp_path, now)

    class Closed(LiveClient):
        def requestable(self, day: date) -> bool:
            return False

    client = Closed(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    clock = FakeClock(now)
    summary = run_soccerway_live(sync, client, clock=clock, sleep=clock.sleep)
    assert client.listing_requests == [] and summary["change_requests"] == 0
    assert summary["ended"] == "TARGETS_NOT_LISTED"


def test_scoped_backfill_retains_full_evidence_and_only_writes_selected_utc_dates(
    connection: psycopg.Connection[Any], tmp_path: Path, score_only_backfill: None
) -> None:
    from football.product.operational_support import SyncCounts
    from football.product.soccerway_recovery import _retain, _Run, backfill_soccerway_history

    from tests.integration.test_soccerway_recovery import _schedule, _seed

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]
    # Another date also needs backfill. Both fixtures share the same provider page.
    excluded, included = fixtures[-2:]
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='SCHEDULED',home_score=NULL,away_score=NULL
           WHERE fixture_id=%s""",
        (excluded,),
    )
    connection.execute(
        "DELETE FROM football.product_team_match_history WHERE fixture_id=%s", (excluded,)
    )
    connection.commit()
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    client = FakeClient(now, rows)
    day = rows[-1][3].date()
    # Prime route discovery with just the target match and no admission.
    _retain(
        _Run(sync, client, SyncCounts(), {}, set(), {}, {}, bounds=(rows[-1][3], rows[-1][3])),
        "scoped-test-listing",
        _response(ROUTE, _feed_rows(rows[-1:])),
    )
    before = connection.execute(
        "SELECT * FROM football.product_fixtures WHERE fixture_id=%s", (excluded,)
    ).fetchone()
    connection.commit()

    result = backfill_soccerway_history(sync, client, dates=(day, day), clock=lambda: 0.0)
    assert result["full_history"] is False
    assert result["corroboration"]["TstLg001"]["reason"] == "ALIGNED"
    assert result["remaining_fixtures"] == 0
    assert connection.execute(
        "SELECT status FROM football.product_fixtures WHERE fixture_id=%s", (included,)
    ).fetchone() == ("FINISHED",)
    assert (
        connection.execute(
            "SELECT * FROM football.product_fixtures WHERE fixture_id=%s", (excluded,)
        ).fetchone()
        == before
    )
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s", (excluded,)
    ).fetchone() == (0,)
    assert connection.execute(
        """SELECT canonical_fixture_id FROM football.product_provider_fixture_observations
           WHERE provider_code='soccerway' AND provider_match_id=%s""",
        (rows[-2][0],),
    ).fetchall() == [(None,)]


def test_change_polls_keep_their_schedule_while_housekeeping_runs_between_them(
    connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1162: slow discovery used to add its time to every poll interval."""
    from football.product import soccerway_live

    now = datetime.now(UTC).replace(microsecond=0)
    sync, _target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    clock = FakeClock(now)
    discover = soccerway_live._discover_live_fixtures

    def slow_discovery(session: Any, at: datetime) -> None:
        clock.sleep(8)
        discover(session, at)

    monkeypatch.setattr(soccerway_live, "_discover_live_fixtures", slow_discovery)
    summary = run_soccerway_live(sync, client, seconds=600, clock=clock, sleep=clock.sleep)

    assert summary["ended"] == "SESSION_LIMIT" and summary["retargets"] >= 9
    # Discovery ran in the slack before each due poll, so polls stayed 15 s apart.
    assert summary["poll_interval_target_seconds"] == 15.0
    assert summary["poll_interval_p95_seconds"] == 15
    assert summary["poll_interval_max_seconds"] == 15
    assert summary["cadence_breach"] is False and summary["housekeeping_deferred"] == 0
    assert summary["step_max_seconds"]["discovery"] == 8.0


def test_polls_without_slack_defer_housekeeping_but_never_starve_it(
    connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from football.product import soccerway_live

    now = datetime.now(UTC).replace(microsecond=0)
    sync, _target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    clock = FakeClock(now)

    class SlowFeed(LiveClient):
        def live_changes(self) -> SoccerwayResponse:
            clock.sleep(13)  # 2 s of slack is less than housekeeping needs
            return replace(super().live_changes(), fetched_at=clock())

    client = SlowFeed(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    discoveries: list[datetime] = []
    discover = soccerway_live._discover_live_fixtures

    def counted(session: Any, at: datetime) -> None:
        discoveries.append(at)
        discover(session, at)

    monkeypatch.setattr(soccerway_live, "_discover_live_fixtures", counted)
    summary = run_soccerway_live(sync, client, seconds=900, clock=clock, sleep=clock.sleep)

    assert summary["housekeeping_deferred"] > 0
    # The first pass, then at least one forced pass once deferral reached five minutes.
    assert len(discoveries) >= 2
    gaps = [later - earlier for earlier, later in zip(discoveries, discoveries[1:], strict=False)]
    assert max(gaps) <= timedelta(minutes=6)
    assert summary["cadence_breach"] is False


def test_cadence_breach_is_reported_when_polls_fall_behind() -> None:
    from football.product.soccerway_live import LiveCounts

    counts = LiveCounts()
    counts.target_intervals = [15.0] * 20
    counts.poll_intervals = [15.0] * 10 + [75.0] * 10
    cadence = counts.to_dict()
    assert cadence["poll_interval_p95_seconds"] == 75 and cadence["cadence_breach"] is True
    counts.poll_intervals = [15.0] * 20
    assert counts.to_dict()["cadence_breach"] is False
