"""Outcome-blind external association against one existing fixture."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from football.identity.names import normalize_team_name, similar_names
from football.product.competition_identity import (
    CompetitionNameKey,
    competition_alias_keys,
    competition_markers,
    competition_name_key,
    country_slug,
)
from football.product.competition_language import translated_names_agree
from football.product.external_match_context import (
    CompetitionContext,
    CompetitionRelation,
    NameForm,
    NameRule,
    competition_context,
    competition_relation,
    competition_season,
    country_key,
    match_name,
    scoped_name_form,
)

POLICY_VERSION = "EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V9"

AliasScope = Literal["COMPETITION", "COUNTRY", "GLOBAL", "UNSCOPED"]
Classification = Literal["VERIFIED", "CONTEXTUAL_MATCH", "NEEDS_REVIEW", "UNMATCHED"]
DateRelation = Literal[
    "EXACT_KICKOFF",
    "SAME_DAY",
    "MIDNIGHT_ADJACENT",
    "ADJACENT_DAY",
    "RESCHEDULED",
    "KICKOFF_MISMATCH",
]

# Day boundaries each source publishes in. R2Bet pages show UTC+01:00 kickoffs;
# the other pages carry no timezone, so both UTC and the collector's day count.
SOURCE_TIMEZONES: dict[str, tuple[str, ...]] = {
    "r2bet": ("Africa/Lagos",),
    "eaglepredict": ("Africa/Lagos",),
}
DEFAULT_TIMEZONES = ("UTC", "Africa/Lagos")
# A kickoff this close to the source day's boundary may print on the other day.
MIDNIGHT_WINDOW = timedelta(hours=3)
# Candidate fixtures are loaded this many days either side of the prediction date.
SEARCH_DAYS = 2
# One-sided candidates kept on an UNMATCHED decision for review.
NEAR_CANDIDATES = 5
ACCEPTED_DATES = frozenset({"EXACT_KICKOFF", "SAME_DAY", "MIDNIGHT_ADJACENT"})
UNRESOLVED_RESOLUTIONS = frozenset(
    {"AMBIGUOUS_QUARANTINED", "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED"}
)


# The competition organizer documents the Premier League Cup as Under-21.
# The geographic and name checks prevent applying the rule to another cup.
_PREMIER_LEAGUE_CUP = competition_name_key("Premier League Cup")
_CONCACAF_NATIONS_LEAGUE = competition_name_key("Concacaf Nations League")


@dataclass(frozen=True, slots=True)
class SourcePrediction:
    """The retained source facts the policy may use."""

    source_code: str
    prediction_date: date
    competition: str
    home_team: str
    away_team: str
    source_kickoff_at: datetime | None = None
    conflicting_evidence: bool = False
    native_contradicted: bool = False


@dataclass(frozen=True, slots=True)
class ScheduleChange:
    """Validated old and new observations of one accepted native fixture."""

    previous_kickoff: datetime
    provider: str
    native_id: str
    previous_snapshot: UUID
    current_snapshot: UUID
    identity_decision: UUID

    def evidence(self) -> dict[str, str]:
        return {
            "previous_kickoff_at": self.previous_kickoff.isoformat(),
            "provider": self.provider,
            "native_id": self.native_id,
            "previous_snapshot_id": str(self.previous_snapshot),
            "current_snapshot_id": str(self.current_snapshot),
            "identity_decision_id": str(self.identity_decision),
        }


@dataclass(frozen=True, slots=True)
class TeamAliasEntry:
    """A reviewed team name and the context it was verified for."""

    name: str
    provider_code: str | None = None
    alias_kind: str | None = None
    provenance: str | None = None
    confidence: str | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    scope: AliasScope = "UNSCOPED"
    competition_id: UUID | None = None
    country: str | None = None
    # The team's category when the printed name omits it ("Futures" for a reserve side).
    team_category: str | None = None
    # Every surviving record reviewed as this one club, its own included.
    club: frozenset[UUID] = frozenset()

    def applies_to(self, source_code: str, reference_date: date) -> bool:
        if self.provider_code is not None and self.provider_code != source_code:
            return False
        if self.valid_from is not None and reference_date < self.valid_from:
            return False
        return self.valid_to is None or reference_date <= self.valid_to


class TeamIndex(dict[str, tuple[UUID, ...]]):
    """Normalized names and aliases to the surviving teams holding them, with the names
    the catalogue itself prints, each team's countries and every reviewed alias claim."""

    def __init__(
        self,
        names: Mapping[str, tuple[UUID, ...]] | None = None,
        *,
        catalogued: Mapping[str, tuple[UUID, ...]] | None = None,
        countries: Mapping[UUID, frozenset[str]] | None = None,
        claims: Mapping[str, tuple[TeamAliasEntry, ...]] | None = None,
    ) -> None:
        super().__init__(names or {})
        self.catalogued = catalogued or {}
        self.countries = countries or {}
        self.claims = claims or {}


@dataclass(frozen=True, slots=True)
class CompetitionAliasEntry:
    """A verified name of the fixture's competition, for every source or one of them."""

    normalized_name: str
    provider_code: str | None
    provenance: str


