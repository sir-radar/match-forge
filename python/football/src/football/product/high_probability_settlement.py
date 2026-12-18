"""Authoritative high-probability market prediction settlement service."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from typing import Any, TypeGuard
from uuid import UUID

from psycopg import Connection, Error
from psycopg.rows import dict_row

from football.markets.settlement import MatchSettlementData, SettlementOutcome, settle_market

LOGGER = logging.getLogger(__name__)

DEFAULT_GLOBAL_THRESHOLD_PCT = 80.0
THRESHOLD_EPSILON = 1e-12
SETTLEMENT_BATCH_LIMIT = 256
VOID_FIXTURE_STATUSES = frozenset({"CANCELLED", "ABANDONED", "AWARDED"})
SETTLEABLE_FIXTURE_STATUSES = frozenset({"FINISHED", "CANCELLED", "ABANDONED", "AWARDED"})

_TOTAL_GOAL_LINES: tuple[tuple[float, str, str, str], ...] = (
    (1.5, "1.5", "1_5", "TOTAL_GOALS_1_5"),
    (2.5, "2.5", "2_5", "TOTAL_GOALS_2_5"),
    (3.5, "3.5", "3_5", "TOTAL_GOALS_3_5"),
    (4.5, "4.5", "4_5", "TOTAL_GOALS_4_5"),
    (5.5, "5.5", "5_5", "TOTAL_GOALS_5_5"),
)


@dataclass(frozen=True, slots=True)
class QualifyingPrediction:
    """One eligible model prediction that meets its configured market threshold."""

    forecast_id: UUID
    model_id: str
    model_version: str
    market_id: str
    selection_key: str
    probability: float


@dataclass(frozen=True, slots=True)
class FixtureSettlementResult:
    """Outcome summary for settling one canonical fixture."""

    fixture_id: UUID
    label: str
    status: str
    score_basis: str
    won_count: int
    lost_count: int
    void_count: int
    pending_count: int
    changed: bool
    blockers: tuple[str, ...] = ()


def _valid_probability(value: Any) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and 0.0 <= float(value) <= 1.0
    )


def _find_total_goal_line_by_float(line: float) -> tuple[float, str, str, str] | None:
    for spec in _TOTAL_GOAL_LINES:
        if abs(line - spec[0]) < 1e-6:
            return spec
    return None


def _find_total_goal_line_by_market_id(market_id: str) -> tuple[float, str, str, str] | None:
    for spec in _TOTAL_GOAL_LINES:
        if spec[3] == market_id:
            return spec
    return None


def _parse_total_goal_line_param(
    params: dict[str, Any] | None,
) -> tuple[float, str, str, str] | None:
    if not params or "line" not in params or params["line"] is None:
        return None
    raw = params["line"]
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return _find_total_goal_line_by_float(float(raw))
    if isinstance(raw, str):
        trimmed = raw.strip()
        for spec in _TOTAL_GOAL_LINES:
            if trimmed in (spec[1], spec[2]):
                return spec
    return None


def _parse_total_goal_selection_key(raw_key: str) -> tuple[str, str]:
    upper = raw_key.strip().upper()
    if upper.startswith("TOTAL_"):
        upper = upper[len("TOTAL_") :]
    if upper == "OVER":
        return "OVER", ""
    if upper == "UNDER":
        return "UNDER", ""
    if upper.startswith("OVER_"):
        return "OVER", upper[len("OVER_") :]
    if upper.startswith("UNDER_"):
        return "UNDER", upper[len("UNDER_") :]
    return "", ""


def _resolve_total_goals_candidate(
    market: dict[str, Any],
    sel: dict[str, Any],
) -> tuple[str, str] | None:
    side, key_suffix = _parse_total_goal_selection_key(str(sel.get("key") or ""))
    if not side:
        return None
    market_id = str(market.get("market_id") or "")
    spec: tuple[float, str, str, str] | None = None
    if market_id == "TOTAL_GOALS":
        spec = _parse_total_goal_line_param(market.get("parameters"))
        if spec is None and key_suffix:
            for candidate in _TOTAL_GOAL_LINES:
                if candidate[2] == key_suffix:
                    spec = candidate
                    break
    else:
        spec = _find_total_goal_line_by_market_id(market_id)
    if spec is None:
        return None
    return spec[3], side


def _format_line_suffix(line: float) -> str:
    text = f"{line:g}"
    return text.replace(".", "_")


def _param_float(params: dict[str, Any] | None, key: str) -> float | None:
    if not params or key not in params or params[key] is None:
        return None
    raw = params[key]
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, str):
        try:
            return float(raw.strip())
        except ValueError:
            return None
    return None


def _disambiguate_selection_key(market: dict[str, Any], sel: dict[str, Any]) -> str:
    market_id = str(market.get("market_id") or "")
    sel_key = str(sel.get("key") or "").strip()
    params = market.get("parameters") or {}
    team = str(params.get("team") or "").strip().upper()

    if market_id in {"TEAM_TO_SCORE", "CLEAN_SHEET", "WIN_TO_NIL"} and team:
        return f"{team}_{sel_key.upper()}"
    if market_id == "TEAM_GOALS" and team:
        line = _param_float(params, "line")
        if line is not None:
            return f"{team}_{sel_key.upper()}_{_format_line_suffix(line)}"
    if market_id in {"TEAM_EXACT_GOALS", "TEAM_GOAL_RANGE"} and team:
        return f"{team}_{sel_key.upper()}"
    if market_id in {"ASIAN_GOAL_HANDICAP", "EUROPEAN_GOAL_HANDICAP"}:
        hcap = _param_float(params, "home_handicap")
        if hcap is not None:
            return f"{sel_key.upper()}_{hcap:g}"
    if market_id in {"RESULT_GOALS", "DOUBLE_CHANCE_GOALS", "GOALS_BTTS"}:
        line = _param_float(params, "goal_line")
        if line is not None:
            return f"{sel_key.upper()}_{_format_line_suffix(line)}"
    return sel_key


def _extract_scalar_total_goals(
    probs: dict[str, Any],
    enabled_markets: set[str],
) -> list[tuple[str, str, float]]:
    out: list[tuple[str, str, float]] = []
    for _, _, key_suffix, market_id in _TOTAL_GOAL_LINES:
        if market_id not in enabled_markets:
            continue
        over_val = probs.get(f"total_over_{key_suffix}")
        under_val = probs.get(f"total_under_{key_suffix}")
        if _valid_probability(over_val):
            out.append((market_id, "OVER", float(over_val)))
            if not _valid_probability(under_val) and _valid_probability(1.0 - float(over_val)):
                out.append((market_id, "UNDER", 1.0 - float(over_val)))
        if _valid_probability(under_val):
            out.append((market_id, "UNDER", float(under_val)))
            if not _valid_probability(over_val) and _valid_probability(1.0 - float(under_val)):
                out.append((market_id, "OVER", 1.0 - float(under_val)))
    return out


def _extract_scalar_candidates(
    probs: dict[str, Any],
    enabled_markets: set[str],
) -> list[tuple[str, str, float]]:
    out: list[tuple[str, str, float]] = []
    mappings = (
        ("home", "RESULT_1X2", "HOME"),
        ("draw", "RESULT_1X2", "DRAW"),
        ("away", "RESULT_1X2", "AWAY"),
        ("btts_yes", "BTTS", "YES"),
        ("home_clean_sheet", "CLEAN_SHEET", "HOME"),
        ("away_clean_sheet", "CLEAN_SHEET", "AWAY"),
    )
    for prob_key, market_id, sel_key in mappings:
        val = probs.get(prob_key)
        if market_id in enabled_markets and _valid_probability(val):
            out.append((market_id, sel_key, float(val)))
    btts_yes = probs.get("btts_yes")
    if "BTTS" in enabled_markets and _valid_probability(btts_yes):
        btts_no = 1.0 - float(btts_yes)
        if _valid_probability(btts_no):
            out.append(("BTTS", "NO", btts_no))
    home, draw, away = probs.get("home"), probs.get("draw"), probs.get("away")
    if (
        "DOUBLE_CHANCE" in enabled_markets
        and _valid_probability(home)
        and _valid_probability(draw)
        and _valid_probability(away)
    ):
        for sel_key, prob in (
            ("HOME_OR_DRAW", float(home) + float(draw)),
            ("AWAY_OR_DRAW", float(away) + float(draw)),
            ("HOME_OR_AWAY", float(home) + float(away)),
        ):
            if _valid_probability(prob):
                out.append(("DOUBLE_CHANCE", sel_key, prob))
    out.extend(_extract_scalar_total_goals(probs, enabled_markets))
    return out


def _extract_interpretation_candidates(
    markets: list[dict[str, Any]],
    enabled_markets: set[str],
) -> list[tuple[str, str, float]]:
    out: list[tuple[str, str, float]] = []
    for market in markets:
        market_id = str(market.get("market_id") or "")
        selections = market.get("selections") or []
        is_total = market_id == "TOTAL_GOALS" or market_id.startswith("TOTAL_GOALS_")
        if not is_total and market_id not in enabled_markets:
            continue
        for sel in selections:
            if not sel.get("exact") or not _valid_probability(sel.get("probability")):
                continue
            if is_total:
                resolved = _resolve_total_goals_candidate(market, sel)
                if resolved is None or resolved[0] not in enabled_markets:
                    continue
                out.append((resolved[0], resolved[1], float(sel["probability"])))
            else:
                out.append(
                    (market_id, _disambiguate_selection_key(market, sel), float(sel["probability"]))
                )
    return out


def _extract_candidates(
    interpretation: dict[str, Any] | None,
    probabilities: dict[str, Any] | None,
    enabled_markets: set[str],
) -> list[tuple[str, str, float]]:
    markets = interpretation.get("markets") if interpretation else None
    if isinstance(markets, list) and markets:
        return _extract_interpretation_candidates(markets, enabled_markets)
    if probabilities:
        return _extract_scalar_candidates(probabilities, enabled_markets)
    return []


def _load_policy_and_catalogue(
    connection: Connection[Any],
) -> tuple[float, int, dict[str, float], set[str]]:
    with connection.cursor(row_factory=dict_row) as cursor:
        global_row = cursor.execute(
            """
            SELECT default_threshold_pct::double precision AS default_pct, version
            FROM football.market_threshold_global_settings
            WHERE singleton = true
            """
        ).fetchone()
        global_pct = (
            float(global_row["default_pct"]) if global_row else DEFAULT_GLOBAL_THRESHOLD_PCT
        )
        policy_version = int(global_row["version"]) if global_row else 1

        overrides = {
            row["market_id"]: float(row["threshold_pct"])
            for row in cursor.execute(
                "SELECT market_id, threshold_pct::double precision AS threshold_pct "
                "FROM football.market_threshold_overrides"
            ).fetchall()
        }
        enabled_markets = {
            row["market_id"]
            for row in cursor.execute(
                """
                SELECT market_id
                FROM football.market_catalogue
                WHERE NOT deprecated
                  AND prediction_enabled
                  AND support_status = 'PREDICTION_ENABLED'
                """
            ).fetchall()
        }
    return global_pct, policy_version, overrides, enabled_markets


def _load_qualifying_predictions(
    connection: Connection[Any],
    fixture_id: UUID,
    global_pct: float,
    overrides: dict[str, float],
    enabled_markets: set[str],
) -> list[QualifyingPrediction]:
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT DISTINCT ON (f.fixture_id, f.model_label, f.model_algorithm_version)
                   f.forecast_id,
                   f.model_label AS model_id,
                   f.model_algorithm_version AS model_version,
                   f.probabilities,
                   report.record_bytes AS interpretation
            FROM football.product_prematch_forecasts f
            JOIN football.product_fixtures pf ON pf.fixture_id = f.fixture_id
            LEFT JOIN LATERAL (
                SELECT r.record_bytes
                FROM football.product_read_reports r
                WHERE r.report_kind = 'INTERPRETATION'
                  AND r.scope_id = f.forecast_id
                  AND r.horizon = 'LATEST'
                ORDER BY r.registered_at DESC, r.input_sha256
                LIMIT 1
            ) report ON true
            WHERE f.fixture_id = %s
              AND NOT EXISTS (
                  SELECT 1 FROM football.product_forecasts s
                  WHERE s.supersedes_forecast_id = f.forecast_id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM football.runtime_model_registrations reg
                  WHERE reg.artifact_sha256 = f.model_artifact_sha256
                    AND reg.lifecycle_state IN ('RESEARCH', 'CHALLENGER', 'RETIRED')
              )
              AND (
                  NOT EXISTS (
                      SELECT 1 FROM football.runtime_model_registrations
                      WHERE lifecycle_state = 'CHAMPION'
                  )
                  OR EXISTS (
                      SELECT 1 FROM football.runtime_model_registrations champ
                      WHERE champ.artifact_sha256 = f.model_artifact_sha256
                        AND champ.lifecycle_state = 'CHAMPION'
                  )
              )
            ORDER BY f.fixture_id, f.model_label, f.model_algorithm_version,
                     f.created_at DESC, f.forecast_id DESC
            """,
            (fixture_id,),
        ).fetchall()

    seen: set[tuple[str, str, str, str]] = set()
    qualifying: list[QualifyingPrediction] = []
    for row in rows:
        interp = row["interpretation"]
        if isinstance(interp, (bytes, bytearray, memoryview)):
            interp = json.loads(bytes(interp).decode("utf-8"))
        probs = row["probabilities"]
        if isinstance(probs, (bytes, bytearray, memoryview)):
            probs = json.loads(bytes(probs).decode("utf-8"))
        for market_id, sel_key, prob in _extract_candidates(interp, probs, enabled_markets):
            dedup_key = (row["model_id"], row["model_version"], market_id, sel_key)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            threshold_pct = overrides.get(market_id, global_pct)
            if (prob * 100.0) + THRESHOLD_EPSILON < threshold_pct:
                continue
            qualifying.append(
                QualifyingPrediction(
                    forecast_id=row["forecast_id"],
                    model_id=row["model_id"],
                    model_version=row["model_version"],
                    market_id=market_id,
                    selection_key=sel_key,
                    probability=prob,
                )
            )
    return qualifying


