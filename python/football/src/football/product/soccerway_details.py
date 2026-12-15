"""Post-match Soccerway enrichment through the operational provider resource store."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import islice
from typing import Any
from urllib.error import URLError
from uuid import UUID

from football.contracts.observations import ObservationProvenance, ObservationTime
from football.contracts.observations_v2 import (
    EventObservationV2,
    ExpectedGoalsObservationV2,
    LineupObservationV2,
    TeamStatisticObservationV2,
)
from football.contracts.observations_v3 import PlayerStatisticObservationV3
from football.identity.names import fold
from football.product.domain import stable_id
from football.product.history_requests import HistoryDeferred
from football.product.live_resources import SAME_FEED
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import DetailCounts
from football.providers.base import ProviderFetchError
from football.providers.normalization.common import NormalizationContext, NormalizationResult
from football.providers.normalization.pipeline import normalize_resource
from football.providers.pitchapi import PitchApiFixture
from football.providers.soccerway import STAGES, SoccerwayClient, SoccerwayResponse
from football.providers.sources.contracts import ProviderPayload
from football.providers.sources.soccerway import DetailFeed, SoccerwayMatchDetail
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks
from football.storage.raw import ImmutableFileStore

_OUTCOMES = {
    "statistics": "NORMALIZED_STATISTICS",
    "events": "NORMALIZED_EVENTS",
    "lineups": "LINEUPS",
    "summary": "MATCH_DETAILS",
    "player_statistics": "PLAYER_RATINGS",
}
_METADATA = frozenset({"contract", "provenance", "time", "versions", "fixture", "team", "player"})
_PLAYED = {code for code, (status, _, _) in STAGES.items() if status == "FINISHED"}

# Match bindings are indexed by provider/native ID. The effective fixture view
# supplies the representative and keeps hidden members out of the backlog.
_TARGETS = """
SELECT f.fixture_id, m.provider_match_id, f.kickoff_at,
       state.last_success_at, state.next_attempt_at, state.last_error
FROM football.match_provider_mappings m
JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
JOIN football.product_effective_fixtures f ON f.fixture_id=m.match_id
LEFT JOIN football.product_provider_refresh_state state
  ON state.provider_code=p.code AND state.resource_name='rich-match:' || m.provider_match_id
WHERE m.valid_to IS NULL AND m.mapping_confidence=1
  AND m.mapping_method IN ('explicit_crosswalk','manual','deterministic')
  AND f.status='FINISHED' AND f.identity_status='VERIFIED'
  AND f.kickoff_at <= statement_timestamp()
  AND (%(start)s::timestamptz IS NULL OR f.kickoff_at >= %(start)s)
  AND (%(end)s::timestamptz IS NULL OR f.kickoff_at <= %(end)s)
  AND NOT EXISTS (
      SELECT 1 FROM football.match_provider_mappings other
      WHERE other.provider_id=m.provider_id AND other.match_id=m.match_id
        AND other.valid_to IS NULL AND other.mapping_confidence=1 AND other.id<>m.id)
  AND NOT EXISTS (
      SELECT 1 FROM football.fixture_identity_resolutions r
      WHERE r.member_fixture_id=f.fixture_id AND r.active
        AND r.representative_fixture_id<>r.member_fixture_id)
"""

_SOURCE = """
SELECT provider_match_id, provider_competition_id,
       provider_home_team_id, provider_away_team_id,
       provider_home_team_name, provider_away_team_name,
       kickoff_at, canonical_status, provider_status,
       home_score, away_score, match_minute, added_time, period,
       source_updated_at, observed_at, provider_competition_name,
       source_snapshot_id, result_score_basis
FROM football.product_provider_fixture_observations
WHERE provider_code='soccerway' AND provider_match_id=%s
  AND (canonical_fixture_id=%s OR canonical_fixture_id IS NULL)
  AND provider_home_team_id IS NOT NULL
  AND provider_away_team_id IS NOT NULL AND provider_home_team_name IS NOT NULL
  AND provider_away_team_name IS NOT NULL