@dataclass(frozen=True, slots=True)
class CandidateFixture:
    """A catalogue fixture near the prediction date; no status or score fields."""

    fixture_id: UUID
    kickoff_at: datetime
    home_names: tuple[str, ...]
    away_names: tuple[str, ...]
    competition_name: str
    competition_country: str
    competition_type: str
    division: int | None
    identity_status: str
    effective_fixture_id: UUID
    resolution_status: str | None = None
    earlier_kickoffs: tuple[datetime, ...] = ()
    competition_id: UUID | None = None
    season_id: UUID | None = None
    season_start: date | None = None
    season_end: date | None = None
    home_team_id: UUID | None = None
    away_team_id: UUID | None = None
    schedule_changes: tuple[ScheduleChange, ...] = ()
    home_aliases: tuple[TeamAliasEntry, ...] = ()
    away_aliases: tuple[TeamAliasEntry, ...] = ()
    competition_aliases: tuple[CompetitionAliasEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class Assessment:
    fixture: CandidateFixture
    home: NameRule | None
    away: NameRule | None
    reversed: bool
    competition: CompetitionRelation
    date: DateRelation | None
    category_unconfirmed: bool = False
    season_relation: Literal["MATCH", "UNKNOWN", "CONFLICT"] | None = None
    competition_markers: frozenset[str] = frozenset()
    schedule_change: ScheduleChange | None = None
    home_alias_provenance: str | None = None
    away_alias_provenance: str | None = None
    competition_alias_provenance: str | None = None
    competition_translated: bool = False

    @property
    def paired(self) -> bool:
        return self.home is not None and self.away is not None and self.date is not None

    @property
    def strong(self) -> bool:
        return (
            self.paired
            and not self.reversed
            and self.competition != "CONFLICT"
            and self.season_relation not in {"CONFLICT", "UNKNOWN"}
            and not self.category_unconfirmed
            and (
                self.date in ACCEPTED_DATES
                or (
                    self.schedule_change is not None
                    and self.home == self.away == "EXACT"
                    and self.fixture.identity_status == "VERIFIED"
                    and not self.unresolved
                )
                # Some source pages print a pick under the day after kickoff. A named
                # competition that matches keeps a neighbouring-day game unambiguous.
                or (self.date == "ADJACENT_DAY" and self.competition == "MATCH")
            )
        )

    @property
    def unresolved(self) -> bool:
        return (
            self.fixture.resolution_status in UNRESOLVED_RESOLUTIONS
            or self.fixture.identity_status == "QUARANTINED"
        )

    def supporting_evidence(self) -> list[str]:
        tags: list[str] = []
        if self.home is not None:
            tags.append(f"HOME_{self.home}")
        if self.away is not None:
            tags.append(f"AWAY_{self.away}")
        if self.home_alias_provenance:
            tags.append("HOME_CANONICAL_ALIAS")
        if self.away_alias_provenance:
            tags.append("AWAY_CANONICAL_ALIAS")
        if self.competition in {"MATCH", "COMPATIBLE"}:
            tags.append(f"COMPETITION_{self.competition}")
        tags += ["COMPETITION_CANONICAL_ALIAS"] * bool(self.competition_alias_provenance)
        tags += ["COMPETITION_TRANSLATED"] * self.competition_translated
        if self.date in ACCEPTED_DATES:
            tags.append(f"DATE_{self.date}")
        if self.fixture.identity_status == "VERIFIED" and not self.unresolved:
            tags.append("VERIFIED_FIXTURE")
        if self.schedule_change is not None:
            tags.append("SCHEDULE_CHANGE_VERIFIED")
        return tags

    def conflicting_evidence(self) -> list[str]:
        tags = [
            tag
            for cond, tag in (
                (self.home is None, "HOME_UNMATCHED"),
                (self.away is None, "AWAY_UNMATCHED"),
                (self.reversed, "ORIENTATION_REVERSED"),
                (self.competition == "CONFLICT", "COMPETITION_CONFLICT"),
                (self.category_unconfirmed, "CATEGORY_UNCONFIRMED"),
            )
            if cond
        ]
        if self.season_relation in {"CONFLICT", "UNKNOWN"}:
            tags.append(f"SEASON_{self.season_relation}")
        if self.date in {"KICKOFF_MISMATCH", "ADJACENT_DAY"}:
            tags.append(str(self.date))
        elif self.date is None:
            tags.append("DATE_OUT_OF_WINDOW")
        if self.unresolved:
            tags.append("QUARANTINED_OR_UNRESOLVED_FIXTURE")
        elif self.fixture.identity_status == "PROVISIONAL":
            tags.append("PROVISIONAL_FIXTURE")
        return tags

    def evidence(self) -> dict[str, Any]:
        fixture = self.fixture
        return {
            "fixture_id": str(fixture.fixture_id),
            "effective_fixture_id": str(fixture.effective_fixture_id),
            "kickoff_at": fixture.kickoff_at.isoformat(),
            "home_team": fixture.home_names[0],
            "away_team": fixture.away_names[0],
            "competition": fixture.competition_name,
            "competition_country": fixture.competition_country,
            "competition_markers": sorted(self.competition_markers),
            "category_unconfirmed": self.category_unconfirmed,
            "season_id": str(fixture.season_id) if fixture.season_id else None,
            "competition_id": str(fixture.competition_id) if fixture.competition_id else None,
            "home_team_id": str(fixture.home_team_id) if fixture.home_team_id else None,
            "away_team_id": str(fixture.away_team_id) if fixture.away_team_id else None,
            "season_relation": self.season_relation,
            "identity_status": fixture.identity_status,
            "resolution_status": fixture.resolution_status,
            "home_rule": self.home,
            "away_rule": self.away,
            "orientation": "REVERSED" if self.reversed else "HOME_AWAY",
            "competition_relation": self.competition,
            "date_relation": self.date,
            "supporting_evidence": self.supporting_evidence(),
            "conflicting_evidence": self.conflicting_evidence(),
            **(
                {"home_alias_provenance": self.home_alias_provenance}
                if self.home_alias_provenance
                else {}
            ),
            **(
                {"away_alias_provenance": self.away_alias_provenance}
                if self.away_alias_provenance
                else {}
            ),
            **(
                {"competition_alias_provenance": self.competition_alias_provenance}
                if self.competition_alias_provenance
                else {}
            ),
            **(
                {"schedule_change": self.schedule_change.evidence()} if self.schedule_change else {}
            ),
        }


@dataclass(frozen=True, slots=True)
class Decision:
    classification: Classification
    reason: str
    fixture_id: UUID | None = None
    candidates: tuple[Assessment, ...] = field(default=())
    diagnosis: dict[str, Any] | None = field(default=None, repr=False, compare=False)

    def evidence(self, source: SourcePrediction) -> dict[str, Any]:
        chosen = next(
            (
                item
                for item in self.candidates
                if item.fixture.effective_fixture_id == self.fixture_id
            ),
            None,
        )
        payload: dict[str, Any] = {
            "policy_version": POLICY_VERSION,
            "classification": self.classification,
            "reason": self.reason,
            "fixture_id": str(self.fixture_id) if self.fixture_id else None,
            "date_relation": chosen.date if chosen else None,
            "source": {
                "source_code": source.source_code,
                "prediction_date": source.prediction_date.isoformat(),
                "competition": source.competition,
                "home_team": source.home_team,
                "away_team": source.away_team,
                "source_kickoff_at": source.source_kickoff_at.isoformat()
                if source.source_kickoff_at
                else None,
                "timezones": list(source_timezones(source.source_code)),
            },
            "candidates": [item.evidence() for item in self.candidates],
        }
        if self.diagnosis is not None:
            payload["diagnosis"] = self.diagnosis
        return payload


def source_timezones(source_code: str) -> tuple[str, ...]:
    return SOURCE_TIMEZONES.get(source_code, DEFAULT_TIMEZONES)


def search_window(prediction_date: date) -> tuple[date, date]:
    return prediction_date - timedelta(days=SEARCH_DAYS), prediction_date + timedelta(
        days=SEARCH_DAYS + 1
    )


def decide(
    source: SourcePrediction,
    fixtures: Sequence[CandidateFixture],
    countries: frozenset[str],
    *,
    known_teams: Mapping[str, tuple[UUID, ...]] | None = None,
) -> Decision:
    """Classify one prediction against the fixtures in its search window."""
    context = competition_context(source.competition, countries)
    source_key = competition_name_key(" ".join(context.name))
    concacaf = source_key == _CONCACAF_NATIONS_LEAGUE
    home, away = (scoped_name_form(name, concacaf) for name in (source.home_team, source.away_team))
    if not home.core or not away.core:
        return _with_diagnosis(
            Decision("UNMATCHED", "SOURCE_CONTEXT_MISSING"),
            source,
            known_teams=known_teams,
        )
    assessments = []
    for fixture in fixtures:
        scoped = concacaf and _is_concacaf(fixture)
        if _mentions(source, home, fixture, scoped) or _mentions(source, away, fixture, scoped):
            item = _assess(source, home, away, context, fixture, scoped, known_teams)
            assessments.append(_infer_opponent(item, source, (home, away), known_teams))
    paired = _ranked(item for item in assessments if item.paired)
    if source.native_contradicted or source.conflicting_evidence:
        reason = (
            "NATIVE_IDENTITY_CONTRADICTED"
            if source.native_contradicted
            else "SOURCE_EVIDENCE_CONFLICT"
        )
        return _with_diagnosis(
            Decision("NEEDS_REVIEW", reason, candidates=paired),
            source,
            known_teams=known_teams,
        )
    if paired:
        # A known scope or a compatible named competition elsewhere in the window makes
        # a dissimilar candidate label a reason to review.
        named = source_key in {_PREMIER_LEAGUE_CUP, _CONCACAF_NATIONS_LEAGUE} or (
            bool(source_key.words)
            and any(
                (
                    _competition_key(fixture.competition_name) == source_key
                    or _competition_alias(source, context, fixture) is not None
                )
                and competition_relation(
                    context,
                    name=fixture.competition_name,
                    country=fixture.competition_country,
                    competition_type=fixture.competition_type,
                    division=fixture.division,
                )
                != "CONFLICT"
                for fixture in fixtures
            )
        )
        return _with_diagnosis(
            _classify_paired(context, paired, named=named),
            source,
            known_teams=known_teams,
        )
    if not fixtures:
        return _with_diagnosis(
            Decision("UNMATCHED", "NO_FIXTURES_FOR_DATE"),
            source,
            known_teams=known_teams,
        )
    # One-sided fixtures on nearby days are kept so a reviewer can see what was close.
    category = _ranked(item for item in assessments if item.date and item.category_unconfirmed)
    if category:
        return _with_diagnosis(
            Decision("NEEDS_REVIEW", "TEAM_CATEGORY_UNCONFIRMED", candidates=category),
            source,
            known_teams=known_teams,
        )
    near = _ranked(item for item in assessments if item.date and (item.home or item.away))
    if any(_plausible_opponent_miss(item) for item in near):
        return _with_diagnosis(
            Decision("NEEDS_REVIEW", "OPPONENT_UNCONFIRMED", candidates=near[:NEAR_CANDIDATES]),
            source,
            known_teams=known_teams,
        )
    if near:
        return _with_diagnosis(
            Decision("UNMATCHED", "ONE_TEAM_ONLY", candidates=near[:NEAR_CANDIDATES]),
            source,
            known_teams=known_teams,
        )
    return _with_diagnosis(
        Decision("UNMATCHED", "NO_CORRESPONDING_FIXTURE"),
        source,
        known_teams=known_teams,
    )


def _plausible_opponent_miss(item: Assessment) -> bool:
    """One team exact on the source day: credible enough for review, never automatic."""
    return (
        "EXACT" in (item.home, item.away)
        and item.date == "SAME_DAY"
        and not item.reversed
        and item.competition != "CONFLICT"
    )


def _classify_paired(
    context: CompetitionContext,
    paired: tuple[Assessment, ...],
    *,
    named: bool,
) -> Decision:
    chosen, reason = _single_fixture(_plausible_candidates(paired))
    if chosen is None:
        return Decision("NEEDS_REVIEW", reason, candidates=paired)
    review = _review_reason(context, chosen, named=named)
    if review:
        return Decision("NEEDS_REVIEW", review, candidates=paired)
    return Decision("CONTEXTUAL_MATCH", reason, chosen.fixture.effective_fixture_id, paired)


def _plausible_candidates(paired: tuple[Assessment, ...]) -> tuple[Assessment, ...]:
    """An exact, verified candidate can rule out alternatives contradicted by source facts."""
    qualified = next(
        (
            item
            for item in paired
            if item.strong
            and not item.unresolved
            and item.fixture.identity_status == "VERIFIED"
            and item.home == item.away == "EXACT"
            and (item.competition == "MATCH" or item.date == "EXACT_KICKOFF")
        ),
        None,
    )
    if qualified is None:
        return paired
    return tuple(
        item
        for item in paired
        if item.fixture.effective_fixture_id == qualified.fixture.effective_fixture_id
        or not (
            item.season_relation == "CONFLICT"
            or (qualified.competition == "MATCH" and item.competition == "CONFLICT")
            or (qualified.date == "EXACT_KICKOFF" and item.date == "KICKOFF_MISMATCH")
            or (not qualified.reversed and item.reversed and item.unresolved)
        )
    )


def _single_fixture(paired: tuple[Assessment, ...]) -> tuple[Assessment | None, str]:
    """The one fixture the paired candidates describe, or the reason there is none."""
    strong = [item for item in paired if item.strong]
    if not strong:
        return None, _blocker(paired[0])
    if len({item.fixture.effective_fixture_id for item in paired}) == 1:
        if any(item.unresolved for item in paired):
            return None, "CANONICAL_IDENTITY_UNRESOLVED"
        return strong[0], "UNIQUE_" + str(strong[0].date)
    has_verified_reversed = any(
        item.reversed and item.fixture.identity_status == "VERIFIED" for item in paired
    )
    if (
        len({item.fixture.effective_fixture_id for item in strong}) == 1
        and strong[0].fixture.identity_status == "VERIFIED"
        and not any(item.unresolved for item in strong)
        and not has_verified_reversed
        and all(
            item.fixture.effective_fixture_id == strong[0].fixture.effective_fixture_id
            or not item.strong
            for item in paired
        )
    ):
        return strong[0], "UNIQUE_" + str(strong[0].date)
    twin = None if has_verified_reversed else _verified_twin(tuple(strong))
    return (twin, "UNIQUE_VERIFIED_TWIN") if twin else (None, "MULTIPLE_CANDIDATES")


def _verified_twin(paired: tuple[Assessment, ...]) -> Assessment | None:
    """One VERIFIED record whose rivals are PROVISIONAL copies at the identical kickoff.

    Unresolved twins stay unresolved canonically; only the external association
    uses the VERIFIED record. Two VERIFIED records, a moved kickoff or any weaker
    rival still needs review.
    """
    if any(not item.strong for item in paired) or len({i.fixture.kickoff_at for i in paired}) > 1:
        return None
    verified = [
        item
        for item in paired
        if item.fixture.identity_status == "VERIFIED" and not item.unresolved
    ]
    targets = {item.fixture.effective_fixture_id for item in verified}
    rivals = [item for item in paired if item.fixture.effective_fixture_id not in targets]
    if (
        len(targets) != 1
        or not rivals
        or any(item.fixture.identity_status != "PROVISIONAL" for item in rivals)
    ):
        return None
    keys = {
        (fixture.competition_id, fixture.season_id, fixture.home_team_id, fixture.away_team_id)
        for fixture in (item.fixture for item in paired)
    }
    if len(keys) == 1 and None not in next(iter(keys)):
        return verified[0]
    exact_straight = all(item.home == item.away == "EXACT" and not item.reversed for item in paired)
    countries = {country_key(item.fixture.competition_country) for item in paired}
    if (
        exact_straight
        and (
            len(countries) == 1
            or (
                countries <= _NO_COUNTRY
                and len({_competition_key(item.fixture.competition_name) for item in paired}) == 1
            )
        )
        and verified[0].competition != "CONFLICT"
    ):
        return verified[0]
    return None


def _review_reason(
    context: CompetitionContext,
    chosen: Assessment,
    *,
    named: bool,
) -> str | None:
    weak_name = "VARIANT" in (chosen.home, chosen.away)
    if named and chosen.competition != "MATCH":
        return "COMPETITION_UNCONFIRMED"
    if not context.known and chosen.date == "MIDNIGHT_ADJACENT":
        return "WEAK_CORROBORATION"
    if not context.known and weak_name:
        # A single verified same-day fixture with at least one exact side and no
        # competition/category/orientation conflict is corroborated enough to match
        # directly; both-variant or provisional candidates still require review.
        strong_verified_single = (
            chosen.fixture.identity_status == "VERIFIED"
            and not chosen.unresolved
            and not chosen.reversed
            and not chosen.category_unconfirmed
            and chosen.competition != "CONFLICT"
            and chosen.date in {"EXACT_KICKOFF", "SAME_DAY"}
            and "EXACT" in (chosen.home, chosen.away)
        )
        if not strong_verified_single:
            return "WEAK_CORROBORATION"
    return None


def _blocker(item: Assessment) -> str:
    if item.date == "KICKOFF_MISMATCH":
        return "KICKOFF_MISMATCH"
    if item.date == "RESCHEDULED":
        return "RESCHEDULED_KICKOFF"
    if item.season_relation in {"CONFLICT", "UNKNOWN"}:
        return "COMPETITION_SEASON_UNCONFIRMED"
    if item.category_unconfirmed:
        return "TEAM_CATEGORY_UNCONFIRMED"
    if item.date == "ADJACENT_DAY":
        return "DATE_OFFSET"
    if item.reversed:
        return "HOME_AWAY_REVERSED"
    return "COMPETITION_MISMATCH"


def _ranked(items: Iterable[Assessment]) -> tuple[Assessment, ...]:
    """Strongest, verified, exact-name candidates first; never a nearest-match pick."""
    return tuple(
        sorted(
            items,
            key=lambda item: (
                not item.strong,
                item.unresolved,
                item.fixture.identity_status != "VERIFIED",
                item.fixture.fixture_id != item.fixture.effective_fixture_id,
                (item.home != "EXACT") + (item.away != "EXACT"),
                item.competition != "MATCH",
                item.reversed,
                item.date not in ACCEPTED_DATES,
                item.competition == "CONFLICT",
                item.fixture.kickoff_at,
                str(item.fixture.fixture_id),
            ),
        )
    )


@lru_cache(maxsize=4096)
def _competition_key(name: str) -> CompetitionNameKey:
    return competition_name_key(competition_season(name)[0])


def _is_concacaf(fixture: CandidateFixture) -> bool:
    return _competition_key(fixture.competition_name) == _CONCACAF_NATIONS_LEAGUE and country_key(
        fixture.competition_country
    ) in {"world", "international"}


def _season_relation(
    context: CompetitionContext, fixture: CandidateFixture
) -> Literal["MATCH", "UNKNOWN", "CONFLICT"] | None:
    if context.season is None:
        return None
    _, edition = competition_season(fixture.competition_name)
    if edition is None and fixture.season_start and fixture.season_end:
        edition = (fixture.season_start.year, fixture.season_end.year)
    if edition is None:
        return "UNKNOWN"
    if context.season[0] == context.season[1] == edition[0] or context.season == edition:
        return "MATCH"
    return "CONFLICT"


# Catalogue geographies that name no single association.
_NO_COUNTRY = frozenset(
    {"", "world", "international", "unknown", "europe", "asia", "africa", "oceania"}
    | {"south america", "north america", "north central america"}
)
_ALIAS_LEVELS: tuple[AliasScope, ...] = ("COMPETITION", "COUNTRY", "GLOBAL")


def _alias_level(entry: TeamAliasEntry, fixture: CandidateFixture) -> int | None:
    """How narrowly the alias was verified for this fixture's own competition; None when
    it was not. A country alias says nothing about a cross-border competition."""
    country = country_key(fixture.competition_country)
    covered = {
        "COMPETITION": entry.competition_id is not None
        and entry.competition_id == fixture.competition_id,
        "COUNTRY": country not in _NO_COUNTRY and country_key(entry.country or "") == country,
        "GLOBAL": country != "" and fixture.competition_id is not None,
        "UNSCOPED": False,
    }
    return _ALIAS_LEVELS.index(entry.scope) if covered[entry.scope] else None


def _alias_resolves(
    entry: TeamAliasEntry,
    source_code: str,
    context: CompetitionContext,
    fixture: CandidateFixture,
    known_teams: Mapping[str, tuple[UUID, ...]] | None,
) -> bool:
    """The alias names its club, and only that club, in the fixture's competition.

    The narrowest verified scope decides. A claim on the same name by another club at
    that scope or a narrower one leaves the name ambiguous, and so does an unreviewed
    club already holding the name where a country or global alias would apply.
    """
    day = fixture.kickoff_at.date()
    level = _alias_level(entry, fixture)
    if level is None or not entry.applies_to(source_code, day):
        return False
    broad = entry.scope != "COMPETITION"
    if not isinstance(known_teams, TeamIndex):
        return not broad
    if broad and not context.known:
        return False
    label = normalize_team_name(entry.name)
    for rival in known_teams.claims.get(label, ()):
        if rival.club & entry.club or not rival.applies_to(source_code, day):
            continue
        rival_level = _alias_level(rival, fixture)
        if entry.scope == "GLOBAL" or (rival_level is not None and rival_level <= level):
            return False
    if not broad:
        return True
    country = country_key(fixture.competition_country)
    for holder in known_teams.catalogued.get(label, ()):
        places = known_teams.countries.get(holder, frozenset()) - _NO_COUNTRY
        elsewhere = entry.scope == "COUNTRY" and places and country not in places
        if holder not in entry.club and not elsewhere:
            return False
    return True


def _competition_alias(
    source: SourcePrediction, context: CompetitionContext, fixture: CandidateFixture
) -> str | None:
    """Provenance of the verified alias the source printed for the fixture's competition."""
    if not fixture.competition_aliases:
        return None
    printed = _printed_names(
        source.competition, " ".join(context.name), _slug(fixture.competition_country)
    )
    return next(
        (
            alias.provenance
            for alias in fixture.competition_aliases
            if alias.normalized_name in printed
            and alias.provider_code in {None, source.source_code}
        ),
        None,
    )


@lru_cache(maxsize=65536)
def _printed_names(text: str, name: str, country: str) -> frozenset[str]:
    return competition_alias_keys(text, country) | competition_alias_keys(name, country)


@lru_cache(maxsize=1024)
def _slug(country: str) -> str:
    return country_slug(country)


def _infer_opponent(
    item: Assessment,
    source: SourcePrediction,
    forms: tuple[NameForm, NameForm],
    known_teams: Mapping[str, tuple[UUID, ...]] | None,
) -> Assessment:
    """Read a differently spelled opponent from its exact team and named competition.

    A club plays one match a day in a competition, so an exact team on the source day in
    the competition the source names leaves one opponent. Its printed name must still
    resemble that opponent, carry the same category, and belong to no other known club.
    """
    fixture = item.fixture
    if (
        known_teams is None
        or item.reversed
        or (item.home is None) == (item.away is None)
        or "EXACT" not in (item.home, item.away)
        or item.date not in {"EXACT_KICKOFF", "SAME_DAY"}
        or not (item.competition == "MATCH" or item.competition_translated)
        or item.season_relation in {"CONFLICT", "UNKNOWN"}
        or item.unresolved
        or fixture.identity_status != "VERIFIED"
    ):
        return item
    at_home = item.home is None
    printed = source.home_team if at_home else source.away_team
    names = fixture.home_names if at_home else fixture.away_names
    team = fixture.home_team_id if at_home else fixture.away_team_id
    normalized = normalize_team_name(printed)
    canonical = _team_forms(names, item.competition_markers, False)[0]
    form = _with_markers(forms[0] if at_home else forms[1], item.competition_markers)
    if (
        any(owner != team for owner in known_teams.get(normalized, ()))
        or form.markers != canonical.markers
        or not similar_names({normalized}, {normalize_team_name(name) for name in names})
    ):
        return item
    if at_home:
        return replace(item, home="VARIANT", home_alias_provenance="COMPETITION_DAY_OPPONENT")
    return replace(item, away="VARIANT", away_alias_provenance="COMPETITION_DAY_OPPONENT")


def _assess(
    source: SourcePrediction,
    home: NameForm,
    away: NameForm,
    context: CompetitionContext,
    fixture: CandidateFixture,
    concacaf: bool,
    known_teams: Mapping[str, tuple[UUID, ...]] | None,
) -> Assessment:
    relation = competition_relation(
        context,
        name=fixture.competition_name,
        country=fixture.competition_country,
        competition_type=fixture.competition_type,
        division=fixture.division,
    )
    alias = _competition_alias(source, context, fixture) if relation != "CONFLICT" else None
    if alias is not None:
        relation = "MATCH"
    translated = (
        relation in {"COMPATIBLE", "UNKNOWN"}
        and bool(context.name)
        and (
            translated_names_agree(
                " ".join(context.name), fixture.competition_name, _slug(fixture.competition_country)
            )
        )
    )
    markers = competition_markers(fixture.competition_name)
    scoped_u21 = (
        relation == "MATCH"
        and fixture.competition_type == "CUP"
        and country_key(fixture.competition_country) == "england"
        and _competition_key(fixture.competition_name) == _PREMIER_LEAGUE_CUP
    )
    source_markers = context.markers or (frozenset({"U21"}) if scoped_u21 else frozenset())
    home, away = (_with_markers(form, source_markers) for form in (home, away))
    home_alias_entries, away_alias_entries = (
        tuple(
            entry
            for entry in entries
            if _alias_resolves(entry, source.source_code, context, fixture, known_teams)
        )
        for entries in (fixture.home_aliases, fixture.away_aliases)
    )
    home_names = _team_forms(fixture.home_names, markers, concacaf)
    away_names = _team_forms(fixture.away_names, markers, concacaf)
    home_alias_forms = _alias_forms(home_alias_entries, home_names[0], markers, concacaf)
    away_alias_forms = _alias_forms(away_alias_entries, away_names[0], markers, concacaf)

    straight_home, straight_home_prov = _best_with_alias(home, home_names, home_alias_forms)
    straight_away, straight_away_prov = _best_with_alias(away, away_names, away_alias_forms)
    straight = (straight_home, straight_away)

    swapped_home, swapped_home_prov = _best_with_alias(home, away_names, away_alias_forms)
    swapped_away, swapped_away_prov = _best_with_alias(away, home_names, home_alias_forms)
    swapped = (swapped_home, swapped_away)

    reversed_only = None in straight and None not in swapped
    rules = swapped if reversed_only else straight
    home_prov, away_prov = (
        (swapped_home_prov, swapped_away_prov)
        if reversed_only
        else (straight_home_prov, straight_away_prov)
    )
    category_unconfirmed = (
        not source_markers
        and None in rules
        and (
            _same_base(home, home_names + tuple(form for form, _ in home_alias_forms))
            and _same_base(away, away_names + tuple(form for form, _ in away_alias_forms))
        )
    )
    date_rel = date_relation(source, fixture)
    return Assessment(
        fixture=fixture,
        home=rules[0],
        away=rules[1],
        reversed=reversed_only,
        competition=relation,
        date=date_rel,
        category_unconfirmed=category_unconfirmed,
        season_relation=_season_relation(context, fixture),
        competition_markers=source_markers if scoped_u21 else markers,
        schedule_change=_schedule_change(source, fixture) if date_rel == "RESCHEDULED" else None,
        home_alias_provenance=home_prov,
        away_alias_provenance=away_prov,
        competition_alias_provenance=alias,
        competition_translated=translated,
    )


def _schedule_change(source: SourcePrediction, fixture: CandidateFixture) -> ScheduleChange | None:
    return next(
        (
            proof
            for proof in fixture.schedule_changes
            if (
                proof.previous_kickoff == source.source_kickoff_at
                if source.source_kickoff_at is not None
                else _day_offset(source, proof.previous_kickoff) == 0
            )
        ),
        None,
    )


def _mentions(
    source_pred: SourcePrediction,
    source: NameForm,
    fixture: CandidateFixture,
    concacaf: bool,
) -> bool:
    """Cheap first-word screen; match_name requires the first words to correspond."""
    ref_date = fixture.kickoff_at.date()
    alias_names = tuple(
        entry.name
        for entry in (fixture.home_aliases + fixture.away_aliases)
        if entry.applies_to(source_pred.source_code, ref_date)
    )
    all_names = fixture.home_names + fixture.away_names + alias_names
    leading_pairs = _leading_words(all_names, concacaf)
    source_keys: list[tuple[str, bool]] = [source.core[0]]
    if len(source.core) >= 2 and not source.core[0][1] and source.core[0][0] in {"al", "el"}:
        source_keys.append(source.core[1])
    if source.canonical:
        source_keys.append((source.canonical.split(" ", 1)[0], False))
    return any(
        key == src_word
        or (src_abbr and key.startswith(src_word))
        or (key_abbr and src_word.startswith(key))
        for src_word, src_abbr in source_keys
        for key, key_abbr in leading_pairs
    )


@lru_cache(maxsize=262144)
def _leading_words(names: tuple[str, ...], concacaf: bool) -> frozenset[tuple[str, bool]]:
    forms = [scoped_name_form(name, concacaf) for name in names]
    words: set[tuple[str, bool]] = set()
    for form in forms:
        if form.core:
            words.add(form.core[0])
            if len(form.core) >= 2 and not form.core[0][1] and form.core[0][0] in {"al", "el"}:
                words.add(form.core[1])
        if form.canonical:
            words.add((form.canonical.split(" ", 1)[0], False))
    return frozenset(words)


def _with_markers(form: NameForm, markers: frozenset[str]) -> NameForm:
    return replace(form, markers=markers) if markers and not form.markers else form


@lru_cache(maxsize=262144)
def _team_forms(
    names: tuple[str, ...], competition: frozenset[str], concacaf: bool
) -> tuple[NameForm, ...]:
    canonical, *aliases = (scoped_name_form(name, concacaf) for name in names)
    markers = canonical.markers or competition
    return tuple(
        _with_markers(form, markers)
        for form in (canonical, *aliases)
        if not form.markers or form.markers == markers
    )


def _alias_forms(
    entries: tuple[TeamAliasEntry, ...],
    team: NameForm,
    competition: frozenset[str],
    concacaf: bool,
) -> tuple[tuple[NameForm, str], ...]:
    """Alias spellings of the team's own category. An alias that omits the category must
    record it; otherwise the name may belong to the club's senior side."""
    forms: list[tuple[NameForm, str]] = []
    for entry in entries:
        form = scoped_name_form(entry.name, concacaf)
        printed = form.markers or competition
        if printed != team.markers and team.markers != {entry.team_category}:
            continue
        provenance = ":".join(
            part for part in (entry.scope, entry.alias_kind, entry.provenance) if part
        )
        forms.append((_with_markers(form, printed), provenance))
    return tuple(forms)


def _best_with_alias(
    source: NameForm,
    names: tuple[NameForm, ...],
    alias_forms: tuple[tuple[NameForm, str], ...],
) -> tuple[NameRule | None, str | None]:
    """The catalogue's own names first, then a reviewed alias printed in full."""
    base_rules = {match_name(source, name) for name in names}
    if "EXACT" in base_rules:
        return "EXACT", None
    for form, provenance in alias_forms:
        if match_name(source, form) == "EXACT":
            return "EXACT", provenance
    return ("VARIANT", None) if "VARIANT" in base_rules else (None, None)


def _same_base(source: NameForm, names: tuple[NameForm, ...]) -> bool:
    return any(source.words == name.words for name in names)


def date_relation(source: SourcePrediction, fixture: CandidateFixture) -> DateRelation | None:
    """How the fixture's kickoff relates to the day the source published the pick."""
    offset = _day_offset(source, fixture.kickoff_at)
    if source.source_kickoff_at is not None:
        if source.source_kickoff_at == fixture.kickoff_at:
            return "EXACT_KICKOFF"
        if source.source_kickoff_at in fixture.earlier_kickoffs:
            return "RESCHEDULED"
        return "KICKOFF_MISMATCH" if abs(offset) <= 1 else None
    if offset and any(_day_offset(source, kickoff) == 0 for kickoff in fixture.earlier_kickoffs):
        return "RESCHEDULED"
    if offset == 0:
        return "SAME_DAY"
    if abs(offset) == 1:
        return "MIDNIGHT_ADJACENT" if _near_boundary(source, fixture.kickoff_at) else "ADJACENT_DAY"
    return None


def _day_offset(source: SourcePrediction, kickoff: datetime) -> int:
    offsets = [
        (kickoff.astimezone(ZoneInfo(zone)).date() - source.prediction_date).days
        for zone in source_timezones(source.source_code)
    ]
    return min(offsets, key=abs)


def _near_boundary(source: SourcePrediction, kickoff: datetime) -> bool:
    """True when the kickoff is within MIDNIGHT_WINDOW of the source day's edge."""
    for zone in source_timezones(source.source_code):
        local = kickoff.astimezone(ZoneInfo(zone))
        day_start = datetime.combine(source.prediction_date, datetime.min.time(), local.tzinfo)
        day_end = day_start + timedelta(days=1)
        if day_start - MIDNIGHT_WINDOW <= local < day_end + MIDNIGHT_WINDOW:
            return True
    return False


def _with_diagnosis(
    decision: Decision,
    source: SourcePrediction,
    *,
    known_teams: Mapping[str, tuple[UUID, ...]] | None = None,
) -> Decision:
    if decision.classification == "CONTEXTUAL_MATCH":
        return decision
    return replace(decision, diagnosis=_build_diagnosis(decision, source, known_teams=known_teams))


def _unmatched_side_details(
    top: Assessment | None,
    source: SourcePrediction,
    known_teams: Mapping[str, tuple[UUID, ...]] | None,
) -> tuple[str | None, str | None, str | None, str | None, list[str]]:
    if top is None or (top.home is not None and top.away is not None):
        return None, None, None, None, []
    if top.home is None and top.away is None:
        return "BOTH", None, None, None, []
    if top.home is None:
        side = "HOME"
        unmatched_text = source.home_team
        candidate_team_id = str(top.fixture.home_team_id) if top.fixture.home_team_id else None
        candidate_team_name = top.fixture.home_names[0]
    else:
        side = "AWAY"
        unmatched_text = source.away_team
        candidate_team_id = str(top.fixture.away_team_id) if top.fixture.away_team_id else None
        candidate_team_name = top.fixture.away_names[0]

    distinct_ids: list[str] = []
    if unmatched_text and known_teams and candidate_team_id is not None:
        known_ids = known_teams.get(normalize_team_name(unmatched_text), ())
        distinct_ids = [str(tid) for tid in known_ids if str(tid) != candidate_team_id]
    return side, unmatched_text, candidate_team_id, candidate_team_name, distinct_ids


_STATIC_DIAGNOSIS: dict[str, tuple[str, str, str]] = {
    "SOURCE_EVIDENCE_CONFLICT": (
        "CONTRADICTORY_EVIDENCE",
        "Source evidence conflicts with native identity.",
        "REVIEW_CONFLICTING_EVIDENCE",
    ),
    "NATIVE_IDENTITY_CONTRADICTED": (
        "CONTRADICTORY_EVIDENCE",
        "Native identity is contradicted.",
        "REVIEW_CONFLICTING_EVIDENCE",
    ),
    "SOURCE_CONTEXT_MISSING": (
        "SOURCE_CONTEXT_MISSING",
        "Source prediction is missing usable team names.",
        "INSPECT_SOURCE_PARSER",
    ),
    "TEAM_CATEGORY_UNCONFIRMED": (
        "TEAM_CATEGORY_MISMATCH",
        "Base names match but youth/reserve/women markers are unconfirmed.",
        "VERIFY_TEAM_CATEGORY_MARKERS",
    ),
    "NO_FIXTURES_FOR_DATE": (
        "MISSING_FIXTURE",
        "No fixture in the catalogue window matched either team.",
        "VERIFY_PROVIDER_FIXTURE_COVERAGE",
    ),
    "NO_CORRESPONDING_FIXTURE": (
        "MISSING_FIXTURE",
        "No fixture in the catalogue window matched either team.",
        "VERIFY_PROVIDER_FIXTURE_COVERAGE",
    ),
    "CANONICAL_IDENTITY_UNRESOLVED": (
        "UNRESOLVED_CANONICAL_CROSSWALK",
        "Candidate fixture is quarantined or awaiting canonical identity resolution.",
        "RESOLVE_CANONICAL_FIXTURE_DUPLICATE",
    ),
    "MULTIPLE_CANDIDATES": (
        "AMBIGUOUS_CANDIDATES",
        "Multiple candidate fixtures survived in the search window.",
        "RESOLVE_CANONICAL_FIXTURE_DUPLICATE",
    ),
    "WEAK_CORROBORATION": (
        "WEAK_CORROBORATION",
        "Matched via variant name or midnight boundary without competition confirmation.",
        "CONFIRM_MATCH_OR_COMPETITION",
    ),
}


def _build_diagnosis(
    decision: Decision,
    source: SourcePrediction,
    *,
    known_teams: Mapping[str, tuple[UUID, ...]] | None = None,
) -> dict[str, Any]:
    reason = decision.reason
    top = decision.candidates[0] if decision.candidates else None
    side, unmatched_text, cand_id, cand_name, distinct_ids = _unmatched_side_details(
        top, source, known_teams
    )
    if reason in {"OPPONENT_UNCONFIRMED", "ONE_TEAM_ONLY"}:
        if distinct_ids:
            category = "DISTINCT_CLUB_CONFLICT"
            actionable = (
                f"Source team '{unmatched_text}' resolves to a different known canonical club "
                f"than candidate '{cand_name}'."
            )
            recommended = "DO_NOT_MERGE_DISTINCT_CLUBS"
        else:
            category = "MISSING_TEAM_ALIAS"
            actionable = (
                f"Matched one side on candidate fixture; '{unmatched_text}' has no matching alias "
                f"for '{cand_name}'."
            )
            recommended = "CONFIRM_AND_REGISTER_TEAM_ALIAS"
    elif reason in _STATIC_DIAGNOSIS:
        category, actionable, recommended = _STATIC_DIAGNOSIS[reason]
    else:
        category = "CONTRADICTORY_EVIDENCE"
        actionable = f"Paired candidate blocked by {reason}."
        recommended = "REVIEW_CONFLICTING_EVIDENCE"

    return {
        "category": category,
        "actionable_reason": actionable,
        "missing_side": side,
        "unmatched_team_text": unmatched_text,
        "candidate_team_id": cand_id,
        "candidate_team_name": cand_name,
        "distinct_known_team_ids": distinct_ids,
        "recommended_action": recommended,
    }
