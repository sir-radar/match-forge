"""ProductFixtureRescheduleV1 on a disposable database.

A postponed or stale copy resolves into the final of the same league match played on
another date; every guard that admits a second meeting keeps both fixtures served.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.fixture_reschedule import (
    RESOLUTION_VERSION,
    assess,
    resolve_reschedules,
    reverse,
)
from psycopg import Connection

from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    LEAGUE,
    OPPONENTS_A,
    PROVIDER_A,
    PROVIDER_B,
    SEASON,
    SNAPSHOTS,
    SPURS_A,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database

NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
POSTPONED_AT = NOW - timedelta(days=10)
CODES = {PROVIDER_A: "same_event_a", PROVIDER_B: "same_event_b"}


@pytest.fixture
def c() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _fixture(
    c: Connection[Any],
    number: int,
    kickoff: datetime,
    status: str,
    *,
    score: tuple[int, int] | None = None,
    home: UUID = SPURS_A,
    away: UUID = IPSWICH_A,
    provider: UUID | None = None,
    native: str | None = None,
    round_name: str | None = None,
    identity: str = "VERIFIED",
) -> UUID:
    fixture = UUID(int=52000 + number)
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, LEAGUE, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,result_score_basis,
               forecast_availability,updated_at,identity_status,round_name)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'NOT_ENOUGH_HISTORY',%s,%s,%s)""",
        (
            fixture, LEAGUE, home, away, kickoff, status, *(score or (None, None)),
            "REGULATION_90" if score else "UNKNOWN", kickoff, identity, round_name,
        ),
    )  # fmt: skip
    if provider is not None:
        c.execute(
            """INSERT INTO football.match_provider_mappings (match_id,provider_id,
                   provider_match_id,first_seen_at,last_seen_at,mapping_method,
                   mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
            (fixture, provider, native or str(number), kickoff, kickoff, SNAPSHOTS[provider]),
        )
    return fixture


def _observe(
    c: Connection[Any],
    provider: UUID,
    native: str,
    kickoff: datetime,
    status: str,
    score: tuple[int, int] | None = None,
) -> None:
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations
           (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
            source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,
            provider_home_team_id,provider_away_team_id,observed_at,stale_after,last_fetched_at)
           VALUES (md5(%s)||md5(%s),%s,%s,'league',%s,%s,%s,%s,%s,'home','away',%s,%s,%s)""",
        (
            native, status, CODES[provider], native, SNAPSHOTS[provider], kickoff, status,
            *(score or (None, None)), NOW, NOW, NOW,
        ),
    )  # fmt: skip


