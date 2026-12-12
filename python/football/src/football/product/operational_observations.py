"""Observation ingestion and replay for the operational provider sync."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import UTC, date
from typing import Any, cast
from uuid import UUID

from psycopg import Error, ProgrammingError
from psycopg.errors import RaiseException

from football.product.competition_geography import (
    refresh_competition_geography,
)
from football.product.domain import sha256_json
from football.product.fixture_same_event import resolve_new_fixtures
from football.product.fixture_schedule import record_fixture_mapping_decision
from football.product.kickoff_time import OUTSIDE_REQUESTED_DAY
from football.product.operational_identity import NATIVE_COLLISION, OperationalIdentityMixin
from football.product.operational_support import (
    IDENTITY_CONFLICT,
    IDENTITY_CONFLICT_BLOCKED,
    FixtureObservation,
    SyncCounts,
    _fixture_observation_digests,
    _fotmob_season_rows,
)
from football.providers.fotmob import (
    FotmobResponse,
)
from football.providers.pitchapi import (
    PitchApiClient,
    PitchApiFixture,
    PitchApiResponse,
    normalize_pitchapi_matches,
)
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

# A final committed while its team history waits for identity review.
HISTORY_HELD = "historical admission held"


class OperationalObservationMixin(OperationalIdentityMixin):
    """Ingest, replay and backfill stored provider observations."""

    def _calendar_rows(
        self,
        rows: Sequence[FixtureObservation],
        snapshot: UUID,
        day: date,
        counts: SyncCounts,
    ) -> list[FixtureObservation]:
        accepted: list[FixtureObservation] = []
        for row in rows:
            if row.kickoff_at.astimezone(UTC).date() == day:
                accepted.append(row)
                continue
            reason = OUTSIDE_REQUESTED_DAY
            record_fixture_mapping_decision(
                self.connection,
                self.provider_code,
                row.provider_match_id,
                row.observed_at,
                snapshot,
                None,
                "REVIEW_REQUIRED",
                reason,
                {"kickoff_at": row.kickoff_at.isoformat(), "requested_date": day.isoformat()},
            )
            counts.deferred_reasons[reason] = counts.deferred_reasons.get(reason, 0) + 1
        return accepted

    def _ingest_observations(
        self,
        rows: Sequence[FixtureObservation],
        snapshot_id: UUID,
        counts: SyncCounts,
        *,
        create_missing: bool = True,
        defer_identity_conflicts: bool = False,
    ) -> list[tuple[FixtureObservation, UUID | None]]:
        resolved: list[tuple[FixtureObservation, UUID | None]] = []
        self._load_geographic_scopes()
        team_alias_cache: dict[UUID, frozenset[str]] = {}
        self._team_alias_cache = team_alias_cache
        try:
            unchanged = self._refresh_unchanged_mapped_observations(rows) if len(rows) > 1 else {}
            unchanged_held = (
                self._refresh_unchanged_held_observations(rows, unchanged)
                if len(rows) > 1
                else set()
            )
            self._last_unchanged_held = {rows[i].provider_match_id for i in unchanged_held}
            self._release_row_transaction()
            for index, row in enumerate(rows):
                if index in unchanged:
                    resolved.append((row, unchanged[index]))
                    counts.skipped += 1
                    counts.matched += 1
                    continue
                if index in unchanged_held:
                    resolved.append((row, None))
                    counts.skipped += 1
                    counts.unmatched += 1
                    continue
                self._release_row_transaction()
                try:
                    created = inserted = matched = updated = history_inserted = 0
                    unmatched = skipped = 0
                    with self.connection.transaction():
                        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
                        fixture_id = self._resolve_fixture(row, snapshot_id)
                        if fixture_id is None and create_missing:
                            fixture_id = self._create_provider_scoped_fixture(row, snapshot_id)
                            created = int(fixture_id is not None)
                        observation_inserted = self._store_observation(row, snapshot_id, fixture_id)
                        inserted = int(observation_inserted)
                        skipped = int(not observation_inserted)
                        if fixture_id is None:
                            unmatched = 1
                        else:
                            matched = 1
                            updated = self._update_canonical_fixture(row, fixture_id, snapshot_id)
                            self._reconcile_retained_members(row, fixture_id, snapshot_id)
                            admitted = self._admit_history(row, fixture_id, snapshot_id)
                            if admitted is None:
                                self._count_held_history(counts, defer_identity_conflicts)
                            history_inserted = admitted or 0
                            if created:
                                # A new fixture meets the real match it repeats in this commit.
                                resolve_new_fixtures(self.connection, (fixture_id,))
                                self._team_alias_cache.clear()
                    resolved.append((row, fixture_id))
                    counts.canonical_fixtures_created += created
                    counts.inserted += inserted
                    counts.skipped += skipped
                    counts.unmatched += unmatched
                    counts.matched += matched
                    counts.updated += updated
                    counts.history_inserted += history_inserted
                except (Error, ValueError) as error:
                    reason = str(error).splitlines()[0]
                    self._record_failed_observation(row, snapshot_id, reason)
                    if reason == NATIVE_COLLISION or (
                        defer_identity_conflicts
                        and isinstance(error, RaiseException)
                        and reason == IDENTITY_CONFLICT
                    ):
                        # A refused second native is recorded with its reason and held,
                        # never a failed acquisition (V3 R08_ID).
                        held = (
                            NATIVE_COLLISION
                            if reason == NATIVE_COLLISION
                            else IDENTITY_CONFLICT_BLOCKED
                        )
                        deferred = counts.deferred_reasons
                        deferred[held] = deferred.get(held, 0) + 1
                    else:
                        counts.failed += 1
                        counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1
        finally:
            self._team_alias_cache.clear()
        return resolved

    def _refresh_unchanged_mapped_observations(
        self, rows: Sequence[FixtureObservation]
    ) -> dict[int, UUID]:
        """Fast-path unchanged mapped observations without taking the global identity lock."""
        match_ids = sorted({row.provider_match_id for row in rows})
        mapped_rows = self.connection.execute(
            """WITH mapped AS MATERIALIZED (
                   SELECT m.provider_match_id, f.fixture_id, f.kickoff_at, f.status,
                          f.home_score, f.away_score
                   FROM football.match_provider_mappings m
                   JOIN football.providers p ON p.id = m.provider_id AND p.code = %s
                   JOIN football.product_fixtures f ON f.fixture_id = m.match_id
                   WHERE m.valid_to IS NULL AND m.provider_match_id = ANY(%s)
                     AND NOT EXISTS (
                         SELECT 1 FROM football.fixture_identity_resolutions r
                         WHERE r.member_fixture_id = f.fixture_id AND r.active
                           AND r.representative_fixture_id <> f.fixture_id
                     )
                     AND NOT EXISTS (
                         SELECT 1 FROM football.product_provider_fixture_observations u
                         WHERE u.provider_code = %s
                           AND u.provider_match_id = m.provider_match_id
                           AND u.canonical_fixture_id IS NULL
                     )
               )
               SELECT mapped.*, mapped.fixture_id IN (
                          SELECT h.fixture_id
                          FROM football.product_eligible_fixture_history_at(
                              statement_timestamp(), ARRAY(SELECT fixture_id FROM mapped)
                          ) h
                      ) AS has_history
               FROM mapped""",
            (self.provider_code, match_ids, self.provider_code),
        ).fetchall()
        mapped: dict[str, tuple[UUID, Any, str, int | None, int | None, bool]] = {
            row[0]: (row[1], row[2], row[3], row[4], row[5], bool(row[6])) for row in mapped_rows
        }
        if not mapped:
            return {}
        candidates = self._unchanged_digest_candidates(rows, mapped)
        if not candidates:
            return {}
        digests = list({digest for _, _, pair in candidates for digest in pair})
        existing = {
            (row[0], row[1], row[2])
            for row in self.connection.execute(
                """SELECT semantic_sha256, canonical_fixture_id, kickoff_at
                   FROM football.product_provider_fixture_observations
                   WHERE semantic_sha256 = ANY(%s)
                     AND provider_competition_name IS NOT NULL
                     AND provider_home_team_name IS NOT NULL
                     AND provider_away_team_name IS NOT NULL""",
                (digests,),
            ).fetchall()
        }
        matched: dict[int, UUID] = {}
        refreshes: dict[str, tuple[Any, Any]] = {}
        for index, fixture_id, (legacy, semantic) in candidates:
            row = rows[index]
            hit = next(
                (d for d in (legacy, semantic) if (d, fixture_id, row.kickoff_at) in existing),
                None,
            )
            if hit is None:
                continue
            matched[index] = fixture_id
            cache_expires = getattr(row, "cache_expires_at", None)
            stale_after = max(row.observed_at + self.stale_after, cache_expires or row.observed_at)
            prev = refreshes.get(hit)
            if prev is None:
                refreshes[hit] = (row.observed_at, stale_after)
            else:
                refreshes[hit] = (max(prev[0], row.observed_at), max(prev[1], stale_after))
        if refreshes:
            refresh_digests = list(refreshes)
            refresh_times = [refreshes[d][0] for d in refresh_digests]
            refresh_stale = [refreshes[d][1] for d in refresh_digests]
            self.connection.execute(
                """UPDATE football.product_provider_fixture_observations AS o
                   SET last_fetched_at = GREATEST(o.last_fetched_at, u.observed_at),
                       stale_after = GREATEST(o.stale_after, u.stale_after)
                   FROM unnest(%s::text[], %s::timestamptz[], %s::timestamptz[])
                     AS u(semantic_sha256, observed_at, stale_after)
                   WHERE o.semantic_sha256 = u.semantic_sha256""",
                (refresh_digests, refresh_times, refresh_stale),
            )
            self._release_row_transaction()
        return matched

    def _eligible_unchanged_held_natives(
        self, pending: Sequence[tuple[int, FixtureObservation]]
    ) -> set[str]:
        match_ids = sorted({row.provider_match_id for _, row in pending})
        comp_ids = sorted(
            {row.provider_competition_id for _, row in pending if row.provider_competition_id}
        )
        pending_comp = {row.provider_match_id: row.provider_competition_id for _, row in pending}
        min_kickoff = min(row.kickoff_at for _, row in pending) - self.kickoff_tolerance
        max_kickoff = max(row.kickoff_at for _, row in pending) + self.kickoff_tolerance
        change_row = self.connection.execute(
            """SELECT greatest(
                   (SELECT max(decided_at) FROM football.product_identity_admissions
                    WHERE provider_code = %(provider)s),
                   (SELECT max(decided_at) FROM football.product_team_merge_decisions),
                   (SELECT max(greatest(decided_at, reversed_at))
                    FROM football.competition_identity_redirects),
                   (SELECT max(decided_at) FROM football.provider_admission_decisions
                    WHERE provider_code = %(provider)s),
                   (SELECT max(created_at) FROM football.team_provider_mappings
                    WHERE valid_to IS NULL),
                   (SELECT max(checked_at) FROM football.product_provider_competition_alignments
                    WHERE provider_code = %(provider)s),
                   (SELECT max(updated_at) FROM football.product_provider_discovery_knowledge
                    WHERE provider_code = %(provider)s AND status = 'ACTIVE')
               )""",
            {"provider": self.provider_code},
        ).fetchone()
        latest_identity_change = change_row[0] if change_row is not None else None
        comp_updates: dict[str, Any] = {}
        if comp_ids:
            comp_updates = {
                str(comp_id): updated_at
                for comp_id, updated_at in self.connection.execute(
                    """SELECT m.provider_competition_id, max(f.updated_at)
                       FROM football.competition_provider_mappings m
                       JOIN football.providers p ON p.id = m.provider_id AND p.code = %s
                       JOIN football.product_fixtures f ON f.competition_id = m.competition_id
                       WHERE m.valid_to IS NULL
                         AND m.provider_competition_id = ANY(%s)
                         AND f.kickoff_at BETWEEN %s AND %s
                       GROUP BY 1""",
                    (self.provider_code, comp_ids, min_kickoff, max_kickoff),
                ).fetchall()
                if updated_at is not None
            }
        held_rows = self.connection.execute(
            """SELECT provider_match_id, observed_at
               FROM football.native_latest_mapping_decisions
               WHERE provider_code = %s
                 AND provider_match_id = ANY(%s)
                 AND disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY')
                 AND observed_at >= statement_timestamp() - interval '6 hours'""",
            (self.provider_code, match_ids),
        ).fetchall()
        eligible: set[str] = set()
        for native, obs_at in held_rows:
            native_str = str(native)
            comp_change = comp_updates.get(pending_comp.get(native_str, ""))
            latest_change = (
                max(latest_identity_change, comp_change)
                if latest_identity_change is not None and comp_change is not None
                else (latest_identity_change if comp_change is None else comp_change)
            )
            if latest_change is None or obs_at >= latest_change:
                eligible.add(native_str)
        return eligible

    def _refresh_unchanged_held_observations(
        self, rows: Sequence[FixtureObservation], already_matched: Mapping[int, UUID]
    ) -> set[int]:
        """Fast-path unchanged held observations when no identity or fixture changed since."""
        pending = [(index, row) for index, row in enumerate(rows) if index not in already_matched]
        if not pending:
            return set()
        eligible_natives = self._eligible_unchanged_held_natives(pending)
        if not eligible_natives:
            return set()
        candidates: list[tuple[int, tuple[str, str]]] = []
        for index, row in pending:
            if row.provider_match_id in eligible_natives:
                candidates.append(
                    (index, _fixture_observation_digests(self.provider_code, row, None))
                )
        if not candidates:
            return set()
        digests = list({d for _, pair in candidates for d in pair})
        existing = {
            (row[0], row[1])
            for row in self.connection.execute(
                """SELECT semantic_sha256, kickoff_at
                   FROM football.product_provider_fixture_observations
                   WHERE semantic_sha256 = ANY(%s)
                     AND canonical_fixture_id IS NULL""",
                (digests,),
            ).fetchall()
        }
        skipped_indices: set[int] = set()
        refreshes: dict[str, tuple[Any, Any]] = {}
        for index, (legacy, semantic) in candidates:
            row = rows[index]
            hit = next(
                (d for d in (legacy, semantic) if (d, row.kickoff_at) in existing),
                None,
            )
            if hit is None:
                continue
            skipped_indices.add(index)
            cache_expires = getattr(row, "cache_expires_at", None)
            stale_after = max(row.observed_at + self.stale_after, cache_expires or row.observed_at)
            prev = refreshes.get(hit)
            if prev is None:
                refreshes[hit] = (row.observed_at, stale_after)
            else:
                refreshes[hit] = (max(prev[0], row.observed_at), max(prev[1], stale_after))
        if refreshes:
            refresh_digests = list(refreshes)
            refresh_times = [refreshes[d][0] for d in refresh_digests]
            refresh_stale = [refreshes[d][1] for d in refresh_digests]
            self.connection.execute(
                """UPDATE football.product_provider_fixture_observations AS o
                   SET last_fetched_at = GREATEST(o.last_fetched_at, u.observed_at),
                       stale_after = GREATEST(o.stale_after, u.stale_after)
                   FROM unnest(%s::text[], %s::timestamptz[], %s::timestamptz[])
                     AS u(semantic_sha256, observed_at, stale_after)
                   WHERE o.semantic_sha256 = u.semantic_sha256
                     AND o.canonical_fixture_id IS NULL""",
                (refresh_digests, refresh_times, refresh_stale),
            )
        return skipped_indices

    def _unchanged_digest_candidates(
        self,
        rows: Sequence[FixtureObservation],
        mapped: dict[str, tuple[UUID, Any, str, int | None, int | None, bool]],
    ) -> list[tuple[int, UUID, tuple[str, str]]]:
        candidates: list[tuple[int, UUID, tuple[str, str]]] = []
        for index, row in enumerate(rows):
            state = mapped.get(row.provider_match_id)
            if state is None:
                continue
            fixture_id, kickoff_at, status, home_score, away_score, has_history = state
            if (kickoff_at, status, home_score, away_score) != (
                row.kickoff_at,
                row.status,
                row.home_score,
                row.away_score,
            ):
                continue
            if (
                row.status == "FINISHED"
                and row.home_score is not None
                and row.away_score is not None
                and not has_history
            ):
                continue
            digests = _fixture_observation_digests(self.provider_code, row, fixture_id)
            candidates.append((index, fixture_id, digests))
        return candidates

    def _admit_history(
        self, row: FixtureObservation, fixture_id: UUID, snapshot_id: UUID
    ) -> int | None:
        """Qualify history in a savepoint; None when the identity guard holds it.

        The fixture's lifecycle and result commit without it. A held admission is
        recorded once per fixture, score and conflicting fixtures, not once per
        snapshot, and is retried on each later observation of the final, so it
        is admitted once identity review resolves the twin.
        """
        try:
            with self.connection.transaction():
                return self._insert_qualified_history(row, fixture_id, snapshot_id)
        except RaiseException as error:
            if str(error).splitlines()[0] != IDENTITY_CONFLICT:
                raise
        self._record_held_history(row, fixture_id, snapshot_id)
        return None

    def _record_held_history(
        self, row: FixtureObservation, fixture_id: UUID, snapshot_id: UUID
    ) -> None:
        twins: list[UUID] = [
            item[0]
            for item in self.connection.execute(
                """SELECT existing.fixture_id
                     FROM football.product_effective_fixtures fixture
                     JOIN football.product_team_match_history existing
                       ON existing.fixture_id <> fixture.fixture_id
                      AND existing.kickoff_at = fixture.kickoff_at
                      AND (existing.home_team_id IN (fixture.home_team_id, fixture.away_team_id)
                           OR existing.away_team_id IN (fixture.home_team_id,
                                                        fixture.away_team_id))
                    WHERE fixture.fixture_id = %s ORDER BY existing.fixture_id""",
                (fixture_id,),
            ).fetchall()
        ]
        facts = {
            "fixture_id": str(fixture_id),
            "kickoff_at": row.kickoff_at.astimezone(UTC).isoformat(),
            "home_goals": row.home_score,
            "away_goals": row.away_score,
            "stage": "HISTORY_QUALIFICATION",
        }
        conflict = sha256_json(
            {
                "provider": self.provider_code,
                "provider_match_id": row.provider_match_id,
                "existing_fixture_ids": [str(twin) for twin in twins],
                "facts": facts,
            }
        )
        inserted = self.connection.execute(
            """INSERT INTO football.fixture_identity_ingestion_conflicts
               (conflict_sha256, provider_code, provider_match_id, source_snapshot_id,
                existing_fixture_ids, conflict_reason, incoming_facts, created_at)
               VALUES (%s, %s, %s, %s, %s, 'TEAM_TIMESTAMP_CONFLICT', %s::jsonb, %s)
               ON CONFLICT (conflict_sha256) DO NOTHING""",
            (
                conflict,
                self.provider_code,
                row.provider_match_id,
                snapshot_id,
                twins or [fixture_id],
                json.dumps(facts, sort_keys=True),
                row.observed_at,
            ),
        ).rowcount
        if inserted:
            self._record_mapping_decision(
                row,
                snapshot_id,
                fixture_id,
                "REVIEW_REQUIRED",
                HISTORY_HELD,
                {"error": IDENTITY_CONFLICT, "conflict_sha256": conflict, **facts},
            )

    @staticmethod
    def _count_held_history(counts: SyncCounts, defer: bool) -> None:
        """Count a history hold separately from whole-row fixture holds."""
        if defer:
            counts.history_held += 1
        else:
            counts.failed += 1
            reason = IDENTITY_CONFLICT
            counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1

    def _release_row_transaction(self) -> None:
        """Commit before each row so the row publishes in its own transaction.

        Nested in an outer transaction, the identity admission lock taken per
        row would be held until the whole batch committed, serializing every
        other provider sync behind this one for minutes. A caller that owns an
        explicit ``transaction()`` block keeps it: rows then stay savepoints.
        """
        # psycopg forbids commit() inside a caller's transaction() block.
        with suppress(ProgrammingError):
            self.connection.commit()

    def backfill_league_response(
        self,
        league_id: str,
        season: str,
        response: PitchApiResponse | FotmobResponse,
        *,
        network_acquired: bool = False,
    ) -> dict[str, object]:
        """Replay an immutable league snapshot through the existing ingestion path."""
        snapshot_id = self._record_response(f"league-{league_id}-{season}", response)
        self.connection.execute("SELECT football.check_provider_scope_work()")
        self.connection.commit()
        counts = SyncCounts(
            attempted_requests=int(network_acquired), successful_requests=int(network_acquired)
        )
        rows: Sequence[FixtureObservation] = (
            _fotmob_season_rows(response, league_id, season)
            if isinstance(response, FotmobResponse)
            else normalize_pitchapi_matches(response)
        )
        counts.fetched = len(rows)
        self._load_geographic_scopes()
        self.connection.commit()
        for row in rows:
            self._heartbeat_history_scope()
            try:
                created = inserted = matched = updated = history_inserted = 0
                unmatched = skipped = 0
                with self.connection.transaction():
                    acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
                    fixture_id = self._resolve_fixture(row, snapshot_id)
                    if fixture_id is None:
                        fixture_id = self._create_provider_scoped_fixture(
                            row, snapshot_id, season_label=season
                        )
                        created = int(fixture_id is not None)
                    observation_inserted = self._store_observation(row, snapshot_id, fixture_id)
                    inserted = int(observation_inserted)
                    skipped = int(not observation_inserted)
                    if fixture_id is None:
                        unmatched = 1
                    else:
                        matched = 1
                        self._set_verified_league_season(row, fixture_id, season)
                        updated = self._update_canonical_fixture(row, fixture_id, snapshot_id)
                        self._reconcile_retained_members(row, fixture_id, snapshot_id)
                        admitted = self._admit_history(row, fixture_id, snapshot_id)
                        if admitted is None:
                            self._count_held_history(counts, defer=False)
                        history_inserted = admitted or 0
                    self.connection.execute("SELECT football.check_provider_scope_work()")
                counts.canonical_fixtures_created += created
                counts.inserted += inserted
                counts.skipped += skipped
                counts.unmatched += unmatched
                counts.matched += matched
                counts.updated += updated
                counts.history_inserted += history_inserted
            except (Error, ValueError) as error:
                counts.failed += 1
                reason = str(error).splitlines()[0]
                counts.failure_reasons[reason] = counts.failure_reasons.get(reason, 0) + 1
                self._record_failed_observation(row, snapshot_id, reason)
        self.connection.commit()
        geography = refresh_competition_geography(
            self.connection, self.data_root, self.provider_code
        )
        self.connection.execute("SELECT football.check_provider_scope_work()")
        self.connection.commit()
        qualification = self._season_qualification(snapshot_id, rows, counts)
        return {
            "provider": self.provider_code,
            "competition_geography": geography,
            "league_id": league_id,
            "season": season,
            "status": "COMPLETED_WITH_ERRORS"
            if counts.failed or geography["invalid_snapshots"]
            else qualification["status"],
            "qualification": qualification,
            **counts.to_dict(),
        }

    def backfill_pitchapi_league(
        self, client: PitchApiClient, league_id: str, season: str
    ) -> dict[str, object]:
        """Import one bounded PitchAPI played-season scope through the normal path."""
        self.pacer.wait()
        response = client.league_matches(league_id, season=season, status="played")
        return self.backfill_league_response(league_id, season, response, network_acquired=True)

    def _heartbeat_history_scope(self) -> None:
        self.connection.execute("SELECT football.heartbeat_provider_scope_work()")
        self.connection.commit()

    def reconcile_stored_observations(self, *, create_missing: bool = False) -> int:
        """Retry deterministic mappings from immutable stored observations."""
        self._restore_legacy_pitchapi_identity()
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT DISTINCT ON (provider_match_id)
                          provider_match_id, provider_competition_id,
                          provider_home_team_id, provider_away_team_id,
                          provider_home_team_name, provider_away_team_name,
                          kickoff_at, canonical_status, provider_status,
                          home_score, away_score, match_minute, added_time, period,
                          source_updated_at, observed_at, provider_competition_name,
                          source_snapshot_id, result_score_basis
                     FROM football.product_provider_fixture_observations
                    WHERE provider_code = %s AND (canonical_fixture_id IS NULL OR EXISTS (
                        SELECT 1 FROM football.product_effective_fixtures fixture
                        WHERE fixture.fixture_id = canonical_fixture_id
                          AND fixture.identity_status = 'PROVISIONAL'
                    ))
                      AND provider_competition_id IS NOT NULL
                      AND provider_home_team_id IS NOT NULL
                      AND provider_away_team_id IS NOT NULL
                      AND provider_home_team_name IS NOT NULL
                      AND provider_away_team_name IS NOT NULL
                    ORDER BY provider_match_id, observed_at DESC, observation_id DESC""",
                (self.provider_code,),
            )
            stored = cursor.fetchall()
        self.connection.commit()
        self._load_geographic_scopes()
        self.connection.commit()
        reconciled = 0
        for source in stored:
            try:
                with self.connection.transaction():
                    reconciled += int(
                        self.reconcile_retained_observation(source, create_missing=create_missing)
                        is not None
                    )
            except (Error, ValueError) as failure:
                row = self._retained_fixture(source)
                self._record_failed_observation(row, source[17], str(failure).splitlines()[0])
        return reconciled

    def _retained_fixture(self, source: tuple[Any, ...]) -> PitchApiFixture:
        basis = source[18]
        if basis == "UNKNOWN" and self.provider_code == "fotmob":
            label = (source[8] or "").upper()
            if label in {"FT", "FULL TIME", "FULL-TIME"}:
                basis = "REGULATION_90"
        return PitchApiFixture(
            provider_match_id=source[0],
            provider_competition_id=source[1],
            provider_home_team_id=source[2],
            provider_away_team_id=source[3],
            home_team_name=source[4],
            away_team_name=source[5],
            kickoff_at=source[6],
            status=source[7],
            provider_status=source[8] or "",
            home_score=source[9],
            away_score=source[10],
            minute=source[11],
            added_time=source[12],
            period=source[13],
            source_updated_at=source[14],
            observed_at=source[15],
            provider_competition_name=source[16],
            result_score_basis=basis,
        )

    def _retained_fotmob_season(self, row: PitchApiFixture) -> str | None:
        if self.provider_code != "fotmob":
            return None
        from football.product.provider_history_scopes import cached_response
        from football.providers.fotmob import FotmobResponse, infer_season_from_league_page

        cached = cached_response(
            cast(Any, self), f"league-page-{row.provider_competition_id}", freshness=None
        )
        if isinstance(cached, FotmobResponse) and isinstance(cached.data, Mapping):
            season = infer_season_from_league_page(
                cached.data, row.kickoff_at, row.provider_match_id
            )
            if season is not None:
                return season
        match_cached = cached_response(
            cast(Any, self), f"match-page-{row.provider_match_id}", freshness=None
        )
        if isinstance(match_cached, FotmobResponse) and isinstance(match_cached.data, Mapping):
            general = match_cached.data.get("general")
            if isinstance(general, Mapping):
                season_val = general.get("parentLeagueSeason") or general.get("seasonName")
                if isinstance(season_val, str) and season_val.strip():
                    return season_val.strip()
        return None

    def reconcile_retained_observation(
        self, source: tuple[Any, ...], *, create_missing: bool = False
    ) -> UUID | None:
        """Replay one retained observation; caller owns proof, locks and commit."""
        row = self._retained_fixture(source)
        snapshot_id = cast(UUID, source[17])
        season_label = self._retained_fotmob_season(row)
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        fixture_id = self._resolve_fixture(row, snapshot_id)
        if fixture_id is None and create_missing:
            fixture_id = self._create_provider_scoped_fixture(
                row, snapshot_id, season_label=season_label
            )
        if fixture_id is None:
            return None
        self._store_observation(row, snapshot_id, fixture_id)
        self._update_canonical_fixture(row, fixture_id, snapshot_id)
        self._reconcile_retained_members(row, fixture_id, snapshot_id)
        self._admit_history(row, fixture_id, snapshot_id)
        return fixture_id

    def _restore_legacy_pitchapi_identity(self) -> None:
        if self.provider_code != "pitchapi":
            return
        stored = self.connection.execute(
            """SELECT snapshot.id, snapshot.manifest_path, snapshot.manifest_sha256,
                      snapshot.acquired_at, array_agg(observation.provider_match_id)
               FROM football.product_provider_fixture_observations observation
               JOIN football.source_snapshots snapshot
                 ON snapshot.id = observation.source_snapshot_id
               WHERE observation.provider_code = 'pitchapi'
                 AND observation.canonical_fixture_id IS NULL
                 AND (observation.provider_home_team_name IS NULL
                      OR observation.provider_away_team_name IS NULL)
               GROUP BY snapshot.id"""
        ).fetchall()
        self.connection.commit()
        for snapshot_id, path, checksum, acquired_at, match_ids in stored:
            raw = (self.data_root / path).read_bytes()
            if hashlib.sha256(raw).hexdigest() != checksum:
                raise ValueError("legacy PitchAPI snapshot checksum mismatch")
            response = PitchApiResponse(
                "/v1/date/stored-replay", acquired_at, checksum, raw, json.loads(raw)["data"]
            )
            with self.connection.transaction():
                for row in normalize_pitchapi_matches(response):
                    if row.provider_match_id in match_ids:
                        self._store_observation(row, snapshot_id, None)
                        self.connection.execute(
                            """UPDATE football.product_provider_fixture_observations SET
                               provider_competition_name = COALESCE(provider_competition_name, %s),
                               provider_home_team_name = COALESCE(provider_home_team_name, %s),
                               provider_away_team_name = COALESCE(provider_away_team_name, %s)
                               WHERE provider_code = 'pitchapi' AND provider_match_id = %s
                                 AND source_snapshot_id = %s""",
                            (
                                row.provider_competition_name,
                                row.home_team_name,
                                row.away_team_name,
                                row.provider_match_id,
                                snapshot_id,
                            ),
                        )

    def backfill_stored_history(self) -> dict[str, object]:
        """Create canonical fixtures and history from already captured provider data."""
        before = self._stored_backfill_counts()
        processed = self.reconcile_stored_observations(create_missing=True)
        after = self._stored_backfill_counts()
        return {
            "provider": self.provider_code,
            "stored_observations_processed": processed,
            "canonical_fixtures_created": after[0] - before[0],
            "history_matches_inserted": after[1] - before[1],
            "remaining_unmatched_observations": after[2],
        }

    def _stored_backfill_counts(self) -> tuple[int, int, int]:
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT
                       (SELECT count(*) FROM football.match_provider_mappings mapping
                         JOIN football.providers provider ON provider.id = mapping.provider_id
                        WHERE provider.code = %s),
                       (SELECT count(*) FROM football.product_team_match_history
                        WHERE source_provider_code = %s),
                       (SELECT count(*) FROM football.product_provider_fixture_observations
                        WHERE provider_code = %s AND canonical_fixture_id IS NULL)""",
                (self.provider_code, self.provider_code, self.provider_code),
            )
            row = cursor.fetchone()
        if row is None:
            return 0, 0, 0
        return cast(tuple[int, int, int], tuple(row))