ORDER BY (canonical_status='FINISHED') DESC, observed_at DESC, observation_id DESC LIMIT 1
"""


@dataclass(slots=True)
class RichDetailCounts:
    requests: int = 0
    fixtures: int = 0
    resources: dict[str, set[UUID]] = field(default_factory=dict)
    findings: Counter[str] = field(default_factory=Counter)
    errors: Counter[str] = field(default_factory=Counter)
    blocked: bool = False


@dataclass(frozen=True, slots=True)
class SoccerwayDetailTarget:
    fixture: UUID
    native_id: str
    kickoff: datetime
    last_success: datetime | None
    next_attempt: datetime | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class _Match:
    target: SoccerwayDetailTarget
    row: PitchApiFixture
    detail: SoccerwayMatchDetail
    page_snapshot: UUID
    listing_snapshot: UUID
    lineup_snapshot: UUID | None = None


def due_soccerway_details(
    sync: OperationalProviderSync,
    bounds: tuple[datetime | None, datetime | None] | None,
    limit: int,
) -> Iterator[SoccerwayDetailTarget]:
    """Select a bounded batch lazily so interleaving reuses a single backlog query."""
    start, end = bounds if bounds else (None, None)
    rows = sync.connection.execute(
        _TARGETS
        + """ AND (state.next_attempt_at IS NULL OR state.next_attempt_at <= statement_timestamp())
            ORDER BY (state.last_error IS DISTINCT FROM 'RICH_FIXTURE_INTERRUPTED'),
                     state.last_attempt_at NULLS FIRST, f.kickoff_at DESC, f.fixture_id
            LIMIT %(limit)s""",
        {"start": start, "end": end, "limit": limit},
    ).fetchall()
    sync.connection.commit()
    yield from (SoccerwayDetailTarget(*values) for values in rows)


def recover_soccerway_details(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    *,
    targets: Iterator[SoccerwayDetailTarget],
    limit: int,
    spent: Callable[[], bool],
    counts: RichDetailCounts,
    on_request: Callable[[], None],
    historical_freshness: Callable[[timedelta | None], timedelta],
) -> None:
    for target in islice(targets, limit):
        if spent():
            break
        name = "rich-match:" + target.native_id
        claimed = sync._claim_refresh(name)
        if claimed is None:
            continue
        before = counts.requests
        error: str | None = None
        try:
            complete = _recover_match(sync, client, target, spent, counts, on_request)
        except HistoryDeferred as failure:
            _complete(
                sync,
                name,
                claimed,
                counts.requests - before,
                str(failure),
                retry_after=failure.until,
            )
            raise
        except (ProviderFetchError, ValueError) as failure:
            error = str(failure).splitlines()[0]
            counts.errors[error] += 1
            complete = False
        if complete:
            counts.fixtures += 1
            fresh_for = (
                timedelta(days=1)
                if target.kickoff > datetime.now(UTC) - timedelta(days=1)
                else historical_freshness(_previous_freshness(target))
            )
        else:
            fresh_for = timedelta(minutes=30) if error else sync.stale_after
        _complete(
            sync,
            name,
            claimed,
            counts.requests - before,
            error or (None if complete else "RICH_FIXTURE_INTERRUPTED"),
            fresh_for,
        )
        if error and ("HTTP 403" in error or "HTTP 429" in error):
            counts.blocked = True
            break


def _previous_freshness(target: SoccerwayDetailTarget) -> timedelta | None:
    if target.last_success is not None and target.next_attempt is not None:
        return target.next_attempt - target.last_success
    return None


def _complete(
    sync: OperationalProviderSync,
    name: str,
    claimed: datetime,
    requested: int,
    error: str | None,
    delay: timedelta | None = None,
    *,
    retry_after: datetime | None = None,
) -> None:
    sync._complete_refresh(
        name,
        claimed,
        DetailCounts(attempted_requests=requested, failed_requests=int(error is not None)),
        error=error,
        retry_after=retry_after,
        retry_delay=delay,
    )


def _recover_match(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    target: SoccerwayDetailTarget,
    spent: Callable[[], bool],
    counts: RichDetailCounts,
    on_request: Callable[[], None],
) -> bool:
    source = sync.connection.execute(_SOURCE, (target.native_id, target.fixture)).fetchone()
    sync.connection.commit()
    if source is None:
        raise ValueError("No bound Soccerway played fixture observation")
    row = sync._retained_fixture(source)
    page, page_snapshot = _match_page(sync, client, target, counts, on_request)
    detail = client.match_detail(page)
    _verify_page(row, detail)
    match = _Match(target, row, detail, page_snapshot, source[17])
    player_teams: dict[str, str] = {}
    failure = None
    for family in detail.feeds:
        name = f"rich-match:{target.native_id}:{family}"
        previous = _completed_feed(sync, client, match, name, family)
        if previous is not None:
            if family == "lineups":
                player_teams = _lineup_teams(_normalize(match, previous, family, {}))
                match = replace(match, lineup_snapshot=_snapshot_id(previous))
            continue
        if spent():
            return False
        counts.requests += 1
        on_request()
        feed = _fetch_detail(partial(client.detail_feed, page, family), f"RICH_FEED:{family}")
        result = _normalize(match, feed, family, player_teams)
        if _record_feed(sync, client, match, feed, family, result, name, counts):
            if family == "lineups":
                player_teams = _lineup_teams(result)
                match = replace(match, lineup_snapshot=_snapshot_id(feed))
        else:
            failure = f"RICH_FEED:{family}: response failed the source contract"
    if failure:
        raise ValueError(failure)
    return True


def _record_feed(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    match: _Match,
    feed: ProviderPayload,
    family: DetailFeed,
    result: NormalizationResult,
    name: str,
    counts: RichDetailCounts,
) -> bool:
    counts.findings.update(f.rule_code for f in result.findings if f.severity != "INFO")
    if _publish(sync, client, match, feed, family, result):
        counts.resources.setdefault(family, set()).add(match.target.fixture)
    if _invalid_resource(result):
        return False
    _record_feed_checkpoint(sync, name)
    return True


def _invalid_resource(result: NormalizationResult) -> bool:
    return not result.observations and any(
        finding.severity in {"FATAL", "QUARANTINE"} for finding in result.findings
    )


def _fetch_detail(fetch: Callable[[], ProviderPayload], stage: str) -> ProviderPayload:
    try:
        return fetch()
    except HistoryDeferred:
        raise
    except ProviderFetchError as error:
        cause = error.__cause__
        if isinstance(cause, URLError) and isinstance(cause.reason, OSError):
            cause = cause.reason
        reason = f" ({type(cause).__name__})" if cause else ""
        raise ProviderFetchError(f"{stage}: {error}{reason}") from error


def _match_page(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    target: SoccerwayDetailTarget,
    counts: RichDetailCounts,
    on_request: Callable[[], None],
) -> tuple[ProviderPayload, UUID]:
    key = "match/" + target.native_id
    error = target.last_error or ""
    if error == "RICH_FIXTURE_INTERRUPTED" or error.startswith("RICH_FEED:"):
        cached = _retained_payload(sync, key)
        if cached is not None:
            return cached
    counts.requests += 1
    on_request()
    page = _fetch_detail(lambda: client.match_page(target.native_id), "RICH_PAGE")
    snapshot = sync._record_response(key, client.retained_detail(page))
    sync.connection.commit()
    return page, snapshot


def _retained_payload(
    sync: OperationalProviderSync, key: str
) -> tuple[ProviderPayload, UUID] | None:
    row = sync.connection.execute(
        """SELECT s.id, s.manifest_path, s.manifest_sha256, s.acquired_at, r.media_type
           FROM football.source_snapshots s
           JOIN football.providers p ON p.id=s.provider_id AND p.code='soccerway'
           JOIN football.source_resources r ON r.source_snapshot_id=s.id AND r.provider_path=%s
           WHERE s.source_identity=%s AND s.status='validated'
             AND s.acquired_at > clock_timestamp() - interval '12 hours'
           ORDER BY s.acquired_at DESC LIMIT 1""",
        (key, key),
    ).fetchone()
    sync.connection.commit()
    if row is None:
        return None
    snapshot, path, checksum, acquired_at, media_type = row
    file = ImmutableFileStore(sync.data_root).path_for(path)
    if not file.is_file():
        return None
    payload = ProviderPayload(
        provider="soccerway",
        resource_key=key,
        acquired_at=acquired_at,
        raw=file.read_bytes(),
        media_type=media_type,
    )
    if payload.sha256 != checksum:
        raise ValueError("Soccerway retained match resource checksum changed")
    return payload, snapshot


def _completed_feed(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    match: _Match,
    name: str,
    family: DetailFeed,
) -> ProviderPayload | None:
    row = sync.connection.execute(
        """SELECT last_success_at FROM football.product_provider_refresh_state
           WHERE provider_code='soccerway' AND resource_name=%s
             AND last_success_at > coalesce(%s, '-infinity'::timestamptz)
             AND last_success_at > clock_timestamp() - interval '12 hours'""",
        (name, match.target.last_success),
    ).fetchone()
    sync.connection.commit()
    if row is None:
        return None
    retained = _retained_payload(sync, client.detail_resource_key(match.target.native_id, family))
    return retained[0] if retained else None


def _record_feed_checkpoint(sync: OperationalProviderSync, name: str) -> None:
    sync.connection.execute(
        """INSERT INTO football.product_provider_refresh_state (
                 provider_code,resource_name,last_attempt_at,last_success_at,next_attempt_at)
           VALUES ('soccerway',%s,clock_timestamp(),clock_timestamp(),clock_timestamp())
           ON CONFLICT (provider_code,resource_name) DO UPDATE
           SET last_attempt_at=EXCLUDED.last_attempt_at,
               last_success_at=EXCLUDED.last_success_at,
               next_attempt_at=EXCLUDED.next_attempt_at""",
        (name,),
    )
    sync.connection.commit()


def _verify_page(row: PitchApiFixture, detail: SoccerwayMatchDetail) -> None:
    if str(detail.stage) not in _PLAYED or detail.kickoff_at != row.kickoff_at:
        raise ValueError("Soccerway detail conflicts with the retained played fixture or kickoff")
    if detail.teams != (row.provider_home_team_id, row.provider_away_team_id):
        raise ValueError("Soccerway detail has different ordered teams from the retained fixture")


def _snapshot_id(payload: ProviderPayload) -> UUID:
    return stable_id("source-snapshot", payload.provider, payload.resource_key, payload.sha256)


def _normalize(
    match: _Match, feed: ProviderPayload, family: DetailFeed, player_teams: dict[str, str]
) -> NormalizationResult:
    acquired = feed.acquired_at
    snapshot = _snapshot_id(feed)
    context = NormalizationContext(
        provenance=ObservationProvenance(
            feed.provider,
            None,
            snapshot,
            stable_id("source-resource", snapshot, feed.resource_key),
            feed.sha256,
        ),
        time=ObservationTime(observed_at=acquired, acquired_at=acquired, known_at=acquired),
        resource_key=feed.resource_key,
        fixture_native_id=match.target.native_id,
        source_team_ids=match.detail.teams,
        source_participant_ids=match.detail.participants,
        source_player_teams=player_teams,
    )
    resource = "match_lineups" if family == "lineups" else family
    if family in {"summary", "events", "statistics"} and feed.raw.strip() == b"0":
        return NormalizationResult((), (), 0)
    return normalize_resource(context, resource, feed.raw)


def _lineup_teams(result: NormalizationResult) -> dict[str, str]:
    found: dict[str, set[str]] = {}
    for row in result.observations:
        if isinstance(row, LineupObservationV2) and row.team.provider_native_id is not None:
            for member in row.players:
                key = member.player.provider_native_id
                if key is not None:
                    found.setdefault(key, set()).add(row.team.provider_native_id)
    return {key: next(iter(teams)) for key, teams in found.items() if len(teams) == 1}


def _publish(
    sync: OperationalProviderSync,
    client: SoccerwayClient,
    match: _Match,
    feed: ProviderPayload,
    family: DetailFeed,
    result: NormalizationResult,
) -> bool:
    response = client.retained_detail(feed)
    snapshot = sync._record_response(
        feed.resource_key,
        response,
        parse_failed=_invalid_resource(result),
    )
    sync.connection.commit()
    if not result.observations:
        return False
    with sync.connection.transaction():
        acquire_locks(sync.connection, (IDENTITY_ADMISSION_LOCK,))
        teams = _verified_teams(sync, match)
        if teams is None:
            raise ValueError("Soccerway rich data has no current verified fixture binding")
        if _same_family_resource(sync, match, family, response.sha256):
            return False
        native_players = _player_ids(result)
        players = _mapped_players(sync, native_players, match.row.kickoff_at)
        payload = _resource_payload(match, family, result, teams, players)
        if not payload:
            return False
        sync._store_resource(
            match.target.native_id,
            match.target.fixture,
            _OUTCOMES[family],
            payload,
            response,
            snapshot,
            eligibility="INELIGIBLE_POST_MATCH",
            provenance={
                "request": response.resource_url,
                "match_page_snapshot_id": str(match.page_snapshot),
                "fixture_observation_snapshot_id": str(match.listing_snapshot),
                "lineup_snapshot_id": str(match.lineup_snapshot)
                if family == "player_statistics"
                else None,
                "findings": [
                    {"rule": f.rule_code, "path": f.field_path, "evidence": f.evidence}
                    for f in result.findings
                    if f.severity != "INFO"
                ],
            },
        )
        if family == "lineups":
            _persist_coach_observations(sync, match, result, teams, response, snapshot)
    return True


def normalize_coach_name(name: str) -> str:
    """Fold accents, whitespace, and punctuation for coach name comparison."""
    return " ".join(fold(name).split())


def canonical_coach_id(provider_code: str, provider_coach_id: str | None) -> UUID | None:
    """Deterministic canonical coach ID keyed by provider-native ID (never name-only)."""
    native = (provider_coach_id or "").strip()
    if not native:
        return None
    return stable_id("coach", provider_code, native)


def _persist_coach_observations(
    sync: OperationalProviderSync,
    match: _Match,
    result: NormalizationResult,
    teams: dict[str, str],
    response: SoccerwayResponse,
    snapshot: UUID,
) -> int:
    inserted = 0
    for row in result.observations:
        if not isinstance(row, LineupObservationV2) or row.coach is None:
            continue
        native_coach_id = (row.coach.provider_native_id or "").strip()
        coach_id = canonical_coach_id("soccerway", native_coach_id)
        team_raw = teams.get(row.team.provider_native_id or "")
        if coach_id is None or not team_raw:
            continue
        team_id = UUID(team_raw)
        obs_id = stable_id(
            "coach-observation", team_id, coach_id, match.row.kickoff_at, response.sha256
        )
        cur = sync.connection.execute(
            """INSERT INTO football.product_coach_observations (
                   coach_observation_id, team_id, coach_id, provider_coach_id,
                   effective_at, observed_at, known_at, provider,
                   source_snapshot_id, source_checksum
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'soccerway', %s, %s)
               ON CONFLICT (team_id, coach_id, effective_at, source_checksum) DO NOTHING""",
            (
                obs_id,
                team_id,
                coach_id,
                native_coach_id,
                match.row.kickoff_at,
                response.fetched_at,
                response.fetched_at,
                snapshot,
                response.sha256,
            ),
        )
        inserted += cur.rowcount or 0
    return inserted


def backfill_soccerway_coach_observations(connection: Any, *, limit: int = 500) -> dict[str, int]:
    """Idempotently backfill point-in-time coach observations from stored Soccerway lineups."""
    rows = connection.execute(
        """SELECT r.canonical_fixture_id, f.kickoff_at, r.last_fetched_at,
                  r.source_snapshot_id, r.source_checksum, r.payload
           FROM football.product_uncontested_provider_resources r
           JOIN football.product_fixtures f ON f.fixture_id = r.canonical_fixture_id
           WHERE r.provider_code = 'soccerway'
             AND r.resource_type = 'LINEUPS'
           ORDER BY f.kickoff_at DESC
           LIMIT %s""",
        (limit,),
    ).fetchall()
    checked = inserted = 0
    for _fixture_id, kickoff_at, fetched_at, snapshot_id, checksum, payload in rows:
        checked += 1
        if not isinstance(payload, dict):
            continue
        for obs in payload.get("observations") or []:
            if not isinstance(obs, dict):
                continue
            team = obs.get("team") or {}
            coach = obs.get("coach") or {}
            team_raw = team.get("canonical_id")
            native_coach_id = str(coach.get("provider_native_id") or "").strip()
            coach_id = canonical_coach_id("soccerway", native_coach_id)
            if not team_raw or coach_id is None:
                continue
            team_id = UUID(str(team_raw))
            obs_id = stable_id("coach-observation", team_id, coach_id, kickoff_at, checksum)
            cur = connection.execute(
                """INSERT INTO football.product_coach_observations (
                       coach_observation_id, team_id, coach_id, provider_coach_id,
                       effective_at, observed_at, known_at, provider,
                       source_snapshot_id, source_checksum
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'soccerway', %s, %s)
                   ON CONFLICT (team_id, coach_id, effective_at, source_checksum) DO NOTHING""",
                (
                    obs_id,
                    team_id,
                    coach_id,
                    native_coach_id,
                    kickoff_at,
                    fetched_at,
                    fetched_at,
                    snapshot_id,
                    checksum,
                ),
            )
            inserted += cur.rowcount or 0
    connection.commit()
    return {"checked": checked, "inserted": inserted}


def _same_family_resource(
    sync: OperationalProviderSync, match: _Match, family: DetailFeed, checksum: str
) -> bool:
    row = sync.connection.execute(
        """SELECT 1 FROM football.product_uncontested_provider_resources
           WHERE canonical_fixture_id=%s AND provider_code=ANY(%s)
             AND resource_type=%s AND source_checksum=%s LIMIT 1""",
        (match.target.fixture, sorted(SAME_FEED - {"soccerway"}), _OUTCOMES[family], checksum),
    ).fetchone()
    return row is not None


def _verified_teams(sync: OperationalProviderSync, match: _Match) -> dict[str, str] | None:
    native_id = match.target.native_id
    binding = sync.connection.execute(
        _TARGETS + " AND f.fixture_id=%(fixture)s AND m.provider_match_id=%(native)s",
        {"start": None, "end": None, "fixture": match.target.fixture, "native": native_id},
    ).fetchone()
    if binding is None or sync._resolve_fixture(match.row) != match.target.fixture:
        return None
    canonical = sync.connection.execute(
        """SELECT home_team_id,away_team_id FROM football.product_effective_fixtures
           WHERE fixture_id=%s""",
        (match.target.fixture,),
    ).fetchone()
    mapped = tuple(sync._canonical_or_scoped_team(key) for key in match.detail.teams)
    if canonical is None or mapped != canonical:
        return None
    return dict(zip(match.detail.teams, map(str, mapped), strict=True))


def _player_ids(result: NormalizationResult) -> set[str]:
    players = set(_lineup_teams(result))
    for row in result.observations:
        if isinstance(row, EventObservationV2):
            if row.player is not None and row.player.provider_native_id is not None:
                players.add(row.player.provider_native_id)
        elif isinstance(row, PlayerStatisticObservationV3) and row.player.provider_native_id:
            players.add(row.player.provider_native_id)
    return players


def _mapped_players(
    sync: OperationalProviderSync, native_ids: set[str], kickoff_at: datetime
) -> dict[str, str]:
    if not native_ids:
        return {}
    rows = sync.connection.execute(
        """SELECT m.provider_player_id,min(m.player_id::text)
           FROM football.player_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.provider_player_id=ANY(%s) AND m.mapping_confidence=1
             AND m.mapping_method IN ('explicit_crosswalk','manual','deterministic')
             AND (m.valid_from IS NULL OR m.valid_from<=%s)
             AND (m.valid_to IS NULL OR m.valid_to>%s)
           GROUP BY m.provider_player_id HAVING count(DISTINCT m.player_id)=1""",
        (sorted(native_ids), kickoff_at, kickoff_at),
    ).fetchall()
    return dict(rows)


def _resource_payload(
    match: _Match,
    family: DetailFeed,
    result: NormalizationResult,
    teams: dict[str, str],
    players: dict[str, str],
) -> dict[str, Any]:
    facts = [_bound_observation(row.to_dict(), teams, players) for row in result.observations]
    payload = {"observations": facts, "teams": teams}
    if family == "statistics":
        stats = _statistics(match, result)
        return {**payload, "statistics": stats} if stats else {}
    if family == "events":
        events = _events(match, result, players)
        return {**payload, "events": events} if events else {}
    return payload if facts else {}


def _bound_observation(
    row: dict[str, Any], teams: dict[str, str], players: dict[str, str]
) -> dict[str, Any]:
    bound = {key: value for key, value in row.items() if key not in {"time", "provenance"}}
    bound["source_record_key"] = row["provenance"]["source_record_key"]
    team = bound.get("team")
    if isinstance(team, dict):
        team["canonical_id"] = teams.get(team["provider_native_id"])
    for item in [bound, *bound.get("players", [])]:
        player = item.get("player")
        if isinstance(player, dict):
            player["canonical_id"] = players.get(player["provider_native_id"])
    return bound


def _statistics(match: _Match, result: NormalizationResult) -> list[dict[str, Any]]:
    teams = dict(zip(match.detail.teams, ("home", "away"), strict=True))
    stats: dict[tuple[str, str], dict[str, Any]] = {}
    for row in result.observations:
        if isinstance(row, TeamStatisticObservationV2):
            values = {
                key: value
                for key, value in row.to_dict().items()
                if key not in _METADATA and key != "period" and value is not None
            }
            _add_stats(stats, row.period, teams.get(row.team.provider_native_id or ""), values)
        elif isinstance(row, ExpectedGoalsObservationV2):
            _add_stats(
                stats,
                "FULL_MATCH",
                teams.get(row.team.provider_native_id or ""),
                {"expected_goals": row.expected_goals},
            )
    return list(stats.values())


def _add_stats(
    stats: dict[tuple[str, str], dict[str, Any]],
    period: str,
    side: str | None,
    values: dict[str, Any],
) -> None:
    if side is None:
        return
    for key, value in values.items():
        item = stats.setdefault(
            (period, key),
            {
                "metric": key,
                "label": key.replace("_", " ").title(),
                "period": period,
                "unit": "percent" if key == "possession" else "number",
                "available": True,
                "home": None,
                "away": None,
                "original_field": "",
            },
        )
        item[side] = value


def _events(
    match: _Match, result: NormalizationResult, players: dict[str, str]
) -> list[dict[str, Any]]:
    sides = dict(zip(match.detail.teams, ("HOME", "AWAY"), strict=True))
    events = []
    for row in result.observations:
        if not isinstance(row, EventObservationV2):
            continue
        native_id = row.provenance.provider_native_id
        native_team = row.team.provider_native_id if row.team is not None else None
        player = row.player.provider_native_id if row.player is not None else None
        events.append(
            {
                "id": f"soccerway:{native_id}:{row.event_type}",
                "provider_event_id": native_id,
                "type": row.event_type,
                "team_side": sides.get(native_team or ""),
                "provider_team_id": native_team,
                "player_id": player,
                "canonical_player_id": players.get(player or ""),
                "minute": row.minute,
                "added_time": row.added_time,
                "period": row.period,
                "own_goal": row.own_goal is True,
                "penalty": row.penalty is True,
                "disallowed": row.event_type == "DISALLOWED_GOAL",
            }
        )
    return events
