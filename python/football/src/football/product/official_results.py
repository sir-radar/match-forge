"""Official result precedence: recover missing results and correct outdated ones (G2).

An admitted official scope's retained snapshot is re-parsed and each final result
is reconciled with MatchForge's canonical fixture:

* Identity: the scope's mapped competition, the official date (one day either
  side, since a date-only kickoff is a local date), and both teams named exactly
  as MatchForge, a provider or a team alias already names them, in the same
  orientation. A name may belong to several teams (provisional duplicates); the
  one fixture between the named sides on that date identifies the match. Two
  candidate fixtures or a reversed orientation is AMBIGUOUS; nothing matching is
  UNMATCHED. No similarity matching.
* Outcome: RECOVER (no canonical final yet), CORRECT (a different final, or the
  same score with an unknown basis), CONFIRMED, STALE (a later official revision
  is already in force), HELD (a review case holds it), BASIS_MISMATCH (extra time
  or penalties on either side) or NOT_APPLICABLE (the fixture is not a played
  match in MatchForge, such as postponed or awarded).
* Holds: an owner decision (held, deferred, evidence requested) or evidence that
  someone other than this writer registered holds the fixture; an approved
  value holds unless it equals the official score. Provider disagreement alone
  never holds an official correction.

Every reconciliation is an immutable decision; the same official revision against
the same canonical state is recorded once, so replays add nothing. RECOVER and
CORRECT apply through the governed path when ``canonical_writes()`` allows it:
the official observation joins the provider observations (its triggers queue
settlement, context, report and serving refresh), the fixture result and team
history change under ``matchforge.official_result_writer``, derived standings
are recalculated, and the application is recorded once. The database then keeps
that result against later non-official writes (``keep_official_*_result``).
Ambiguous, held and conflicting cases are registered as official evidence in the
Resolution Center without blocking anything else.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.contracts.observations_v2 import (
    FixtureObservationV2,
    ResultObservationV2,
    TeamObservationV2,
)
from football.product import result_review
from football.product.derived_standings import DERIVED, calculate_standings
from football.product.domain import sha256_json, stable_id
from football.product.official_source_discovery import normalize
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

WRITER = "agent:official-results"
APPLY = frozenset({"RECOVER", "CORRECT"})
# A kickoff this recent may still be in play; the official final waits.
SETTLE_AFTER = timedelta(hours=3)
_NOT_PLAYED = {"POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED", "INTERRUPTED", "AWARDED"}
_OPEN = {"SCHEDULED", "LIVE", "HALF_TIME"}


@dataclass(frozen=True)
class OfficialResult:
    key: str
    record_key: str
    day: date
    kickoff_at: datetime
    precision: str
    home: str
    away: str
    home_goals: int
    away_goals: int
    score_basis: str
    native_id: str | None


@dataclass(frozen=True)
class Decision:
    outcome: str
    fixture_id: UUID | None
    reason: str
    canonical: tuple[Any, ...] = (None, None, None, None)
    evidence: dict[str, Any] | None = None


def official_results(observations: Iterable[object]) -> list[OfficialResult]:
    """Final results with their fixture date and team names, from one extraction."""
    items = list(observations)
    names = {
        item.team.source_record_key: item.name
        for item in items
        if isinstance(item, TeamObservationV2)
    }
    finals = {
        item.fixture.source_record_key: item
        for item in items
        if isinstance(item, ResultObservationV2)
        and item.status == "FINISHED"
        and item.home_goals is not None
        and item.away_goals is not None
    }
    results = []
    for item in items:
        if not isinstance(item, FixtureObservationV2):
            continue
        record = item.fixture.source_record_key
        final = finals.get(record)
        home = names.get(item.home_team.source_record_key)
        away = names.get(item.away_team.source_record_key)
        if final is None or home is None or away is None or record is None:
            continue
        native = item.fixture.provider_native_id
        day = item.kickoff_at.date() if item.kickoff_precision == "DATE_ONLY" else None
        local = day or item.kickoff_at.date()
        key = f"native:{native}" if native else f"{local}|{normalize(home)}|{normalize(away)}"
        assert final.home_goals is not None and final.away_goals is not None
        results.append(
            OfficialResult(
                key=key,
                record_key=record,
                day=local,
                kickoff_at=item.kickoff_at,
                precision=item.kickoff_precision,
                home=home,
                away=away,
                home_goals=final.home_goals,
                away_goals=final.away_goals,
                score_basis=final.score_basis,
                native_id=native,
            )
        )
    return results


def team_names(connection: Connection[Any], competition_id: UUID) -> dict[str, set[UUID]]:
    """Names MatchForge or its providers use for the competition's teams."""
    rows = connection.execute(
        """WITH teams AS (
               SELECT home_team_id AS team_id FROM football.product_fixtures
                WHERE competition_id=%(c)s
               UNION SELECT away_team_id FROM football.product_fixtures
                WHERE competition_id=%(c)s)
           SELECT t.team_id, t.name FROM football.product_teams t JOIN teams USING (team_id)
           UNION
           SELECT f.home_team_id, o.provider_home_team_name
             FROM football.product_provider_fixture_observations o
             JOIN football.product_fixtures f ON f.fixture_id=o.canonical_fixture_id
            WHERE f.competition_id=%(c)s AND o.provider_home_team_name IS NOT NULL
           UNION
           SELECT f.away_team_id, o.provider_away_team_name
             FROM football.product_provider_fixture_observations o
             JOIN football.product_fixtures f ON f.fixture_id=o.canonical_fixture_id
            WHERE f.competition_id=%(c)s AND o.provider_away_team_name IS NOT NULL
           UNION
           SELECT a.team_id, a.normalized_name FROM football.product_team_aliases a
             JOIN teams USING (team_id)""",
        {"c": competition_id},
    ).fetchall()
    names: dict[str, set[UUID]] = defaultdict(set)
    for team_id, name in rows:
        if key := normalize(name):
            names[key].add(team_id)
    return names


