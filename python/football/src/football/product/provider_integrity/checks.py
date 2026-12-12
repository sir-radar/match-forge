"""Rule-based integrity checks over one provider's records.

Each check compares a record's stored value (the database row), its raw value (the
retained upstream entry re-read with the current parser) and its independent values
(other providers' values for the same match, matched by oriented MatchForge teams
through accepted identity, never by names). Checks return findings; they never write.

Statuses follow policy v1: FULL and TRIAL runs only suspect. A VERIFICATION run
confirms a contradiction only with a value re-derived from retained raw bytes of a
provider the independence register lists as INDEPENDENT (or an accepted official
result) that no other independent value disputes, and confirms a structural
impossibility only from the flagged provider's own retained bytes.
"""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from football.product.provider_integrity.policies import Policy

FULL, VERIFICATION, TRIAL = "FULL", "VERIFICATION", "TRIAL"
SAME_FIXTURE, OTHER_FIXTURE, OFFICIAL = "SAME_FIXTURE", "OTHER_FIXTURE", "OFFICIAL"
RAW, DATABASE = "RAW", "DATABASE"
DUPLICATE_CHECKS = frozenset({"INTERNAL_DUPLICATE", "CROSS_PROVIDER_DUPLICATE"})
_MATCHDAY = re.compile(r"^Matchday (\d+)$")
_SPLIT_SEASON = re.compile(r"^(\d{4})[-_]\d{2,4}$")
_CALENDAR_SEASON = re.compile(r"^(\d{4})$")
_QUARANTINED = {"AMBIGUOUS_QUARANTINED", "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED"}


@dataclass(frozen=True, slots=True)
class IndependentValue:
    """Another provider's value for the same match (or a candidate, for date shifts)."""

    provider: str
    reference: str
    relation: str
    derivation: str
    kickoff_at: datetime
    precision: str
    home_goals: int | None = None
    away_goals: int | None = None
    reversed: bool = False
    basis: str | None = None

    @property
    def day(self) -> date:
        return self.kickoff_at.date()

    def score(self) -> tuple[int, int] | None:
        if self.home_goals is None or self.away_goals is None:
            return None
        return self.home_goals, self.away_goals

    def as_json(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "reference": self.reference,
            "relation": self.relation,
            "derivation": self.derivation,
            "kickoff_at": self.kickoff_at.isoformat(),
            "precision": self.precision,
            "score": list(self.score() or ()) or None,
            "reversed": self.reversed,
            "basis": self.basis,
        }


@dataclass(frozen=True, slots=True)
class RawEntry:
    """One upstream entry as published, with the current parser's reading."""

    index: int
    day: date
    time: str | None
    home: str
    away: str
    home_goals: int | None
    away_goals: int | None
    round: str | None
    score_keys: tuple[str, ...]
    parsed_kickoff: datetime | None
    parsed_precision: str | None
    # The provider match ID the current parser gives this entry.
    native_id: str = ""

    def matchday(self) -> int | None:
        found = _MATCHDAY.fullmatch((self.round or "").strip())
        return int(found.group(1)) if found else None

    def score(self) -> tuple[int, int] | None:
        if self.home_goals is None or self.away_goals is None:
            return None
        return self.home_goals, self.away_goals

    def as_json(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "date": self.day.isoformat(),
            "time": self.time,
            "home": self.home,
            "away": self.away,
            "score": list(self.score() or ()) or None,
            "round": self.round,
            "score_keys": list(self.score_keys),
            "parsed_kickoff": self.parsed_kickoff.isoformat() if self.parsed_kickoff else None,
            "parsed_precision": self.parsed_precision,
        }