def _served(c: Connection[Any], fixture: UUID) -> bool:
    row = c.execute(
        "SELECT count(*) FROM football.product_serving_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone()
    assert row is not None
    return bool(row[0])


def _outcome(c: Connection[Any], fixture: UUID) -> str | None:
    decisions = assess(c, fixture_ids=[fixture])
    assert len(decisions) == 1
    return decisions[0].refusal


def test_postponed_copy_resolves_into_its_replay_and_reverses(c: Connection[Any]) -> None:
    copy = _fixture(c, 1, POSTPONED_AT, "POSTPONED", provider=PROVIDER_A, native="old")
    _observe(c, PROVIDER_A, "old", POSTPONED_AT, "POSTPONED")
    replay = _fixture(c, 2, POSTPONED_AT + timedelta(days=3), "FINISHED", score=(2, 1),
                      provider=PROVIDER_A, native="new")  # fmt: skip
    c.commit()

    assert resolve_reschedules(c) == 1
    row = c.execute(
        """SELECT representative_fixture_id,resolution_version,evidence_json->>'member_status'
           FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
        (copy,),
    ).fetchone()
    assert row == (replay, RESOLUTION_VERSION, "POSTPONED")
    assert not _served(c, copy) and _served(c, replay)
    assert resolve_reschedules(c) == 0

    assert reverse(c, [copy]) == 1
    assert _served(c, copy)


def test_stale_copy_resolves_when_its_own_native_moved_with_the_same_score(
    c: Connection[Any],
) -> None:
    played = POSTPONED_AT + timedelta(days=1, hours=2)
    copy = _fixture(c, 1, POSTPONED_AT, "SCHEDULED", provider=PROVIDER_A, native="moved")
    _observe(c, PROVIDER_A, "moved", played, "FINISHED", (1, 0))
    final = _fixture(c, 2, played, "FINISHED", score=(1, 0), provider=PROVIDER_B)
    c.commit()

    assert resolve_reschedules(c) == 1
    assert not _served(c, copy) and _served(c, final)


@pytest.mark.parametrize("final_identity", ["VERIFIED", "PROVISIONAL"])
def test_forecasts_on_a_stale_copy_follow_it_or_hold_it(
    c: Connection[Any], final_identity: str
) -> None:
    """Absorbed forecasts are served under a verified final, judged by its real kickoff."""
    played = POSTPONED_AT + timedelta(days=1, hours=2)
    copy = _fixture(c, 1, POSTPONED_AT, "SCHEDULED", provider=PROVIDER_A, native="moved")
    _observe(c, PROVIDER_A, "moved", played, "FINISHED", (1, 0))
    final = _fixture(c, 2, played, "FINISHED", score=(1, 0), provider=PROVIDER_B,
                     identity=final_identity)  # fmt: skip
    early = forecast(c, copy, POSTPONED_AT - timedelta(days=1))
    # Issued after the real kickoff (as legacy rows on a copy whose kickoff was stale
    # were): never pre-match. The insert guard would refuse it today, so bypass it.
    c.execute("SET session_replication_role = replica")
    forecast(c, copy, played + timedelta(hours=1))
    c.execute("SET session_replication_role = DEFAULT")
    c.commit()

    if final_identity == "PROVISIONAL":
        assert _outcome(c, copy) == "FORECASTS_ON_COPY_FINAL_UNVERIFIED"
        assert resolve_reschedules(c) == 0
        assert _served(c, copy) and _served(c, final)
        return
    assert resolve_reschedules(c) == 1
    assert not _served(c, copy) and _served(c, final)
    assert c.execute(
        "SELECT forecast_id,origin_fixture_id FROM football.product_prematch_forecasts "
        "WHERE fixture_id=%s",
        (final,),
    ).fetchall() == [(early, copy)]
    performance = c.execute(
        "SELECT fixture_id,forecast_id FROM football.product_performance_forecasts(%s,0)",
        ([LEAGUE],),
    ).fetchall()
    assert performance == [(final, early)]

    assert reverse(c, [copy]) == 1
    assert c.execute(
        "SELECT count(*) FROM football.product_fixture_successors WHERE member_fixture_id=%s",
        (copy,),
    ).fetchone() == (0,)


@pytest.mark.parametrize(
    ("setup", "refusal"),
    [
        ("score", "COPY_FINAL_SCORE_DIFFERS:same_event_a"),
        ("two_events", "PROVIDER_LISTS_TWO_EVENTS:same_event_a"),
        ("upcoming", "COPY_STILL_UPCOMING:same_event_a"),
        ("round", "ROUND_CONFLICT"),
        ("repeats", "COMPETITION_REPEATS_MEETINGS"),
        ("too_far", "OUTSIDE_SCHEDULED_WINDOW"),
        ("before", "FINAL_BEFORE_POSTPONEMENT"),
    ],
)
def test_anything_that_allows_a_second_meeting_keeps_both_served(
    c: Connection[Any], setup: str, refusal: str
) -> None:
    status = "POSTPONED" if setup == "before" else "SCHEDULED"
    copy = _fixture(c, 1, POSTPONED_AT, status, provider=PROVIDER_A, native="copy",
                    round_name="Regular Season - 8" if setup == "round" else None)  # fmt: skip
    played = {
        "too_far": POSTPONED_AT + timedelta(days=8),
        "before": POSTPONED_AT - timedelta(days=9),
    }.get(setup, POSTPONED_AT + timedelta(days=1))
    final = _fixture(
        c, 2, played, "FINISHED", score=(2, 0),
        provider=PROVIDER_A if setup == "two_events" else PROVIDER_B,
        round_name="Regular Season - 9" if setup == "round" else None,
    )  # fmt: skip
    if setup == "score":
        _observe(c, PROVIDER_A, "copy", played, "FINISHED", (0, 2))
    elif setup == "two_events":
        _observe(c, PROVIDER_A, "copy", POSTPONED_AT, "SCHEDULED")
    elif setup == "upcoming":
        _observe(c, PROVIDER_A, "copy", NOW + timedelta(days=5), "SCHEDULED")
    elif setup == "repeats":
        # Another pair of this league met twice, on one side, in one season.
        _fixture(c, 3, POSTPONED_AT - timedelta(days=60), "FINISHED", score=(1, 1),
                 home=OPPONENTS_A[0], away=OPPONENTS_A[1])  # fmt: skip
        _fixture(c, 4, POSTPONED_AT - timedelta(days=20), "FINISHED", score=(0, 1),
                 home=OPPONENTS_A[0], away=OPPONENTS_A[1])  # fmt: skip
    c.commit()

    assert _outcome(c, copy) == refusal
    assert resolve_reschedules(c) == 0
    assert _served(c, copy) and _served(c, final)


def test_a_third_meeting_or_a_recent_copy_is_never_assessed_as_a_twin(c: Connection[Any]) -> None:
    copy = _fixture(c, 1, POSTPONED_AT, "SCHEDULED")
    _fixture(c, 2, POSTPONED_AT + timedelta(days=1), "FINISHED", score=(2, 0))
    _fixture(c, 3, POSTPONED_AT + timedelta(days=90), "SCHEDULED")
    recent = _fixture(c, 4, NOW - timedelta(hours=6), "SCHEDULED", home=IPSWICH_A, away=SPURS_A)
    c.commit()

    assert _outcome(c, copy) == "OTHER_SAME_ORIENTATION_FIXTURES"
    assert assess(c, fixture_ids=[recent]) == []


@pytest.mark.parametrize("proof", ["native", "round", None])
def test_outside_a_league_only_positive_proof_resolves_a_copy(
    c: Connection[Any], proof: str | None
) -> None:
    c.execute(
        "UPDATE football.product_competitions SET competition_type='CUP' WHERE competition_id=%s",
        (LEAGUE,),
    )
    played = POSTPONED_AT + timedelta(days=1)
    rounds = "Quarter-finals" if proof == "round" else None
    copy = _fixture(c, 1, POSTPONED_AT, "SCHEDULED", provider=PROVIDER_A, native="copy",
                    round_name=rounds)  # fmt: skip
    if proof == "native":
        _observe(c, PROVIDER_A, "copy", played, "FINISHED", (2, 0))
    final = _fixture(c, 2, played, "FINISHED", score=(2, 0), provider=PROVIDER_B,
                     round_name=rounds)  # fmt: skip
    c.commit()

    if proof is None:
        assert _outcome(c, copy) == "NO_POSITIVE_PROOF_OUTSIDE_LEAGUE"
        assert resolve_reschedules(c) == 0
        assert _served(c, copy)
    else:
        assert resolve_reschedules(c) == 1
        assert not _served(c, copy) and _served(c, final)


def test_the_copys_own_native_proves_a_meeting_in_a_repeating_league(c: Connection[Any]) -> None:
    _fixture(c, 3, POSTPONED_AT - timedelta(days=60), "FINISHED", score=(1, 1),
             home=OPPONENTS_A[0], away=OPPONENTS_A[1])  # fmt: skip
    _fixture(c, 4, POSTPONED_AT - timedelta(days=20), "FINISHED", score=(0, 1),
             home=OPPONENTS_A[0], away=OPPONENTS_A[1])  # fmt: skip
    played = POSTPONED_AT + timedelta(days=2)
    copy = _fixture(c, 1, POSTPONED_AT, "SCHEDULED", provider=PROVIDER_A, native="copy")
    _observe(c, PROVIDER_A, "copy", played, "FINISHED", (3, 1))
    _fixture(c, 2, played, "FINISHED", score=(3, 1), provider=PROVIDER_B)
    c.commit()

    assert resolve_reschedules(c) == 1
    assert not _served(c, copy)


def test_a_postponed_round_placeholder_resolves_into_the_earlier_played_match(
    c: Connection[Any],
) -> None:
    copy = _fixture(c, 1, POSTPONED_AT, "POSTPONED", provider=PROVIDER_A, native="placeholder")
    _observe(c, PROVIDER_A, "placeholder", POSTPONED_AT, "POSTPONED")
    played = _fixture(c, 2, POSTPONED_AT - timedelta(days=2), "FINISHED", score=(1, 1),
                      provider=PROVIDER_B)  # fmt: skip
    c.commit()

    assert resolve_reschedules(c) == 1
    assert not _served(c, copy) and _served(c, played)


def test_one_failing_copy_holds_only_itself_and_resolves_on_retry(
    c: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A batch that fails is written copy by copy; only the failing copy is held."""
    from football.product import fixture_reschedule

    copies = []
    for number, home in ((1, SPURS_A), (3, OPPONENTS_A[0])):
        copy = _fixture(c, number, POSTPONED_AT, "POSTPONED", home=home, provider=PROVIDER_A,
                        native=f"old{number}")  # fmt: skip
        _observe(c, PROVIDER_A, f"old{number}", POSTPONED_AT, "POSTPONED")
        _fixture(c, number + 1, POSTPONED_AT + timedelta(days=3), "FINISHED", score=(2, 1),
                 home=home, provider=PROVIDER_A, native=f"new{number}")  # fmt: skip
        copies.append(copy)
    c.commit()
    write = fixture_reschedule._write

    def refused(db: Connection[Any], decision: Any) -> bool:
        if decision.member == copies[0]:
            raise psycopg.errors.CheckViolation("would be hidden with its dependents")
        return write(db, decision)

    monkeypatch.setattr(fixture_reschedule, "_write", refused)
    # Without a failure list a caller keeps today's behaviour: the error is raised.
    with pytest.raises(psycopg.errors.CheckViolation):
        resolve_reschedules(c)
    assert _served(c, copies[0]) and _served(c, copies[1])
    failures: list[dict[str, Any]] = []
    assert resolve_reschedules(c, failures=failures) == 1
    assert [(f["stage"], f["class"], f["fixture_ids"]) for f in failures] == [
        ("reschedule", "DATABASE_REJECTED", [str(copies[0])])]  # fmt: skip
    assert _served(c, copies[0]) and not _served(c, copies[1])
    monkeypatch.setattr(fixture_reschedule, "_write", write)
    assert resolve_reschedules(c, failures=failures) == 1 and len(failures) == 1
    assert resolve_reschedules(c, failures=failures) == 0 and not _served(c, copies[0])