def _candidates(
    connection: Connection[Any],
    competition_id: UUID,
    result: OfficialResult,
    home: set[UUID],
    away: set[UUID],
) -> list[UUID]:
    rows = connection.execute(
        """SELECT fixture_id FROM football.product_fixtures
            WHERE competition_id=%s AND home_team_id = ANY(%s) AND away_team_id = ANY(%s)
              AND kickoff_at >= %s AND kickoff_at < %s
            ORDER BY fixture_id""",
        (
            competition_id,
            list(home),
            list(away),
            datetime.combine(result.day - timedelta(days=1), time.min, tzinfo=UTC),
            datetime.combine(result.day + timedelta(days=2), time.min, tzinfo=UTC),
        ),
    ).fetchall()
    return [row[0] for row in rows]


def identify(
    connection: Connection[Any],
    competition_id: UUID,
    result: OfficialResult,
    names: dict[str, set[UUID]],
) -> Decision | UUID:
    """The one canonical fixture this official result is, or why there is none."""
    home, away = names.get(normalize(result.home), set()), names.get(normalize(result.away), set())
    teams = {"home": result.home, "away": result.away}
    if not home or not away:
        missing = [side for side, found in (("home", home), ("away", away)) if not found]
        return Decision(
            "UNMATCHED",
            None,
            f"No MatchForge team is named {' or '.join(teams[side] for side in missing)}",
            evidence=teams,
        )
    # A name can belong to several teams, usually a verified club and the
    # provisional duplicates other providers created. The fixture decides: a team
    # plays once on a date, so exactly one fixture of the competition between the
    # named sides on that date is the match, whichever of the name's teams it uses.
    # Two such fixtures (a split, duplicated match) stay ambiguous.
    found = _candidates(connection, competition_id, result, home, away)
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        return Decision(
            "AMBIGUOUS",
            None,
            f"{len(found)} MatchForge fixtures match the date and teams",
            evidence=teams | {"candidates": [str(item) for item in found]},
        )
    reversed_ = _candidates(connection, competition_id, result, away, home)
    if reversed_:
        return Decision(
            "AMBIGUOUS",
            None,
            "MatchForge has this pairing with home and away reversed",
            evidence=teams | {"candidates": [str(item) for item in reversed_]},
        )
    return Decision("UNMATCHED", None, f"No MatchForge fixture on {result.day}", evidence=teams)