@dataclass(slots=True)
class Record:
    """One population member: a current provider match mapping, or a raw TRIAL entry."""

    provider: str
    subject_kind: str
    subject_id: str
    native_id: str
    source_path: str
    fixture_id: UUID | None = None
    snapshot_id: UUID | None = None
    source_revision: str | None = None
    # The stored value is the provider's own history row; None when another provider
    # owns the fixture's history row (an aliased mapping) or nothing was stored.
    kickoff_at: datetime | None = None
    precision: str | None = None
    home_goals: int | None = None
    away_goals: int | None = None
    home_team: UUID | None = None
    away_team: UUID | None = None
    eligible: bool = False
    raw: RawEntry | None = None
    raw_status: str = "NOT_READ"
    recorded_parser: str | None = None
    independent: list[IndependentValue] = dataclasses.field(default_factory=list)
    shift_candidates: list[IndependentValue] = dataclasses.field(default_factory=list)
    resolution_status: str | None = None
    representative_fixture_id: UUID | None = None
    # The provider's own stored team IDs, before identity decisions.
    stored_teams: tuple[UUID | None, UUID | None] | None = None
    orphaned_team_sides: tuple[str, ...] = ()
    native_id_targets: int = 1
    pair_count_in_file: int = 1

    @property
    def season(self) -> str:
        return self.source_path.split("/", 1)[0]

    @property
    def scope(self) -> str:
        return self.source_path.rsplit("/", 1)[-1].removesuffix(".json")

    def stored_score(self) -> tuple[int, int] | None:
        if self.home_goals is None or self.away_goals is None:
            return None
        return self.home_goals, self.away_goals

    def value_day(self) -> date | None:
        if self.kickoff_at is not None:
            return self.kickoff_at.date()
        return self.raw.day if self.raw is not None else None

    def same_event(self, policy: Policy) -> list[IndependentValue]:
        day = self.value_day()
        if day is None:
            return []
        tolerance = policy.date_tolerance_days
        return [
            value
            for value in self.independent
            if not value.reversed and abs((value.day - day).days) <= tolerance
        ]


@dataclass(frozen=True, slots=True)
class Finding:
    check: str
    flags: tuple[str, ...]
    status: str
    reason: str
    field: str | None = None
    stored: Any = None
    raw: Any = None
    independent: tuple[IndependentValue, ...] = ()
    layer: str | None = None
    evidence: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def duplicate(self) -> bool:
        return self.check in DUPLICATE_CHECKS


@dataclass(frozen=True, slots=True)
class Context:
    policy: Policy
    mode: str
    watermark: datetime
    # The provider parser version that produced the raw readings; stored rows from
    # another version were never re-parsed.
    current_parser: str | None = None

    @property
    def verifying(self) -> bool:
        return self.mode == VERIFICATION


def season_span(season: str, margin_days: int) -> tuple[date, date] | None:
    """The span a season label allows, widened by the policy margin."""
    margin = timedelta(days=margin_days)
    if found := _SPLIT_SEASON.fullmatch(season):
        year = int(found.group(1))
        return date(year, 7, 1) - margin, date(year + 1, 8, 31) + margin
    if found := _CALENDAR_SEASON.fullmatch(season):
        year = int(found.group(1))
        return date(year, 1, 1) - margin, date(year, 12, 31) + margin
    return None


def _structural(ctx: Context, record: Record, still_true_in_raw: bool) -> tuple[str, str]:
    if ctx.verifying and record.raw is not None and still_true_in_raw:
        return "CONFIRMED", "Structural impossibility re-derived from the retained raw entry."
    if ctx.verifying:
        return "SUSPECTED", "The retained raw entry could not re-derive the structural signal."
    return "SUSPECTED", "Structural signal; a VERIFICATION run has not re-derived it yet."


def _confirming(ctx: Context, record: Record, values: Iterable[IndependentValue]) -> bool:
    return any(
        value.relation == OFFICIAL
        or (value.derivation == RAW and ctx.policy.independent(record.provider, value.provider))
        for value in values
    )


def _unconfirmed_reason(ctx: Context, values: Iterable[IndependentValue]) -> str:
    if not ctx.verifying:
        return "A VERIFICATION run has not re-derived this contradiction yet."
    if any(value.derivation == RAW for value in values):
        return "Only dependent or UNKNOWN-independence sources were re-derived from raw bytes."
    return "No contradicting value could be re-derived from retained raw bytes."


