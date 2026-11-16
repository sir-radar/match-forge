"""Gate 5 Resolution Center review packet for the provisional FotMob-final backlog.

Read-only. Selects served overdue provisional fixtures (last ``--days`` days, resolved
duplicate members excluded) whose own FotMob match has an unbound final, then joins:

* the latest FotMob mapping decision;
* verified fixtures of the same canonical competition near the provider kickoff that
  share a team (by trusted mapping or normalized name), and for a unique one the
  existing Resolution Center qualification ``preview_reviewed_mapping``;
* season-calendar inference and verified-entity checks from the operational sync;
* the ``identity-backlog`` outputs (plan and blocked requests) produced with
  ``python -m football.product.identity_backlog``.

Each case gets a root cause, a recovery opportunity and one proposed action:

* ``BULK_ELIGIBLE_RESOLVE_DUPLICATE``: a unique verified twin at the exact provider
  kickoff, no score conflict, and the existing reviewed-mapping rules qualify it. A
  ``RESOLVE_DUPLICATE`` request is written to ``resolution-requests.json``; each must
  still be previewed and approved in the Resolution Center.
* ``BULK_ELIGIBLE_PLAN``: an ``identity-backlog`` plan request covers the case.
* ``AUTOMATIC_ON_SEASON_INFERENCE``: verified entities, one dated season, no nearby
  verified fixture sharing a team; resolves once the owner enables
  ``MATCHFORGE_SEASON_CALENDAR_INFERENCE``.
* ``REVIEW_*``: explicit review, with the contradiction named.

Nothing is applied. Usage:
  uv run python -m scripts.gate5_identity_packet --backlog-dir DIR --data-root DIR \\
      --output-dir DIR
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from football.product.domain import normalize_team_name
from football.product.operational_provider_sync import OperationalProviderSync
from football.providers.pitchapi import PitchApiFixture

_CASES = """
WITH overdue AS (
  SELECT f.* FROM football.product_effective_fixtures f
  WHERE f.kickoff_at < now() - interval '3 hours'
    AND f.kickoff_at > now() - make_interval(days => %(days)s)
    AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
    AND f.identity_status = 'PROVISIONAL'
    AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                    WHERE r.member_fixture_id = f.fixture_id AND r.active
                      AND r.representative_fixture_id <> r.member_fixture_id)
), t AS (
  SELECT DISTINCT o.fixture_id, o.kickoff_at, o.competition_id, o.home_team_id,
         o.away_team_id, m.provider_match_id
  FROM overdue o
  JOIN football.match_provider_mappings m ON m.match_id = o.fixture_id AND m.valid_to IS NULL
  JOIN football.providers p ON p.id = m.provider_id AND p.code = 'fotmob'
  WHERE EXISTS (SELECT 1 FROM football.product_provider_fixture_observations ob
                WHERE ob.provider_code = 'fotmob' AND ob.provider_match_id = m.provider_match_id
                  AND ob.canonical_status = 'FINISHED' AND ob.canonical_fixture_id IS NULL)
), decision AS (
  SELECT DISTINCT ON (t.fixture_id) t.fixture_id, d.disposition, d.reason, d.evidence,
         d.observed_at AS decided_at
  FROM t JOIN football.product_provider_mapping_decisions d
    ON d.provider_code = 'fotmob' AND d.provider_match_id = t.provider_match_id
  ORDER BY t.fixture_id, d.observed_at DESC, d.created_at DESC
), final AS (
  SELECT DISTINCT ON (ob.provider_match_id) ob.*
  FROM football.product_provider_fixture_observations ob JOIN t USING (provider_match_id)
  WHERE ob.provider_code = 'fotmob' AND ob.canonical_status = 'FINISHED'
    AND ob.canonical_fixture_id IS NULL
  ORDER BY ob.provider_match_id, ob.observed_at DESC
)
SELECT t.fixture_id, t.provider_match_id, t.kickoff_at, c.name, c.geographic_scope,
       ht.name, at.name, d.disposition, d.reason, d.evidence, d.decided_at,
       f.provider_competition_id, f.provider_competition_name, f.provider_home_team_id,
       f.provider_home_team_name, f.provider_away_team_id, f.provider_away_team_name,
       f.kickoff_at, f.home_score, f.away_score, f.observed_at,
       (SELECT count(DISTINCT b.prediction_id) FROM football.external_prediction_bindings b
         WHERE b.fixture_id = t.fixture_id AND b.match_status = 'MATCHED') AS linked_predictions,
       f.source_snapshot_id, t.competition_id
