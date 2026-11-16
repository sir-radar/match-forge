"""Gate 5 phase 1 dry run: which season-refused observations would now infer a season.

Read-only. Runs the operational sync's own ``_verified_calendar_season_label`` and
``_verified_provider_entities`` checks inside a read-only transaction that is rolled
back, against the latest observation of every provider match whose latest mapping
decision in the window is ``provider season label unavailable``. Writes nothing.

Usage: uv run python -m scripts.gate5_season_dry_run --days 30 [--json PATH]
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg
from football.product.operational_provider_sync import OperationalProviderSync
from football.providers.pitchapi import PitchApiFixture

_REFUSED = """
WITH latest_decision AS (
    SELECT DISTINCT ON (provider_code, provider_match_id)
           provider_code, provider_match_id, reason
    FROM football.product_provider_mapping_decisions
    WHERE observed_at > now() - make_interval(days => %(days)s)
    ORDER BY provider_code, provider_match_id, observed_at DESC, created_at DESC
)
SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
       o.provider_code, o.provider_match_id, o.provider_competition_id,
       o.provider_competition_name, o.provider_home_team_id, o.provider_home_team_name,
       o.provider_away_team_id, o.provider_away_team_name, o.kickoff_at,
       o.canonical_status, o.provider_status, o.home_score, o.away_score, o.observed_at
FROM latest_decision d
JOIN football.product_provider_fixture_observations o
  ON o.provider_code = d.provider_code AND o.provider_match_id = d.provider_match_id
WHERE d.reason = 'provider season label unavailable'
ORDER BY o.provider_code, o.provider_match_id, o.observed_at DESC
"""


def _row(values: tuple[Any, ...]) -> PitchApiFixture:
    return PitchApiFixture(
        provider_match_id=values[1],
        provider_competition_id=values[2],
        provider_competition_name=values[3],
        provider_home_team_id=values[4],
        home_team_name=values[5] or values[4],
        provider_away_team_id=values[6],
        away_team_name=values[7] or values[6],
        kickoff_at=values[8],
        status=values[9],
        provider_status=values[10] or "",
        home_score=values[11],
        away_score=values[12],
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=values[13],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    summary: Counter[tuple[str, str]] = Counter()
    competitions: Counter[tuple[str, str, str]] = Counter()
    cases: list[dict[str, Any]] = []
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        connection.execute("SET default_transaction_read_only = on")
        with connection.transaction(force_rollback=True):
            connection.execute("SET TRANSACTION READ ONLY")
            refused = connection.execute(_REFUSED, {"days": args.days}).fetchall()
            syncs = {
                code: OperationalProviderSync(
                    connection, Path("."), provider_code=code, season_calendar_inference=True
                )
                for code in {item[0] for item in refused}
            }
            for values in refused:
                sync, row = syncs[values[0]], _row(values)
                label = sync._verified_calendar_season_label(row)
                entities = label is not None and sync._verified_provider_entities(row)
                outcome = (
                    "NO_SEASON_EVIDENCE"
                    if label is None
                    else "SEASON_INFERRED_VERIFIED_ENTITIES"
                    if entities
                    else "SEASON_INFERRED_PROVISIONAL_ENTITIES"
                )
                summary[(values[0], outcome)] += 1
                competitions[(values[0], values[3] or values[2], outcome)] += 1
                cases.append(
                    {
                        "provider": values[0],
                        "provider_match_id": values[1],
                        "competition": values[3],
                        "kickoff_at": values[8].isoformat(),
                        "home": values[5],
                        "away": values[7],
                        "status": values[9],
                        "inferred_season": label,
                        "outcome": outcome,
                    }
                )
    result = {
        "window_days": args.days,
        "refused_matches": len(cases),
        "by_provider_outcome": {f"{p}:{o}": n for (p, o), n in sorted(summary.items())},
        "top_competitions": [
            {"provider": p, "competition": c, "outcome": o, "matches": n}
            for (p, c, o), n in competitions.most_common(25)
        ],
    }
    print(json.dumps(result, indent=2))
    if args.json:
        args.json.write_text(json.dumps({**result, "cases": cases}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