def score_contradiction(record: Record, ctx: Context) -> list[Finding]:
    """SCORE: the provider's final score against independent values for the same event."""
    stored = record.stored_score() or (record.raw.score() if record.raw else None)
    if stored is None:
        return []
    values = [value for value in record.same_event(ctx.policy) if value.score() is not None]
    contradicting = [value for value in values if value.score() != stored]
    if not contradicting:
        return []
    raw = record.raw.as_json() if record.raw else None
    layer = "UPSTREAM" if record.raw is None or record.raw.score() == stored else "PARSER"
    caveat = bool(record.raw and {"et", "p"} & set(record.raw.score_keys)) or any(
        value.basis in {"AWARDED", "EXTRA_TIME", "PENALTY_SHOOTOUT"} for value in contradicting
    )
    if caveat:
        return [
            Finding(
                "SCORE_CONTRADICTION",
                ("SCORE",),
                "REFUTED",
                "The result has an extra-time, penalty or awarded basis.",
                "score",
                list(stored),
                raw,
                tuple(values),
                layer,
            )
        ]
    independent_scores = {
        value.score()
        for value in values
        if ctx.policy.independent(record.provider, value.provider) or value.relation == OFFICIAL
    }
    if len(independent_scores) > 1 or len({value.score() for value in contradicting}) > 1:
        return [
            Finding(
                "SCORE_CONTRADICTION",
                ("SCORE",),
                "DISPUTED",
                "Independent values disagree with each other; no provider is blamed.",
                "score",
                list(stored),
                raw,
                tuple(values),
                layer,
            )
        ]
    if (
        ctx.verifying
        and _confirming(ctx, record, contradicting)
        and stored not in independent_scores
    ):
        status = "CONFIRMED"
        reason = "Contradicted by a re-derived independent value no independent value disputes."
    else:
        status, reason = "SUSPECTED", _unconfirmed_reason(ctx, contradicting)
    return [
        Finding(
            "SCORE_CONTRADICTION",
            ("SCORE",),
            status,
            reason,
            "score",
            list(stored),
            raw,
            tuple(values),
            layer,
        )
    ]


def raw_divergence(record: Record, ctx: Context) -> list[Finding]:
    """Stored value differs from the retained raw entry: an internal defect."""
    if record.raw is None or record.stored_score() is None or record.kickoff_at is None:
        return []
    findings: list[Finding] = []
    status = "CONFIRMED" if ctx.verifying else "SUSPECTED"
    reason = (
        "Re-derived from the provider's own retained bytes."
        if ctx.verifying
        else "Stored and retained raw values differ."
    )
    stale = record.recorded_parser is not None and record.recorded_parser != ctx.current_parser
    if record.raw.score() is not None and record.raw.score() != record.stored_score():
        findings.append(
            Finding(
                "RAW_DIVERGENCE",
                ("SCORE",),
                status,
                reason,
                "score",
                list(record.stored_score() or ()),
                record.raw.as_json(),
                layer="PARSER",
                evidence={"stale_parser": stale},
            )
        )
    parsed = record.raw.parsed_kickoff
    # A date-only reading says nothing about the time, so only another date diverges.
    same = parsed == record.kickoff_at or (
        parsed is not None
        and record.raw.parsed_precision == "DATE_ONLY"
        and parsed.date() == record.kickoff_at.date()
    )
    if parsed is not None and not same:
        offset = round((record.kickoff_at - parsed).total_seconds() / 60)
        findings.append(
            Finding(
                "RAW_DIVERGENCE",
                ("KICKOFF",),
                status,
                reason,
                "kickoff_at",
                record.kickoff_at.isoformat(),
                record.raw.as_json(),
                layer="PARSER" if stale else "NORMALIZATION",
                evidence={
                    "stored_minus_parsed_minutes": offset,
                    "recorded_parser": record.recorded_parser,
                    "stale_parser": stale,
                },
            )
        )
    return findings