def _hold(connection: Connection[Any], fixture_id: UUID, goals: tuple[int, int]) -> str | None:
    """Why a review case holds this fixture's official result, if it does.

    The latest owner decision governs: an approval holds unless it approved this
    score; a block, deferral or evidence request holds. Evidence registered by
    anyone but this writer after that decision holds until it is decided.
    Detected provider disagreement alone never holds.
    """
    row = connection.execute(
        """SELECT s.decision_action, s.approved,
                  EXISTS (SELECT 1 FROM football.product_result_review_revisions r
                           WHERE r.case_id=s.case_id AND r.origin='REGISTERED'
                             AND r.submitted_by <> %s
                             AND r.recorded_at > coalesce(s.decided_at, '-infinity'))
             FROM football.product_result_review_status s WHERE s.fixture_id=%s""",
        (WRITER, fixture_id),
    ).fetchone()
    if row is None:
        return None
    action, approved, registered = row
    if action == "APPROVE":
        value = (int(approved["home"]), int(approved["away"])) if approved else None
        if value != goals:
            return f"An approved review value {value} differs"
    elif action in {"BLOCK", "DEFER", "REQUEST_EVIDENCE"}:
        return f"The review decision is {action}"
    if registered:
        return "Registered review evidence awaits a decision"
    return None


def decide(
    connection: Connection[Any],
    fixture_id: UUID,
    result: OfficialResult,
    acquired_at: datetime,
    now: datetime,
) -> Decision:
    status, home, away, basis, kickoff = connection.execute(
        """SELECT status, home_score, away_score, result_score_basis, kickoff_at
             FROM football.product_fixtures WHERE fixture_id=%s FOR UPDATE""",
        (fixture_id,),
    ).fetchone() or (None, None, None, None, None)
    canonical = (status, home, away, basis)
    goals = (result.home_goals, result.away_goals)
    later = connection.execute(
        """SELECT a.home_score, a.away_score FROM football.official_result_applications a
            WHERE a.fixture_id=%s AND a.official_acquired_at > %s
              AND (a.home_score, a.away_score) <> (%s, %s) LIMIT 1""",
        (fixture_id, acquired_at, *goals),
    ).fetchone()
    if later is not None:
        return Decision(
            "STALE", fixture_id, f"A later official revision {later} is in force", canonical
        )
    if result.score_basis != "REGULATION_90" or basis in {"EXTRA_TIME", "PENALTY_SHOOTOUT"}:
        if (home, away, basis) == (*goals, result.score_basis):
            return Decision(
                "CONFIRMED", fixture_id, "Official and MatchForge results agree", canonical
            )
        return Decision(
            "BASIS_MISMATCH",
            fixture_id,
            f"Official {result.score_basis} and MatchForge {basis} results are different facts",
            canonical,
        )
    if status in _NOT_PLAYED:
        return Decision(
            "NOT_APPLICABLE", fixture_id, f"MatchForge records the fixture as {status}", canonical
        )
    if status == "FINISHED" and (home, away) == goals and basis == "REGULATION_90":
        return Decision("CONFIRMED", fixture_id, "Official and MatchForge results agree", canonical)
    if held := _hold(connection, fixture_id, goals):
        return Decision("HELD", fixture_id, held, canonical)
    if status in _OPEN or home is None:
        if kickoff is None or kickoff > now - SETTLE_AFTER:
            return Decision(
                "NOT_APPLICABLE", fixture_id, "The match may still be in play", canonical
            )
        return Decision("RECOVER", fixture_id, "MatchForge has no final result", canonical)
    reason = (
        "Same score; the official record establishes regulation time"
        if (home, away) == goals
        else f"Official {goals[0]}-{goals[1]} replaces {home}-{away}"
    )
    return Decision("CORRECT", fixture_id, reason, canonical)