FROM t JOIN decision d USING (fixture_id) JOIN final f USING (provider_match_id)
LEFT JOIN football.product_competitions c ON c.competition_id = t.competition_id
LEFT JOIN football.product_teams ht ON ht.team_id = t.home_team_id
LEFT JOIN football.product_teams at ON at.team_id = t.away_team_id
ORDER BY c.name, t.kickoff_at
"""

_TWINS = """
SELECT f.fixture_id, c.name, ht.name, at.name, f.kickoff_at, f.status, f.home_score,
       f.away_score, f.identity_status, f.home_team_id, f.away_team_id
FROM football.product_effective_fixtures f
LEFT JOIN football.product_competitions c ON c.competition_id = f.competition_id
JOIN football.product_teams ht ON ht.team_id = f.home_team_id
JOIN football.product_teams at ON at.team_id = f.away_team_id
WHERE f.competition_id = %s AND f.identity_status = 'VERIFIED'
  AND f.kickoff_at BETWEEN %s - interval '30 minutes' AND %s + interval '30 minutes'
"""

_TEAM_MAPPING = """
SELECT tm.provider_team_id, tm.effective_team_id
FROM football.product_effective_team_mappings tm
JOIN football.providers p ON p.id = tm.provider_id AND p.code = 'fotmob'
WHERE tm.valid_to IS NULL AND tm.provider_team_id = ANY(%s)
  AND football.product_mapping_trusted('team', tm.id, tm.effective_team_id)