def out_of_season(record: Record, ctx: Context) -> list[Finding]:
    """DATE: a kickoff outside its season's span."""
    day = record.value_day()
    span = season_span(record.season, ctx.policy.season_margin_days)
    if day is None or span is None or span[0] <= day <= span[1]:
        return []
    raw_outside = record.raw is not None and not span[0] <= record.raw.day <= span[1]
    status, reason = _structural(ctx, record, raw_outside)
    return [
        Finding(
            "OUT_OF_SEASON",
            ("DATE", "OUT_OF_SEASON"),
            status,
            reason,
            "kickoff_at",
            day.isoformat(),
            record.raw.as_json() if record.raw else None,
            layer="UPSTREAM" if raw_outside else "NORMALIZATION",
            evidence={"season_span": [span[0].isoformat(), span[1].isoformat()]},
        )
    ]


def round_order(records: list[Record], ctx: Context) -> dict[str, list[Finding]]:
    """DATE: a later matchday dated before the file's matchday 1 (the 2019-20 restart)."""
    findings: dict[str, list[Finding]] = defaultdict(list)
    by_file: dict[str, list[Record]] = defaultdict(list)
    for record in records:
        if record.raw is not None and record.raw.matchday() is not None:
            by_file[record.source_path].append(record)
    for members in by_file.values():
        first = [r.raw.day for r in members if r.raw is not None and r.raw.matchday() == 1]
        if not first:
            continue
        start = min(first)
        for record in members:
            assert record.raw is not None
            matchday = record.raw.matchday()
            if matchday is not None and matchday > 1 and record.raw.day < start:
                status, reason = _structural(ctx, record, True)
                findings[record.subject_id].append(
                    Finding(
                        "ROUND_ORDER",
                        ("DATE",),
                        status,
                        reason,
                        "kickoff_at",
                        record.raw.day.isoformat(),
                        record.raw.as_json(),
                        layer="UPSTREAM",
                        evidence={"matchday": matchday, "matchday_1_starts": start.isoformat()},
                    )
                )
    return findings


def kickoff_offset(record: Record, ctx: Context) -> list[Finding]:
    """KICKOFF: an EXACT kickoff off by the policy tolerance from the same event."""
    if record.kickoff_at is None or record.precision != "EXACT":
        return []
    tolerance = ctx.policy.kickoff_tolerance_minutes
    exact = [v for v in record.same_event(ctx.policy) if v.precision == "EXACT"]
    if not exact:
        return []
    offsets = {
        v.reference: round((record.kickoff_at - v.kickoff_at).total_seconds() / 60) for v in exact
    }
    off = [v for v in exact if abs(offsets[v.reference]) >= tolerance]
    if not off:
        return []
    agreeing_independent = [
        v
        for v in exact
        if abs(offsets[v.reference]) < tolerance
        and (ctx.policy.independent(record.provider, v.provider) or v.relation == OFFICIAL)
    ]
    if agreeing_independent:
        status, reason = "DISPUTED", "An independent kickoff agrees and another does not."
    elif ctx.verifying and _confirming(ctx, record, off):
        status = "CONFIRMED"
        reason = "Contradicted by a re-derived independent kickoff no independent value disputes."
    else:
        status, reason = "SUSPECTED", _unconfirmed_reason(ctx, off)
    return [
        Finding(
            "KICKOFF_OFFSET",
            ("KICKOFF",),
            status,
            reason,
            "kickoff_at",
            record.kickoff_at.isoformat(),
            record.raw.as_json() if record.raw else None,
            tuple(exact),
            layer="UPSTREAM",
            evidence={"offsets_minutes": offsets},
        )
    ]


def date_shift(record: Record, ctx: Context) -> list[Finding]:
    """DATE: no same-event value, but the pairing's one independent meeting is days away."""
    if record.same_event(ctx.policy) or record.pair_count_in_file != 1:
        return []
    by_provider: dict[str, list[IndependentValue]] = defaultdict(list)
    for value in record.shift_candidates:
        by_provider[value.provider].append(value)
    # One meeting per provider; its database row and raw re-read are the same meeting.
    unique = [
        min(values, key=lambda value: value.derivation != RAW)
        for values in by_provider.values()
        if len({value.day for value in values}) == 1 and len(values) <= 2
    ]
    if not unique:
        return []
    day = record.value_day()
    assert day is not None
    if ctx.verifying and _confirming(ctx, record, unique):
        status = "CONFIRMED"
        reason = "The pairing's only independent meeting, re-derived from raw, is on another date."
    else:
        status, reason = "SUSPECTED", _unconfirmed_reason(ctx, unique)
    return [
        Finding(
            "DATE_SHIFT",
            ("DATE",),
            status,
            reason,
            "kickoff_at",
            day.isoformat(),
            record.raw.as_json() if record.raw else None,
            tuple(unique),
            layer="UPSTREAM",
            evidence={"shift_days": sorted({(v.day - day).days for v in unique})},
        )
    ]


