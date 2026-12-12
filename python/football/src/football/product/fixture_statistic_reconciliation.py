"""Cross-provider reconciliation of full-match count statistics (V3 R09_STATS).

Two steps, both idempotent and bounded:

1. Project the live providers' stored resource observations into typed
   observations (`football.fixture_statistic_observations`), keeping lineage to the
   resource observation and its availability time:
   - NORMALIZED_STATISTICS full-match corners, yellow and red cards (FotMob,
     PitchAPI, Soccerway), definition `<provider>:statistics.<field>`;
   - FotMob card EVENTS split into yellow cards shown (first and second yellows),
     dismissals, second-yellow dismissals and straight reds, counting player cards
     only (staff cards are not counted), definition `fotmob:events.player_cards`.
   An observation is FINAL only if it was captured after the same provider itself
   reported the match FINISHED; otherwise it is PROVISIONAL and never decides.

2. Decide each qualified fixture's metric from FINAL observations only
   (`football.fixture_statistic_decisions`, rule `RULE_VERSION`):
   - providers sharing an upstream feed form one family and never corroborate;
   - a family's value exists only when all of its definitions agree (otherwise the
     family is inconsistent and the metric is DISPUTED);
   - two or more families with one value: ACCEPTED; one family: SINGLE_SOURCE;
     families that disagree: DISPUTED. Nothing is averaged and no provider is
     preferred to reach a threshold;
   - extra time played (a non-regulation score basis, or extra-time periods in the
     provider's statistics): NOT_COMPARABLE, since full-match and regulation counts
     cannot be told apart.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.fixture_statistics import parse_count
from football.product.live_resources import SAME_FEED

RULE_VERSION = "count-statistics-reconciliation-v1"
PARSER_VERSION = "provider-statistics-projection-v1"
LIVE_PROVIDERS = ("fotmob", "pitchapi", "soccerway")
COUNT_METRICS = ("corners", "yellow_cards", "red_cards")
EVENT_METRICS = ("yellow_cards", "red_cards", "second_yellow_red_cards", "straight_red_cards")
EXTRA_TIME_PERIODS = frozenset({"FIRSTEXTRAHALF", "SECONDEXTRAHALF", "EXTRA_TIME"})
NOT_COMPARABLE_BASES = frozenset({"EXTRA_TIME", "PENALTY_SHOOTOUT"})
BATCH = 2000

ACCEPTED, SINGLE_SOURCE, DISPUTED, NOT_COMPARABLE = (
    "ACCEPTED",
    "SINGLE_SOURCE",
    "DISPUTED",
    "NOT_COMPARABLE",
)


def provider_family(provider: str) -> str:
    """Providers that share an upstream feed are one independent source."""
    return "soccerway" if provider in SAME_FEED else provider


# FINAL: the same provider reported the fixture FINISHED no later than this capture.
_FINAL_SQL = """EXISTS (
    SELECT 1 FROM football.product_provider_fixture_observations fo
    WHERE fo.canonical_fixture_id = ro.canonical_fixture_id
      AND fo.provider_code = ro.provider_code AND fo.canonical_status = 'FINISHED'
      AND fo.observed_at <= ro.known_at)"""


def _unprojected_sql(resource_type: str, has_counts: str) -> str:
    """Unprojected resources of one type whose payload has the wanted counts.

    Payloads are large and compressed. Ids are chosen without reading any payload, and
    OFFSET 0 keeps the planner from applying `has_counts` to the whole table.
    """
    return f"""
WITH unprojected AS MATERIALIZED (
    SELECT candidate.resource_observation_id AS id
    FROM football.product_provider_resource_observations candidate
    WHERE candidate.resource_type = '{resource_type}'
      AND candidate.provider_code = ANY(%(providers)s)
      AND candidate.canonical_fixture_id IS NOT NULL AND candidate.known_at IS NOT NULL
      AND candidate.resource_observation_id > %(after)s
      AND NOT EXISTS (SELECT 1 FROM football.fixture_statistic_observations x
                      WHERE x.resource_observation_id = candidate.resource_observation_id)
)
SELECT ro.resource_observation_id, ro.provider_code, ro.provider_match_id,
       ro.canonical_fixture_id, ro.source_snapshot_id, ro.payload, {_FINAL_SQL}
FROM unprojected
CROSS JOIN LATERAL (
    SELECT * FROM football.product_provider_resource_observations stored
    WHERE stored.resource_observation_id = unprojected.id OFFSET 0
) ro
WHERE {has_counts}
ORDER BY unprojected.id
LIMIT %(limit)s
"""


STATISTICS_SQL = _unprojected_sql(
    "NORMALIZED_STATISTICS",
    """jsonb_path_exists(ro.payload, '$.statistics[*] ? (@.period == "FULL_MATCH" &&
      (@.metric == "corners" || @.metric == "yellow_cards" || @.metric == "red_cards"))')""",
)