"""


def _load(path: Path) -> Any:
    return json.loads(path.read_text()) if path.exists() else []


def _fixture_text(item: tuple[Any, ...]) -> str:
    score = "" if item[6] is None else f" {item[6]}-{item[7]}"
    return f"{item[2]} v {item[3]} ({item[1]}), {item[4]:%Y-%m-%d %H:%M} UTC, {item[5]}{score}"


def _observation(values: tuple[Any, ...]) -> PitchApiFixture:
    return PitchApiFixture(
        provider_match_id=values[1],
        provider_competition_id=values[11],
        provider_competition_name=values[12],
        provider_home_team_id=values[13],
        home_team_name=values[14] or values[13],
        provider_away_team_id=values[15],
        away_team_name=values[16] or values[15],
        kickoff_at=values[17],
        status="FINISHED",
        provider_status="finished",
        home_score=values[18],
        away_score=values[19],
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=values[20],
    )


def _plan_index(plan: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for request in plan:
        index[request["case_key"]].append(request)
        for bind in request.get("binds", []):
            if bind.get("change") != "UNCHANGED":
                index[f"{bind['entity']}:{bind['provider_entity_id']}"].append(request)
    return index


def _blocked_keys(blocked: list[dict[str, Any]]) -> set[str]:
    return {r["case_key"] for r in blocked} | {
        f"{b['entity']}:{b['provider_entity_id']}"
        for r in blocked
        for b in r.get("binds", [])
        if b.get("change") != "UNCHANGED"
    }


def _case_keys(case: dict[str, Any]) -> list[str]:
    return [
        f"fixture:fotmob:{case['provider_match_id']}",
        f"team:{case['provider']['home_team_id']}",
        f"team:{case['provider']['away_team_id']}",
        f"competition:{case['provider']['competition_id']}",
    ]


def _classify_twin(case: dict[str, Any]) -> tuple[str, str, str] | None:
    twin, nearby = case["twin"], case["nearby_verified"]
    if twin is None:
        if len(nearby) > 1:
            return (
                "AMBIGUOUS_VERIFIED_TWINS",
                "REVIEW_AMBIGUOUS_TWINS",
                f"{len(nearby)} verified fixtures near the kickoff share a team; choose one.",
            )
        return None
    if twin["preview"]["status"] == "QUALIFIED" and twin["exact_kickoff"]:
        if twin["score_agrees"] is False:
            return (
                "VERIFIED_TWIN_SCORE_CONFLICT",
                "REVIEW_RESOLVE_DUPLICATE",
                f"Verified twin {twin['text']} qualifies, but its score differs from the "
                "FotMob final; review which result is correct.",
            )
        return (
            "VERIFIED_TWIN_UNDER_OTHER_TEAM_IDS",
            "BULK_ELIGIBLE_RESOLVE_DUPLICATE",
            f"The same match exists as verified fixture {twin['text']} at the exact kickoff"
            + (", with the same score" if twin["score_agrees"] else "")
            + ". The existing reviewed-mapping rules qualify binding FotMob match "
            f"{case['provider_match_id']} to it, which retires this provisional duplicate.",
        )
    refusal = (
        f"the reviewed-mapping rules refuse it ({twin['preview']['reason']})"
        if twin["preview"]["status"] != "QUALIFIED"
        else "its kickoff differs from the provider's"
    )
    return (
        "VERIFIED_TWIN_UNDER_OTHER_TEAM_IDS",
        "REVIEW_RESOLVE_DUPLICATE",
        f"Likely the same match as verified fixture {twin['text']}, but {refusal}. "
        "Usually a duplicate canonical team; review the team identity.",
    )


def _classify(
    case: dict[str, Any], plan: dict[str, list[dict[str, Any]]], blocked: set[str]
) -> tuple[str, str, str]:
    """(root cause, proposed action, explanation)."""
    keys = _case_keys(case)
    if any(key in blocked for key in keys):
        return (
            "IDENTITY_PLAN_BLOCKED",
            "REVIEW_BLOCKED_PLAN_REQUEST",
            "An identity-backlog request touches this case but its own safety checks "
            "blocked it (blocked.json); resolve that request first.",
        )
    twin = _classify_twin(case)
    if twin is not None:
        return twin
    if any(plan.get(key) for key in keys):
        purposes = sorted({r["purpose"] for key in keys for r in plan.get(key, [])})
        return (
            "PROVIDER_ENTITY_IDENTITY",
            "BULK_ELIGIBLE_PLAN",
            f"Independently verified Resolution Center request(s) {', '.join(purposes)} "
            "cover this case.",
        )
    season = case["season_inference"]
    if season["inferred_season"] and season["verified_entities"]:
        return (
            "SEASON_LABEL_MISSING_IN_DAILY_LISTING",
            "AUTOMATIC_ON_SEASON_INFERENCE",
            f"Verified competition and teams; the one dated season "
            f"{season['inferred_season']} covers the kickoff and no verified fixture shares "
            "a team nearby. A verified fixture is created and this provisional one merges "
            "into it once MATCHFORGE_SEASON_CALENDAR_INFERENCE is enabled.",
        )
    if not season["verified_entities"]:
        return (
            "PROVIDER_ENTITY_IDENTITY",
            "REVIEW_TEAM_OR_COMPETITION_EVIDENCE",
            "The FotMob competition or a team has no trusted mapping yet and no verified "
            "evidence request covers it.",
        )
    return (
        "SEASON_EVIDENCE_MISSING",
        "REVIEW_SEASON_CALENDAR",
        "Verified entities, but no single dated canonical season covers the kickoff; the "
        f"competition calendar needs dates. Latest decision: {case['decision']['reason']}.",
    )


def _side_matches(provider_name: str, mapped: Any, twin_team: Any, twin_name: str) -> bool:
    return mapped == twin_team or normalize_team_name(provider_name) == normalize_team_name(
        twin_name
    )


def _twin(
    connection: psycopg.Connection[Any],
    sync: OperationalProviderSync,
    values: tuple[Any, ...],
    mapped: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    nearby: dict[Any, tuple[Any, ...]] = {}
    for kickoff in {values[17], values[2]}:
        for item in connection.execute(_TWINS, (values[23], kickoff, kickoff)).fetchall():
            nearby[item[0]] = item
    sharing = []
    for item in nearby.values():
        home = _side_matches(values[14], mapped.get(values[13]), item[9], item[2])
        away = _side_matches(values[16], mapped.get(values[15]), item[10], item[3])
        if home or away:
            sharing.append(
                {
                    "fixture_id": str(item[0]),
                    "text": _fixture_text(item),
                    "both_sides_match": home and away,
                    "exact_kickoff": item[4] == values[17],
                    "finished": item[5] == "FINISHED",
                    "score_agrees": None
                    if item[6] is None
                    else (item[6], item[7]) == (values[18], values[19]),
                }
            )
    if len(sharing) != 1:
        return None, sharing
    twin = sharing[0]
    try:
        with connection.transaction():
            proof = sync.preview_reviewed_mapping(
                values[1], UUID(twin["fixture_id"]), source_snapshot_id=values[22]
            )
        twin["preview"] = {"status": "QUALIFIED", "proof": proof}
    except (psycopg.Error, ValueError, RuntimeError) as error:
        twin["preview"] = {"status": "REFUSED", "reason": str(error).splitlines()[0][:300]}
    return twin, sharing


def _case(values: tuple[Any, ...], sync: OperationalProviderSync) -> dict[str, Any]:
    observation = _observation(values)
    return {
        "fixture_id": str(values[0]),
        "provider_match_id": values[1],
        "fixture": f"{values[5]} v {values[6]} ({values[3]}, {values[4]}), "
        f"{values[2]:%Y-%m-%d %H:%M} UTC",
        "competition": values[3],
        "country": values[4],
        "fotmob_final": f"{values[14]} {values[18]}-{values[19]} {values[16]} "
        f"({values[12]}), {values[17]:%Y-%m-%d %H:%M} UTC",
        "kickoff_delta_minutes": int((values[17] - values[2]).total_seconds() // 60),
        "linked_predictions": values[21],
        "decision": {
            "disposition": values[7],
            "reason": values[8],
            "decided_at": values[10].isoformat(),
        },
        "provider": {
            "competition_id": values[11],
            "home_team_id": values[13],
            "away_team_id": values[15],
        },
        "season_inference": {
            "inferred_season": sync._verified_calendar_season_label(observation),
            "verified_entities": sync._verified_provider_entities(observation),
        },
    }


def build(
    connection: psycopg.Connection[Any], days: int, backlog: Path, data_root: Path
) -> dict[str, Any]:
    plan = _plan_index(_load(backlog / "plan.json"))
    blocked = _blocked_keys(_load(backlog / "blocked.json"))
    sync = OperationalProviderSync(
        connection, data_root, provider_code="fotmob", season_calendar_inference=True
    )
    rows = connection.execute(_CASES, {"days": days}).fetchall()
    team_ids = sorted({v[13] for v in rows} | {v[15] for v in rows})
    mapped = dict(connection.execute(_TEAM_MAPPING, (team_ids,)).fetchall())
    cases, requests = [], []
    for values in rows:
        case = _case(values, sync)
        case["twin"], case["nearby_verified"] = _twin(connection, sync, values, mapped)
        root, action, explanation = _classify(case, plan, blocked)
        twin = case["twin"]
        case.update(
            root_cause=root,
            proposed_action=action,
            explanation=explanation,
            recovery="RESULT_ALREADY_SERVED_ON_VERIFIED_TWIN"
            if twin is not None and twin["finished"]
            else "RECOVERS_FINAL_RESULT",
            bulk_approvable=action.startswith("BULK_ELIGIBLE")
            or action == "AUTOMATIC_ON_SEASON_INFERENCE",
        )
        cases.append(case)
        if action == "BULK_ELIGIBLE_RESOLVE_DUPLICATE":
            requests.append(
                {
                    "case_key": f"fixture:fotmob:{values[1]}",
                    "action": "RESOLVE_DUPLICATE",
                    "purpose": "GATE5_PROVISIONAL_DUPLICATE",
                    "candidate": {
                        "fixture_id": twin["fixture_id"],
                        "source_snapshot_id": str(values[22]),
                    },
                    "reason": explanation,
                }
            )
    summary = {
        "cases": len(cases),
        "by_action": dict(Counter(c["proposed_action"] for c in cases).most_common()),
        "by_root_cause": dict(Counter(c["root_cause"] for c in cases).most_common()),
        "by_recovery": dict(Counter(c["recovery"] for c in cases).most_common()),
        "by_latest_decision": dict(Counter(c["decision"]["reason"] for c in cases).most_common()),
        "by_competition": dict(
            Counter(f"{c['competition']} ({c['country']})" for c in cases).most_common()
        ),
        "bulk_requests": len(requests),
        "linked_external_predictions": sum(c["linked_predictions"] for c in cases),
    }
    return {"summary": summary, "cases": cases, "requests": requests}


def _markdown(packet: dict[str, Any]) -> str:
    lines = [
        "# Gate 5 identity review packet",
        "",
        "```json",
        json.dumps(packet["summary"], indent=1),
        "```",
        "",
    ]
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for case in packet["cases"]:
        groups[case["proposed_action"]].append(case)
    for action, items in sorted(groups.items()):
        lines += [f"## {action} ({len(items)})", ""]
        for case in items:
            lines.append(
                f"- **{case['fixture']}**: FotMob final {case['fotmob_final']}. "
                f"{case['explanation']} (fixture `{case['fixture_id']}`, "
                f"FotMob `{case['provider_match_id']}`)"
            )
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--backlog-dir", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        connection.execute("SET default_transaction_read_only = on")
        with connection.transaction(force_rollback=True):
            packet = build(connection, args.days, args.backlog_dir, args.data_root)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "packet.json").write_text(
        json.dumps(packet, indent=1, sort_keys=True, default=str)
    )
    (args.output_dir / "packet.md").write_text(_markdown(packet))
    (args.output_dir / "resolution-requests.json").write_text(
        json.dumps(packet["requests"], indent=1, sort_keys=True)
    )
    print(json.dumps(packet["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