def finished_before_kickoff(record: Record, ctx: Context) -> list[Finding]:
    """STATUS: a final score for a match that had not kicked off at the watermark."""
    score = record.stored_score() or (record.raw.score() if record.raw else None)
    day = record.value_day()
    if score is None or day is None or day <= ctx.watermark.date():
        return []
    status, reason = _structural(
        ctx, record, record.raw is not None and record.raw.day > ctx.watermark.date()
    )
    return [
        Finding(
            "FINISHED_BEFORE_KICKOFF",
            ("STATUS",),
            status,
            reason,
            "status",
            {"score": list(score), "date": day.isoformat()},
            record.raw.as_json() if record.raw else None,
            layer="UPSTREAM",
        )
    ]


def internal_duplicates(records: list[Record], ctx: Context) -> dict[str, list[Finding]]:
    """DUPLICATE_INTERNAL: the provider holds the same match twice.

    Keys: the raw date and names within one country prefix, the date and oriented
    MatchForge teams, and one independent record matched by two provider records.
    """
    keys: dict[tuple[Any, ...], set[str]] = defaultdict(set)
    for record in records:
        prefix = record.scope.split(".", 1)[0]
        if record.raw is not None:
            keys[("raw", prefix, record.raw.day, record.raw.home, record.raw.away)].add(
                record.subject_id
            )
        day = record.value_day()
        if day is not None and record.home_team is not None and record.away_team is not None:
            keys[("team", day, record.home_team, record.away_team)].add(record.subject_id)
        for value in record.same_event(ctx.policy):
            if value.derivation == DATABASE and value.relation == OTHER_FIXTURE:
                keys[("twin", value.provider, value.reference)].add(record.subject_id)
    by_id = {record.subject_id: record for record in records}
    twins: dict[str, set[str]] = defaultdict(set)
    for members in keys.values():
        if len(members) > 1:
            for member in members:
                twins[member] |= members - {member}
    findings: dict[str, list[Finding]] = {}
    for subject, others in twins.items():
        record = by_id[subject]
        raw_twin = record.raw is not None and any(
            by_id[other].raw is not None
            and (by_id[other].raw.day, by_id[other].raw.home, by_id[other].raw.away)  # type: ignore[union-attr]
            == (record.raw.day, record.raw.home, record.raw.away)
            for other in others
        )
        status, reason = _structural(ctx, record, raw_twin)
        findings[subject] = [
            Finding(
                "INTERNAL_DUPLICATE",
                ("DUPLICATE_INTERNAL",),
                status,
                f"The provider holds this match more than once. {reason}",
                None,
                record.native_id,
                record.raw.as_json() if record.raw else None,
                layer="UPSTREAM",
                evidence={"twins": sorted(by_id[o].native_id for o in others)},
            )
        ]
    return findings


def cross_provider_duplicate(record: Record, ctx: Context) -> list[Finding]:
    """DUPLICATE_CROSS_PROVIDER: another canonical fixture holds the same real match."""
    twins = [v for v in record.same_event(ctx.policy) if v.relation == OTHER_FIXTURE]
    resolved = (
        record.resolution_status == "DUPLICATE_RESOLVED"
        and record.representative_fixture_id is not None
        and record.representative_fixture_id != record.fixture_id
    )
    if not twins and not resolved:
        return []
    return [
        Finding(
            "CROSS_PROVIDER_DUPLICATE",
            ("DUPLICATE_CROSS_PROVIDER",),
            "CONFIRMED" if resolved else "SUSPECTED",
            "Fixture identity resolution records this fixture as a duplicate."
            if resolved
            else "Another canonical fixture holds the same oriented teams and date.",
            None,
            str(record.fixture_id),
            None,
            tuple(twins),
            layer="IDENTITY",
            evidence={
                "representative_fixture_id": str(record.representative_fixture_id)
                if record.representative_fixture_id
                else None
            },
        )
    ]


