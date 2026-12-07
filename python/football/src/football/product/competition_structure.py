"""Read sporting structure from provider labels without making identity decisions."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from football.contracts.observations import CompetitionObservationV1, FixtureObservationV1
from football.product.competition_identity import CompetitionNameKey, competition_name_key
from football.product.domain import fold


class Stage(StrEnum):
    REGULAR_SEASON = "REGULAR_SEASON"
    APERTURA = "APERTURA"
    CLAUSURA = "CLAUSURA"
    GROUP = "GROUP"
    PRELIMINARY = "PRELIMINARY"
    QUALIFICATION = "QUALIFICATION"
    QUALIFICATION_PLAYOFF = "QUALIFICATION_PLAYOFF"
    CHAMPIONSHIP_GROUP = "CHAMPIONSHIP_GROUP"
    CHAMPIONSHIP_PLAYOFF = "CHAMPIONSHIP_PLAYOFF"
    RELEGATION_GROUP = "RELEGATION_GROUP"
    PROMOTION_PLAYOFF = "PROMOTION_PLAYOFF"
    RELEGATION_PLAYOFF = "RELEGATION_PLAYOFF"
    ROUND_OF_32 = "ROUND_OF_32"
    ROUND_OF_16 = "ROUND_OF_16"
    QUARTER_FINAL = "QUARTER_FINAL"
    SEMI_FINAL = "SEMI_FINAL"
    FINAL = "FINAL"
    THIRD_PLACE = "THIRD_PLACE"


class StructureStatus(StrEnum):
    MISSING = "MISSING"
    UNKNOWN = "UNKNOWN"
    AMBIGUOUS = "AMBIGUOUS"
    RECOGNIZED = "RECOGNIZED"


_STAGE_LABELS = {
    Stage.REGULAR_SEASON: ("regular season", "temporada regular", "fase regular"),
    Stage.APERTURA: ("apertura",),
    Stage.CLAUSURA: ("clausura",),
    Stage.GROUP: ("group stage", "group phase", "fase de grupos", "phase de groupes"),
    Stage.PRELIMINARY: ("preliminary round", "preliminary"),
    Stage.QUALIFICATION: ("qualification round", "qualifying round", "qualification", "qualifying"),
    Stage.QUALIFICATION_PLAYOFF: ("qualification playoffs", "qualification playoff"),
    Stage.CHAMPIONSHIP_GROUP: ("championship group",),
    Stage.CHAMPIONSHIP_PLAYOFF: ("championship playoffs", "championship playoff"),
    Stage.RELEGATION_GROUP: ("relegation group",),
    Stage.PROMOTION_PLAYOFF: ("promotion playoffs", "promotion playoff"),
    Stage.RELEGATION_PLAYOFF: ("relegation playoffs", "relegation playoff"),
    Stage.ROUND_OF_32: ("round of 32", "last 32"),
    Stage.ROUND_OF_16: ("round of 16", "last 16"),
    Stage.QUARTER_FINAL: (
        "quarterfinals",
        "quarterfinal",
        "quarter finals",
        "quarter final",
        "1/4 finals",
        "1/4 final",
    ),
    Stage.SEMI_FINAL: (
        "semifinals",
        "semifinal",
        "semi finals",
        "semi final",
        "1/2 finals",
        "1/2 final",
    ),
    Stage.FINAL: ("finals", "final"),
    Stage.THIRD_PLACE: ("third place match", "third place"),
}
_KNOCKOUT_STAGES = frozenset(
    {
        Stage.ROUND_OF_32,
        Stage.ROUND_OF_16,
        Stage.QUARTER_FINAL,
        Stage.SEMI_FINAL,
        Stage.FINAL,
        Stage.THIRD_PLACE,
    }
)
_STAGES = {label: stage for stage, labels in _STAGE_LABELS.items() for label in labels}
_STAGE_PATTERN = "|".join(
    re.escape(label) + (r"(?! \d)" if label.endswith(" round") else "")
    for label in sorted(_STAGES, key=len, reverse=True)
)
_TOKEN = re.compile(
    rf"(?:(?P<stage>{_STAGE_PATTERN})"
    r"|(?P<first_leg>first leg|1st leg|leg 1)"
    r"|(?P<second_leg>second leg|2nd leg|leg 2)"
    r"|(?:group|grupo|groupe|gruppe|girone|grp) (?P<group>[^\W_]+)"
    r"|(?:zone|zona) (?P<zone>[^\W_]+)"
    r"|(?P<replay>replay)"
    r"|(?:round|matchday|jornada|ronda|journee|spieltag|giornata|rodada|тур) "
    r"(?P<round>\d{1,4}))"
    r"(?: |$)"
)
_SEASON = re.compile(r"(\d{4})(?:[/-](\d{4}|\d{2}))?(?: (apertura|clausura))?")
_SEPARATORS = re.compile(r"[\s_\-‐‑‒–—:]+")
_ROUND_SUFFIX = re.compile(r"(.*?) *[-‐‑‒–—:] *(\d{1,4})")
_SIGNED_NUMBER = re.compile(r"(?<!\w)[+−-]\d")
_GROUP_IDENTIFIER = re.compile(
    r"\b((?:championship|relegation) group) ((?:[^\W\d_]|\d+))(?= |$)", re.IGNORECASE
)
_RULE_VERSION = "1"


@dataclass(frozen=True, slots=True)
class RoundStructure:
    """Parsed terms have lexical meaning only. Missing terms stay unknown."""

    rule_version: ClassVar[str] = _RULE_VERSION
    raw: str | None
    status: StructureStatus
    stage: Stage | None = None
    knockout_stage: Stage | None = None
    round_number: int | None = None
    group: str | None = None
    zone: str | None = None
    leg: int | None = None
    replay: bool | None = None


@dataclass(frozen=True, slots=True)
class SeasonStructure:
    """The raw season key remains available for provider acquisition."""

    rule_version: ClassVar[str] = _RULE_VERSION
    raw: str | None
    status: StructureStatus
    years: tuple[int, int] | None = None
    stage: Stage | None = None


class ContextStatus(StrEnum):
    NOT_APPLICABLE = "NOT_APPLICABLE"
    INFERRED = "INFERRED"
    VERIFIED = "VERIFIED"


@dataclass(frozen=True, slots=True)
class ContextValue[T]:
    """A supplied fact retains its evidence and stated qualification."""

    status: ContextStatus
    value: T | None
    evidence_ref: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None

    def __post_init__(self) -> None:
        if not self.evidence_ref.strip():
            raise ValueError("competition context requires an evidence reference")
        if (self.value is None) != (self.status is ContextStatus.NOT_APPLICABLE):
            raise ValueError("only inapplicable competition context may omit its value")
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_from >= self.valid_to
        ):
            raise ValueError("competition context has an empty effective period")


@dataclass(frozen=True, slots=True, kw_only=True)
class FixtureCompetitionContext:
    """Existing identity and competition metadata, with unknown fields omitted."""

    sport: ContextValue[str] | None = None
    association: ContextValue[str] | None = None
    territory: ContextValue[str] | None = None
    competition_id: ContextValue[UUID] | None = None
    edition_id: ContextValue[UUID] | None = None
    tier: ContextValue[int] | None = None
    gender: ContextValue[str] | None = None
    age_category: ContextValue[str] | None = None
    participant_category: ContextValue[str] | None = None
    format: ContextValue[str] | None = None
    competition_scope: ContextValue[str] | None = None


@dataclass(frozen=True, slots=True)
class FixtureStructure:
    """Structured labels alongside original references, times and source lineage."""

    observation: FixtureObservationV1
    round: RoundStructure
    season: SeasonStructure
    context: FixtureCompetitionContext | None
    competition: CompetitionObservationV1 | None
    competition_name: CompetitionNameKey | None


def describe_fixture_structure(
    observation: FixtureObservationV1,
    *,
    context: FixtureCompetitionContext | None = None,
    competition: CompetitionObservationV1 | None = None,
) -> FixtureStructure:
    """Describe existing observations. Callers retain responsibility for time eligibility."""
    if competition is not None and not _matching_competition(observation, competition):
        raise ValueError("fixture and competition observations have different references")
    return FixtureStructure(
        observation,
        normalize_round(observation.round),
        normalize_season(observation.season_label),
        context,
        competition,
        competition_name_key(competition.name) if competition is not None else None,
    )


def _matching_competition(
    fixture: FixtureObservationV1, competition: CompetitionObservationV1
) -> bool:
    fixture_ref, competition_ref = fixture.competition, competition.competition
    if fixture_ref.canonical_id is not None and competition_ref.canonical_id is not None:
        return fixture_ref.canonical_id == competition_ref.canonical_id
    return (
        fixture.provenance.provider == competition.provenance.provider
        and fixture_ref.provider_native_id is not None
        and fixture_ref.provider_native_id == competition_ref.provider_native_id
    )


def _round_words(raw: str) -> list[str]:
    label = unicodedata.normalize("NFC", raw).strip()
    if label.isdecimal():
        return ["round", label]
    words = _SEPARATORS.sub(" ", label).split()
    suffix = _ROUND_SUFFIX.fullmatch(raw.strip())
    if suffix is not None:
        label = " ".join(fold(suffix[1]).split())
        if _STAGES.get(label) in {Stage.REGULAR_SEASON, Stage.APERTURA, Stage.CLAUSURA}:
            return [*label.split(), "round", suffix[2]]
    text = _GROUP_IDENTIFIER.sub(r"\1 group \2", " ".join(words))
    return text.split()


def _component(match: re.Match[str], key: str, words: list[str], text: str) -> tuple[str, str]:
    value = match[key]
    if key in {"first_leg", "second_leg"}:
        return "leg", "1" if key == "first_leg" else "2"
    if key == "round":
        return key, str(int(value))
    if key == "stage":
        stage = _STAGES[value]
        return ("knockout" if stage in _KNOCKOUT_STAGES else key), stage.value
    if key in {"zone", "group"}:
        return key, words[text.count(" ", 0, match.start(key))].lower()
    return key, value


def _tokens(words: list[str]) -> tuple[StructureStatus, dict[str, str]]:
    text = " ".join(map(fold, words))
    values: dict[str, str] = {}
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None or match.lastgroup is None:
            return StructureStatus.UNKNOWN, {}
        key, value = _component(match, match.lastgroup, words, text)
        if key in values and values[key] != value:
            return StructureStatus.AMBIGUOUS, {}
        values[key] = value
        position = match.end()
    return StructureStatus.RECOGNIZED, values


SPLIT_SEASON_STAGES = frozenset({Stage.APERTURA, Stage.CLAUSURA})


def split_season_stage(competition_name: str | None) -> Stage | None:
    """The one split-season stage a competition name states, if it states exactly one."""
    words = set(_SEPARATORS.sub(" ", fold(competition_name or "")).split())
    stages = {stage for stage in SPLIT_SEASON_STAGES if words & set(_STAGE_LABELS[stage])}
    return stages.pop() if len(stages) == 1 else None


def normalize_round(raw: str | None) -> RoundStructure:
    """Recognize complete labels and retain ambiguous or unknown originals."""
    if raw is None or not raw.strip():
        return RoundStructure(raw, StructureStatus.MISSING)
    words = _round_words(raw)
    if not words or _SIGNED_NUMBER.search(raw):
        return RoundStructure(raw, StructureStatus.UNKNOWN)
    status, values = _tokens(words)
    round_number = int(values["round"]) if "round" in values else None
    if round_number == 0:
        return RoundStructure(raw, StructureStatus.UNKNOWN)
    return RoundStructure(
        raw,
        status,
        stage=Stage(values["stage"]) if "stage" in values else None,
        knockout_stage=Stage(values["knockout"]) if "knockout" in values else None,
        round_number=round_number,
        group=values.get("group"),
        zone=values.get("zone"),
        leg=int(values["leg"]) if "leg" in values else None,
        replay=True if "replay" in values else None,
    )


def _following_year(start: int, suffix: str | None) -> int | None:
    if suffix is None:
        return start
    end = start + 1
    expected = end % 100 if len(suffix) == 2 else end
    return end if int(suffix) == expected else None


def normalize_season(raw: str | None) -> SeasonStructure:
    """Describe calendar or adjacent-year terminology without selecting an edition."""
    if raw is None or not raw.strip():
        return SeasonStructure(raw, StructureStatus.MISSING)
    text = unicodedata.normalize("NFKC", raw).strip()
    text = " ".join(fold(text).split())
    text = re.sub(r" *([/\-‐‑‒–—−]) *", lambda match: "/" if match[1] == "/" else "-", text)
    match = _SEASON.fullmatch(text)
    if match is None:
        return SeasonStructure(raw, StructureStatus.UNKNOWN)
    start = int(match[1])
    end = _following_year(start, match[2])
    if end is None or not 1 <= start <= end <= 9999:
        return SeasonStructure(raw, StructureStatus.UNKNOWN)
    stage = _STAGES[match[3]] if match[3] else None
    return SeasonStructure(raw, StructureStatus.RECOGNIZED, (start, end), stage)