EVENTS_SQL = _unprojected_sql(
    "EVENTS",
    """(jsonb_path_exists(ro.payload, '$.events.events[*] ? (@.type == "Card")')
       OR jsonb_path_exists(ro.payload, '$.events[*] ? (@.type == "Card")'))""",
)


@dataclass(frozen=True, slots=True)
class StoredResource:
    resource_observation_id: UUID
    provider_code: str
    provider_match_id: str
    fixture_id: UUID
    snapshot_id: UUID
    payload: Mapping[str, Any]
    final: bool


def statistics_observations(resource: StoredResource) -> list[dict[str, Any]]:
    """Typed full-match counts from one NORMALIZED_STATISTICS payload."""
    rows = [row for row in resource.payload.get("statistics") or [] if isinstance(row, Mapping)]
    extra_time = any(row.get("period") in EXTRA_TIME_PERIODS for row in rows)
    out: list[dict[str, Any]] = []
    for row in rows:
        metric = row.get("metric")
        if row.get("period") != "FULL_MATCH" or metric not in COUNT_METRICS:
            continue
        home = parse_count(None if row.get("home") is None else str(row.get("home")))
        away = parse_count(None if row.get("away") is None else str(row.get("away")))
        if not isinstance(home, int) or not isinstance(away, int):
            continue
        field = str(row.get("original_field") or metric)
        out.append(
            _typed(
                resource,
                metric,
                home,
                away,
                f"{resource.provider_code}:statistics.{field}",
                {
                    "original_field": field,
                    "home": row.get("home"),
                    "away": row.get("away"),
                    "extra_time_periods": extra_time,
                },
            )
        )
    return out