def _record(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    extraction_id: str,
    result: OfficialResult,
    decision: Decision,
) -> tuple[UUID, bool]:
    status, home, away, basis = decision.canonical
    values = (
        scope["publisher_code"],
        scope["scope_code"],
        snapshot["snapshot_id"],
        extraction_id,
        result.key,
        decision.fixture_id,
        decision.outcome,
        result.home_goals,
        result.away_goals,
        result.score_basis,
        status,
        home,
        away,
        basis,
        decision.reason,
        Jsonb(
            (decision.evidence or {})
            | {"record_key": result.record_key, "home": result.home, "away": result.away}
        ),
    )
    row = connection.execute(
        """INSERT INTO football.official_result_decisions
           (publisher_code, scope_code, snapshot_id, extraction_id, official_match_key,
            fixture_id, outcome, official_home, official_away, score_basis, canonical_status,
            canonical_home, canonical_away, canonical_basis, reason, evidence)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING decision_id""",
        values,
    ).fetchone()
    if row is not None:
        return row[0], True
    existing = connection.execute(
        """SELECT decision_id FROM football.official_result_decisions
            WHERE snapshot_id=%s AND official_match_key=%s
              AND fixture_id IS NOT DISTINCT FROM %s AND outcome=%s
              AND official_home=%s AND official_away=%s
              AND canonical_status IS NOT DISTINCT FROM %s
              AND canonical_home IS NOT DISTINCT FROM %s
              AND canonical_away IS NOT DISTINCT FROM %s
              AND canonical_basis IS NOT DISTINCT FROM %s""",
        (
            snapshot["snapshot_id"],
            result.key,
            decision.fixture_id,
            decision.outcome,
            result.home_goals,
            result.away_goals,
            status,
            home,
            away,
            basis,
        ),
    ).fetchone()
    assert existing is not None
    return existing[0], False


def _source_snapshot(
    connection: Connection[Any], scope: dict[str, Any], snapshot: dict[str, Any]
) -> UUID:
    """Register the official snapshot as a provider source snapshot for provenance."""
    provider = f"official_{scope['publisher_code']}"[:63]
    provider_id = stable_id("provider", provider)
    snapshot_id = stable_id("source-snapshot", provider, scope["scope_code"], snapshot["sha256"])
    connection.execute(
        """INSERT INTO football.providers (id, code, name, source_type)
           VALUES (%s,%s,%s,'http_api') ON CONFLICT (code) DO NOTHING""",
        (provider_id, provider, scope["publisher_name"]),
    )
    connection.execute(
        """INSERT INTO football.source_snapshots (id, provider_id, source_identity, source_revision,
               acquired_at, manifest_path, manifest_sha256, status)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'validated')
           ON CONFLICT (provider_id, source_identity, source_revision) DO NOTHING""",
        (
            snapshot_id,
            provider_id,
            f"{scope['publisher_code']}/{scope['scope_code']}",
            snapshot["sha256"],
            snapshot["acquired_at"],
            snapshot["raw_path"],
            snapshot["sha256"],
        ),
    )
    return snapshot_id


def _observe(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    source_snapshot: UUID,
    fixture_id: UUID,
    result: OfficialResult,
) -> None:
    provider = f"official_{scope['publisher_code']}"[:63]
    semantic = sha256_json(
        {
            "provider": provider,
            "match": result.key,
            "fixture": str(fixture_id),
            "score": [result.home_goals, result.away_goals],
            "basis": result.score_basis,
            "snapshot": snapshot["sha256"],
        }
    )
    connection.execute(
        """INSERT INTO football.product_provider_fixture_observations (
               semantic_sha256, provider_code, provider_match_id, provider_competition_id,
               canonical_fixture_id, source_snapshot_id, kickoff_at, canonical_status,
               provider_status, home_score, away_score, observed_at, stale_after,
               provider_competition_name, provider_home_team_name, provider_away_team_name,
               last_fetched_at, result_score_basis)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'FINISHED','OFFICIAL_FINAL',%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (semantic_sha256) DO NOTHING""",
        (
            semantic,
            provider,
            result.native_id or result.key,
            scope["scope_code"],
            fixture_id,
            source_snapshot,
            result.kickoff_at,
            result.home_goals,
            result.away_goals,
            snapshot["acquired_at"],
            snapshot["acquired_at"] + timedelta(days=1),
            scope["name"],
            result.home,
            result.away,
            snapshot["acquired_at"],
            result.score_basis,
        ),
    )