def identity_quarantine(record: Record, ctx: Context) -> list[Finding]:
    """IDENTITY_MISMATCH: fixture identity resolution quarantined this fixture."""
    if record.resolution_status not in _QUARANTINED:
        return []
    return [
        Finding(
            "IDENTITY_QUARANTINE",
            ("IDENTITY_MISMATCH",),
            "SUSPECTED",
            f"Fixture identity resolution status {record.resolution_status}.",
            "fixture_identity",
            record.resolution_status,
            layer="IDENTITY",
        )
    ]


def orientation_reversed(record: Record, ctx: Context) -> list[Finding]:
    """IDENTITY_MISMATCH: independent records hold the pairing reversed on that date."""
    day = record.value_day()
    if day is None or record.same_event(ctx.policy):
        return []
    tolerance = ctx.policy.date_tolerance_days
    reversed_values = [
        v for v in record.independent if v.reversed and abs((v.day - day).days) <= tolerance
    ]
    if not reversed_values:
        return []
    return [
        Finding(
            "ORIENTATION_REVERSED",
            ("IDENTITY_MISMATCH",),
            "SUSPECTED",
            "Independent records hold this pairing with home and away reversed.",
            "orientation",
            "home/away",
            record.raw.as_json() if record.raw else None,
            tuple(reversed_values),
            layer="UPSTREAM",
        )
    ]


def team_identity(record: Record, ctx: Context) -> list[Finding]:
    """IDENTITY_MISMATCH: the stored team is no longer the target of any provider team mapping."""
    if not record.orphaned_team_sides:
        return []
    return [
        Finding(
            "TEAM_IDENTITY",
            ("IDENTITY_MISMATCH",),
            "SUSPECTED",
            "No current provider team mapping targets the stored team ID.",
            "team_id",
            list(record.orphaned_team_sides),
            layer="IDENTITY",
        )
    ]


def provider_id_unstable(record: Record, ctx: Context) -> list[Finding]:
    """PROVIDER_ID_UNSTABLE: the native ID has resolved to more than one fixture."""
    if record.native_id_targets <= 1:
        return []
    return [
        Finding(
            "PROVIDER_ID_UNSTABLE",
            ("PROVIDER_ID_UNSTABLE", "HISTORICAL_REVISION"),
            "SUSPECTED",
            "The provider match ID has mapped to more than one fixture.",
            "provider_match_id",
            record.native_id,
            layer="PARSER",
            evidence={"fixtures": record.native_id_targets},
        )
    ]


RECORD_CHECKS: tuple[Callable[[Record, Context], list[Finding]], ...] = (
    score_contradiction,
    raw_divergence,
    out_of_season,
    kickoff_offset,
    date_shift,
    finished_before_kickoff,
    cross_provider_duplicate,
    identity_quarantine,
    orientation_reversed,
    team_identity,
    provider_id_unstable,
)
GROUP_CHECKS: tuple[Callable[[list[Record], Context], dict[str, list[Finding]]], ...] = (
    round_order,
    internal_duplicates,
)
# The checks a raw TRIAL can run without product data.
TRIAL_RECORD_CHECKS = (out_of_season, finished_before_kickoff)


def run_checks(records: list[Record], ctx: Context) -> dict[str, list[Finding]]:
    per_record = TRIAL_RECORD_CHECKS if ctx.mode == TRIAL else RECORD_CHECKS
    findings: dict[str, list[Finding]] = defaultdict(list)
    for record in records:
        for check in per_record:
            findings[record.subject_id].extend(check(record, ctx))
    for group in GROUP_CHECKS:
        for subject, items in group(records, ctx).items():
            findings[subject].extend(items)
    return findings
