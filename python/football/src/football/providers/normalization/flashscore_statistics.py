"""Source-side statistics remain unresolved until independently bound to teams."""

from __future__ import annotations

import re
from typing import Any

from football.providers.native.flashscore import FlashscoreStatistic, feed_records
from football.providers.native.reader import native_record
from football.providers.normalization.common import ObservationCollector
from football.providers.normalization.measurements import (
    TEAM_METRICS,
    add_measurement,
    compact,
    emit_team_statistics,
    measurement,
)

_METRICS = {
    **TEAM_METRICS,
    "cornerkicks": "corners",
    "ballpossession": "possession",
    "expectedgoalsxg": "expected_goals",
    "xgontarget": "expected_goals_on_target",
    "xgontargetxgot": "expected_goals_on_target",
    "goalkeepersaves": "saves",
    "throwins": "throw_ins",
    "goalkicks": "goal_kicks",
    "hitthewoodwork": "woodwork",
    "tackles": "tackles",
}
_PERIODS = {"Match": "FULL_MATCH", "1st Half": "FIRST_HALF", "2nd Half": "SECOND_HALF"}


def statistics(output: ObservationCollector, payload: object) -> None:
    if not isinstance(payload, bytes):
        raise ValueError("Flashscore statistics requires original feed bytes")
    rows = feed_records(payload.decode("utf-8"), {*FlashscoreStatistic.__annotations__, "SE", "SF"})
    if not any("SE" in row for row in rows) or not any("SD" in row for row in rows):
        raise ValueError("Flashscore statistics feed has no period or named measurement")
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    blocked: dict[tuple[str, str], set[str]] = {}
    period: str | None = None
    if output.context.source_team_ids is None:
        output.finding(
            "TEAM_ID_UNRESOLVED",
            "feed:statistics",
            "Feed has home/away values without native team IDs; source sides remain unresolved",
            severity="WARNING",
        )
    for index, row in enumerate(rows):
        path = f"feed:statistics/{index}"
        with output.record(path):
            if "SE" in row:
                period = _PERIODS.get(row["SE"])
                if period is None:
                    output.finding(
                        "PERIOD_UNKNOWN",
                        path,
                        "Unmapped Flashscore statistics tab",
                        evidence={"source_value": row["SE"]},
                    )
            elif "SD" in row:
                if period is None:
                    raise ValueError("Statistic requires a mapped source period")
                _statistic(
                    output, native_record(FlashscoreStatistic, row), period, path, grouped, blocked
                )
    for (period, side), values in grouped.items():
        emit_team_statistics(
            output,
            "feed:statistics/" + side + "/" + period,
            output.context.source_team(side, "feed:statistics/" + side),
            period,
            values,
        )


def _statistic(
    output: ObservationCollector,
    row: FlashscoreStatistic,
    period: str,
    path: str,
    grouped: dict[tuple[str, str], dict[str, Any]],
    blocked: dict[tuple[str, str], set[str]],
) -> None:
    for side, raw in (("home", row.get("SH")), ("away", row.get("SI"))):
        key = (period, side)
        values = grouped.setdefault(key, {})
        denied = blocked.setdefault(key, set())
        field = path + "/" + side
        with output.record(field):
            for parsed in _measurements(output, row, raw, field):
                add_measurement(output, values, denied, parsed, field)


def _measurements(
    output: ObservationCollector, row: FlashscoreStatistic, raw: str | None, path: str
) -> list[tuple[str, int | float] | None]:
    if raw is None or "/" not in raw:
        metric = _METRICS.get(compact(row["SG"]))
        if raw and "%" in raw and metric in {"expected_goals", "expected_goals_on_target"}:
            raise ValueError("Expected goals require an amount")
        return [measurement(output, row["SG"], raw, path, _METRICS)]
    if output.context.provenance.provider == "soccerway":
        fields = _fraction_fields(row["SD"], compact(row["SG"]), raw)
        if fields is not None:
            return fields
    output.finding(
        "STATISTIC_VALUE_UNQUALIFIED",
        path,
        "Source fraction does not establish the named count definition",
        severity="WARNING",
        evidence={"source_key": row["SG"], "source_value": raw},
    )
    return []


def _fraction_fields(
    source_id: str, label: str, raw: str
) -> list[tuple[str, int | float] | None] | None:
    if (source_id, label) not in {("342", "passes"), ("433", "crosses"), ("475", "tackles")}:
        return None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)% \(([0-9]+)/([0-9]+)\)", raw)
    if match is None:
        raise ValueError("Malformed source count fraction")
    rate, successful, attempted = float(match[1]), int(match[2]), int(match[3])
    if rate > 100 or successful > attempted:
        raise ValueError("Source count fraction is outside its bounds")
    if source_id == "433":
        return [("accurate_crosses", successful)]
    if source_id == "475":
        return [("tackles", attempted)]
    # Older Soccerway seasons supply the pass total with a placeholder 0% (0/N).
    values: list[tuple[str, int | float] | None] = [("passes", attempted)]
    if successful > 0 or attempted == 0:
        values.append(("accurate_passes", successful))
    return values
