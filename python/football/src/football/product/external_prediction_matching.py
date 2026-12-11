"""Outcome-blind external association against one existing fixture."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from football.product.competition_identity import (
    CompetitionNameKey,
    competition_markers,
    competition_name_key,
)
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

POLICY_VERSION = "EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V5"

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
SOURCE_TIMEZONES: dict[str, tuple[str, ...]] = {"r2bet": ("Africa/Lagos",)}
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

    def evidence(self, source: SourcePrediction) -> dict[str, Any]:
        chosen = next(
            (
                item
                for item in self.candidates
                if item.fixture.effective_fixture_id == self.fixture_id
            ),
            None,
        )
        return {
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
) -> Decision:
    """Classify one prediction against the fixtures in its search window."""
    context = competition_context(source.competition, countries)
    source_key = competition_name_key(" ".join(context.name))
    concacaf = source_key == _CONCACAF_NATIONS_LEAGUE
    home, away = (scoped_name_form(name, concacaf) for name in (source.home_team, source.away_team))
    if not home.core or not away.core:
        return Decision("UNMATCHED", "SOURCE_CONTEXT_MISSING")
    assessments = []
    for fixture in fixtures:
        scoped = concacaf and _is_concacaf(fixture)
        if _mentions(home, fixture, scoped) or _mentions(away, fixture, scoped):
            assessments.append(_assess(source, home, away, context, fixture, scoped))
    paired = _ranked(item for item in assessments if item.paired)
    if source.native_contradicted or source.conflicting_evidence:
        reason = (
            "NATIVE_IDENTITY_CONTRADICTED"
            if source.native_contradicted
            else "SOURCE_EVIDENCE_CONFLICT"
        )
        return Decision("NEEDS_REVIEW", reason, candidates=paired)
    if paired:
        # A known scope or a named competition elsewhere in the window makes
        # a dissimilar candidate label a reason to review.
        named = source_key in {_PREMIER_LEAGUE_CUP, _CONCACAF_NATIONS_LEAGUE} or (
            bool(source_key.words)
            and any(
                _competition_key(fixture.competition_name) == source_key for fixture in fixtures
            )
        )
        return _classify_paired(context, paired, named=named)
    if not fixtures:
        return Decision("UNMATCHED", "NO_FIXTURES_FOR_DATE")
    # One-sided fixtures on nearby days are kept so a reviewer can see what was close.
    category = _ranked(item for item in assessments if item.date and item.category_unconfirmed)
    if category:
        return Decision("NEEDS_REVIEW", "TEAM_CATEGORY_UNCONFIRMED", candidates=category)
    near = _ranked(item for item in assessments if item.date and (item.home or item.away))
    if any(_plausible_opponent_miss(item) for item in near):
        return Decision("NEEDS_REVIEW", "OPPONENT_UNCONFIRMED", candidates=near[:NEAR_CANDIDATES])
    if near:
        return Decision("UNMATCHED", "ONE_TEAM_ONLY", candidates=near[:NEAR_CANDIDATES])
    return Decision("UNMATCHED", "NO_CORRESPONDING_FIXTURE")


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
    twin = _verified_twin(paired)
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
    if len(targets) != 1 or any(item.fixture.identity_status != "PROVISIONAL" for item in rivals):
        return None
    keys = {
        (fixture.competition_id, fixture.season_id, fixture.home_team_id, fixture.away_team_id)
        for fixture in (item.fixture for item in paired)
    }
    if len(keys) == 1 and None not in next(iter(keys)):
        return verified[0]
    exact_straight = all(
        item.home == item.away == "EXACT" and not item.reversed for item in paired
    )
    countries = {country_key(item.fixture.competition_country) for item in paired}
    if exact_straight and len(countries) == 1 and verified[0].competition == "MATCH":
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
    if not context.known and (weak_name or chosen.date == "MIDNIGHT_ADJACENT"):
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
    """Strongest first, then a stable fixture order; never a nearest-match pick."""
    return tuple(
        sorted(
            items,
            key=lambda item: (
                not item.strong,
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


def _assess(
    source: SourcePrediction,
    home: NameForm,
    away: NameForm,
    context: CompetitionContext,
    fixture: CandidateFixture,
    concacaf: bool,
) -> Assessment:
    relation = competition_relation(
        context,
        name=fixture.competition_name,
        country=fixture.competition_country,
        competition_type=fixture.competition_type,
        division=fixture.division,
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
    home_names = _team_forms(fixture.home_names, markers, concacaf)
    away_names = _team_forms(fixture.away_names, markers, concacaf)
    straight = (_best(home, home_names), _best(away, away_names))
    swapped = (_best(home, away_names), _best(away, home_names))
    reversed_only = None in straight and None not in swapped
    rules = swapped if reversed_only else straight
    category_unconfirmed = (
        not source_markers
        and None in rules
        and (_same_base(home, home_names) and _same_base(away, away_names))
    )
    date = date_relation(source, fixture)
    return Assessment(
        fixture=fixture,
        home=rules[0],
        away=rules[1],
        reversed=reversed_only,
        competition=relation,
        date=date,
        category_unconfirmed=category_unconfirmed,
        season_relation=_season_relation(context, fixture),
        competition_markers=source_markers if scoped_u21 else markers,
        schedule_change=_schedule_change(source, fixture) if date == "RESCHEDULED" else None,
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


def _mentions(source: NameForm, fixture: CandidateFixture, concacaf: bool) -> bool:
    """Cheap first-word screen; match_name requires the first words to correspond."""
    word, abbreviated = source.core[0]
    leading = source.canonical.split(" ", 1)[0]
    return any(
        key in (word, leading)
        or (abbreviated and key.startswith(word))
        or (key_abbreviated and word.startswith(key))
        for key, key_abbreviated in _leading_words(
            fixture.home_names + fixture.away_names, concacaf
        )
    )


@lru_cache(maxsize=262144)
def _leading_words(names: tuple[str, ...], concacaf: bool) -> frozenset[tuple[str, bool]]:
    forms = [scoped_name_form(name, concacaf) for name in names]
    return frozenset(
        {form.core[0] for form in forms if form.core}
        | {(form.canonical.split(" ", 1)[0], False) for form in forms if form.canonical}
    )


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


def _best(source: NameForm, names: tuple[NameForm, ...]) -> NameRule | None:
    rules = {match_name(source, name) for name in names}
    return "EXACT" if "EXACT" in rules else "VARIANT" if "VARIANT" in rules else None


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
