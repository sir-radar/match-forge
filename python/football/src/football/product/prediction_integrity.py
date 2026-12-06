"""Read-only census of predictions and results that fixture identity has stranded.

Each count is a failure the lineage, routing and reschedule rules exist to prevent;
the operating worker records it daily so a new ingestion or reconciliation path
that strands a forecast, an external prediction or the only final shows up within a
day. ``--details`` lists the fixtures behind each count.

* ``unresolved_twin_forecasts``: a served, unfinished, forecast-bearing fixture past
  kickoff with a served final of the same pairing (team merge roots, or names equal
  up to a trailing word) in the same competition root within seven days;
* ``twin_forecasts_after_real_kickoff``: forecasts on such a fixture issued after its
  final twin kicked off (counted pre-match only while the twins stay apart);
* ``hidden_only_finals``: a hidden copy holds a final its served fixture at the same
  kickoff lacks (consolidation backlog);
* ``unconsolidated_hidden_finals``: a hidden copy's final its served fixture lacks at
  another kickoff or without lineage, not yet revealed (refused, quarantined or in
  conflict); retried every sync;
* ``stranded_hidden_forecasts`` / ``stranded_hidden_predictions``: forecasts or
  external predictions on a hidden fixture with no served successor;
* ``unsettled_finished_predictions``: external predictions effective on a finished,
  served fixture whose settlement is still pending or missing.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row

from football.product.fixture_lineage import SAME_OCCURRENCE

_HIDDEN = """EXISTS (SELECT 1 FROM football.fixture_identity_resolutions h
    WHERE h.member_fixture_id={f}.fixture_id AND h.active
      AND (h.resolution_status IN ('AMBIGUOUS_QUARANTINED','IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED')
           OR (h.resolution_status='DUPLICATE_RESOLVED'
               AND h.representative_fixture_id<>h.member_fixture_id)))"""

_NAME = """btrim(regexp_replace(regexp_replace(lower({t}.name),'[^a-z0-9 ]',' ','g'),
    '\\m(fc|afc|cf|sc|ac|cd|fk|sk)\\M|\\s+',' ','g'))"""

_SAME_SIDE = """(football.product_team_merge_at(a.{side}_team_id,statement_timestamp())
     =football.product_team_merge_at(b.{side}_team_id,statement_timestamp())
  OR {na}={nb} OR {na} LIKE {nb}||' %%' OR {nb} LIKE {na}||' %%')"""

_TWINS = f"""
WITH holders AS MATERIALIZED (
    SELECT l.fixture_id, count(*) AS forecasts, min(f.created_at) AS first_issued,
           array_agg(f.created_at) AS issued
    FROM football.product_forecast_lineage l
    JOIN football.product_forecasts f ON f.forecast_id=l.forecast_id
    GROUP BY l.fixture_id
), stale AS MATERIALIZED (
    SELECT a.*, h.forecasts, h.issued
    FROM holders h JOIN football.product_fixtures a ON a.fixture_id=h.fixture_id
    WHERE a.status NOT IN ('FINISHED','AWARDED','CANCELLED','ABANDONED')
      AND a.kickoff_at < statement_timestamp()-interval '3 hours'
      AND NOT {_HIDDEN.format(f="a")}
)
SELECT DISTINCT ON (a.fixture_id) a.fixture_id, b.fixture_id AS twin_fixture_id,
       a.kickoff_at, b.kickoff_at AS twin_kickoff_at, a.forecasts,
       (SELECT count(*) FROM unnest(a.issued) i WHERE i>=b.kickoff_at) AS after_real_kickoff
FROM stale a
JOIN football.product_teams ah ON ah.team_id=a.home_team_id
JOIN football.product_teams aa ON aa.team_id=a.away_team_id
JOIN football.product_fixtures b
  ON football.product_competition_root(b.competition_id)
     =football.product_competition_root(a.competition_id)
 AND b.fixture_id<>a.fixture_id AND b.status IN ('FINISHED','AWARDED')
 AND b.kickoff_at BETWEEN a.kickoff_at-interval '7 days' AND a.kickoff_at+interval '7 days'
JOIN football.product_teams bh ON bh.team_id=b.home_team_id
JOIN football.product_teams ba ON ba.team_id=b.away_team_id
WHERE NOT {_HIDDEN.format(f="b")}
  AND {_SAME_SIDE.format(side="home", na=_NAME.format(t="ah"), nb=_NAME.format(t="bh"))}
  AND {_SAME_SIDE.format(side="away", na=_NAME.format(t="aa"), nb=_NAME.format(t="ba"))}
ORDER BY a.fixture_id, abs(extract(epoch FROM b.kickoff_at-a.kickoff_at)), b.fixture_id
"""

_HIDDEN_ONLY_FINALS = f"""
SELECT s.member_fixture_id AS fixture_id, s.successor_fixture_id AS served_fixture_id
FROM football.product_fixture_successors s
JOIN football.product_fixtures m ON m.fixture_id=s.member_fixture_id
JOIN football.product_fixtures t ON t.fixture_id=s.successor_fixture_id
WHERE m.status IN ('FINISHED','AWARDED') AND m.home_score IS NOT NULL
  AND t.status NOT IN ('FINISHED','AWARDED','CANCELLED','ABANDONED')
  AND {SAME_OCCURRENCE.format(t="t", m="m")}