def _apply_history(
    connection: Connection[Any],
    fixture_id: UUID,
    result: OfficialResult,
    provider: str,
    source: UUID,
) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            """UPDATE football.product_team_match_history
                  SET home_goals=%s, away_goals=%s, source_provider_code=%s, source_snapshot_id=%s
                WHERE fixture_id=%s AND (home_goals, away_goals, source_provider_code)
                      IS DISTINCT FROM (%s, %s, %s)""",
            (
                result.home_goals,
                result.away_goals,
                provider,
                source,
                fixture_id,
                result.home_goals,
                result.away_goals,
                provider,
            ),
        )
        if cursor.rowcount:
            return cursor.rowcount
        cursor.execute(
            """INSERT INTO football.product_team_match_history (
                   fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                   home_goals, away_goals, source_provider_code, source_snapshot_id,
                   source_kickoff_precision)
               SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                      %s, %s, %s, %s, 'EXACT'
                 FROM football.product_effective_fixtures WHERE fixture_id=%s
               ON CONFLICT (fixture_id) DO NOTHING""",
            (result.home_goals, result.away_goals, provider, source, fixture_id),
        )
        return cursor.rowcount


def _apply_standings(connection: Connection[Any], fixture_id: UUID) -> int:
    row = connection.execute(
        """SELECT f.competition_id, m.season_id FROM football.product_fixtures f
             JOIN football.matches m ON m.id=f.fixture_id WHERE f.fixture_id=%s""",
        (fixture_id,),
    ).fetchone()
    if row is None:
        return 0
    sources = {
        source
        for (source,) in connection.execute(
            "SELECT DISTINCT source_provider_code FROM football.product_standings "
            "WHERE competition_id=%s",
            (row[0],),
        )
    }
    # Imported standings stay as published; only a derived table follows results.
    if sources != {DERIVED}:
        return 0
    return calculate_standings(connection, row[0], row[1], datetime.now(UTC))