def _events(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    nested = payload.get("events")
    values = nested.get("events") if isinstance(nested, Mapping) else nested
    return [row for row in values or [] if isinstance(row, Mapping)]


def event_observations(resource: StoredResource) -> list[dict[str, Any]]:
    """Card counts per side from FotMob events: player cards only, shootouts ignored."""
    cards: Counter[tuple[str, str]] = Counter()
    staff = 0
    seen_card = False
    for event in _events(resource.payload):
        if event.get("type") != "Card" or event.get("isPenaltyShootoutEvent"):
            continue
        card = event.get("card")
        if card not in ("Yellow", "YellowRed", "Red") or not isinstance(event.get("isHome"), bool):
            # An unknown card kind or side makes this payload unusable for cards.
            return []
        seen_card = True
        raw_player = event.get("player")
        player: Mapping[str, Any] = raw_player if isinstance(raw_player, Mapping) else {}
        if not (player.get("id") or event.get("playerId")):
            staff += 1
            continue
        cards[("home" if event["isHome"] else "away", str(card))] += 1
    if not seen_card:
        # No card event is not evidence of zero cards: an empty timeline publishes nothing.
        return []
    out: list[dict[str, Any]] = []
    for metric in EVENT_METRICS:
        values = []
        for side in ("home", "away"):
            yellow, second, red = (cards[(side, k)] for k in ("Yellow", "YellowRed", "Red"))
            values.append(
                {
                    "yellow_cards": yellow + second,
                    "red_cards": red + second,
                    "second_yellow_red_cards": second,
                    "straight_red_cards": red,
                }[metric]
            )
        out.append(
            _typed(
                resource,
                metric,
                values[0],
                values[1],
                "fotmob:events.player_cards",
                {
                    "cards": {f"{side}:{kind}": n for (side, kind), n in sorted(cards.items())},
                    "staff_cards_excluded": staff,
                },
            )
        )
    return out


def _typed(
    resource: StoredResource,
    metric: str,
    home: int,
    away: int,
    definition: str,
    original: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "fixture_id": str(resource.fixture_id),
        "provider_code": resource.provider_code,
        "provider_match_id": resource.provider_match_id,
        "metric": metric,
        "period": "FULL_MATCH",
        "capture_state": "FINAL" if resource.final else "PROVISIONAL",
        "definition": definition,
        "home_value": home,
        "away_value": away,
        "text_value": None,
        "original": dict(original),
        "source_snapshot_id": str(resource.snapshot_id),
        "source_resource_id": None,
        "resource_observation_id": str(resource.resource_observation_id),
        "parser_version": PARSER_VERSION,
    }


def _publish(connection: Connection[Any], rows: Sequence[Mapping[str, Any]]) -> int:
    written = 0
    for start in range(0, len(rows), BATCH):
        result = connection.execute(
            "SELECT football.publish_fixture_statistic_observations(%s::jsonb)",
            (json.dumps(list(rows[start : start + BATCH])),),
        ).fetchone()
        written += int(result[0]) if result else 0
    return written


def project_live_observations(
    connection: Connection[Any], *, limit: int = 20_000
) -> dict[str, object]:
    """Project up to `limit` not yet projected resource observations of each kind.

    Selection skips observations already projected, so successive bounded runs make
    progress; the semantic hash makes any overlap write nothing.
    """
    report: dict[str, object] = {}
    for kind, query, extract, providers in (
        ("statistics", STATISTICS_SQL, statistics_observations, list(LIVE_PROVIDERS)),
        ("events", EVENTS_SQL, event_observations, ["fotmob"]),
    ):
        after = UUID(int=0)
        scanned = offered = written = 0
        states: Counter[str] = Counter()
        while scanned < limit:
            rows = connection.execute(
                query,
                {"providers": providers, "after": after, "limit": min(BATCH, limit - scanned)},
            ).fetchall()
            if not rows:
                break
            batch: list[dict[str, Any]] = []
            for row in rows:
                resource = StoredResource(*row)
                typed = extract(resource)
                states["FINAL" if resource.final else "PROVISIONAL"] += bool(typed)
                batch.extend(typed)
            scanned += len(rows)
            offered += len(batch)
            with connection.transaction():
                written += _publish(connection, batch)
            after = rows[-1][0]
        report[kind] = {
            "resources_scanned": scanned,
            "resources_with_counts": dict(states),
            "observations_offered": offered,
            "observations_written": written,
        }
    return report


@dataclass(frozen=True, slots=True)
class FinalObservation:
    observation_id: UUID
    provider_code: str
    definition: str
    home: int
    away: int
    known_at: Any
    extra_time: bool


def decide(
    observations: Iterable[FinalObservation], *, score_basis: str | None
) -> dict[str, Any] | None:
    """One decision from a fixture-metric's FINAL observations (pure; see module doc)."""
    latest: dict[tuple[str, str], FinalObservation] = {}
    considered = sorted(observations, key=lambda o: (o.known_at, str(o.observation_id)))
    for item in considered:
        # A later FINAL capture of the same provider definition supersedes an earlier one.
        latest[(provider_family(item.provider_code), item.definition)] = item
    if not latest:
        return None
    used = sorted(latest.values(), key=lambda o: str(o.observation_id))
    current = {o.observation_id for o in used}
    families = sorted({family for family, _ in latest})
    evidence = [
        {
            "observation_id": str(o.observation_id),
            "provider": o.provider_code,
            "family": provider_family(o.provider_code),
            "definition": o.definition,
            "home": o.home,
            "away": o.away,
            "superseded": o.observation_id not in current,
        }
        for o in sorted(considered, key=lambda o: str(o.observation_id))
    ]
    base = {
        "provider_families": families,
        # Every FINAL observation considered is cited, superseded ones flagged, so new
        # evidence is exactly the FINAL observations no decision cites yet.
        "observation_ids": sorted(str(o.observation_id) for o in considered),
        "evidence": evidence,
        "home_value": None,
        "away_value": None,
    }
    if (score_basis in NOT_COMPARABLE_BASES) or any(o.extra_time for o in used):
        return {**base, "disposition": NOT_COMPARABLE, "reason": "EXTRA_TIME_SCOPE"}
    by_family: dict[str, set[tuple[int, int]]] = defaultdict(set)
    for (family, _), o in latest.items():
        by_family[family].add((o.home, o.away))
    if any(len(values) > 1 for values in by_family.values()):
        return {**base, "disposition": DISPUTED, "reason": "FAMILY_DEFINITIONS_DISAGREE"}
    values = {next(iter(v)) for v in by_family.values()}
    if len(values) > 1:
        return {**base, "disposition": DISPUTED, "reason": "INDEPENDENT_SOURCES_DISAGREE"}
    home, away = next(iter(values))
    if len(families) == 1:
        return {
            **base,
            "disposition": SINGLE_SOURCE,
            "reason": "ONE_INDEPENDENT_SOURCE",
            "home_value": home,
            "away_value": away,
        }
    return {
        **base,
        "disposition": ACCEPTED,
        "reason": "INDEPENDENT_SOURCES_AGREE",
        "home_value": home,
        "away_value": away,
    }


# The record an observation's statistics belong to: its fixture, or the survivor a
# consolidated duplicate copy lives on (football.consolidated_fixture, #883), so a
# copy's statistics are decided on its survivor and the copy can be deleted.
_COPIES = """
SELECT r.member_fixture_id AS id FROM football.fixture_identity_resolutions r
WHERE r.active AND r.resolution_status = 'DUPLICATE_RESOLVED'
  AND r.member_fixture_id <> r.representative_fixture_id
UNION SELECT d.fixture_id FROM football.deleted_fixtures d
"""

# Qualified fixtures with a FINAL observation (their own or a consolidated copy's)
# that no decision of theirs cites yet. Fixtures that are not eligible qualified
# history wait without taking the batch.
PENDING_SQL = f"""
WITH copies AS MATERIALIZED ({_COPIES}),
observed AS (
    SELECT CASE WHEN c.id IS NULL THEN o.fixture_id
                ELSE football.consolidated_fixture(o.fixture_id) END AS target,
           o.observation_id, o.metric, o.period
    FROM football.fixture_statistic_observations o
    LEFT JOIN copies c ON c.id = o.fixture_id
    WHERE o.capture_state = 'FINAL' AND o.period = 'FULL_MATCH' AND o.metric <> 'referee'
      AND (NOT %(copies_only)s OR c.id IS NOT NULL))
SELECT DISTINCT x.target
FROM observed x
JOIN LATERAL (
    SELECT h.eligible FROM football.product_match_history_decisions h
    WHERE h.fixture_id = x.target ORDER BY h.decided_at DESC, h.decision_id DESC LIMIT 1
) q ON q.eligible
WHERE NOT EXISTS (
      SELECT 1 FROM football.fixture_statistic_decisions d
      WHERE d.fixture_id = x.target AND d.metric = x.metric AND d.period = x.period
        AND x.observation_id = ANY(d.observation_ids))
ORDER BY x.target
LIMIT %(limit)s
"""

EVIDENCE_SQL = f"""
WITH sources AS (
    SELECT t AS target, t AS source FROM unnest(%(fixtures)s::uuid[]) t
    UNION
    SELECT football.consolidated_fixture(c.id), c.id FROM ({_COPIES}) c
    WHERE football.consolidated_fixture(c.id) = ANY(%(fixtures)s::uuid[]))
SELECT s.target, o.metric, o.observation_id, o.provider_code, o.definition,
       o.home_value, o.away_value, o.known_at,
       coalesce((o.original->>'extra_time_periods')::boolean, false),
       pf.result_score_basis
FROM sources s
JOIN football.fixture_statistic_observations o ON o.fixture_id = s.source
LEFT JOIN football.product_fixtures pf ON pf.fixture_id = s.target
WHERE o.capture_state = 'FINAL' AND o.metric <> 'referee' AND o.period = 'FULL_MATCH'
"""


def reconcile(
    connection: Connection[Any], *, limit: int = 5_000, copies_only: bool = False
) -> dict[str, object]:
    """Decide up to `limit` qualified fixtures with new FINAL evidence; with
    ``copies_only``, only survivors of consolidated copies (governed deletion)."""
    fixtures = [
        row[0]
        for row in connection.execute(
            PENDING_SQL, {"limit": limit, "copies_only": copies_only}
        ).fetchall()
    ]
    grouped: dict[tuple[UUID, str], list[FinalObservation]] = defaultdict(list)
    basis: dict[UUID, str | None] = {}
    for (
        fixture,
        metric,
        observation,
        provider,
        definition,
        home,
        away,
        known,
        extra,
        score_basis,
    ) in connection.execute(EVIDENCE_SQL, {"fixtures": fixtures}).fetchall():
        basis[fixture] = score_basis
        grouped[(fixture, metric)].append(
            FinalObservation(observation, provider, definition, home, away, known, extra)
        )
    decisions = []
    dispositions: dict[str, Counter[str]] = defaultdict(Counter)
    for (fixture, metric), items in sorted(
        grouped.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])
    ):
        decision = decide(items, score_basis=basis.get(fixture))
        if decision is None:
            continue
        dispositions[metric][decision["disposition"]] += 1
        decisions.append(
            {
                **decision,
                "fixture_id": str(fixture),
                "metric": metric,
                "period": "FULL_MATCH",
                "rule_version": RULE_VERSION,
            }
        )
    written = 0
    for start in range(0, len(decisions), BATCH):
        with connection.transaction():
            result = connection.execute(
                "SELECT football.decide_fixture_statistics(%s::jsonb)",
                (json.dumps(decisions[start : start + BATCH]),),
            ).fetchone()
            written += int(result[0]) if result else 0
    return {
        "rule_version": RULE_VERSION,
        "fixtures_considered": len(fixtures),
        "decisions_offered": len(decisions),
        "decisions_written": written,
        "dispositions": {k: dict(sorted(v.items())) for k, v in sorted(dispositions.items())},
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    import psycopg

    parser = argparse.ArgumentParser(description="Reconcile full-match count statistics.")
    parser.add_argument("command", choices=("project", "reconcile", "all"))
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--limit", type=int, default=5_000)
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("DATABASE_URL is required")
    report: dict[str, object] = {}
    with psycopg.connect(
        args.database_url, application_name="matchforge-worker-statistics"
    ) as connection:
        if args.command in ("project", "all"):
            report["projection"] = project_live_observations(connection, limit=args.limit * 4)
        if args.command in ("reconcile", "all"):
            report["reconciliation"] = reconcile(connection, limit=args.limit)
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
