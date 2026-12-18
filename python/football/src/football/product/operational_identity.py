"""Fixture identity resolution for the operational provider sync."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from football.identity.names import normalize_team_name, team_names_match
from football.identity.resolver import CompetitionBinding, IdentityResolver, TeamBinding
from football.product.competition_geography import (
    db_geographic_scope,
    infer_competition_geography,
    normalize_geography,
)
from football.product.competition_identity import (
    competition_name_key,
    competition_name_variants,
    competition_names_match,
    competition_scope,
    country_slug,
    names_agree,
    normalize_canonical_competition,
)
from football.product.competition_identity_aliases import CompetitionAliases
from football.product.competition_language import translated_names_agree
from football.product.domain import fixture_identity, sha256_json, stable_id
from football.product.fixture_attribution import fixture_attribution
from football.product.fixture_deletion import deleted_fixture
from football.product.fixture_same_event import FINAL_STATUSES
from football.product.fixture_schedule import (
    SCHEDULE_REVISION,
    conflicts_with_official_kickoff,
    fixture_schedule_candidates,
    record_fixture_mapping_decision,
    retained_fotmob_schedule,
    schedule_context,
)
from football.product.identity_admission import RetainedIdentityVerifier
from football.product.operational_seasons import OperationalSeasonMixin
from football.product.operational_support import FixtureObservation
from football.product.reviewed_schedule import (
    ReviewedScheduleMove,
    trusted_api_football_fixture_schedules,
)
from football.product.season_identity import reconcile_cross_year_history
from football.providers.fotmob import FotmobLiveScore
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

# A provider may move a kickoff by days; a longer move stays in identity review.
REVISED_KICKOFF_WINDOW = timedelta(days=7)
SOCCERWAY_KICKOFF_REVISION = "soccerway_corroborated_kickoff_revision_v1"
# Providers whose newer kickoff Soccerway may corroborate: independent of Soccerway and
# of the FotMob move path (_resolve_pending_schedule).
CORROBORATED_REVISION_PROVIDERS = frozenset({"pitchapi", "api_football"})
# A demoted binding resolved again through admitted native entities (V3 R08_ID).
TRUSTED_BINDING_RULE = "trusted_native_binding_requalified_v1"
# One active native per provider and fixture; an unplayed listing may be reissued.
NATIVE_COLLISION = "PROVIDER_NATIVE_COLLISION"
REISSUE_RULE = "provider_native_reissue_v1"
REISSUED_STATUSES = frozenset({"SCHEDULED", "POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED"})
# Resolving the original into the target would hide its final (the target lacks or
# contradicts it), or its forecasts that lineage would not serve or evaluate there:
# another season at another kickoff, or a verified copy resolved into an unverified one.
# The database refuses both, so the reviewed copy stays served alongside instead.
_DEPENDENTS_LEFT_BEHIND = """
SELECT 1 FROM football.product_fixtures o
JOIN football.matches om ON om.id=o.fixture_id
LEFT JOIN football.product_fixtures t ON t.fixture_id=%(target)s
LEFT JOIN football.matches tm ON tm.id=%(target)s
WHERE o.fixture_id=%(original)s
  AND ((o.status IN ('FINISHED','AWARDED') AND o.home_score IS NOT NULL
        AND (t.fixture_id IS NULL OR t.status NOT IN ('FINISHED','AWARDED')
             OR (t.home_score,t.away_score) IS DISTINCT FROM (o.home_score,o.away_score)))
       OR EXISTS (SELECT 1 FROM football.product_forecasts f WHERE f.fixture_id=o.fixture_id)
  AND (t.fixture_id IS NULL
       OR (football.product_season_root(tm.season_id)
           IS DISTINCT FROM football.product_season_root(om.season_id)
           AND t.kickoff_at IS DISTINCT FROM o.kickoff_at)
       OR (o.identity_status='VERIFIED' AND t.identity_status<>'VERIFIED')))