"""

# Hidden finals consolidation cannot carry (another occurrence or no lineage) and that are
# still hidden: a reveal the backstop refused, or a case held by an open quarantine or
# result conflict. Every operational sync retries them (consolidate_hidden_finals).
_UNCONSOLIDATED_FINALS = f"""
SELECT r.member_fixture_id AS fixture_id,
       COALESCE(s.successor_fixture_id,r.representative_fixture_id) AS served_fixture_id
FROM football.fixture_identity_resolutions r
JOIN football.product_fixtures m ON m.fixture_id=r.member_fixture_id
LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id=r.member_fixture_id
JOIN football.product_fixtures t
  ON t.fixture_id=COALESCE(s.successor_fixture_id,r.representative_fixture_id)
WHERE r.active AND r.resolution_status='DUPLICATE_RESOLVED'
  AND r.member_fixture_id<>r.representative_fixture_id
  AND m.status IN ('FINISHED','AWARDED') AND m.home_score IS NOT NULL
  AND t.status NOT IN ('FINISHED','AWARDED')
  AND (s.member_fixture_id IS NULL OR NOT {SAME_OCCURRENCE.format(t="t", m="m")})
"""

_STRANDED_FORECASTS = f"""
SELECT f.fixture_id, count(*) AS forecasts
FROM football.product_forecasts f
WHERE {_HIDDEN.format(f="f")}
  AND NOT EXISTS (SELECT 1 FROM football.product_fixture_successors s
                  WHERE s.member_fixture_id=f.fixture_id)
GROUP BY f.fixture_id
"""

_STRANDED_PREDICTIONS = f"""
SELECT e.effective_fixture_id AS fixture_id, count(*) AS predictions
FROM football.external_prediction_effective e
JOIN football.product_fixtures f ON f.fixture_id=e.effective_fixture_id
WHERE {_HIDDEN.format(f="f")}
GROUP BY e.effective_fixture_id
"""

_UNSETTLED = f"""
SELECT e.effective_fixture_id AS fixture_id, e.prediction_id,
       coalesce(r.settlement_state,'MISSING') AS settlement_state
FROM football.external_prediction_effective e
JOIN football.product_fixtures f ON f.fixture_id=e.effective_fixture_id
LEFT JOIN football.external_prediction_current_results r ON r.prediction_id=e.prediction_id
WHERE f.status IN ('FINISHED','AWARDED') AND f.result_score_basis='REGULATION_90'
  AND f.updated_at < statement_timestamp()-interval '6 hours'
  AND e.effective_match_status IN ('MATCHED','CONTEXTUAL') AND e.market<>'UNMAPPED'
  AND coalesce(r.settlement_state,'PENDING')='PENDING'
  AND NOT {_HIDDEN.format(f="f")}
"""


def prediction_integrity_census(
    connection: Connection[Any], *, details: bool = False
) -> dict[str, Any]:
    """Counts (and, with ``details``, rows) of every stranding pattern."""
    with connection.cursor(row_factory=dict_row) as cursor:
        twins = cursor.execute(_TWINS).fetchall()
        hidden_finals = cursor.execute(_HIDDEN_ONLY_FINALS).fetchall()
        unconsolidated = cursor.execute(_UNCONSOLIDATED_FINALS).fetchall()
        forecasts = cursor.execute(_STRANDED_FORECASTS).fetchall()
        predictions = cursor.execute(_STRANDED_PREDICTIONS).fetchall()
        unsettled = cursor.execute(_UNSETTLED).fetchall()
    report: dict[str, Any] = {
        "unresolved_twin_forecast_fixtures": len(twins),
        "unresolved_twin_forecasts": sum(row["forecasts"] for row in twins),
        "twin_forecasts_after_real_kickoff": sum(row["after_real_kickoff"] for row in twins),
        "hidden_only_finals": len(hidden_finals),
        "unconsolidated_hidden_finals": len(unconsolidated),
        "stranded_hidden_forecast_fixtures": len(forecasts),
        "stranded_hidden_forecasts": sum(row["forecasts"] for row in forecasts),
        "stranded_hidden_prediction_fixtures": len(predictions),
        "stranded_hidden_predictions": sum(row["predictions"] for row in predictions),
        "unsettled_finished_predictions": len(unsettled),
    }
    if details:
        report["details"] = {
            "unresolved_twins": twins,
            "hidden_only_finals": hidden_finals,
            "unconsolidated_hidden_finals": unconsolidated,
            "stranded_hidden_forecasts": forecasts,
            "stranded_hidden_predictions": predictions,
            "unsettled_finished_predictions": unsettled,
        }
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args(argv)
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        report = prediction_integrity_census(connection, details=args.details)
    print(json.dumps(report, default=str, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