def _load_fixture_settlement_context(
    connection: Connection[Any],
    fixture_id: UUID,
) -> dict[str, Any] | None:
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT pf.fixture_id,
                   ht.name || ' vs ' || at.name AS label,
                   pf.status AS fixture_status,
                   pf.identity_status,
                   pf.home_score,
                   pf.away_score,
                   pf.result_score_basis AS canonical_score_basis,
                   (recovery.provider_code IS NOT NULL) AS observed_regulation,
                   (history.source_provider_code IS NOT NULL) AS has_history_regulation,
                   ht_obs.ht_home_score,
                   ht_obs.ht_away_score,
                   (
                       official.source_snapshot_id IS NULL
                       AND (
                           EXISTS (
                               SELECT 1 FROM football.product_source_result_conflicts c
                               WHERE c.canonical_match_id = pf.fixture_id
                           )
                           OR EXISTS (
                               SELECT 1 FROM football.product_result_disputes d
                               WHERE d.fixture_id = pf.fixture_id
                           )
                       )
                   ) AS result_conflict,
                   EXISTS (
                       SELECT 1 FROM football.fixture_identity_resolutions r
                       WHERE r.active
                         AND r.member_fixture_id = pf.fixture_id
                         AND (
                             r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                             OR r.representative_fixture_id <> pf.fixture_id
                         )
                   ) AS identity_conflict
            FROM football.product_fixtures pf
            JOIN football.product_teams ht ON ht.team_id = pf.home_team_id
            JOIN football.product_teams at ON at.team_id = pf.away_team_id
            LEFT JOIN LATERAL football.official_result_in_force(pf.fixture_id) official
                ON pf.status = 'FINISHED'
               AND (official.home_score, official.away_score) = (pf.home_score, pf.away_score)
            LEFT JOIN LATERAL (
                SELECT o.provider_code
                FROM football.product_provider_fixture_observations o
                JOIN football.source_snapshots snap ON snap.id = o.source_snapshot_id
                WHERE o.canonical_fixture_id = pf.fixture_id
                  AND o.canonical_status = 'FINISHED'
                  AND o.result_score_basis = 'REGULATION_90'
                  AND o.home_score = pf.home_score
                  AND o.away_score = pf.away_score
                  AND snap.status = 'validated'
                ORDER BY o.observed_at DESC, o.observation_id DESC
                LIMIT 1
            ) recovery ON pf.status = 'FINISHED' AND pf.result_score_basis = 'UNKNOWN'
            LEFT JOIN LATERAL (
                SELECT h.source_provider_code
                FROM football.product_team_match_history h
                JOIN football.source_snapshots snap ON snap.id = h.source_snapshot_id
                WHERE h.fixture_id = pf.fixture_id
                  AND h.home_goals = pf.home_score
                  AND h.away_goals = pf.away_score
                  AND snap.status = 'validated'
                LIMIT 1
            ) history ON pf.status = 'FINISHED' AND pf.result_score_basis = 'UNKNOWN'
            LEFT JOIN LATERAL (
                SELECT o.home_score AS ht_home_score, o.away_score AS ht_away_score
                FROM football.product_provider_fixture_observations o
                JOIN football.source_snapshots snap ON snap.id = o.source_snapshot_id
                WHERE o.canonical_fixture_id = pf.fixture_id
                  AND o.canonical_status = 'HALF_TIME'
                  AND o.home_score IS NOT NULL
                  AND o.away_score IS NOT NULL
                  AND snap.status = 'validated'
                ORDER BY coalesce(o.source_updated_at, o.observed_at) DESC, o.observation_id DESC
                LIMIT 1
            ) ht_obs ON pf.status = 'FINISHED'
            WHERE pf.fixture_id = %s
            """,
            (fixture_id,),
        ).fetchone()
    if row is None:
        return None
    score_basis = row["canonical_score_basis"]
    if score_basis == "UNKNOWN" and (row["observed_regulation"] or row["has_history_regulation"]):
        score_basis = "REGULATION_90"
    row["score_basis"] = score_basis
    return row


def _evaluate_prediction(ctx: dict[str, Any], pred: QualifyingPrediction) -> SettlementOutcome:
    if ctx["identity_conflict"]:
        return SettlementOutcome("PENDING", "PENDING_RESULT", "IDENTITY_CONFLICT")
    if ctx["identity_status"] != "VERIFIED":
        return SettlementOutcome("PENDING", "PENDING_RESULT", "FIXTURE_IDENTITY")
    if ctx["result_conflict"] and ctx["fixture_status"] == "FINISHED":
        return SettlementOutcome("PENDING", "PENDING_RESULT", "RESULT_CONFLICT")
    data = MatchSettlementData(
        fixture_status=ctx["fixture_status"],
        score_basis=ctx["score_basis"],
        home_goals=ctx["home_score"],
        away_goals=ctx["away_score"],
        ht_home_goals=ctx.get("ht_home_score"),
        ht_away_goals=ctx.get("ht_away_score"),
    )
    return settle_market(pred.market_id, pred.selection_key, data)


def _stage_fixture_settlement_event(connection: Connection[Any], fixture_id: UUID) -> None:
    row = connection.execute(
        """
        SELECT football.product_event_day_scope(kickoff_at) AS scope
        FROM football.product_fixtures
        WHERE fixture_id = %s
        """,
        (fixture_id,),
    ).fetchone()
    if row is None:
        return
    payload = [
        {
            "scope": row[0],
            "entity_type": "fixture",
            "entity_id": str(fixture_id),
            "changes": ["high_probability_settlement"],
            "invalidates": ["fixture", "high_probability_markets"],
        }
    ]
    connection.execute("SELECT football.stage_product_events(%s::jsonb)", (json.dumps(payload),))


def _upsert_settlement_row(
    cursor: Any,
    fixture_id: UUID,
    pred: QualifyingPrediction,
    outcome: SettlementOutcome,
    ctx: dict[str, Any],
    policy_version: int,
) -> None:
    cursor.execute(
        """
        INSERT INTO football.high_probability_prediction_settlements (
            fixture_id, forecast_id, model_id, model_version, market_id, selection_key,
            outcome, outcome_detail, blocker, fixture_status, score_basis,
            home_score, away_score, policy_version, settled_at, updated_at
        ) VALUES (
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, clock_timestamp(), clock_timestamp()
        )
        ON CONFLICT (
            fixture_id, forecast_id, model_id, model_version, market_id, selection_key
        )
        DO UPDATE SET
            outcome = EXCLUDED.outcome,
            outcome_detail = EXCLUDED.outcome_detail,
            blocker = EXCLUDED.blocker,
            fixture_status = EXCLUDED.fixture_status,
            score_basis = EXCLUDED.score_basis,
            home_score = EXCLUDED.home_score,
            away_score = EXCLUDED.away_score,
            policy_version = EXCLUDED.policy_version,
            updated_at = clock_timestamp()
        """,
        (
            fixture_id,
            pred.forecast_id,
            pred.model_id,
            pred.model_version,
            pred.market_id,
            pred.selection_key,
            outcome.state,
            outcome.detail,
            outcome.blocker,
            ctx["fixture_status"],
            ctx["score_basis"],
            ctx["home_score"],
            ctx["away_score"],
            policy_version,
        ),
    )


def settle_fixture_high_probability_predictions(
    connection: Connection[Any],
    fixture_id: UUID,
    *,
    policy_cache: tuple[float, int, dict[str, float], set[str]] | None = None,
) -> FixtureSettlementResult:
    """Evaluate and idempotently persist high-probability settlements for one fixture."""
    ctx = _load_fixture_settlement_context(connection, fixture_id)
    if ctx is None:
        return FixtureSettlementResult(
            fixture_id, str(fixture_id), "UNKNOWN", "UNKNOWN", 0, 0, 0, 0, False, ()
        )

    global_pct, policy_version, overrides, enabled_markets = (
        policy_cache if policy_cache is not None else _load_policy_and_catalogue(connection)
    )
    qualifying = _load_qualifying_predictions(
        connection, fixture_id, global_pct, overrides, enabled_markets
    )

    with connection.cursor(row_factory=dict_row) as cursor:
        existing_rows = {
            (
                r["forecast_id"],
                r["model_id"],
                r["model_version"],
                r["market_id"],
                r["selection_key"],
            ): (
                r["outcome"],
                r["outcome_detail"],
                r["blocker"],
                r["fixture_status"],
                r["score_basis"],
                r["home_score"],
                r["away_score"],
                r["policy_version"],
            )
            for r in cursor.execute(
                """
                SELECT forecast_id, model_id, model_version, market_id, selection_key,
                       outcome, outcome_detail, blocker, fixture_status, score_basis,
                       home_score, away_score, policy_version
                FROM football.high_probability_prediction_settlements
                WHERE fixture_id = %s
                """,
                (fixture_id,),
            ).fetchall()
        }

        desired_keys: set[tuple[UUID, str, str, str, str]] = set()
        counts = {"WON": 0, "LOST": 0, "VOID": 0, "PENDING": 0}
        blockers: list[str] = []
        changed = False

        for pred in qualifying:
            key = (
                pred.forecast_id,
                pred.model_id,
                pred.model_version,
                pred.market_id,
                pred.selection_key,
            )
            desired_keys.add(key)
            outcome = _evaluate_prediction(ctx, pred)
            counts[outcome.state] = counts.get(outcome.state, 0) + 1
            if outcome.state == "PENDING" and outcome.blocker and outcome.blocker not in blockers:
                blockers.append(outcome.blocker)

            new_tuple = (
                outcome.state,
                outcome.detail,
                outcome.blocker,
                ctx["fixture_status"],
                ctx["score_basis"],
                ctx["home_score"],
                ctx["away_score"],
                policy_version,
            )
            if existing_rows.get(key) != new_tuple:
                changed = True
                _upsert_settlement_row(cursor, fixture_id, pred, outcome, ctx, policy_version)

        stale_keys = [k for k in existing_rows if k not in desired_keys]
        for forecast_id, model_id, model_version, market_id, selection_key in stale_keys:
            changed = True
            cursor.execute(
                """
                DELETE FROM football.high_probability_prediction_settlements
                WHERE fixture_id = %s
                  AND forecast_id = %s
                  AND model_id = %s
                  AND model_version = %s
                  AND market_id = %s
                  AND selection_key = %s
                """,
                (fixture_id, forecast_id, model_id, model_version, market_id, selection_key),
            )

        if changed:
            _refresh_fixture_summary(cursor, fixture_id)

    if changed:
        _stage_fixture_settlement_event(connection, fixture_id)

    return FixtureSettlementResult(
        fixture_id=fixture_id,
        label=ctx["label"],
        status=ctx["fixture_status"],
        score_basis=ctx["score_basis"],
        won_count=counts["WON"],
        lost_count=counts["LOST"],
        void_count=counts["VOID"],
        pending_count=counts["PENDING"],
        changed=changed,
        blockers=tuple(blockers),
    )


def enqueue_eligible_high_probability_fixtures(
    connection: Connection[Any],
    *,
    matchday: str | None = None,
    timezone_name: str = "Africa/Lagos",
) -> int:
    """Enqueue eligible finished/voided fixtures missing or having pending HP settlements."""
    with connection.cursor() as cursor:
        rows = cursor.execute(
            """
            SELECT football.enqueue_high_probability_settlement(pf.fixture_id)
            FROM football.product_fixtures pf
            WHERE pf.identity_status = 'VERIFIED'
              AND pf.status = ANY(%s)
              AND EXISTS (
                  SELECT 1 FROM football.product_prematch_forecasts f
                  WHERE f.fixture_id = pf.fixture_id
              )
              AND (
                  %s::date IS NULL
                  OR timezone(%s, pf.kickoff_at)::date = %s::date
              )
              AND (
                  NOT EXISTS (
                      SELECT 1 FROM football.high_probability_prediction_settlements s
                      WHERE s.fixture_id = pf.fixture_id
                  )
                  OR EXISTS (
                      SELECT 1 FROM football.high_probability_prediction_settlements s
                      WHERE s.fixture_id = pf.fixture_id
                        AND s.outcome = 'PENDING'
                  )
              )
            ORDER BY pf.kickoff_at DESC, pf.fixture_id
            """,
            (list(SETTLEABLE_FIXTURE_STATUSES), matchday, timezone_name, matchday),
        ).fetchall()
    return len(rows)


def settle_pending_high_probability_predictions(
    connection: Connection[Any],
    *,
    pending_only: bool = True,
    matchday: str | None = None,
    timezone_name: str = "Africa/Lagos",
    limit: int = SETTLEMENT_BATCH_LIMIT,
) -> dict[str, Any]:
    """Process queued high-probability fixture settlements safely and idempotently."""
    enqueued = 0
    if not pending_only:
        with connection.transaction():
            enqueued = enqueue_eligible_high_probability_fixtures(
                connection, matchday=matchday, timezone_name=timezone_name
            )

    policy_cache = _load_policy_and_catalogue(connection)
    with connection.cursor(row_factory=dict_row) as cursor:
        work_rows = cursor.execute(
            """
            SELECT w.fixture_id, w.generation, w.attempt_count
            FROM football.high_probability_settlement_work w
            JOIN football.product_fixtures pf ON pf.fixture_id = w.fixture_id
            WHERE w.generation > w.completed_generation
              AND w.retry_at <= statement_timestamp()
              AND (
                  %s::date IS NULL
                  OR timezone(%s, pf.kickoff_at)::date = %s::date
              )
            ORDER BY w.requested_at ASC, w.fixture_id ASC
            LIMIT %s
            FOR UPDATE OF w SKIP LOCKED
            """,
            (matchday, timezone_name, matchday, limit),
        ).fetchall()

    summary: dict[str, Any] = {
        "enqueued": enqueued,
        "fixtures_scanned": len(work_rows),
        "fixtures_settled": 0,
        "fixtures_pending": 0,
        "fixtures_failed": 0,
        "predictions_settled": 0,
        "predictions_won": 0,
        "predictions_lost": 0,
        "predictions_void": 0,
        "predictions_pending": 0,
        "failed_fixtures": [],
    }

    for work in work_rows:
        fixture_id: UUID = work["fixture_id"]
        generation: int = int(work["generation"])
        attempt_count: int = int(work["attempt_count"])
        try:
            with connection.transaction():
                result = settle_fixture_high_probability_predictions(
                    connection, fixture_id, policy_cache=policy_cache
                )
                connection.execute(
                    """
                    UPDATE football.high_probability_settlement_work
                    SET completed_generation = GREATEST(completed_generation, %s),
                        completed_at = clock_timestamp(),
                        retry_at = '-infinity'::timestamptz,
                        attempt_count = 0,
                        last_error = NULL
                    WHERE fixture_id = %s
                    """,
                    (generation, fixture_id),
                )
            settled_preds = result.won_count + result.lost_count + result.void_count
            summary["predictions_won"] += result.won_count
            summary["predictions_lost"] += result.lost_count
            summary["predictions_void"] += result.void_count
            summary["predictions_pending"] += result.pending_count
            summary["predictions_settled"] += settled_preds
            if result.pending_count > 0 and settled_preds == 0:
                summary["fixtures_pending"] += 1
                summary["failed_fixtures"].append(
                    {
                        "fixture_id": str(fixture_id),
                        "label": result.label,
                        "reason": ", ".join(result.blockers) or "PENDING_RESULT",
                    }
                )
            elif settled_preds > 0 or result.pending_count == 0:
                summary["fixtures_settled"] += 1
        except (Error, ValueError, KeyError, json.JSONDecodeError) as exc:
            LOGGER.warning("high-probability settlement failed for %s: %s", fixture_id, exc)
            backoff_seconds = min(300, 15 * (2 ** min(attempt_count, 5)))
            with connection.transaction():
                connection.execute(
                    """
                    UPDATE football.high_probability_settlement_work
                    SET attempt_count = attempt_count + 1,
                        retry_at = clock_timestamp() + make_interval(secs => %s),
                        last_error = %s
                    WHERE fixture_id = %s
                    """,
                    (backoff_seconds, str(exc)[:500], fixture_id),
                )
            summary["fixtures_failed"] += 1
            summary["failed_fixtures"].append(
                {"fixture_id": str(fixture_id), "label": str(fixture_id), "reason": str(exc)[:200]}
            )

    return summary


def _refresh_fixture_summary(cursor: Any, fixture_id: UUID) -> None:
    """Recompute and upsert the single-fixture HP summary row atomically.

    Deduplicates across multiple forecasts/revisions for the same
    ``(fixture_id, market_id, selection_key)``, excludes VOID/PENDING rows from
    the fixture score denominator, and deletes the summary row if no settlement
    rows remain.
    """
    row = cursor.execute(
        """
        WITH dedup AS (
            SELECT DISTINCT ON (hp.fixture_id, hp.market_id, hp.selection_key)
                hp.fixture_id,
                hp.market_id,
                hp.outcome,
                hp.outcome_detail,
                hp.policy_version,
                hp.settled_at,
                hp.updated_at
            FROM football.high_probability_prediction_settlements hp
            WHERE hp.fixture_id = %s
            ORDER BY hp.fixture_id, hp.market_id, hp.selection_key,
                     hp.updated_at DESC, hp.settled_at DESC, hp.forecast_id DESC
        ),
        by_market AS (
            SELECT
                d.fixture_id,
                d.market_id,
                COUNT(*) FILTER (WHERE d.outcome = 'WON')::int AS won_count,
                COUNT(*) FILTER (WHERE d.outcome = 'LOST')::int AS lost_count,
                COUNT(*) FILTER (WHERE d.outcome = 'VOID')::int AS void_count,
                COUNT(*) FILTER (WHERE d.outcome = 'PENDING')::int AS pending_count,
                COUNT(*) FILTER (WHERE d.outcome IN ('WON', 'LOST'))::int AS settled_count,
                COALESCE(SUM(CASE
                    WHEN d.outcome = 'WON' AND d.outcome_detail = 'HALF_WON' THEN 0.75
                    WHEN d.outcome = 'WON' THEN 1.0
                    WHEN d.outcome = 'LOST' AND d.outcome_detail = 'HALF_LOST' THEN 0.25
                    WHEN d.outcome = 'LOST' THEN 0.0
                    ELSE 0.0
                END), 0.0)::double precision AS score_sum,
                MAX(d.policy_version) AS policy_version,
                MAX(d.settled_at) AS settled_at,
                MAX(d.updated_at) AS updated_at
            FROM dedup d
            GROUP BY d.fixture_id, d.market_id
        ),
        by_fixture AS (
            SELECT
                m.fixture_id,
                SUM(m.settled_count)::int AS settled_selections,
                SUM(m.won_count)::int AS won_selections,
                SUM(m.lost_count)::int AS lost_selections,
                SUM(m.void_count)::int AS void_selections,
                SUM(m.pending_count)::int AS pending_selections,
                COALESCE(SUM(m.score_sum), 0.0)::double precision AS score_sum,
                CASE
                    WHEN SUM(m.settled_count) > 0
                    THEN (SUM(m.score_sum) / SUM(m.settled_count)::double precision)
                    ELSE NULL
                END AS fixture_score,
                jsonb_object_agg(
                    m.market_id,
                    jsonb_build_object(
                        'won', m.won_count,
                        'lost', m.lost_count,
                        'void', m.void_count,
                        'pending', m.pending_count,
                        'settled', m.settled_count,
                        'score_sum', m.score_sum
                    )
                ) AS market_breakdown,
                MAX(m.policy_version) AS policy_version,
                MAX(m.settled_at) AS settled_at,
                MAX(m.updated_at) AS updated_at
            FROM by_market m
            GROUP BY m.fixture_id
        )
        INSERT INTO football.high_probability_fixture_summaries (
            fixture_id,
            competition_id,
            kickoff_at,
            settled_selections,
            won_selections,
            lost_selections,
            void_selections,
            pending_selections,
            score_sum,
            fixture_score,
            market_breakdown,
            policy_version,
            settled_at,
            updated_at
        )
        SELECT
            f.fixture_id,
            pf.competition_id,
            pf.kickoff_at,
            f.settled_selections,
            f.won_selections,
            f.lost_selections,
            f.void_selections,
            f.pending_selections,
            f.score_sum,
            f.fixture_score,
            f.market_breakdown,
            f.policy_version,
            f.settled_at,
            f.updated_at
        FROM by_fixture f
        JOIN football.product_fixtures pf ON pf.fixture_id = f.fixture_id
        ON CONFLICT (fixture_id) DO UPDATE SET
            competition_id = EXCLUDED.competition_id,
            kickoff_at = EXCLUDED.kickoff_at,
            settled_selections = EXCLUDED.settled_selections,
            won_selections = EXCLUDED.won_selections,
            lost_selections = EXCLUDED.lost_selections,
            void_selections = EXCLUDED.void_selections,
            pending_selections = EXCLUDED.pending_selections,
            score_sum = EXCLUDED.score_sum,
            fixture_score = EXCLUDED.fixture_score,
            market_breakdown = EXCLUDED.market_breakdown,
            policy_version = EXCLUDED.policy_version,
            settled_at = EXCLUDED.settled_at,
            updated_at = EXCLUDED.updated_at
        RETURNING fixture_id
        """,
        (fixture_id,),
    ).fetchone()
    if row is None:
        cursor.execute(
            "DELETE FROM football.high_probability_fixture_summaries WHERE fixture_id = %s",
            (fixture_id,),
        )


def backfill_high_probability_fixture_summaries(
    connection: Connection[Any],
    *,
    batch_size: int = 500,
) -> dict[str, int]:
    """Idempotently backfill ``high_probability_fixture_summaries`` in bounded batches."""
    total_scanned = 0
    total_refreshed = 0
    cursor_fixture_id: UUID | None = None
    while True:
        with connection.cursor() as cursor:
            if cursor_fixture_id is None:
                rows = cursor.execute(
                    """
                    SELECT DISTINCT fixture_id
                    FROM football.high_probability_prediction_settlements
                    ORDER BY fixture_id
                    LIMIT %s
                    """,
                    (batch_size,),
                ).fetchall()
            else:
                rows = cursor.execute(
                    """
                    SELECT DISTINCT fixture_id
                    FROM football.high_probability_prediction_settlements
                    WHERE fixture_id > %s
                    ORDER BY fixture_id
                    LIMIT %s
                    """,
                    (cursor_fixture_id, batch_size),
                ).fetchall()
        if not rows:
            break
        fixture_ids = [r[0] for r in rows]
        cursor_fixture_id = fixture_ids[-1]
        with connection.transaction(), connection.cursor() as cursor:
            for fid in fixture_ids:
                _refresh_fixture_summary(cursor, fid)
                total_refreshed += 1
        total_scanned += len(fixture_ids)
    return {"fixtures_scanned": total_scanned, "fixtures_refreshed": total_refreshed}