"""


_SKIP_SCOPED_INSERT = object()

_NON_DOMESTIC_TEAM_SCOPES = frozenset(
    {
        "International",
        "World",
        "Europe",
        "Asia",
        "Africa",
        "South America",
        "North America",
        "Central America",
        "North & Central America",
        "Oceania",
        "UEFA",
        "CONMEBOL",
        "CONCACAF",
        "AFC",
        "CAF",
        "OFC",
        "Unknown",
    }
)


def _domestic_team_country(geographic_scope: str | None) -> str | None:
    """Return a canonical domestic country for team admission, or None for international scopes."""
    scoped = db_geographic_scope(geographic_scope)
    if scoped is None or scoped in _NON_DOMESTIC_TEAM_SCOPES:
        return None
    return scoped


class OperationalIdentityMixin(OperationalSeasonMixin):
    """Resolve provider fixtures to canonical fixtures and teams."""

    def _provider_scoped_identity(self, table: str, provider_value: str) -> UUID:
        if table == "competition_provider_mappings":
            return stable_id("provider-scoped-competition", self.provider_code, provider_value)
        if table == "team_provider_mappings":
            return stable_id("provider-scoped-team", self.provider_code, provider_value)
        if table == "match_provider_mappings":
            return stable_id("provider-scoped-match", self.provider_code, provider_value)
        raise ValueError(f"unsupported provider mapping table: {table}")

    def _competition_scope(self, row: FixtureObservation) -> str:
        """The normalized competition name a scoped competition mapping must carry."""
        return competition_scope(row.provider_competition_name)

    def _identity(self) -> IdentityResolver:
        """A resolver for one lookup: never older than the decisions it reads."""
        return IdentityResolver(self.connection)

    def _competition_bindings(
        self, row: FixtureObservation, *, scoped: bool = True
    ) -> Sequence[CompetitionBinding]:
        """The row's competition mappings in force, for its scope unless ``scoped`` is off."""
        return self._identity().provider_competition_bindings(
            self.provider_code,
            row.provider_competition_id,
            scope=self._competition_scope(row) if scoped else None,
        )

    def _team_bindings(self, *native_ids: str | None) -> dict[str, TeamBinding]:
        return self._identity().provider_team_bindings(self.provider_code, native_ids)

    def _scoped_native_competition(self, row: FixtureObservation) -> bool:
        """True when this native competition ID is mapped per competition name."""
        return any(binding.scope for binding in self._competition_bindings(row, scoped=False))

    def _infer_scoped_competition_by_teams(self, row: FixtureObservation) -> UUID | None:
        """Disambiguate a multi-scope competition (e.g. Highland/Lowland) via mapped teams."""
        if not self._scoped_native_competition(row):
            return None
        competitions = sorted(
            {
                binding.canonical_id
                for binding in self._competition_bindings(row, scoped=False)
                if binding.scope and binding.confidence == 1
            },
            key=str,
        )
        teams = [
            self._canonical_or_scoped_team(row.provider_home_team_id),
            self._canonical_or_scoped_team(row.provider_away_team_id),
        ]
        rows = self.connection.execute(
            """SELECT DISTINCT fixture.competition_id
               FROM football.product_effective_fixtures fixture
               WHERE fixture.competition_id = ANY(%s)
                 AND (fixture.home_team_id = ANY(%s) OR fixture.away_team_id = ANY(%s))""",
            (competitions, teams, teams),
        ).fetchall()
        if len(rows) == 1:
            return cast(UUID, rows[0][0])
        return None

    def _provider_scoped_competition(self, row: FixtureObservation) -> UUID:
        """Provisional competition for an unmapped native ID, kept apart per scope."""
        if self._scoped_native_competition(row):
            return stable_id(
                "provider-scoped-competition",
                self.provider_code,
                row.provider_competition_id,
                self._competition_scope(row),
            )
        return self._provider_scoped_identity(
            "competition_provider_mappings", row.provider_competition_id
        )

    def _mapped_or_scoped_team(self, provider_team_id: str) -> UUID:
        """The team a new row for this provider team stores: its full-confidence mapping
        (after identity corrections, before merges, so a reversed merge restores it), or
        the provider-scoped team."""
        binding = self._team_bindings(provider_team_id).get(provider_team_id)
        if binding is not None and binding.confidence == 1:
            return binding.effective_team_id
        return stable_id("provider-scoped-team", self.provider_code, provider_team_id)

    def _canonical_or_scoped_team(self, provider_team_id: str) -> UUID:
        """The team this provider team is, through merges in force: what comparisons with
        stored fixtures (``product_effective_fixtures`` applies merges) must use."""
        binding = self._team_bindings(provider_team_id).get(provider_team_id)
        if binding is not None and binding.confidence == 1:
            return binding.canonical_id
        return stable_id("provider-scoped-team", self.provider_code, provider_team_id)

    def _verified_provider_entities(self, row: FixtureObservation) -> bool:
        """Both teams and the competition have admitted full-confidence mappings to
        canonical (not provider-scoped) identities, and the competition is VERIFIED."""
        competitions = [binding for binding in self._competition_bindings(row) if binding.full]
        teams = self._team_bindings(row.provider_home_team_id, row.provider_away_team_id)
        if not competitions or row.provider_home_team_id == row.provider_away_team_id:
            return False
        status = self.connection.execute(
            "SELECT metadata_status FROM football.product_competitions WHERE competition_id = %s",
            (competitions[0].competition_id,),
        ).fetchone()
        return (
            status is not None
            and status[0] == "VERIFIED"
            and competitions[0].competition_id
            != self._provider_scoped_identity(
                "competition_provider_mappings", row.provider_competition_id
            )
            and all(
                (binding := teams.get(team)) is not None
                and binding.full
                and binding.effective_team_id
                != self._provider_scoped_identity("team_provider_mappings", team)
                for team in (row.provider_home_team_id, row.provider_away_team_id)
            )
        )

    def _candidate_mapping_conflict(
        self, row: FixtureObservation, candidate: Sequence[Any], *, honor_team_merge: bool = False
    ) -> str | None:
        """Why the row's own mappings rule out this candidate fixture, if they do.

        A competition mapping agrees when it names the candidate's competition or a
        redirected copy of it. A team mapping agrees when it binds the candidate's team;
        with ``honor_team_merge``, also when it is admitted and a merge in force makes the
        two one team (the original binding is kept so reversing the merge restores it).
        Provider-scoped placeholders never contradict.
        """
        identity = self._identity()
        competitions = self._competition_bindings(row)
        if competitions:
            candidate_root = identity.competition(cast(UUID, candidate[1]))
            scoped = self._provider_scoped_identity(
                "competition_provider_mappings", row.provider_competition_id
            )
            first = competitions[0]
            if first.canonical_id != candidate_root and first.competition_id != scoped:
                return "verified competition_provider_mappings contradicts exact-name candidate"
        teams = self._team_bindings(row.provider_home_team_id, row.provider_away_team_id)
        for native, candidate_team in (
            (row.provider_home_team_id, candidate[2]),
            (row.provider_away_team_id, candidate[3]),
        ):
            binding = teams.get(native)
            if (
                binding is None
                or binding.effective_team_id == candidate_team
                or binding.effective_team_id
                == self._provider_scoped_identity("team_provider_mappings", native)
            ):
                continue
            if (
                honor_team_merge
                and binding.trusted
                and binding.canonical_id == identity.team(cast(UUID, candidate_team))
            ):
                continue
            return "verified team_provider_mappings contradicts exact-name candidate"
        return None

    def _revise_trusted_schedule(
        self, row: FixtureObservation, snapshot: UUID | None, fixture: UUID
    ) -> UUID | None:
        if snapshot is None or self.provider_code != "fotmob" or row.status != "SCHEDULED":
            return None
        context = self._schedule_revision_context(row, fixture)
        if context is None:
            return None
        competition, season, home, away, current_kickoff, updated, origin = context
        previous = retained_fotmob_schedule(
            self.connection, self.data_root, origin, row.provider_match_id
        )
        incoming = retained_fotmob_schedule(
            self.connection, self.data_root, snapshot, row.provider_match_id
        )
        if (
            previous is None
            or incoming is None
            or previous.season is None
            or previous.round_name != incoming.round_name
            or incoming.season not in {None, previous.season}
            or schedule_context(previous.row) != schedule_context(row)
            or schedule_context(incoming.row) != schedule_context(row)
            or incoming.row.kickoff_at != row.kickoff_at
            or previous.row.status != incoming.row.status
            or incoming.row.status != "SCHEDULED"
        ):
            return None
        label = self._canonical_crosswalk_season_label(
            row, (None, "VERIFIED"), previous.season, competition
        )
        if stable_id("season", competition, label) != season:
            return None
        if incoming.row.observed_at <= updated:
            # An observed older kickoff still belongs to this fixture.
            return fixture if snapshot == origin else None
        candidates = fixture_schedule_candidates(
            self.connection, (competition, season, home, away), row.kickoff_at
        )
        split_members = [
            candidate[0]
            for candidate in candidates
            if candidate[0] != fixture and candidate[1] == row.kickoff_at
        ]
        if split_members:
            self._record_mapping_decision(
                row,
                snapshot,
                split_members[0],
                "CONTRADICTORY",
                "trusted schedule revision already has a separate fixture",
                {
                    "existing_fixture_id": str(fixture),
                    "candidate_fixture_ids": [str(member) for member in split_members],
                },
            )
            return None
        with fixture_attribution(self.connection, snapshot):
            self.connection.execute(
                """UPDATE football.product_fixtures
                   SET kickoff_at=%s,round_name=COALESCE(round_name,%s),updated_at=%s
                   WHERE fixture_id=%s AND kickoff_at=%s""",
                (
                    row.kickoff_at,
                    incoming.round_name,
                    incoming.row.observed_at,
                    fixture,
                    current_kickoff,
                ),
            )
        self._record_mapping_decision(
            row,
            snapshot,
            fixture,
            "AUTO_ACCEPTED",
            SCHEDULE_REVISION,
            {
                "prior_kickoff_at": current_kickoff.isoformat(),
                "kickoff_at": row.kickoff_at.isoformat(),
                "origin_snapshot_id": str(origin),
                "origin_sha256": previous.sha256,
                "snapshot_sha256": incoming.sha256,
                "round_name": incoming.round_name,
                "season_id": str(season),
            },
        )
        return fixture

    def _schedule_revision_context(
        self, row: FixtureObservation, fixture: UUID
    ) -> tuple[UUID, UUID, UUID, UUID, datetime, datetime, UUID] | None:
        candidate = self.connection.execute(
            """SELECT f.fixture_id,f.competition_id,f.home_team_id,f.away_team_id,
                      m.season_id,f.kickoff_at,f.updated_at,d.source_snapshot_id
               FROM football.product_effective_fixtures f
               JOIN football.matches m ON m.id=f.fixture_id AND m.competition_id=f.competition_id
               JOIN football.seasons s ON s.id=m.season_id
               JOIN LATERAL (
                   SELECT source_snapshot_id FROM football.product_provider_mapping_decisions
                   WHERE provider_code='fotmob' AND provider_match_id=%s
                     AND candidate_fixture_id=f.fixture_id AND disposition='AUTO_ACCEPTED'
                     AND evidence->>'identity_scope'='verified_provider_ids'
                   ORDER BY observed_at,decision_id LIMIT 1
               ) d ON true
               WHERE f.fixture_id=%s AND f.kickoff_at<>%s
                 AND f.status='SCHEDULED' AND f.identity_status='VERIFIED'
                 AND (s.start_date IS NULL OR s.start_date<=%s)
                 AND (s.end_date IS NULL OR s.end_date>=%s)
                 AND NOT EXISTS (
                   SELECT 1 FROM football.product_team_match_history h
                   WHERE h.fixture_id=f.fixture_id
                 )
                 AND NOT EXISTS (
                   SELECT 1 FROM football.fixture_identity_resolutions r
                   WHERE r.member_fixture_id=f.fixture_id AND r.active
                     AND r.resolution_status IN ('DUPLICATE_RESOLVED','AMBIGUOUS_QUARANTINED')
                 )""",
            (
                row.provider_match_id,
                fixture,
                row.kickoff_at,
                row.kickoff_at.date(),
                row.kickoff_at.date(),
            ),
        ).fetchone()
        if (
            candidate is None
            or not self._verified_provider_entities(row)
            or self._candidate_mapping_conflict(row, candidate[:4]) is not None
        ):
            return None
        _, competition, home, away, season, kickoff, updated, origin = candidate
        return competition, season, home, away, kickoff, updated, origin

    def _settle_native_collision(
        self,
        row: FixtureObservation,
        snapshot_id: UUID,
        provider_id: UUID,
        fixture_id: UUID,
        table: str,
        mapping_method: str,
    ) -> None:
        """Keep one active native of a provider per fixture (V3 R08_ID).

        A provider that cancels, postpones or abandons a match and lists it again
        under a new ID reissues it: the old binding is closed and recorded as
        superseded. Any other second native is a collision and is refused, so the
        binding owner records the reason instead of serving two natives. An
        operator's explicit review keeps precedence and is never refused here, but
        it still supersedes a reissued native: otherwise the abandoned or postponed
        listing stays bound beside the replayed one.
        """
        if table != "match_provider_mappings":
            return
        others = self.connection.execute(
            """SELECT m.id,m.provider_match_id,(
                   SELECT o.canonical_status FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code=%s AND o.provider_match_id=m.provider_match_id
                   ORDER BY o.observed_at DESC,o.observation_id DESC LIMIT 1)
               FROM football.match_provider_mappings m
               WHERE m.provider_id=%s AND m.match_id=%s AND m.valid_to IS NULL
                 AND m.provider_match_id<>%s FOR UPDATE""",
            (self.provider_code, provider_id, fixture_id, row.provider_match_id),
        ).fetchall()
        for mapping_id, native, status in others:
            if status not in REISSUED_STATUSES:
                if mapping_method == "manual":
                    continue
                raise ValueError(NATIVE_COLLISION)
            self.connection.execute(
                """UPDATE football.match_provider_mappings
                   SET valid_to=greatest(clock_timestamp(),coalesce(valid_from,first_seen_at)
                                         + interval '1 microsecond')
                   WHERE id=%s""",
                (mapping_id,),
            )
            record_fixture_mapping_decision(
                self.connection,
                self.provider_code,
                native,
                row.observed_at,
                snapshot_id,
                None,
                "REVIEW_REQUIRED",
                "provider reissued the match under a new native ID",
                {
                    "rule": REISSUE_RULE,
                    "superseded_fixture_id": str(fixture_id),
                    "superseded_status": status,
                    "reissued_as": row.provider_match_id,
                },
            )

    def _requalify_trusted_binding(
        self, row: FixtureObservation, snapshot_id: UUID | None, fixture_id: UUID
    ) -> None:
        """Record once that a binding is trusted again (V3 R08_ID).

        A binding accepted before stricter admission was demoted by later review
        decisions while it stayed active. When its competition and teams qualify
        again it resolves directly; without a decision its native kept showing the
        stale review. An open contradiction keeps precedence over this decision.
        """
        if snapshot_id is None:
            return
        state = self.connection.execute(
            """SELECT state,latest_decision_id FROM football.native_identity_states
               WHERE provider_code=%s AND provider_match_id=%s""",
            (self.provider_code, row.provider_match_id),
        ).fetchone()
        if state is None or state[0] != "REVIEW_REQUIRED":
            return
        self._record_mapping_decision(
            row,
            snapshot_id,
            fixture_id,
            "AUTO_ACCEPTED",
            "trusted native binding requalified",
            {"rule": TRUSTED_BINDING_RULE, "supersedes_decision_id": str(state[1])},
        )

    def _trusted_direct_fixture(self, fixture_id: UUID, row: FixtureObservation) -> bool:
        if not self._verified_provider_entities(row):
            return False
        candidate = self.connection.execute(
            """SELECT fixture_id, competition_id, home_team_id, away_team_id
               FROM football.product_fixtures WHERE fixture_id = %s
                 AND kickoff_at BETWEEN %s AND %s
                 AND NOT (%s='fotmob' AND %s='SCHEDULED' AND kickoff_at<>%s
                          AND EXISTS (
                    SELECT 1 FROM football.product_provider_mapping_decisions d
                    WHERE d.provider_code='fotmob' AND d.provider_match_id=%s
                      AND d.disposition='CONTRADICTORY'
                      AND d.reason='trusted schedule revision already has a separate fixture'
                      AND d.evidence->>'existing_fixture_id'=fixture_id::text
                      AND d.observed_at=%s
                 ))""",
            (
                fixture_id,
                row.kickoff_at - self.kickoff_tolerance,
                row.kickoff_at + self.kickoff_tolerance,
                self.provider_code,
                row.status,
                row.kickoff_at,
                row.provider_match_id,
                row.observed_at,
            ),
        ).fetchone()
        return candidate is not None and self._candidate_mapping_conflict(row, candidate) is None

    def _trusted_duplicate_representative(
        self, member_fixture_id: UUID, row: FixtureObservation
    ) -> UUID | None:
        candidate = self.connection.execute(
            """SELECT fixture.fixture_id,fixture.competition_id,
                      fixture.home_team_id,fixture.away_team_id
                 FROM football.fixture_identity_resolutions resolution
                 JOIN football.product_effective_fixtures fixture
                   ON fixture.fixture_id=resolution.representative_fixture_id
                WHERE resolution.member_fixture_id=%s AND resolution.active
                  AND resolution.resolution_status='DUPLICATE_RESOLVED'
                  AND fixture.identity_status='VERIFIED'
                  AND fixture.kickoff_at BETWEEN %s AND %s""",
            (
                member_fixture_id,
                row.kickoff_at - self.kickoff_tolerance,
                row.kickoff_at + self.kickoff_tolerance,
            ),
        ).fetchone()
        if (
            candidate is None
            or not self._verified_provider_entities(row)
            or self._candidate_mapping_conflict(row, candidate, honor_team_merge=True) is not None
        ):
            return None
        return cast(UUID, candidate[0])

    def _reconcile_direct_mapping_candidate(
        self,
        row: FixtureObservation,
        snapshot_id: UUID,
        member_fixture_id: UUID,
        representative_fixture_id: UUID,
    ) -> bool:
        if member_fixture_id == representative_fixture_id:
            return False
        self._reconcile_retained_members(row, representative_fixture_id, snapshot_id)
        return (
            self._trusted_duplicate_representative(member_fixture_id, row)
            == representative_fixture_id
        )

    def _resolve_conflicting_candidate(
        self,
        row: FixtureObservation,
        snapshot_id: UUID | None,
        direct: tuple[UUID, str],
        fixture_id: UUID,
        history_snapshot: UUID | None,
    ) -> UUID | None:
        """Only an evidence-backed reconciliation may replace a conflicting native binding."""
        if snapshot_id is None:
            return None
        if self._reconcile_direct_mapping_candidate(row, snapshot_id, direct[0], fixture_id):
            return fixture_id
        parent = self._fixture_parent(fixture_id)
        self._record_mapping_decision(
            row,
            snapshot_id,
            parent,
            "CONTRADICTORY",
            "existing match mapping conflicts with exact fixture candidate",
            {
                "rule": "verified_provider_ids_unique_exact_kickoff",
                "existing_fixture_id": str(direct[0]),
                "existing_mapping_method": direct[1],
                "candidate_fixture_id": str(fixture_id),
            }
            | (
                {"candidate_history_source_snapshot_id": str(history_snapshot)}
                if parent is None and history_snapshot is not None
                else {}
            ),
        )
        return None

    def _reconcile_exact_fixture(self, row: FixtureObservation, snapshot_id: UUID) -> UUID | None:
        competition_name = row.provider_competition_name
        if competition_name is None:
            self._record_mapping_decision(
                row, snapshot_id, None, "REVIEW_REQUIRED", "provider competition name missing", {}
            )
            return None
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT fixture.fixture_id, fixture.competition_id,
                       fixture.home_team_id, fixture.away_team_id,
                       competition.name, home.name, away.name,
                       fixture.status, fixture.home_score, fixture.away_score,
                       fixture.history_source_snapshot_id
                FROM (
                    SELECT fixture_id, competition_id, home_team_id, away_team_id,
                           kickoff_at, status, home_score, away_score,
                           NULL::uuid AS history_source_snapshot_id
                    FROM football.product_effective_fixtures WHERE identity_status = 'VERIFIED'
                    UNION ALL
                    SELECT history.fixture_id, history.competition_id, history.home_team_id,
                           history.away_team_id, history.kickoff_at, 'FINISHED',
                           history.home_goals, history.away_goals, history.source_snapshot_id
                    FROM football.product_eligible_fixture_history_at(
                        statement_timestamp(), ARRAY(
                            SELECT h.fixture_id FROM football.product_team_match_history h
                            WHERE h.kickoff_at BETWEEN %s AND %s
                        )) history
                    WHERE NOT EXISTS (SELECT 1 FROM football.product_fixtures existing
                                      WHERE existing.fixture_id = history.fixture_id)
                      AND history.source_kickoff_precision = 'EXACT'
                ) fixture
                JOIN football.product_competitions competition
                  ON competition.competition_id = fixture.competition_id
                JOIN football.product_teams home ON home.team_id = fixture.home_team_id
                JOIN football.product_teams away ON away.team_id = fixture.away_team_id
                WHERE fixture.kickoff_at BETWEEN %s AND %s
                ORDER BY fixture.fixture_id
                """,
                (
                    row.kickoff_at - self.kickoff_tolerance,
                    row.kickoff_at + self.kickoff_tolerance,
                    row.kickoff_at - self.kickoff_tolerance,
                    row.kickoff_at + self.kickoff_tolerance,
                ),
            )
            nearby = cursor.fetchall()
        # A requalified provider-scoped fixture is this native's own record, not a
        # second provider's candidate for it.
        own = stable_id("provider-scoped-match", self.provider_code, row.provider_match_id)
        nearby = [candidate for candidate in nearby if candidate[0] != own]
        trusted_competitions = self._trusted_competitions_for_row(row)
        trusted_teams = self._trusted_teams_for_row(row)
        aliases_by_team = self._team_aliases_for_candidates(nearby)
        # Stored fixtures and mappings compare as the teams and competitions they are now.
        identity = self._identity()
        team_roots = identity.teams(
            {cast(UUID, c[2]) for c in nearby} | {cast(UUID, c[3]) for c in nearby}
        )
        competition_roots = identity.competitions({cast(UUID, c[1]) for c in nearby})
        exact = [
            candidate
            for candidate in nearby
            if (
                competition_roots[candidate[1]] in trusted_competitions
                if trusted_competitions
                else competition_names_match(
                    competition_name, candidate[4], scope_prefixed=self.provider_code == "soccerway"
                )
            )
            and (
                (
                    row.provider_home_team_id is not None
                    and trusted_teams.get(row.provider_home_team_id) == team_roots[candidate[2]]
                )
                or team_names_match(
                    row.home_team_name, candidate[5], aliases_by_team.get(candidate[2], frozenset())
                )
            )
            and (
                (
                    row.provider_away_team_id is not None
                    and trusted_teams.get(row.provider_away_team_id) == team_roots[candidate[3]]
                )
                or team_names_match(
                    row.away_team_name, candidate[6], aliases_by_team.get(candidate[3], frozenset())
                )
            )
        ]
        if len(exact) > 1:
            exact = self._collapse_duplicate_candidates(exact)
        evidence = {
            "rule": "unique_exact_competition_home_away_utc_kickoff_v1",
            "kickoff_tolerance_seconds": int(self.kickoff_tolerance.total_seconds()),
            "provider_competition": competition_name,
            "provider_home_team": row.home_team_name,
            "provider_away_team": row.away_team_name,
            "nearby_candidates": len(nearby),
            "exact_candidates": [str(item[0]) for item in exact],
        }
        if len(exact) != 1:
            if not exact and row.kickoff_at > row.observed_at + timedelta(days=14):
                # Future fixtures beyond the 14-day scheduling horizon are retained as
                # observations and matched once a canonical fixture enters the window.
                return None
            reason = "no exact canonical candidate" if not exact else "ambiguous exact candidates"
            self._record_mapping_decision(
                row, snapshot_id, None, "REVIEW_REQUIRED", reason, evidence
            )
            return None
        candidate = exact[0]
        fixture_id = cast(UUID, candidate[0])
        conflict = self._candidate_mapping_conflict(row, candidate)
        if (
            conflict is None
            and row.status == "FINISHED"
            and candidate[7] == "FINISHED"
            and candidate[8] is not None
            and (candidate[8], candidate[9]) != (row.home_score, row.away_score)
        ):
            conflict = "finished score contradicts canonical result"
            evidence |= {
                "canonical_score": [candidate[8], candidate[9]],
                "provider_score": [row.home_score, row.away_score],
            }
        parent = (
            self._fixture_parent(fixture_id)
            if conflict is not None
            else self._materialize_history_fixture(fixture_id, row.observed_at)
        )
        if parent is None and candidate[10] is not None:
            evidence["candidate_history_source_snapshot_id"] = str(candidate[10])
        self._record_mapping_decision(
            row,
            snapshot_id,
            parent,
            "CONTRADICTORY" if conflict is not None else "REVIEW_REQUIRED",
            conflict
            or (
                "explicit cross-provider evidence required"
                if parent is not None
                else "exact candidate no longer has eligible history or a product fixture"
            ),
            evidence,
        )
        return None

    def _collapse_duplicate_candidates(self, exact: Sequence[Sequence[Any]]) -> list[Sequence[Any]]:
        """Collapse already-resolved duplicate members to their active representative."""
        candidate_ids = [cast(UUID, item[0]) for item in exact]
        reps = active_representative_map(self.connection, candidate_ids)
        if not reps:
            return list(exact)
        by_id = {cast(UUID, item[0]): item for item in exact}
        unique_reps = {reps.get(cid, cid) for cid in candidate_ids}
        if len(unique_reps) != 1:
            return list(exact)
        rep_id = next(iter(unique_reps))
        if rep_id in by_id:
            return [by_id[rep_id]]
        return list(exact)

    def _trusted_competitions_for_row(self, row: FixtureObservation) -> set[UUID]:
        """Canonical competitions the row's admitted full-confidence mappings name."""
        return {
            binding.canonical_id
            for binding in self._competition_bindings(row)
            if binding.full and binding.method in {"explicit_crosswalk", "manual", "deterministic"}
        }

    def _trusted_teams_for_row(self, row: FixtureObservation) -> dict[str, UUID]:
        """Canonical team of each row team that has an admitted full-confidence mapping."""
        return {
            native: binding.canonical_id
            for native, binding in self._team_bindings(
                row.provider_home_team_id, row.provider_away_team_id
            ).items()
            if binding.full
        }

    def _team_aliases_for_candidates(
        self, nearby: Sequence[Sequence[Any]]
    ) -> dict[UUID, frozenset[str]]:
        team_ids = sorted({cast(UUID, c[2]) for c in nearby} | {cast(UUID, c[3]) for c in nearby})
        if not team_ids:
            return {}
        cache: dict[UUID, frozenset[str]] | None = getattr(self, "_team_alias_cache", None)
        missing = [tid for tid in team_ids if cache is None or tid not in cache]
        if missing:
            by_team: dict[UUID, set[str]] = {tid: set() for tid in missing}
            for tid, alias in self.connection.execute(
                """WITH direct AS (
                       SELECT a.team_id AS effective_team_id, a.normalized_name
                       FROM football.product_team_aliases a
                       LEFT JOIN football.providers p ON p.code = a.provider_code
                       LEFT JOIN football.team_provider_mappings m
                         ON m.provider_id = p.id
                        AND m.provider_team_id = a.provider_team_id
                        AND m.valid_to IS NULL
                       WHERE a.team_id = ANY(%s)
                         AND (
                             m.id IS NULL
                             OR COALESCE(
                                 football.product_team_identity_at(m.id, statement_timestamp()),
                                 a.team_id
                             ) = a.team_id
                         )
                   ),
                   redirected AS (
                       SELECT DISTINCT m.provider_id, m.provider_team_id,
                              football.product_team_identity_at(
                                  m.id, statement_timestamp()
                              ) AS effective_team_id
                       FROM football.product_identity_admissions ia
                       JOIN football.team_provider_mappings m ON m.id = ia.mapping_id
                       WHERE ia.entity_type = 'team'
                         AND ia.canonical_id = ANY(%s)
                         AND ia.disposition IN ('ORIGIN_ANCHOR', 'CROSSWALK')
                         AND m.valid_to IS NULL
                   ),
                   red_aliases AS (
                       SELECT r.effective_team_id, a.normalized_name
                       FROM redirected r
                       JOIN football.providers p ON p.id = r.provider_id
                       JOIN football.product_team_aliases a
                         ON a.provider_code = p.code AND a.provider_team_id = r.provider_team_id
                       WHERE r.effective_team_id = ANY(%s)
                   )
                   SELECT effective_team_id, normalized_name FROM direct
                   UNION
                   SELECT effective_team_id, normalized_name FROM red_aliases""",
                (missing, missing, missing),
            ).fetchall():
                if alias:
                    by_team[cast(UUID, tid)].add(str(alias))
            if cache is not None:
                for tid, names in by_team.items():
                    cache[tid] = frozenset(names)
            else:
                return {tid: frozenset(names) for tid, names in by_team.items() if names}
        assert cache is not None
        return {tid: cache[tid] for tid in team_ids if cache.get(tid)}

    def _fixture_parent(self, fixture_id: UUID) -> UUID | None:
        parent = self.connection.execute(
            "SELECT fixture_id FROM football.product_fixtures WHERE fixture_id=%s FOR KEY SHARE",
            (fixture_id,),
        ).fetchone()
        return cast(UUID, parent[0]) if parent is not None else None

    def _materialize_history_fixture(self, fixture_id: UUID, observed_at: datetime) -> UUID | None:
        # The history row's own provider supplies the values, so it must still be permitted.
        history = self.connection.execute(
            """SELECT h.source_snapshot_id, h.fixture_id, h.competition_id, h.home_team_id,
                      h.away_team_id, h.kickoff_at, h.home_goals, h.away_goals
               FROM football.product_eligible_fixture_history_at(
                        statement_timestamp(), ARRAY[%s]::uuid[]) h
               WHERE football.provider_may_write_fixture(
                         h.source_provider_code, h.fixture_id, h.source_snapshot_id)""",
            (fixture_id,),
        ).fetchone()
        if history is not None:
            with fixture_attribution(self.connection, history[0]):
                inserted = self.connection.execute(
                    """INSERT INTO football.product_fixtures (
                           fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                           status, home_score, away_score, forecast_availability, updated_at,
                           result_score_basis
                       ) VALUES (%s, %s, %s, %s, %s, 'FINISHED', %s, %s, 'NOT_ENOUGH_HISTORY',
                                 %s, 'REGULATION_90')
                       ON CONFLICT (fixture_id) DO NOTHING""",
                    (*history[1:], observed_at),
                ).rowcount
            if inserted:
                return fixture_id
        # No insert: an existing parent, or an ineligible or no longer permitted history row.
        return self._fixture_parent(fixture_id)

    def _direct_schedule_representative(
        self, fixture: UUID, row: FixtureObservation, snapshot: UUID | None
    ) -> UUID | None:
        return self._trusted_duplicate_representative(
            fixture, row
        ) or self._revise_trusted_schedule(row, snapshot, fixture)

    def _resolve_fixture(
        self, row: FixtureObservation, snapshot_id: UUID | None = None
    ) -> UUID | None:
        if snapshot_id is not None:
            acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        with self.connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT mapping.match_id, mapping.mapping_method
                FROM football.match_provider_mappings mapping
                JOIN football.providers provider ON provider.id = mapping.provider_id
                WHERE provider.code = %s AND mapping.provider_match_id = %s
                  AND mapping.valid_to IS NULL
                  AND mapping.mapping_method IN ('explicit_crosswalk', 'manual', 'deterministic')
                  AND mapping.mapping_confidence = 1
                """,
                (self.provider_code, row.provider_match_id),
            )
            direct = cursor.fetchall()
            if len(direct) == 1 and conflicts_with_official_kickoff(
                self.connection, direct[0][0], row.kickoff_at
            ):
                if snapshot_id is not None:
                    self._record_mapping_decision(
                        row,
                        snapshot_id,
                        direct[0][0],
                        "REVIEW_REQUIRED",
                        "native kickoff change conflicts with the accepted official schedule",
                        {"candidate_kickoff_at": row.kickoff_at.isoformat()},
                    )
                return None
            if len(direct) == 1:
                representative = self._direct_schedule_representative(
                    direct[0][0], row, snapshot_id
                )
                if representative is not None:
                    return representative
            if (
                len(direct) == 1
                and self._trusted_direct_fixture(direct[0][0], row)
                and direct[0][0]
                != stable_id("provider-scoped-match", self.provider_code, row.provider_match_id)
            ):
                self._requalify_trusted_binding(row, snapshot_id, cast(UUID, direct[0][0]))
                return cast(UUID, direct[0][0])
            cursor.execute(
                """
                SELECT fixture.fixture_id, fixture.competition_id,
                       home_mapping.effective_team_id, away_mapping.effective_team_id,
                       fixture.history_source_snapshot_id
                FROM (
                    SELECT fixture_id, competition_id, home_team_id, away_team_id,
                           kickoff_at, 'EXACT' AS source_kickoff_precision,
                           home_score, away_score, NULL::uuid AS history_source_snapshot_id
                    FROM football.product_effective_fixtures WHERE identity_status = 'VERIFIED'
                    UNION ALL
                    SELECT history.fixture_id, history.competition_id, history.home_team_id,
                           history.away_team_id, history.kickoff_at,
                           history.source_kickoff_precision, history.home_goals, history.away_goals,
                           history.source_snapshot_id
                    FROM football.product_eligible_fixture_history_at(
                        statement_timestamp(), ARRAY(
                            SELECT h.fixture_id FROM football.product_team_match_history h
                            WHERE h.kickoff_at BETWEEN %s AND %s
                        )) history
                    WHERE NOT EXISTS (SELECT 1 FROM football.product_fixtures existing
                                      WHERE existing.fixture_id = history.fixture_id)
                ) fixture
                JOIN football.competition_provider_mappings competition_mapping
                  ON competition_mapping.competition_id = fixture.competition_id
                JOIN football.providers provider
                  ON provider.id = competition_mapping.provider_id AND provider.code = %s
                -- A provider still mapped to a merged team ID matches the survivor's
                -- fixture, so no second serving fixture is created. The provider's own
                -- team IDs are returned, so its native bindings stay as recorded and a
                -- reversal finds them unchanged.
                JOIN LATERAL (
                    SELECT hm.effective_team_id FROM football.product_effective_team_mappings hm
                    WHERE hm.provider_id = provider.id AND hm.provider_team_id = %s
                      AND hm.valid_to IS NULL
                      AND football.product_mapping_trusted('team', hm.id, hm.effective_team_id)
                      AND football.product_team_merge_at(
                              hm.effective_team_id, statement_timestamp())
                          = football.product_team_merge_at(
                              fixture.home_team_id, statement_timestamp())
                    ORDER BY hm.effective_team_id = fixture.home_team_id DESC LIMIT 1
                ) home_mapping ON true
                JOIN LATERAL (
                    SELECT am.effective_team_id FROM football.product_effective_team_mappings am
                    WHERE am.provider_id = provider.id AND am.provider_team_id = %s
                      AND am.valid_to IS NULL
                      AND football.product_mapping_trusted('team', am.id, am.effective_team_id)
                      AND football.product_team_merge_at(
                              am.effective_team_id, statement_timestamp())
                          = football.product_team_merge_at(
                              fixture.away_team_id, statement_timestamp())
                    ORDER BY am.effective_team_id = fixture.away_team_id DESC LIMIT 1
                ) away_mapping ON true
                WHERE competition_mapping.provider_competition_id = %s
                  AND competition_mapping.provider_competition_scope IN ('', %s)
                  AND competition_mapping.valid_to IS NULL
                  AND competition_mapping.mapping_method IN (
                      'explicit_crosswalk', 'manual', 'deterministic'
                  )
                  AND competition_mapping.mapping_confidence = 1
                  AND football.product_mapping_trusted(
                      'competition', competition_mapping.id, competition_mapping.competition_id)
                  AND ((fixture.source_kickoff_precision = 'EXACT'
                        AND fixture.kickoff_at BETWEEN %s AND %s)
                       OR (fixture.source_kickoff_precision = 'DATE_ONLY'
                           AND fixture.kickoff_at::date = %s::date
                           AND fixture.home_score = %s AND fixture.away_score = %s))
                ORDER BY fixture.fixture_id
                """,
                (
                    row.kickoff_at - timedelta(days=1),
                    row.kickoff_at + timedelta(days=1),
                    self.provider_code,
                    row.provider_home_team_id,
                    row.provider_away_team_id,
                    row.provider_competition_id,
                    self._competition_scope(row),
                    row.kickoff_at - self.kickoff_tolerance,
                    row.kickoff_at + self.kickoff_tolerance,
                    row.kickoff_at,
                    row.home_score,
                    row.away_score,
                ),
            )
            candidates = cursor.fetchall()
        if len(candidates) == 1:
            return self._resolve_unique_candidate(
                row, snapshot_id, direct[0] if len(direct) == 1 else None, candidates[0]
            )
        if snapshot_id is None:
            return None
        reconciled = self._resolve_pending_schedule(
            row, snapshot_id
        ) or self._reconcile_exact_fixture(row, snapshot_id)
        if reconciled is None and len(direct) == 1 and self._verified_provider_entities(row):
            return None
        provisional_id = stable_id(
            "provider-scoped-match", self.provider_code, row.provider_match_id
        )
        return reconciled or (
            provisional_id if any(item[0] == provisional_id for item in direct) else None
        )

    def _resolve_unique_candidate(
        self,
        row: FixtureObservation,
        snapshot_id: UUID | None,
        direct: tuple[UUID, str] | None,
        candidate: tuple[UUID, UUID, UUID, UUID, UUID | None],
    ) -> UUID | None:
        fixture_id, _, _, _, history_snapshot = candidate
        if direct is not None and direct[0] != fixture_id:
            return self._resolve_conflicting_candidate(
                row, snapshot_id, direct, fixture_id, history_snapshot
            )
        parent = self._materialize_history_fixture(fixture_id, row.observed_at)
        if snapshot_id is None:
            return parent
        evidence = {"rule": "verified_competition_team_ids_unique_kickoff_or_date_score"}
        if parent is None:
            evidence["candidate_fixture_id"] = str(fixture_id)
            if history_snapshot is not None:
                evidence["candidate_history_source_snapshot_id"] = str(history_snapshot)
            self._record_mapping_decision(
                row,
                snapshot_id,
                None,
                "REVIEW_REQUIRED",
                "exact candidate no longer has eligible history or a product fixture",
                evidence,
            )
            return None
        if self.score_only and direct is None:
            self.missing_mappings_detected.append(
                {
                    "provider": self.provider_code,
                    "provider_match_id": row.provider_match_id,
                    "fixture_id": str(parent),
                    "reason": "trusted_entities_unique_kickoff",
                }
            )
            return parent
        self._persist_deterministic_mapping(
            row, snapshot_id, candidate, mapping_method="explicit_crosswalk"
        )
        self._record_mapping_decision(
            row,
            snapshot_id,
            parent,
            "AUTO_ACCEPTED",
            "verified provider IDs and kickoff matched",
            evidence,
        )
        return parent

    def _resolve_pending_schedule(self, row: FixtureObservation, snapshot: UUID) -> UUID | None:
        if self.provider_code != "fotmob" or row.status != "SCHEDULED":
            return None
        target = self._pending_schedule_target(row)
        if target is None:
            return None
        fixture, competition, home, away, season, origin, original_kickoff = target
        verifier = RetainedIdentityVerifier(self.data_root)
        prior = retained_fotmob_schedule(
            self.connection, self.data_root, origin, row.provider_match_id, verifier=verifier
        )
        incoming = retained_fotmob_schedule(
            self.connection, self.data_root, snapshot, row.provider_match_id, verifier=verifier
        )
        api = trusted_api_football_fixture_schedules(self.connection, verifier, fixture)
        if (
            prior is None
            or incoming is None
            or len(api) != 1
            or prior.row.kickoff_at != original_kickoff
            or incoming.row.kickoff_at != row.kickoff_at
            or prior.row.observed_at >= incoming.row.observed_at
            or schedule_context(prior.row) != schedule_context(row)
            or schedule_context(incoming.row) != schedule_context(row)
            or {prior.row.status, incoming.row.status} != {"SCHEDULED"}
        ):
            return None
        api_snapshot, approved = api[0]
        if (
            prior.season != f"{approved.season}/{int(approved.season) + 1}"
            or incoming.season not in {None, prior.season}
            or stable_id("season", competition, approved.season) != season
            or approved.kickoff != row.kickoff_at
            or {prior.round_name, incoming.round_name} != {approved.round_name}
        ):
            return None
        occurrence = (competition, season, home, away)
        candidates = fixture_schedule_candidates(
            self.connection, occurrence, row.kickoff_at, incoming.round_name
        )
        if len(candidates) != 1 or candidates[0][0] != fixture:
            return None
        self._persist_deterministic_mapping(
            row, snapshot, target[:4], mapping_method="explicit_crosswalk"
        )
        self._record_mapping_decision(
            row,
            snapshot,
            fixture,
            "AUTO_ACCEPTED",
            "retained native move corroborates existing fixture kickoff",
            {
                "prior_snapshot_id": str(origin),
                "prior_sha256": prior.sha256,
                "api_football_snapshot_id": str(api_snapshot),
                "api_football_sha256": approved.sha256,
                "snapshot_sha256": incoming.sha256,
            },
        )
        return fixture

    def _pending_schedule_target(
        self, row: FixtureObservation
    ) -> tuple[UUID, UUID, UUID, UUID, UUID, UUID, datetime] | None:
        candidates = self.connection.execute(
            """SELECT DISTINCT f.fixture_id,f.competition_id,f.home_team_id,f.away_team_id,
                      m.season_id,o.source_snapshot_id,o.kickoff_at
               FROM football.product_provider_mapping_decisions d
               JOIN football.product_provider_fixture_observations o
                 ON o.provider_code=d.provider_code AND o.provider_match_id=d.provider_match_id
                AND o.source_snapshot_id=d.source_snapshot_id
               JOIN football.product_effective_fixtures f ON f.fixture_id=d.candidate_fixture_id
               JOIN football.matches m ON m.id=f.fixture_id
               WHERE d.provider_code='fotmob' AND d.provider_match_id=%s
                 AND d.disposition='REVIEW_REQUIRED'
                 AND d.reason='nearby verified fixture requires occurrence evidence'
                 AND o.canonical_fixture_id IS NULL AND o.canonical_status='SCHEDULED'
                 AND o.kickoff_at<>%s AND f.kickoff_at=%s AND f.status='SCHEDULED'
                 AND f.identity_status='VERIFIED'
                 AND NOT EXISTS (
                     SELECT 1 FROM football.match_provider_mappings b
                     JOIN football.providers p ON p.id=b.provider_id AND p.code=d.provider_code
                     WHERE b.provider_match_id=d.provider_match_id AND b.valid_to IS NULL
                 )
               LIMIT 2""",
            (row.provider_match_id, row.kickoff_at, row.kickoff_at),
        ).fetchall()
        if len(candidates) != 1 or not self._verified_provider_entities(row):
            return None
        target = candidates[0]
        if self._candidate_mapping_conflict(row, target[:4]) is not None:
            return None
        return cast(tuple[UUID, UUID, UUID, UUID, UUID, UUID, datetime], target)

    def _resolve_scoped_insert_valid_from(
        self,
        cursor: Any,
        scoped: bool,
        write_scope: str,
        provider_id: UUID,
        provider_value: str,
        canonical_value: UUID,
        mapping_at: datetime,
        observed_at: datetime,
        valid_from: datetime | None,
    ) -> Any:
        if not scoped or write_scope == "":
            return valid_from
        handled, resolved = self._prepare_scoped_competition_insert(
            cursor,
            provider_id,
            provider_value,
            canonical_value,
            mapping_at,
            observed_at,
            valid_from,
        )
        return _SKIP_SCOPED_INSERT if handled else resolved

    def _prepare_scoped_competition_insert(
        self,
        cursor: Any,
        provider_id: UUID,
        provider_value: str,
        canonical_value: UUID,
        mapping_at: datetime,
        observed_at: datetime,
        valid_from: datetime | None,
    ) -> tuple[bool, datetime | None]:
        """Avoid duplicate scoped inserts and overlapping retired unscoped ranges."""
        cursor.execute(
            """SELECT id, last_seen_at
                 FROM football.competition_provider_mappings
                WHERE provider_id = %s AND provider_competition_id = %s
                  AND competition_id = %s AND valid_to IS NULL
                ORDER BY valid_from DESC NULLS LAST LIMIT 1""",
            (provider_id, provider_value, canonical_value),
        )
        same_comp = cursor.fetchone()
        if same_comp is not None:
            if same_comp[1] < observed_at:
                cursor.execute(
                    "UPDATE football.competition_provider_mappings "
                    "SET last_seen_at = %s WHERE id = %s",
                    (observed_at, same_comp[0]),
                )
            return True, valid_from
        if valid_from is None:
            cursor.execute(
                """SELECT max(valid_to)
                     FROM football.competition_provider_mappings
                    WHERE provider_id = %s AND provider_competition_id = %s
                      AND provider_competition_scope = '' AND valid_to IS NOT NULL""",
                (provider_id, provider_value),
            )
            retired = cursor.fetchone()
            if retired is not None and retired[0] is not None:
                valid_from = max(mapping_at, retired[0])
        return False, valid_from

    def _insert_provider_mapping_row(
        self,
        cursor: Any,
        table: str,
        canonical_column: str,
        identity_column: str,
        scoped: bool,
        write_scope: str,
        canonical_value: UUID,
        provider_id: UUID,
        provider_value: str,
        mapping_at: datetime,
        observed_at: datetime,
        mapping_method: str,
        snapshot_id: UUID,
    ) -> None:
        valid_from = mapping_at if mapping_method in {"manual", "explicit_crosswalk"} else None
        valid_from = self._resolve_scoped_insert_valid_from(
            cursor,
            scoped,
            write_scope,
            provider_id,
            provider_value,
            canonical_value,
            mapping_at,
            observed_at,
            valid_from,
        )
        if valid_from is _SKIP_SCOPED_INSERT:
            return
        cursor.execute(
            f"""INSERT INTO football.{table} (
                    {canonical_column}, provider_id, {identity_column},
                    valid_from, first_seen_at, last_seen_at,
                    mapping_method, mapping_confidence, source_snapshot_id
                    {", provider_competition_scope" if scoped else ""}
                 ) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s
                    {", %s" if scoped else ""})""",
            (
                canonical_value,
                provider_id,
                provider_value,
                valid_from,
                mapping_at,
                max(mapping_at, observed_at),
                mapping_method,
                snapshot_id,
                *((write_scope,) if scoped else ()),
            ),
        )

    def _persist_deterministic_mapping(
        self,
        row: FixtureObservation,
        snapshot_id: UUID,
        candidate: Sequence[Any],
        *,
        mapping_method: str = "deterministic",
        competition_only: bool = False,
        preserve_observations: bool = False,
    ) -> None:
        fixture_id, competition_id, home_team_id, away_team_id = candidate[:4]
        mapping_at = (
            datetime.now(UTC)
            if mapping_method in {"manual", "explicit_crosswalk"}
            else row.observed_at
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM football.providers WHERE code = %s", (self.provider_code,)
            )
            provider = cursor.fetchone()
            if provider is None:
                raise ValueError("provider registration missing")
            provider_id = provider[0]
            entities = (
                (
                    "competition_provider_mappings",
                    "provider_competition_id",
                    "competition_id",
                    row.provider_competition_id,
                    competition_id,
                ),
                (
                    "team_provider_mappings",
                    "provider_team_id",
                    "team_id",
                    row.provider_home_team_id,
                    home_team_id,
                ),
                (
                    "team_provider_mappings",
                    "provider_team_id",
                    "team_id",
                    row.provider_away_team_id,
                    away_team_id,
                ),
                (
                    "match_provider_mappings",
                    "provider_match_id",
                    "match_id",
                    row.provider_match_id,
                    fixture_id,
                ),
            )
            scope = self._competition_scope(row)
            write_scope = scope if self._scoped_native_competition(row) else ""
            for table, identity_column, canonical_column, provider_value, canonical_value in (
                entities[:1] if competition_only else entities
            ):
                scoped = table == "competition_provider_mappings"
                scope_filter = "AND provider_competition_scope IN ('', %s)" if scoped else ""
                scope_value: tuple[str, ...] = (scope,) if scoped else ()
                read_table = (
                    "product_effective_team_mappings"
                    if table == "team_provider_mappings"
                    else table
                )
                read_column = (
                    "effective_team_id" if table == "team_provider_mappings" else canonical_column
                )
                trust = (
                    f"football.product_mapping_trusted('team',id,{read_column})"
                    if table == "team_provider_mappings"
                    else f"football.product_mapping_trusted('competition',id,{read_column})"
                    if table == "competition_provider_mappings"
                    else "false"
                )
                cursor.execute(
                    f"""SELECT {read_column}, mapping_method, {canonical_column}, {trust}
                         FROM football.{read_table}
                         WHERE provider_id = %s AND {identity_column} = %s AND valid_to IS NULL
                         {scope_filter}""",
                    (provider_id, provider_value, *scope_value),
                )
                existing = cursor.fetchone()
                if existing is not None:
                    corrected = existing[0] != existing[2]
                    preserve_observations |= corrected
                    admitted = existing[3]
                    if corrected and existing[0] != canonical_value:
                        raise ValueError(
                            "linked correction conflicts with requested fixture mapping"
                        )
                    if existing[0] != canonical_value or (
                        mapping_method == "manual"
                        and existing[1] != "manual"
                        and not corrected
                        and not admitted
                    ):
                        provisional_id = (
                            self._provider_scoped_competition(row)
                            if scoped
                            else self._provider_scoped_identity(table, provider_value)
                        )
                        if mapping_method != "manual" and (
                            mapping_method != "explicit_crosswalk" or existing[0] != provisional_id
                        ):
                            raise ValueError(f"contradictory existing {table} mapping")
                        cursor.execute(
                            f"""UPDATE football.{table}
                                   SET valid_to = %s, last_seen_at = GREATEST(last_seen_at, %s)
                                 WHERE provider_id = %s AND {identity_column} = %s
                                   AND valid_to IS NULL {scope_filter}""",
                            (mapping_at, mapping_at, provider_id, provider_value, *scope_value),
                        )
                    else:
                        cursor.execute(
                            f"""UPDATE football.{table}
                                   SET last_seen_at = %s
                                 WHERE provider_id = %s AND {identity_column} = %s
                                   AND valid_to IS NULL AND last_seen_at < %s {scope_filter}""",
                            (
                                row.observed_at,
                                provider_id,
                                provider_value,
                                row.observed_at,
                                *scope_value,
                            ),
                        )
                        continue
                self._settle_native_collision(
                    row, snapshot_id, provider_id, fixture_id, table, mapping_method
                )
                self._insert_provider_mapping_row(
                    cursor,
                    table,
                    canonical_column,
                    identity_column,
                    scoped,
                    write_scope,
                    canonical_value,
                    provider_id,
                    provider_value,
                    mapping_at,
                    row.observed_at,
                    mapping_method,
                    snapshot_id,
                )
            team_aliases = (
                (row.provider_home_team_id, row.home_team_name, home_team_id),
                (row.provider_away_team_id, row.away_team_name, away_team_id),
            )
            for provider_team_id, team_name, team_id in () if competition_only else team_aliases:
                normalized_name = normalize_team_name(team_name)
                if not normalized_name:
                    logging.getLogger(__name__).warning(
                        "search alias unavailable for provider=%s team=%s snapshot=%s; "
                        "original name retained",
                        self.provider_code,
                        provider_team_id,
                        snapshot_id,
                    )
                    continue
                cursor.execute(
                    """INSERT INTO football.product_team_aliases (
                           provider_code, provider_team_id, normalized_name, team_id
                       ) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (provider_code, provider_team_id) DO UPDATE SET
                           normalized_name = EXCLUDED.normalized_name,
                           team_id = CASE WHEN %s IN ('manual', 'explicit_crosswalk')
                               THEN EXCLUDED.team_id
                               ELSE football.product_team_aliases.team_id END""",
                    (
                        self.provider_code,
                        provider_team_id,
                        normalized_name,
                        team_id,
                        mapping_method,
                    ),
                )
            if not preserve_observations and not competition_only:
                cursor.execute(
                    """UPDATE football.product_provider_resource_observations
                      SET canonical_fixture_id = %s,
                          known_at = CASE WHEN point_in_time_eligibility = 'UNKNOWN'
                              THEN GREATEST(COALESCE(known_at, observed_at), %s)
                              ELSE known_at END,
                          point_in_time_eligibility = CASE
                              WHEN point_in_time_eligibility = 'UNKNOWN' THEN 'ELIGIBLE'
                              ELSE point_in_time_eligibility END
                    WHERE provider_code = %s AND provider_match_id = %s""",
                    (fixture_id, mapping_at, self.provider_code, row.provider_match_id),
                )
        self._store_observation(row, snapshot_id, fixture_id)

    def _create_provider_scoped_fixture(
        self, row: FixtureObservation, snapshot_id: UUID, *, season_label: str | None = None
    ) -> UUID | None:
        """Create a fixture only when its competition season is known."""
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK,))
        existing_mapping = self.connection.execute(
            """SELECT mapping.match_id
                 FROM football.match_provider_mappings mapping
                 JOIN football.providers provider ON provider.id=mapping.provider_id
                WHERE provider.code=%s AND mapping.provider_match_id=%s
                  AND mapping.valid_to IS NULL""",
            (self.provider_code, row.provider_match_id),
        ).fetchone()
        provisional_id = self._provider_scoped_identity(
            "match_provider_mappings", row.provider_match_id
        )
        if existing_mapping is not None and existing_mapping[0] != provisional_id:
            # A native bound elsewhere is never admitted here; recording an admission
            # review would supersede the decision that explains why it stayed unbound.
            return None
        resolved_season = self._resolved_admission_season(row, snapshot_id, season_label)
        if resolved_season is None:
            return None
        season_label, season_source = resolved_season
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT football.product_competition_root(mapping.competition_id)
                     FROM football.competition_provider_mappings mapping
                     JOIN football.providers provider ON provider.id = mapping.provider_id
                    WHERE provider.code = %s
                      AND mapping.provider_competition_id = %s
                      AND mapping.provider_competition_scope IN ('', %s)
                      AND mapping.valid_to IS NULL
                      AND mapping.mapping_confidence = 1""",
                (self.provider_code, row.provider_competition_id, self._competition_scope(row)),
            )
            mapped_competition = cursor.fetchone()
        competition_id = (
            cast(UUID, mapped_competition[0])
            if mapped_competition is not None
            else (
                self._infer_scoped_competition_by_teams(row)
                or self._provider_scoped_competition(row)
            )
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT season_label, metadata_status, geographic_scope
                   FROM football.product_competitions
                   WHERE competition_id = %s""",
                (competition_id,),
            )
            metadata = cursor.fetchone()
        season_label = self._usable_provider_season_label(row, snapshot_id, season_label, metadata)
        if season_label is None:
            return None
        self._load_geographic_scopes()
        assert self._geographic_scopes is not None
        inferred_geo = self._geographic_scopes.get(
            row.provider_competition_id
        ) or infer_competition_geography(self.provider_code, row.provider_competition_name)
        normalized_comp = normalize_canonical_competition(
            self.provider_code,
            row.provider_competition_name or "",
            inferred_geo,
        )
        if normalized_comp.edition and season_source != "PROVIDER":
            season_label = normalized_comp.edition
        if mapped_competition is None:
            competition_id, metadata = self._maybe_retarget_verified_competition(
                row, normalized_comp, competition_id, metadata
            )
        geographic_scope = self._resolve_competition_geography(
            row, snapshot_id, metadata, normalized_comp, inferred_geo
        )
        if geographic_scope is None:
            return None
        source_season_label = season_label
        season_label = self._admission_season_label(
            row, metadata, season_label, season_source, competition_id
        )
        season_id = stable_id("season", competition_id, season_label)
        home_id = self._mapped_or_scoped_team(row.provider_home_team_id)
        away_id = self._mapped_or_scoped_team(row.provider_away_team_id)
        verified = self._fixture_identity_is_verified(
            row, competition_id, metadata, season_label, home_id, away_id
        )
        if (
            verified
            and (
                settled := self._settle_nearby_schedule(
                    row, snapshot_id, (competition_id, season_id, home_id, away_id)
                )
            )[0]
        ):
            return settled[1]
        fixture_id = (
            fixture_identity(competition_id, season_label, row.kickoff_at, home_id, away_id)
            if verified
            else stable_id("provider-scoped-match", self.provider_code, row.provider_match_id)
        )
        # A copy removed by governed deletion lives on its survivor (#883).
        survivor = None if home_id == away_id else deleted_fixture(self.connection, fixture_id)
        if home_id == away_id or survivor:
            return survivor
        norm_geo_scope, norm_geo_continent = normalize_geography(geographic_scope)
        resolved_country = (
            norm_geo_scope
            or (normalized_comp.country if normalized_comp.country != "Unknown" else None)
            or "Unknown"
        )
        resolved_continent = (
            norm_geo_continent
            or (normalized_comp.continent if normalized_comp.continent != "Unknown" else None)
            or "Unknown"
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO football.competitions (id) VALUES (%s) ON CONFLICT DO NOTHING",
                (competition_id,),
            )
            cursor.execute(
                """INSERT INTO football.product_competitions (
                       competition_id, name, country, continent, division,
                       competition_type, season_label, fixtures_available,
                       results_available, availability_status, source_roles, updated_at,
                       metadata_status, geographic_scope
                   ) VALUES (%s, %s, %s, %s, NULL, 'UNKNOWN', %s, true, %s,
                       'SOURCE_DATA_INCOMPLETE', %s::jsonb, %s, 'PROVISIONAL', %s)
                   ON CONFLICT (competition_id) DO UPDATE SET
                       name = CASE WHEN football.product_competitions.metadata_status = 'VERIFIED'
                           THEN football.product_competitions.name
                           ELSE EXCLUDED.name END,
                       country = CASE
                           WHEN football.product_competitions.metadata_status = 'VERIFIED'
                               AND lower(football.product_competitions.country) <> 'unknown'
                           THEN football.product_competitions.country
                           WHEN lower(EXCLUDED.country) <> 'unknown'
                           THEN EXCLUDED.country
                           ELSE football.product_competitions.country END,
                       continent = CASE
                           WHEN football.product_competitions.metadata_status = 'VERIFIED'
                               AND lower(football.product_competitions.continent) <> 'unknown'
                           THEN football.product_competitions.continent
                           WHEN lower(EXCLUDED.continent) <> 'unknown'
                           THEN EXCLUDED.continent
                           ELSE football.product_competitions.continent END,
                       geographic_scope = COALESCE(
                           football.product_competitions.geographic_scope,
                           EXCLUDED.geographic_scope),
                       updated_at = GREATEST(
                           football.product_competitions.updated_at, EXCLUDED.updated_at
                       )""",
                (
                    competition_id,
                    normalized_comp.name or row.provider_competition_name,
                    resolved_country,
                    resolved_continent,
                    season_label,
                    row.status == "FINISHED" and row.home_score is not None,
                    json.dumps(
                        {
                            "fixtures": [self.provider_code],
                            "results": [self.provider_code],
                            "standings": [],
                            "h2h": [],
                            "team_stats": [],
                        },
                        sort_keys=True,
                    ),
                    row.observed_at,
                    db_geographic_scope(geographic_scope),
                ),
            )
            cursor.execute(
                """INSERT INTO football.seasons (id, competition_id)
                   VALUES (%s, %s) ON CONFLICT DO NOTHING""",
                (season_id, competition_id),
            )
            team_country = _domestic_team_country(geographic_scope)
            for team_id, name in ((home_id, row.home_team_name), (away_id, row.away_team_name)):
                cursor.execute(
                    """INSERT INTO football.teams (id, entity_kind)
                       VALUES (%s, 'club') ON CONFLICT DO NOTHING""",
                    (team_id,),
                )
                cursor.execute(
                    """INSERT INTO football.product_teams (team_id, name, country, updated_at)
                       VALUES (%s, %s, %s, %s) ON CONFLICT (team_id) DO UPDATE SET
                           country = COALESCE(
                               NULLIF(football.product_teams.country, ''),
                               EXCLUDED.country
                           ),
                           updated_at = GREATEST(
                               football.product_teams.updated_at, EXCLUDED.updated_at
                           )""",
                    (team_id, name, team_country, row.observed_at),
                )
            cursor.execute(
                """INSERT INTO football.matches (id, competition_id, season_id)
                   VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
                (fixture_id, competition_id, season_id),
            )
            with fixture_attribution(self.connection, snapshot_id):
                cursor.execute(
                    """INSERT INTO football.product_fixtures (
                           fixture_id, competition_id, home_team_id, away_team_id,
                           kickoff_at, status, home_score, away_score,
                           forecast_availability, updated_at, result_score_basis, identity_status,
                           round_name
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                           %s, %s, %s, %s, %s)
                       ON CONFLICT (fixture_id) DO NOTHING""",
                    (
                        fixture_id,
                        competition_id,
                        home_id,
                        away_id,
                        row.kickoff_at,
                        row.status,
                        row.home_score,
                        row.away_score,
                        "NOT_ENOUGH_HISTORY" if verified else "SOURCE_DATA_INCOMPLETE",
                        row.source_updated_at or row.observed_at,
                        row.result_score_basis,
                        "VERIFIED" if verified else "PROVISIONAL",
                        row.round_name if isinstance(row, FotmobLiveScore) else None,
                    ),
                )
            created = cursor.rowcount == 1
        candidate = (
            fixture_id,
            competition_id,
            home_id,
            away_id,
            row.provider_competition_name,
            row.home_team_name,
            row.away_team_name,
            row.status,
            row.home_score,
            row.away_score,
        )
        self._persist_deterministic_mapping(
            row,
            snapshot_id,
            candidate,
            mapping_method="explicit_crosswalk" if verified else "deterministic",
        )
        self._record_mapping_decision(
            row,
            snapshot_id,
            fixture_id,
            "AUTO_ACCEPTED",
            "provider-scoped canonical fixture created",
            {
                "identity_scope": "verified_provider_ids" if verified else "provider",
                "forecast_eligible": verified,
                "season_label": season_label,
                "source_season_label": source_season_label,
                "season_source": season_source,
            },
        )
        return fixture_id if created else fixture_id

    def _resolve_competition_geography(
        self,
        row: FixtureObservation,
        snapshot_id: UUID,
        metadata: Any,
        normalized_comp: Any,
        inferred_geo: str | None,
    ) -> str | None:
        geographic_scope = normalized_comp.geographic_scope or inferred_geo
        if metadata is not None and metadata[2] is not None:
            norm_provider_geo, _ = normalize_geography(geographic_scope)
            norm_canonical_geo, _ = normalize_geography(metadata[2])
            if (
                norm_provider_geo is not None
                and norm_canonical_geo is not None
                and norm_provider_geo != norm_canonical_geo
            ):
                self._record_mapping_decision(
                    row,
                    snapshot_id,
                    None,
                    "REVIEW_REQUIRED",
                    "CONFLICTING_COMPETITION_GEOGRAPHY",
                    {"provider_scope": norm_provider_geo, "canonical_scope": norm_canonical_geo},
                )
                return None
            geographic_scope = norm_canonical_geo or metadata[2]
        if geographic_scope is None:
            self._record_mapping_decision(
                row,
                snapshot_id,
                None,
                "REVIEW_REQUIRED",
                "CANONICAL_FIXTURE_GEOGRAPHY_REQUIRED",
                {},
            )
            return None
        return str(geographic_scope)

    def _maybe_retarget_verified_competition(
        self,
        row: FixtureObservation,
        normalized_comp: Any,
        competition_id: UUID,
        metadata: Any,
    ) -> tuple[UUID, Any]:
        verified_id = self._resolve_verified_competition(row, normalized_comp)
        if verified_id is None and getattr(normalized_comp, "edition", None):
            verified_id = self._resolve_exact_edition_competition(normalized_comp)
        if verified_id is None or verified_id == competition_id:
            return competition_id, metadata
        with self.connection.cursor() as cursor:
            cursor.execute(
                """SELECT season_label, metadata_status, geographic_scope
                   FROM football.product_competitions
                   WHERE competition_id = %s""",
                (verified_id,),
            )
            return verified_id, cursor.fetchone()

    def _resolve_exact_edition_competition(self, normalized: Any) -> UUID | None:
        """Bind a year-bearing competition name (e.g. 'Reykjavik Cup - 2027') to a unique
        existing VERIFIED non-retired canonical competition with identical scope and key."""
        if not normalized.name:
            return None
        geo_value = (normalized.geographic_scope or normalized.country or "").strip()
        target_slug = country_slug(geo_value)
        is_international = not target_slug and geo_value.casefold() in {"international", "world"}
        if not target_slug and not is_international:
            return None
        target_key = competition_name_key(normalized.name)
        if not target_key.words:
            return None
        if is_international and len(target_key.words) < 2 and target_key.confederation is None:
            return None
        rows = self.connection.execute(
            """SELECT football.product_competition_root(c.competition_id),
                      c.name, COALESCE(c.geographic_scope, c.country, '')
               FROM football.product_competitions c
               WHERE c.metadata_status = 'VERIFIED'
                 AND NOT football.product_competition_retired(c.competition_id)
                 AND NOT EXISTS (
                     SELECT 1 FROM football.competition_identity_redirects r
                     WHERE r.reversed_at IS NULL AND r.competition_id = c.competition_id
                 )"""
        ).fetchall()
        matched: set[UUID] = set()
        for cid, cname, cgeo in rows:
            cnorm = normalize_canonical_competition("", cname, cgeo)
            cgeo_val = (cnorm.geographic_scope or cgeo or "").strip()
            cslug = country_slug(cgeo_val)
            if is_international:
                scope_ok = not cslug and cgeo_val.casefold() in {"international", "world"}
            else:
                scope_ok = cslug == target_slug
            if scope_ok and competition_name_key(cnorm.name) == target_key:
                matched.add(cast(UUID, cid))
        return next(iter(matched)) if len(matched) == 1 else None

    def _resolve_verified_competition(
        self, row: FixtureObservation, normalized: Any
    ) -> UUID | None:
        """Bind an unmapped provider competition to a unique corroborated VERIFIED root."""
        if not normalized.name:
            return None
        target_slug = country_slug(normalized.geographic_scope or normalized.country)
        row_variants = competition_name_variants(normalized.name, target_slug)
        if not row_variants:
            return None
        if self._verified_competitions is None:
            self._verified_competitions = self.connection.execute(
                """SELECT c.competition_id, c.name, COALESCE(c.geographic_scope, c.country, '')
                   FROM football.product_competitions c
                   WHERE c.metadata_status = 'VERIFIED'
                     AND NOT football.product_competition_retired(c.competition_id)
                     AND NOT EXISTS (
                         SELECT 1 FROM football.competition_identity_redirects r
                         WHERE r.reversed_at IS NULL AND r.competition_id = c.competition_id
                     )"""
            ).fetchall()
        candidates = self._verified_competitions
        local = [
            (cid, cname) for cid, cname, cgeo in candidates if country_slug(cgeo) == target_slug
        ]
        # A verified alias names the competition; its own name is compared otherwise.
        if self._competition_aliases is None:
            self._competition_aliases = CompetitionAliases.load(self.connection)
        aliased = self._competition_aliases.roots(normalized.name, target_slug, self.provider_code)
        matched = [cid for cid, _ in local if cid in aliased] or [
            cid
            for cid, cname in local
            if any(
                names_agree(a, b)
                for a in row_variants
                for b in competition_name_variants(cname, target_slug)
            )
        ]
        if len(aliased) > 1 or len(matched) > 1:
            return None
        if not matched:
            return self._translated_competition(row, normalized.name, target_slug, local)
        candidate_id = matched[0]
        # A verified alias is recorded evidence for the name: one club then corroborates.
        # A name that only agrees needs both clubs.
        clubs = 1 if aliased else 2
        return candidate_id if self._competition_corroborated(row, candidate_id, clubs) else None

    def _translated_competition(
        self, row: FixtureObservation, name: str, slug: str, local: Sequence[tuple[UUID, str]]
    ) -> UUID | None:
        """The one competition whose name means the same in the country's languages, when
        the row's teams already play in it. Translation alone binds nothing."""
        matched = [cid for cid, cname in local if translated_names_agree(name, cname, slug)]
        if len(matched) != 1:
            return None
        return matched[0] if self._competition_corroborated(row, matched[0]) else None

    def _competition_corroborated(
        self, row: FixtureObservation, competition_id: UUID, clubs_needed: int = 2
    ) -> bool:
        """Whether the row's teams already play in a competition its name points to.

        A competition name only proposes a candidate. It binds when a team of the row with
        an admitted mapping plays in the competition, or when ``clubs_needed`` of its clubs
        (both, unless a verified competition alias named it), by name or stored alias, are
        among its teams. A shared kickoff time never corroborates: many competitions kick
        off at the same time.
        """
        mapped = sorted(
            {
                binding.canonical_id
                for binding in self._team_bindings(
                    row.provider_home_team_id, row.provider_away_team_id
                ).values()
                if binding.full
            },
            key=str,
        )
        if (
            mapped
            and self.connection.execute(
                """SELECT 1 FROM football.product_effective_fixtures f
               WHERE f.competition_id = %s AND f.identity_status = 'VERIFIED'
                 AND (f.home_team_id = ANY(%s) OR f.away_team_id = ANY(%s))
               LIMIT 1""",
                (competition_id, mapped, mapped),
            ).fetchone()
        ):
            return True
        clubs = {normalize_team_name(row.home_team_name), normalize_team_name(row.away_team_name)}
        clubs.discard("")
        if len(clubs) < clubs_needed:
            return False
        known: set[str] = set()
        for name, alias in self.connection.execute(
            """WITH member AS (
                   SELECT DISTINCT side.team_id FROM football.product_fixtures f
                   CROSS JOIN LATERAL (VALUES (f.home_team_id), (f.away_team_id)) side(team_id)
                   WHERE f.competition_id = %s AND f.identity_status = 'VERIFIED'
               )
               SELECT t.name, a.normalized_name FROM member
               JOIN football.product_teams t USING (team_id)
               LEFT JOIN football.product_team_aliases a USING (team_id)""",
            (competition_id,),
        ):
            known.add(normalize_team_name(name))
            if alias:
                known.add(alias)
        return len(clubs & known) >= clubs_needed

    def _admission_season_label(
        self,
        row: FixtureObservation,
        metadata: Sequence[Any] | None,
        season_label: str,
        season_source: str,
        competition_id: UUID,
    ) -> str:
        """The canonical season label a new fixture is admitted under.

        An inferred label already names the one dated canonical season covering the
        kickoff, so a provider-season crosswalk must not move it to another season.
        """
        if season_source in {"VERIFIED_COMPETITION_CALENDAR", "PROVISIONAL_LISTING_CALENDAR"}:
            return season_label
        return self._canonical_crosswalk_season_label(row, metadata, season_label, competition_id)

    def _season_with_source(
        self, row: FixtureObservation, season_label: str | None
    ) -> tuple[str | None, str]:
        """The provider's label when it has one; otherwise a calendar inference if enabled."""
        if not self.season_calendar_inference or (
            season_label is not None and season_label.strip().casefold() not in {"", "unknown"}
        ):
            return season_label, "PROVIDER"
        inferred = self._verified_calendar_season_label(row)
        if inferred is not None:
            return inferred, "VERIFIED_COMPETITION_CALENDAR"
        provisional = self._provisional_listing_season_label(row)
        if provisional is not None:
            return provisional, "PROVISIONAL_LISTING_CALENDAR"
        return season_label, "PROVIDER"

    def _provisional_listing_season_label(self, row: FixtureObservation) -> str | None:
        """Infer a provisional season for an unmapped competition in a daily listing."""
        if row.provider_competition_name is None:
            return None
        mapped = self.connection.execute(
            """SELECT c.metadata_status, c.season_label
               FROM football.competition_provider_mappings mapping
               JOIN football.providers provider ON provider.id = mapping.provider_id
               JOIN football.product_competitions c ON c.competition_id = mapping.competition_id
               WHERE provider.code = %s AND mapping.provider_competition_id = %s
                 AND mapping.provider_competition_scope IN ('', %s)
                 AND mapping.valid_to IS NULL AND mapping.mapping_confidence = 1""",
            (self.provider_code, row.provider_competition_id, self._competition_scope(row)),
        ).fetchall()
        if any(status == "VERIFIED" for status, _ in mapped):
            return None
        kickoff = row.kickoff_at.astimezone(UTC)
        start_year = kickoff.year if kickoff.month >= 7 else kickoff.year - 1
        default_label = f"{start_year}/{start_year + 1}"
        provisional_id = self._provider_scoped_competition(row)
        existing = self.connection.execute(
            "SELECT season_label FROM football.product_competitions WHERE competition_id = %s",
            (provisional_id,),
        ).fetchone()
        if existing is not None:
            stored = str(existing[0]).strip()
            if stored and stored.casefold() != "unknown":
                return stored
        return default_label

    def _verified_calendar_season_label(self, row: FixtureObservation) -> str | None:
        """The one season of a verified competition whose dated calendar covers the kickoff.

        A daily listing carries no season label. When the provider competition has a
        trusted mapping to a verified canonical competition, the canonical seasons with
        recorded start and end dates are evidence: if exactly one of them covers the
        kickoff date, and its identity is one of the competition's own label conventions
        (calendar year, start year, or a cross-year pair), that label is used. Overlapping
        seasons, undated seasons or an unrecognised season identity infer nothing.
        """
        competition = self.connection.execute(
            """SELECT mapping.competition_id, competition.season_label
               FROM football.competition_provider_mappings mapping
               JOIN football.providers provider ON provider.id = mapping.provider_id
               JOIN football.product_competitions competition
                 ON competition.competition_id = mapping.competition_id
               WHERE provider.code = %s AND mapping.provider_competition_id = %s
                 AND mapping.provider_competition_scope IN ('', %s)
                 AND mapping.valid_to IS NULL AND mapping.mapping_confidence = 1
                 AND competition.metadata_status = 'VERIFIED'
                 AND football.product_mapping_trusted(
                     'competition', mapping.id, mapping.competition_id)""",
            (self.provider_code, row.provider_competition_id, self._competition_scope(row)),
        ).fetchall()
        if len(competition) != 1:
            return None
        competition_id, current_label = competition[0]
        if competition_id == self._provider_scoped_identity(
            "competition_provider_mappings", row.provider_competition_id
        ):
            return None
        kickoff = row.kickoff_at.date()
        seasons = self.connection.execute(
            """SELECT id, start_date, end_date FROM football.seasons
               WHERE competition_id = %s""",
            (competition_id,),
        ).fetchall()
        covering = [
            row_season
            for row_season in seasons
            if row_season[1] is not None
            and row_season[2] is not None
            and row_season[1] <= kickoff <= row_season[2]
        ]
        if len(covering) > 1 or self._verified_fixture_near(row, competition_id):
            return None
        year = kickoff.year
        conventions = {
            str(year - 1),
            str(year),
            f"{year - 1}/{year}",
            f"{year}/{year + 1}",
        }
        if isinstance(current_label, str) and current_label.strip():
            conventions.add(current_label.strip())
        if len(covering) == 1:
            matches = [
                label
                for label in conventions
                if stable_id("season", competition_id, label) == covering[0][0]
            ]
            return matches[0] if len(matches) == 1 else None
        if seasons:
            return None
        # No season row exists for the competition yet: use the verified competition's
        # own season_label when it matches the kickoff year, else the cross-year pair.
        if isinstance(current_label, str) and current_label.strip() in {
            str(year - 1),
            str(year),
            f"{year - 1}/{year}",
            f"{year}/{year + 1}",
        }:
            return current_label.strip()
        start_year = kickoff.year if kickoff.month >= 7 else kickoff.year - 1
        return f"{start_year}/{start_year + 1}"

    def _has_nearby_verified_mapped_fixture(
        self, row: FixtureObservation, snapshot_id: UUID
    ) -> bool:
        """True when a mapped verified competition already has a nearby verified fixture."""
        if not self.season_calendar_inference or row.provider_competition_name is None:
            return False
        verified = {
            binding.competition_id for binding in self._competition_bindings(row) if binding.full
        }
        competition = self.connection.execute(
            """SELECT competition_id FROM football.product_competitions
               WHERE competition_id = ANY(%s) AND metadata_status = 'VERIFIED'""",
            (sorted(verified, key=str),),
        ).fetchall()
        if len(competition) != 1:
            return False
        competition_id = cast(UUID, competition[0][0])
        if not self._verified_fixture_near(row, competition_id):
            return False
        existing = self.connection.execute(
            """SELECT 1 FROM football.product_provider_mapping_decisions
               WHERE provider_code = %s AND provider_match_id = %s AND source_snapshot_id = %s
               LIMIT 1""",
            (self.provider_code, row.provider_match_id, snapshot_id),
        ).fetchone()
        if existing is None:
            self._record_mapping_decision(
                row,
                snapshot_id,
                None,
                "REVIEW_REQUIRED",
                "nearby verified fixture requires identity reconciliation",
                {
                    "reason_code": "NEARBY_VERIFIED_FIXTURE_EXISTS",
                    "provider_competition_id": row.provider_competition_id,
                    "competition_id": str(competition_id),
                },
            )
        return True

    def _resolved_admission_season(
        self, row: FixtureObservation, snapshot_id: UUID, season_label: str | None
    ) -> tuple[str, str] | None:
        raw_season = (
            season_label if season_label is not None else getattr(row, "season_label", None)
        )
        resolved_label, season_source = self._season_with_source(row, raw_season)
        if resolved_label is None and self._has_nearby_verified_mapped_fixture(row, snapshot_id):
            return None
        usable = self._usable_provider_season_label(row, snapshot_id, resolved_label)
        if usable is None:
            return None
        return usable, season_source

    def _verified_fixture_near(self, row: FixtureObservation, competition_id: UUID) -> bool:
        """True when a verified fixture may already be this match under other team IDs.

        Inference creates a verified fixture, so it must not run beside a verified
        fixture of the same competition within the kickoff tolerance that shares either
        mapped team or either normalized team name: that is a duplicate-team or
        schedule question for review, never a second verified fixture.
        """
        nearby = self.connection.execute(
            """SELECT fixture.home_team_id, fixture.away_team_id, home.name, away.name
               FROM football.product_effective_fixtures fixture
               JOIN football.product_teams home ON home.team_id = fixture.home_team_id
               JOIN football.product_teams away ON away.team_id = fixture.away_team_id
               WHERE fixture.competition_id = %s AND fixture.identity_status = 'VERIFIED'
                 AND fixture.kickoff_at BETWEEN %s AND %s""",
            (
                competition_id,
                row.kickoff_at - self.kickoff_tolerance,
                row.kickoff_at + self.kickoff_tolerance,
            ),
        ).fetchall()
        if not nearby:
            return False
        team_ids = {
            self._canonical_or_scoped_team(row.provider_home_team_id),
            self._canonical_or_scoped_team(row.provider_away_team_id),
        }
        names = {normalize_team_name(row.home_team_name), normalize_team_name(row.away_team_name)}
        return any(
            {home_id, away_id} & team_ids
            or {normalize_team_name(home), normalize_team_name(away)} & names
            for home_id, away_id, home, away in nearby
        )

    def _settle_nearby_schedule(
        self, row: FixtureObservation, snapshot: UUID, occurrence: tuple[UUID, UUID, UUID, UUID]
    ) -> tuple[bool, UUID | None]:
        """(settled, fixture): a corroborated kickoff move, or a nearby fixture held."""
        revised = self._soccerway_corroborated_revision(row, snapshot, occurrence)
        if revised is not None:
            return True, revised
        return self._unresolved_schedule_candidate(row, snapshot, occurrence), None

    def _soccerway_corroborated_revision(
        self, row: FixtureObservation, snapshot: UUID, occurrence: tuple[UUID, UUID, UUID, UUID]
    ) -> UUID | None:
        """Move a stale verified kickoff when Soccerway independently reports the new one.

        The incoming provider's teams, competition and season already identify the one
        nearby verified fixture; only the kickoff differs. A final qualifies when Soccerway
        reports the same final, so a match played before this rule saw it is not stranded
        on its placeholder. The kickoff moves only when
        every observation mapped to that fixture is older than both reports, a validated
        Soccerway observation of the same pairing in the same competition gives the same
        kickoff, and nothing else (history, a duplicate resolution, another fixture of
        the pairing, a conflicting mapping) is at stake. Anything else stays in review.
        """
        if self.provider_code not in CORROBORATED_REVISION_PROVIDERS or row.status not in {
            "SCHEDULED",
            "FINISHED",
        }:
            return None
        final = row.status == "FINISHED"
        if final and (row.home_score is None or row.away_score is None):
            return None
        candidates = fixture_schedule_candidates(
            self.connection, occurrence, row.kickoff_at, None,
            native=(self.provider_code, row.provider_match_id),
        )  # fmt: skip
        if len(candidates) != 1 or candidates[0][1] == row.kickoff_at:
            return None
        competition, season, home, away = occurrence
        fixture, prior_kickoff = candidates[0][0], candidates[0][1]
        target = self.connection.execute(
            """SELECT f.home_team_id,f.away_team_id,home.name,away.name,
                      football.product_team_merge_at(%(home)s,statement_timestamp()),
                      football.product_team_merge_at(%(away)s,statement_timestamp()),
                      (SELECT max(o.observed_at)
                       FROM football.product_provider_fixture_observations o
                       WHERE o.canonical_fixture_id=f.fixture_id)
               FROM football.product_effective_fixtures f
               JOIN football.product_teams home ON home.team_id=f.home_team_id
               JOIN football.product_teams away ON away.team_id=f.away_team_id
               WHERE f.fixture_id=%(fixture)s AND f.competition_id=%(competition)s
                 AND f.status='SCHEDULED' AND f.identity_status='VERIFIED'
                 AND f.kickoff_at=%(prior)s
                 AND NOT EXISTS (SELECT 1 FROM football.product_team_match_history h
                                 WHERE h.fixture_id=f.fixture_id)
                 AND NOT EXISTS (
                     SELECT 1 FROM football.fixture_identity_resolutions r
                     WHERE r.member_fixture_id=f.fixture_id AND r.active
                       AND r.resolution_status IN
                           ('DUPLICATE_RESOLVED','AMBIGUOUS_QUARANTINED'))""",
            {"fixture": fixture, "competition": competition, "prior": prior_kickoff,
             "home": home, "away": away},
        ).fetchone()  # fmt: skip
        if target is None or target[6] is None:
            return None
        _, _, home_name, away_name, home_root, away_root, mapped_latest = target
        if row.observed_at <= mapped_latest or not self._verified_provider_entities(row):
            return None
        if self._candidate_mapping_conflict(row, (fixture, competition, home, away)) is not None:
            return None
        pairing = self._soccerway_pairing(
            competition,
            (min(prior_kickoff, row.kickoff_at), max(prior_kickoff, row.kickoff_at)),
            (home_root, home_name),
            (away_root, away_name),
        )
        # One Soccerway match of this pairing in the window: a repeated meeting or a
        # second report leaves the move to review.
        if len(pairing) != 1:
            return None
        report = pairing[0]
        # A final reported after the stale placeholder moves only when Soccerway
        # independently reports the same final: same kickoff, status and score.
        if (
            report[3] != row.kickoff_at
            or report[4] != row.status
            or (final and (report[10], report[11]) != (row.home_score, row.away_score))
            or report[2] <= mapped_latest
            or report[5] not in {None, fixture}
        ):
            return None
        with fixture_attribution(self.connection, snapshot):
            moved = self.connection.execute(
                """UPDATE football.product_fixtures SET kickoff_at=%s,updated_at=%s
                   WHERE fixture_id=%s AND kickoff_at=%s""",
                (row.kickoff_at, max(row.observed_at, report[2]), fixture, prior_kickoff),
            ).rowcount
        if moved != 1:
            return None
        self._persist_deterministic_mapping(
            row, snapshot, (fixture, competition, home, away), mapping_method="explicit_crosswalk"
        )
        self._record_mapping_decision(
            row,
            snapshot,
            fixture,
            "AUTO_ACCEPTED",
            SOCCERWAY_KICKOFF_REVISION,
            {
                "prior_kickoff_at": prior_kickoff.isoformat(),
                "kickoff_at": row.kickoff_at.isoformat(),
                "mapped_observed_at": mapped_latest.isoformat(),
                "soccerway_match_id": report[0],
                "soccerway_snapshot_id": str(report[1]),
                "soccerway_observed_at": report[2].isoformat(),
                "season_id": str(season),
                "status": row.status,
            },
        )
        return fixture

    def _soccerway_pairing(
        self,
        competition: UUID,
        span: tuple[datetime, datetime],
        home: tuple[UUID, str],
        away: tuple[UUID, str],
    ) -> list[tuple[Any, ...]]:
        """Latest validated Soccerway report per match of this pairing near the span.

        A side matches when its Soccerway team maps to the same merged team or, unmapped,
        carries the canonical team's normalized name or belongs to the split team group
        the competition's schedule alignment recorded for it.
        """
        reports = self.connection.execute(
            """WITH nearby AS (
                   SELECT DISTINCT o.provider_match_id
                   FROM football.product_provider_fixture_observations o
                   JOIN football.providers p ON p.code=o.provider_code
                   WHERE o.provider_code='soccerway'
                     AND o.kickoff_at BETWEEN %(start)s AND %(end)s
                     AND (EXISTS (
                            SELECT 1 FROM football.competition_provider_mappings cm
                            WHERE cm.provider_id=p.id AND cm.valid_to IS NULL
                              AND cm.provider_competition_id=o.provider_competition_id
                              AND cm.competition_id=%(competition)s)
                          OR EXISTS (
                            SELECT 1 FROM football.product_provider_competition_alignments a
                            WHERE a.provider_code='soccerway'
                              AND a.provider_competition_id=o.provider_competition_id
                              AND a.evidence->>'canonical_competition_id'
                                  =%(competition)s::text))
               ), latest AS (
                   -- The latest validated report of each such match, wherever it now is.
                   SELECT DISTINCT ON (o.provider_match_id) o.*
                   FROM football.product_provider_fixture_observations o
                   JOIN nearby n USING (provider_match_id)
                   JOIN football.source_snapshots s
                     ON s.id=o.source_snapshot_id AND s.status='validated'
                   WHERE o.provider_code='soccerway'
                   ORDER BY o.provider_match_id,o.observed_at DESC,o.observation_id DESC
               )
               SELECT o.provider_match_id,o.source_snapshot_id,o.observed_at,o.kickoff_at,
                      o.canonical_status,o.canonical_fixture_id,
                      o.provider_home_team_name,o.provider_away_team_name,
                      (SELECT football.product_team_merge_at(m.team_id,statement_timestamp())
                       FROM football.team_provider_mappings m JOIN football.providers p
                         ON p.id=m.provider_id AND p.code='soccerway'
                       WHERE m.provider_team_id=o.provider_home_team_id
                         AND m.valid_to IS NULL LIMIT 1),
                      (SELECT football.product_team_merge_at(m.team_id,statement_timestamp())
                       FROM football.team_provider_mappings m JOIN football.providers p
                         ON p.id=m.provider_id AND p.code='soccerway'
                       WHERE m.provider_team_id=o.provider_away_team_id
                         AND m.valid_to IS NULL LIMIT 1),
                      o.home_score,o.away_score,
                      ARRAY(SELECT football.product_team_merge_at(
                                       g.team::uuid,statement_timestamp())
                            FROM football.product_provider_competition_alignments a
                            CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(
                                a.evidence->'canonical_duplicate_team_groups'
                                    ->o.provider_home_team_id,'[]'::jsonb)) g(team)
                            WHERE a.provider_code='soccerway'
                              AND a.provider_competition_id=o.provider_competition_id
                              AND a.evidence->>'canonical_competition_id'
                                  =%(competition)s::text),
                      ARRAY(SELECT football.product_team_merge_at(
                                       g.team::uuid,statement_timestamp())
                            FROM football.product_provider_competition_alignments a
                            CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(
                                a.evidence->'canonical_duplicate_team_groups'
                                    ->o.provider_away_team_id,'[]'::jsonb)) g(team)
                            WHERE a.provider_code='soccerway'
                              AND a.provider_competition_id=o.provider_competition_id
                              AND a.evidence->>'canonical_competition_id'
                                  =%(competition)s::text)
               FROM latest o ORDER BY o.provider_match_id""",
            {"start": span[0] - REVISED_KICKOFF_WINDOW,
             "end": span[1] + REVISED_KICKOFF_WINDOW,
             "competition": competition},
        ).fetchall()  # fmt: skip

        def side(
            root: UUID | None, name: str, group: list[UUID], team_root: UUID, team_name: str
        ) -> bool:
            if root is not None:
                return bool(root == team_root)
            # The competition alignment proved this unmapped Soccerway team plays as
            # every canonical team in its split group (unmerged duplicates, #910).
            return team_root in group or normalize_team_name(name) == normalize_team_name(team_name)

        return [
            report[:12]
            for report in reports
            if side(report[8], report[6], report[12], *home)
            and side(report[9], report[7], report[13], *away)
        ]

    def _unresolved_schedule_candidate(
        self, row: FixtureObservation, snapshot: UUID, occurrence: tuple[UUID, UUID, UUID, UUID]
    ) -> bool:
        candidates = [
            candidate
            for candidate in fixture_schedule_candidates(
                self.connection,
                occurrence,
                row.kickoff_at,
                row.round_name if isinstance(row, FotmobLiveScore) else None,
                native=(self.provider_code, row.provider_match_id),
            )
            if candidate[1] != row.kickoff_at
        ]
        if not candidates:
            return False
        self._record_mapping_decision(
            row,
            snapshot,
            candidates[0][0],
            "REVIEW_REQUIRED",
            "nearby verified fixture requires occurrence evidence",
            {
                "candidate_fixture_ids": [str(candidate[0]) for candidate in candidates],
                "kickoff_at": row.kickoff_at.isoformat(),
            },
        )
        return True

    def _insert_qualified_history(
        self, row: FixtureObservation, fixture_id: UUID, snapshot_id: UUID
    ) -> int:
        if row.status != "FINISHED" or row.home_score is None or row.away_score is None:
            return 0
        with self.connection.cursor() as cursor:
            if row.result_score_basis != "REGULATION_90":
                if self.provider_code != "pitchapi":
                    return 0
                cursor.execute(
                    """SELECT competition.competition_type,
                              fixture.forecast_availability
                         FROM football.product_effective_fixtures fixture
                         JOIN football.product_competitions competition
                           ON competition.competition_id = fixture.competition_id
                        WHERE fixture.fixture_id = %s""",
                    (fixture_id,),
                )
                qualification = cursor.fetchone()
                if (
                    qualification is None
                    or qualification[0] != "LEAGUE"
                    or qualification[1] == "SOURCE_DATA_INCOMPLETE"
                ):
                    return 0
            verified = self._verified_provider_entities(row)
            if verified and row.result_score_basis == "REGULATION_90":
                reconcile_cross_year_history(
                    self.connection,
                    fixture_id,
                    snapshot_id,
                    self.provider_code,
                    row.kickoff_at,
                    (row.home_score, row.away_score),
                )
            cursor.execute(
                """INSERT INTO football.product_team_match_history (
                       fixture_id, competition_id, home_team_id, away_team_id,
                       kickoff_at, home_goals, away_goals, source_provider_code,
                       source_snapshot_id, source_kickoff_precision
                   ) SELECT fixture_id, competition_id, home_team_id, away_team_id,
                            kickoff_at, %s, %s, %s, %s, 'EXACT'
                       FROM football.product_effective_fixtures WHERE fixture_id = %s
                   ON CONFLICT (fixture_id) DO UPDATE SET
                       competition_id=EXCLUDED.competition_id,
                       home_team_id=EXCLUDED.home_team_id,away_team_id=EXCLUDED.away_team_id,
                       kickoff_at=EXCLUDED.kickoff_at,
                       source_provider_code=EXCLUDED.source_provider_code,
                       source_snapshot_id=EXCLUDED.source_snapshot_id,
                       source_kickoff_precision=EXCLUDED.source_kickoff_precision
                   WHERE %s AND
                     (football.product_team_match_history.home_goals,
                      football.product_team_match_history.away_goals)=
                     (EXCLUDED.home_goals,EXCLUDED.away_goals)
                     AND NOT EXISTS (SELECT 1 FROM football.product_eligible_fixture_history_at(
                         statement_timestamp(),ARRAY[EXCLUDED.fixture_id]))
                     AND (football.product_team_match_history.source_provider_code,
                          football.product_team_match_history.source_snapshot_id)
                         IS DISTINCT FROM
                         (EXCLUDED.source_provider_code,EXCLUDED.source_snapshot_id)""",
                (
                    row.home_score,
                    row.away_score,
                    self.provider_code,
                    snapshot_id,
                    fixture_id,
                    verified,
                ),
            )
            return cursor.rowcount

    def _retained_fixture_members(self, row: FixtureObservation) -> list[UUID]:
        members = self.connection.execute(
            """SELECT DISTINCT canonical_fixture_id
               FROM football.product_provider_fixture_observations
               WHERE provider_code=%s AND provider_match_id=%s
                 AND provider_competition_id=%s AND provider_home_team_id=%s
                 AND provider_away_team_id=%s AND kickoff_at=%s
                 AND canonical_fixture_id IS NOT NULL""",
            (
                self.provider_code,
                row.provider_match_id,
                row.provider_competition_id,
                row.provider_home_team_id,
                row.provider_away_team_id,
                row.kickoff_at,
            ),
        ).fetchall()
        return [member[0] for member in members]

    def _resolve_reviewed_member(
        self,
        original: UUID | None,
        target: tuple[Any, ...],
        row: FixtureObservation,
        snapshot: UUID,
        review: UUID,
        *,
        move: ReviewedScheduleMove | None = None,
    ) -> None:
        if original is None or original == target[0]:
            return
        evidence = {
            "provider_mapping_decision_id": str(review),
            "provider": self.provider_code,
            "provider_match_id": row.provider_match_id,
            "source_snapshot_id": str(snapshot),
            "original_fixture_id": str(original),
            "reviewed_fixture_id": str(target[0]),
            **({"schedule_move": move.evidence} if move is not None else {}),
        }
        acquire_locks(self.connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        provisional = self.connection.execute(
            "SELECT identity_status,kickoff_at,status,home_score,away_score "
            "FROM football.product_fixtures "
            "WHERE fixture_id = %s FOR UPDATE",
            (original,),
        ).fetchone()
        if provisional is None or provisional[0] not in {"PROVISIONAL", "VERIFIED"}:
            return
        expected_kickoff = move.old_kickoff if move is not None else row.kickoff_at
        if provisional[1] != expected_kickoff or (
            provisional[2] == row.status == "FINISHED"
            and (provisional[3], provisional[4]) != (row.home_score, row.away_score)
        ):
            raise ValueError("retained fixture member contradicts reviewed context")
        if self.connection.execute(
            """SELECT 1 FROM football.fixture_identity_resolutions
               WHERE member_fixture_id=%s AND representative_fixture_id=%s
                 AND resolution_status='DUPLICATE_RESOLVED' AND active""",
            (original, target[0]),
        ).fetchone():
            return
        if self.connection.execute(
            _DEPENDENTS_LEFT_BEHIND, {"original": original, "target": target[0]}
        ).fetchone():
            # Forecast lineage (#869) serves a resolved copy's forecasts only within its
            # season or kickoff and evaluates them only on a verified fixture; otherwise the
            # reviewed copy is served alongside rather than hiding the forecasts.
            return
        if self._resolves_into(target[0], original):
            # The target is already a copy of the original. Pointing the original at it
            # as well would hide both. The review hands representation to the target,
            # unless that would let a non-final copy hide the final result.
            status = self.connection.execute(
                "SELECT status FROM football.product_fixtures WHERE fixture_id=%s",
                (target[0],),
            ).fetchone()
            if provisional[2] in FINAL_STATUSES and (
                status is None or status[0] not in FINAL_STATUSES
            ):
                return
            self.connection.execute(
                """UPDATE football.fixture_identity_resolutions SET active = false
                   WHERE member_fixture_id = %s AND active
                     AND resolution_status = 'DUPLICATE_RESOLVED'""",
                (target[0],),
            )
        self.connection.execute(
            """UPDATE football.fixture_identity_resolutions SET active = false
               WHERE member_fixture_id = %s AND active""",
            (original,),
        )
        self.connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id, member_fixture_id, representative_fixture_id,
                   resolution_status, selected_competition_id, resolution_reason, evidence_json,
                   evidence_sha256, resolution_version, active, created_at)
               VALUES (%s, %s, %s, 'DUPLICATE_RESOLVED', %s,
                       'Reviewed retained provider IDs and fixture context',
                       %s::jsonb, %s, %s, true, clock_timestamp())""",
            (
                target[0],
                original,
                target[0],
                target[1],
                json.dumps(evidence),
                sha256_json(evidence),
                f"operator-review:{review}",
            ),
        )

    def _resolves_into(self, fixture: UUID, other: UUID) -> bool:
        """Whether active duplicate resolutions lead from ``fixture`` to ``other``."""
        row = self.connection.execute(
            """WITH RECURSIVE walk (fixture_id, depth) AS (
                   SELECT %s::uuid, 0
                   UNION
                   SELECT r.representative_fixture_id, walk.depth + 1
                   FROM walk JOIN football.fixture_identity_resolutions r
                     ON r.member_fixture_id = walk.fixture_id AND r.active
                    AND r.resolution_status = 'DUPLICATE_RESOLVED'
                    AND r.representative_fixture_id <> r.member_fixture_id
                   WHERE walk.depth < 64)
               SELECT EXISTS (SELECT 1 FROM walk WHERE fixture_id = %s AND depth > 0)""",
            (fixture, other),
        ).fetchone()
        return bool(row and row[0])

    def _reconcile_retained_members(
        self, row: FixtureObservation, fixture_id: UUID, snapshot: UUID
    ) -> None:
        """Reconcile earlier copies only after native competition and team IDs qualify."""
        if not self._verified_provider_entities(row):
            return
        target = self.connection.execute(
            """SELECT fixture_id,competition_id,home_team_id,away_team_id
               FROM football.product_effective_fixtures WHERE fixture_id=%s
                 AND identity_status='VERIFIED' AND kickoff_at=%s""",
            (fixture_id, row.kickoff_at),
        ).fetchone()
        if target is None or self._candidate_mapping_conflict(row, target) is not None:
            return
        moves: list[tuple[UUID, ReviewedScheduleMove | None]] = [
            (member, None) for member in self._retained_fixture_members(row) if member != fixture_id
        ]
        revised = self._revised_provisional_member(row, target)
        if revised is not None:
            moves.append((revised.member, revised))
        quarantine = self.connection.execute(
            """SELECT canonical_real_fixture_id,evidence_sha256
               FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active
                 AND resolution_status='AMBIGUOUS_QUARANTINED'
                 AND resolution_reason='PROVISIONAL_PROVIDER_IDENTITY'
                 AND evidence_json->'member_fixture_ids'=jsonb_build_array(%s::text)""",
            (fixture_id, fixture_id),
        ).fetchone()
        if not moves and quarantine is None:
            return
        decision = self._record_mapping_decision(
            row,
            snapshot,
            fixture_id,
            "AUTO_ACCEPTED",
            "admitted native IDs identify retained fixture members",
            {"rule": "admitted_competition_home_away_exact_kickoff_native_fixture_id"}
            | ({"revised_kickoff_member": revised.evidence} if revised is not None else {}),
        )
        for member, move in moves:
            try:
                self._resolve_reviewed_member(member, target, row, snapshot, decision, move=move)
            except ValueError as error:
                reason = str(error).splitlines()[0]
                if reason != "retained fixture member contradicts reviewed context":
                    raise
                self._record_mapping_decision(
                    row,
                    snapshot,
                    fixture_id,
                    "CONTRADICTORY",
                    reason,
                    {
                        "member_fixture_id": str(member),
                        "rule": "retained_provider_observation_context_review",
                    },
                )
        if quarantine is not None:
            evidence = {
                "provider_mapping_decision_id": str(decision),
                "source_snapshot_id": str(snapshot),
                "previous_evidence_sha256": quarantine[1],
            }
            self.connection.execute(
                """UPDATE football.fixture_identity_resolutions SET active=false
                   WHERE member_fixture_id=%s AND active""",
                (fixture_id,),
            )
            self.connection.execute(
                """INSERT INTO football.fixture_identity_resolutions (
                     canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                     resolution_status,selected_competition_id,resolution_reason,evidence_json,
                     evidence_sha256,resolution_version,active,created_at)
                   VALUES (%s,%s,%s,'UNIQUE',%s,'Admitted native provider identities',
                           %s::jsonb,%s,%s,true,clock_timestamp())""",
                (
                    quarantine[0],
                    fixture_id,
                    fixture_id,
                    target[1],
                    json.dumps(evidence),
                    sha256_json(evidence),
                    f"admitted-native-ids:{decision}",
                ),
            )

    def _revised_provisional_member(
        self, row: FixtureObservation, target: Sequence[Any]
    ) -> ReviewedScheduleMove | None:
        """This native's own provisional copy, left behind at a revised kickoff.

        The copy was created before the provider's teams were admitted, so it holds
        provider-scoped teams and the native binding. It is the target's duplicate only
        when nothing but this native ever described it, it has no result or history,
        it agrees with the target on competition, season and admitted teams, and no
        other meeting of the same teams is near either kickoff.
        """
        member = stable_id("provider-scoped-match", self.provider_code, row.provider_match_id)
        target_id, competition, home, away = target[:4]
        found = self.connection.execute(
            """SELECT f.kickoff_at,f.home_team_id,f.away_team_id,m.season_id
               FROM football.product_fixtures f
               JOIN football.matches m ON m.id=f.fixture_id
               JOIN football.matches t ON t.id=%(target)s
                AND football.product_season_root(t.season_id)
                    =football.product_season_root(m.season_id)
               JOIN football.match_provider_mappings b ON b.match_id=f.fixture_id
                AND b.valid_to IS NULL AND b.provider_match_id=%(native)s
               JOIN football.providers p ON p.id=b.provider_id AND p.code=%(provider)s
               WHERE f.fixture_id=%(member)s AND f.identity_status='PROVISIONAL'
                 AND f.competition_id=%(competition)s AND f.kickoff_at<>%(kickoff)s
                 AND f.kickoff_at BETWEEN %(kickoff)s-%(window)s AND %(kickoff)s+%(window)s
                 AND f.status IN ('SCHEDULED','POSTPONED') AND f.home_score IS NULL
                 AND NOT EXISTS (SELECT 1 FROM football.product_team_match_history h
                     WHERE h.fixture_id=f.fixture_id)
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                     WHERE r.member_fixture_id=f.fixture_id AND r.active)
                 AND NOT EXISTS (SELECT 1 FROM football.match_provider_mappings other
                     WHERE other.match_id=f.fixture_id AND other.valid_to IS NULL
                       AND other.id<>b.id)
                 AND EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                     WHERE o.canonical_fixture_id=f.fixture_id AND o.kickoff_at=f.kickoff_at)
                 AND NOT EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                     WHERE o.canonical_fixture_id=f.fixture_id
                       AND (o.provider_code,o.provider_match_id,o.provider_competition_id,
                            o.provider_home_team_id,o.provider_away_team_id)
                           IS DISTINCT FROM (%(provider)s,%(native)s,%(provider_competition)s,
                                             %(provider_home)s,%(provider_away)s))
                 AND NOT EXISTS (SELECT 1 FROM football.match_provider_mappings taken
                     WHERE taken.match_id=%(target)s AND taken.provider_id=p.id
                       AND taken.valid_to IS NULL)
                 AND NOT EXISTS (SELECT 1 FROM football.product_fixtures near
                     JOIN football.matches nm ON nm.id=near.fixture_id
                     WHERE near.fixture_id NOT IN (f.fixture_id,%(target)s)
                       AND football.product_season_root(nm.season_id)
                           =football.product_season_root(m.season_id)
                       AND near.competition_id=f.competition_id
                       AND near.home_team_id IN (%(home)s,f.home_team_id)
                       AND near.away_team_id IN (%(away)s,f.away_team_id)
                       AND (near.kickoff_at BETWEEN f.kickoff_at-%(window)s
                                                AND f.kickoff_at+%(window)s
                            OR near.kickoff_at BETWEEN %(kickoff)s-%(window)s
                                                   AND %(kickoff)s+%(window)s))""",
            {
                "member": member,
                "target": target_id,
                "native": row.provider_match_id,
                "provider": self.provider_code,
                "competition": competition,
                "kickoff": row.kickoff_at,
                "window": REVISED_KICKOFF_WINDOW,
                "provider_competition": row.provider_competition_id,
                "provider_home": row.provider_home_team_id,
                "provider_away": row.provider_away_team_id,
                "home": home,
                "away": away,
            },
        ).fetchone()
        if found is None:
            return None
        old_kickoff, member_home, member_away, season = found
        scoped = self._provider_scoped_identity
        if member_home not in {home, scoped("team_provider_mappings", row.provider_home_team_id)}:
            return None
        if member_away not in {away, scoped("team_provider_mappings", row.provider_away_team_id)}:
            return None
        return ReviewedScheduleMove(
            member,
            old_kickoff,
            {
                "member_fixture_id": str(member),
                "representative_fixture_id": str(target_id),
                "season_id": str(season),
                "previous_kickoff_at": old_kickoff.isoformat(),
                "revised_kickoff_at": row.kickoff_at.isoformat(),
                "rule": "own_provisional_native_copy_at_revised_kickoff",
            },
        )


def active_representative_map(connection: Any, fixture_ids: Sequence[UUID]) -> dict[UUID, UUID]:
    """Resolve active duplicate members to their terminal representative, cycle-safe."""
    if not fixture_ids:
        return {}
    rows = connection.execute(
        """WITH RECURSIVE chain(start_id, current_id, depth, path) AS (
               SELECT r.member_fixture_id, r.representative_fixture_id, 1,
                      ARRAY[r.member_fixture_id, r.representative_fixture_id]
               FROM football.fixture_identity_resolutions r
               WHERE r.member_fixture_id = ANY(%s) AND r.active
               UNION ALL
               SELECT c.start_id, r.representative_fixture_id, c.depth + 1,
                      c.path || r.representative_fixture_id
               FROM chain c
               JOIN football.fixture_identity_resolutions r
                 ON r.member_fixture_id = c.current_id AND r.active
               WHERE c.depth < 10
                 AND r.representative_fixture_id <> c.current_id
                 AND NOT (r.representative_fixture_id = ANY(c.path))
           )
           SELECT DISTINCT ON (c.start_id) c.start_id, c.current_id
           FROM chain c
           JOIN football.product_fixtures f ON f.fixture_id = c.current_id
           ORDER BY c.start_id, c.depth DESC""",
        (list(fixture_ids),),
    ).fetchall()
    return {cast(UUID, member): cast(UUID, rep) for member, rep in rows}


def settle_reissued_natives(connection: Any) -> int:
    """Close bindings an operator's binding of a reissued match left behind (R08_ID).

    ``_settle_native_collision`` once returned early for manual bindings, so an
    abandoned or postponed native stayed bound beside the operator-bound replay
    (FotMob 5110001/6425703, USL Championship, 10/14 October 2026). Each such
    binding is closed with the same reissue decision the resolver records.
    """
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        rows = connection.execute(
            """SELECT stale.id, provider.code, stale.provider_match_id, stale.match_id,
                      kept.provider_match_id, old.canonical_status, old.source_snapshot_id,
                      old.observed_at
               FROM football.match_provider_mappings stale
               JOIN football.providers provider ON provider.id = stale.provider_id
               JOIN football.match_provider_mappings kept
                 ON kept.provider_id = stale.provider_id AND kept.match_id = stale.match_id
                AND kept.valid_to IS NULL AND kept.id <> stale.id
                AND kept.mapping_method = 'manual'
               JOIN LATERAL (
                   SELECT o.canonical_status, o.source_snapshot_id, o.observed_at
                   FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code = provider.code
                     AND o.provider_match_id = stale.provider_match_id
                   ORDER BY o.observed_at DESC, o.observation_id DESC LIMIT 1) old ON true
               JOIN LATERAL (
                   SELECT o.canonical_status
                   FROM football.product_provider_fixture_observations o
                   WHERE o.provider_code = provider.code
                     AND o.provider_match_id = kept.provider_match_id
                   ORDER BY o.observed_at DESC, o.observation_id DESC LIMIT 1) new ON true
               WHERE stale.valid_to IS NULL AND stale.mapping_method <> 'manual'
                 AND old.canonical_status = ANY(%(reissued)s)
                 AND NOT new.canonical_status = ANY(%(reissued)s)
               FOR UPDATE OF stale""",
            {"reissued": sorted(REISSUED_STATUSES)},
        ).fetchall()
        for mapping_id, provider, native, fixture, kept, status, snapshot, observed in rows:
            connection.execute(
                """UPDATE football.match_provider_mappings
                   SET valid_to = greatest(clock_timestamp(),
                       coalesce(valid_from, first_seen_at) + interval '1 microsecond')
                   WHERE id = %s""",
                (mapping_id,),
            )
            record_fixture_mapping_decision(
                connection,
                provider,
                native,
                observed,
                snapshot,
                None,
                "REVIEW_REQUIRED",
                "provider reissued the match under a new native ID",
                {
                    "rule": REISSUE_RULE,
                    "superseded_fixture_id": str(fixture),
                    "superseded_status": status,
                    "reissued_as": kept,
                },
            )
    return len(rows)