def apply(
    connection: Connection[Any],
    decision_id: UUID,
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    result: OfficialResult,
    decision: Decision,
) -> bool:
    """Apply one RECOVER or CORRECT decision once; False when canonical state moved on."""
    assert decision.fixture_id is not None
    fixture_id = decision.fixture_id
    if connection.execute(
        "SELECT 1 FROM football.official_result_applications WHERE decision_id=%s", (decision_id,)
    ).fetchone():
        return False
    acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
    connection.execute("SELECT set_config('matchforge.official_result_writer','on',true)")
    provider = f"official_{scope['publisher_code']}"[:63]
    source = _source_snapshot(connection, scope, snapshot)
    _observe(connection, scope, snapshot, source, fixture_id, result)
    status, home, away, basis = decision.canonical
    updated = connection.execute(
        """UPDATE football.product_fixtures
              SET status='FINISHED', home_score=%s, away_score=%s,
                  result_score_basis='REGULATION_90', updated_at=statement_timestamp()
            WHERE fixture_id=%s AND (status, home_score, away_score, result_score_basis)
                  IS NOT DISTINCT FROM (%s, %s, %s, %s)""",
        (result.home_goals, result.away_goals, fixture_id, status, home, away, basis),
    ).rowcount
    if not updated:
        connection.execute("SELECT set_config('matchforge.official_result_writer','',true)")
        return False
    history = _apply_history(connection, fixture_id, result, provider, source)
    standings = _apply_standings(connection, fixture_id)
    connection.execute(
        """INSERT INTO football.official_result_applications
           (decision_id, fixture_id, home_score, away_score, source_snapshot_id,
            official_acquired_at, history_rows, standings_rows)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            decision_id,
            fixture_id,
            result.home_goals,
            result.away_goals,
            source,
            snapshot["acquired_at"],
            history,
            standings,
        ),
    )
    # Secondary finals no longer dispute the official result; release any quarantine.
    connection.execute("SELECT football.refresh_result_quarantine(%s)", (fixture_id,))
    connection.execute("SELECT set_config('matchforge.official_result_writer','',true)")
    return True


_REVIEW_CONFLICT = {
    "AMBIGUOUS": "IDENTITY_UNVERIFIED",
    "HELD": "OFFICIAL_RECORD_CONFLICT",
    "BASIS_MISMATCH": "SCORE_BASIS_CONFLICT",
    "NOT_APPLICABLE": "OFFICIAL_RECORD_CONFLICT",
}


def _review(
    connection: Connection[Any],
    scope: dict[str, Any],
    snapshot: dict[str, Any],
    result: OfficialResult,
    decision: Decision,
) -> int:
    """Register the official result as evidence on each fixture a reviewer must decide."""
    conflict = _REVIEW_CONFLICT.get(decision.outcome)
    if conflict is None or (
        decision.outcome == "NOT_APPLICABLE" and decision.canonical[0] in _OPEN
    ):
        return 0
    fixtures = (
        [UUID(item) for item in (decision.evidence or {}).get("candidates", [])]
        if decision.fixture_id is None
        else [decision.fixture_id]
    )
    evidence = {
        "summary": f"{scope['publisher_name']} reports {result.home} {result.home_goals}-"
        f"{result.away_goals} {result.away} on {result.day}. {decision.reason}.",
        "conflict": conflict,
        "claims": [
            {
                "claim_id": f"official-{scope['publisher_code']}"[:64].replace("_", "-"),
                "source": f"{scope['publisher_name']}: {scope['name']}"[:200],
                "authority": "OFFICIAL",
                "home": result.home_goals,
                "away": result.away_goals,
                "score_basis": result.score_basis,
                "finality": "FINAL",
                "note": "As published by the organizer in its results; appeals are not checked.",
                "citations": [
                    {
                        "url": snapshot["url"],
                        "title": scope["name"][:300],
                        "sha256": snapshot["sha256"],
                        "retrieved_at": snapshot["acquired_at"].isoformat(),
                    }
                ],
            }
        ],
        "authority_scope": f"{scope['publisher_name']}, {scope['name']}"[:500],
        "native_crosswalk": (
            f"Official match {result.native_id}" if result.native_id else "No native match ID"
        ),
    }
    added = 0
    for fixture in fixtures:
        added += int(result_review.register(connection, fixture, evidence, WRITER) is not None)
    return added


def _snapshot(
    connection: Connection[Any], scope: dict[str, Any], snapshot_id: str | None
) -> dict[str, Any] | None:
    """The scope's given snapshot, or its latest one."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """SELECT snapshot_id, url, sha256, raw_path, acquired_at
                 FROM football.official_source_snapshots
                WHERE publisher_code=%s AND scope_code=%s
                  AND (%s::uuid IS NULL OR snapshot_id=%s::uuid)
                ORDER BY acquired_at DESC LIMIT 1""",
            (scope["publisher_code"], scope["scope_code"], snapshot_id, snapshot_id),
        ).fetchone()


def reconcile_scope(
    connection: Connection[Any],
    scope: dict[str, Any],
    data_root: Path,
    *,
    parse: Callable[[bytes, dict[str, Any]], tuple[list[object], str]],
    allowed: bool,
    now: datetime | None = None,
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    """Reconcile one official snapshot (the latest by default); apply RECOVER/CORRECT if allowed.

    ``parse`` returns the observations and the extraction ID for retained bytes.
    Each official result is decided and applied in its own transaction.
    """
    summary: dict[str, Any] = {"applied": 0, "decisions": 0, "replayed": 0, "reviews": 0}
    outcomes: dict[str, int] = defaultdict(int)
    if scope.get("competition_id") is None or scope.get("score_basis") is None:
        return summary | {"skipped": "The scope has no mapped competition and score basis"}
    snapshot = _snapshot(connection, scope, snapshot_id)
    if snapshot is None:
        return summary | {"skipped": "No retained snapshot"}
    raw = (data_root / snapshot["raw_path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != snapshot["sha256"]:
        raise ValueError(f"Snapshot {snapshot['snapshot_id']} bytes do not match their checksum")
    observations, extraction_id = parse(raw, snapshot)
    names = team_names(connection, scope["competition_id"])
    moment = now or datetime.now(UTC)
    for result in official_results(observations):
        with connection.transaction():
            identified = identify(connection, scope["competition_id"], result, names)
            if isinstance(identified, Decision):
                decision = identified
            else:
                decision = decide(connection, identified, result, snapshot["acquired_at"], moment)
            decision_id, new = _record(connection, scope, snapshot, extraction_id, result, decision)
            outcomes[decision.outcome] += 1
            summary["decisions" if new else "replayed"] += 1
            if new:
                summary["reviews"] += _review(connection, scope, snapshot, result, decision)
            if allowed and decision.outcome in APPLY:
                summary["applied"] += int(
                    apply(connection, decision_id, scope, snapshot, result, decision)
                )
    return summary | {
        "outcomes": dict(outcomes),
        "snapshot_id": str(snapshot["snapshot_id"]),
        "canonical_writes": "APPLIED" if allowed else "PLANNED",
    }
