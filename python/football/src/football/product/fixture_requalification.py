"""Promote provisional fixtures once every identity input is independently verified.

A provider fixture is admitted PROVISIONAL, under a provider-scoped ID, while its teams,
competition or season are unproven. Nothing used to revisit it after those inputs were
proven, so provisional admission became permanent. This rule closes that gap in place:
the fixture keeps its ID and every reference, and gains a UNIQUE resolution recording
the evidence that qualified it.

Grandfathered team confirmations (``PRE_ADMISSION_LEDGER_V1``) are not evidence. Those
teams include unreconciled duplicates, so their fixtures wait for team admission.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.domain import sha256_json, stable_id

RESOLUTION_VERSION = "ProvisionalFixtureRequalificationV1"
RESOLUTION_REASON = "Provisional fixture requalified: competition, season and teams verified"
BATCH = 500
# Any other fixture of either team this close is a duplicate or schedule conflict to settle
# first; it matches the window the schedule-conflict quarantine uses.
TWIN_WINDOW = "36 hours"
CHECKS = (
    "COMPETITION_METADATA_VERIFIED",
    "SEASON_KNOWN",
    "TEAMS_ADMITTED_WITH_EVIDENCE",
    "NO_OPEN_TEAM_RECONCILIATION",
    "SINGLE_UNCONTRADICTED_NATIVE",
    "NO_FIXTURE_OF_EITHER_TEAM_WITHIN_WINDOW",
)

CANDIDATES = f"""
WITH evidenced AS (
    SELECT team_id,rule,evidence_sha256 FROM football.team_identity_admissions
    WHERE state='CONFIRMED' AND rule<>'PRE_ADMISSION_LEDGER_V1'
), open_teams AS (
    SELECT DISTINCT unnest(o.team_ids) AS team_id
    FROM football.product_team_reconciliation_outcomes o
    WHERE o.run_id=(SELECT run_id FROM football.product_team_reconciliation_runs
                    ORDER BY started_at DESC LIMIT 1)
      AND o.outcome IN ('ELIGIBLE','HELD','DEFERRED','FAILED')
)
SELECT f.fixture_id,f.competition_id,m.season_id,
       f.home_team_id,home.rule,home.evidence_sha256,
       f.away_team_id,away.rule,away.evidence_sha256,
       native.provider_code,native.provider_match_id
FROM football.product_fixtures f
JOIN football.matches m ON m.id=f.fixture_id
JOIN football.product_competitions c
  ON c.competition_id=f.competition_id AND c.metadata_status='VERIFIED'
JOIN evidenced home ON home.team_id=f.home_team_id
JOIN evidenced away ON away.team_id=f.away_team_id
CROSS JOIN LATERAL (
    SELECT min(o.provider_code) AS provider_code,min(o.provider_match_id) AS provider_match_id,
           count(DISTINCT (o.provider_code,o.provider_match_id)) AS natives
    FROM football.product_provider_fixture_observations o
    WHERE o.canonical_fixture_id=f.fixture_id
) native
WHERE f.identity_status='PROVISIONAL'
  AND (%(ids)s::uuid[] IS NULL OR f.fixture_id=ANY(%(ids)s::uuid[]))
  AND native.natives=1
  AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                  WHERE r.member_fixture_id=f.fixture_id AND r.active)
  AND NOT EXISTS (SELECT 1 FROM open_teams t WHERE t.team_id IN (f.home_team_id,f.away_team_id))
  AND NOT EXISTS (SELECT 1 FROM football.native_latest_mapping_decisions d
                  WHERE d.provider_code=native.provider_code
                    AND d.provider_match_id=native.provider_match_id
                    AND d.disposition='CONTRADICTORY')
  AND NOT EXISTS (
      SELECT 1 FROM football.product_fixtures o
      WHERE o.fixture_id<>f.fixture_id
        AND o.kickoff_at BETWEEN f.kickoff_at-interval '{TWIN_WINDOW}'
                             AND f.kickoff_at+interval '{TWIN_WINDOW}'
        AND (o.home_team_id IN (f.home_team_id,f.away_team_id)
             OR o.away_team_id IN (f.home_team_id,f.away_team_id)))
ORDER BY f.kickoff_at,f.fixture_id
LIMIT %(limit)s
"""


def requalify_provisional_fixtures(
    connection: Connection[Any], *, fixture_ids: tuple[UUID, ...] | None = None, limit: int = BATCH
) -> int:
    """Verify up to ``limit`` qualifying provisional fixtures; return how many changed.

    The caller holds the identity admission lock, so team admissions and merges cannot
    change between the candidate read and the promotion.
    """
    rows = connection.execute(
        CANDIDATES,
        {"ids": list(fixture_ids) if fixture_ids is not None else None, "limit": limit},
    ).fetchall()
    promoted = 0
    for (
        fixture,
        competition,
        season,
        home,
        home_rule,
        home_evidence,
        away,
        away_rule,
        away_evidence,
        provider,
        native,
    ) in rows:
        if season == stable_id("season", competition, "Unknown"):
            continue
        updated = connection.execute(
            """UPDATE football.product_fixtures SET identity_status='VERIFIED',
                      updated_at=clock_timestamp()
               WHERE fixture_id=%s AND identity_status='PROVISIONAL'""",
            (fixture,),
        )
        if not updated.rowcount:
            continue
        evidence = {
            "rule": RESOLUTION_VERSION,
            "checks": list(CHECKS),
            "competition_id": str(competition),
            "season_id": str(season),
            "home_team": {
                "team_id": str(home),
                "admission_rule": home_rule,
                "admission_evidence_sha256": home_evidence,
            },
            "away_team": {
                "team_id": str(away),
                "admission_rule": away_rule,
                "admission_evidence_sha256": away_evidence,
            },
            "native": {"provider_code": provider, "provider_match_id": native},
            "twin_window": TWIN_WINDOW,
        }
        connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,active,created_at)
               VALUES (%s,%s,%s,'UNIQUE',%s,%s,%s::jsonb,%s,%s,true,clock_timestamp())""",
            (
                fixture,
                fixture,
                fixture,
                competition,
                RESOLUTION_REASON,
                json.dumps(evidence),
                sha256_json(evidence),
                RESOLUTION_VERSION,
            ),
        )
        promoted += 1
    return promoted
