"""FULL assessment of SoccerVital's staged finals, the evidence its admission cites.

SoccerVital republishes API-Football under API-Football's match IDs, so a final is compared
on the fixture API-Football's accepted mapping serves and only with providers outside that
feed. A different score is a SUSPECTED contradiction; a match without an independent final
stays unverifiable and is never counted as agreement.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.live_resources import feed_family
from football.product.provider_integrity.checks import (
    DATABASE,
    FULL,
    Finding,
    IndependentValue,
    Record,
)
from football.product.provider_integrity.engine import Operational
from football.product.provider_integrity.openfootball import persisted
from football.product.provider_integrity.policies import Policy
from football.product.shared_feed_identity import FEED_ORIGIN, same_published_name

PROVIDER = "soccervital"
CHECK = "RESULT_CONTRADICTED"

_FINALS = """
SELECT latest.provider_match_id, latest.source_snapshot_id, latest.home_score, latest.away_score,
       latest.provider_competition_id, latest.provider_home_team_name,
       latest.provider_away_team_name, latest.observed_at, fixture.fixture_id,
       fixture.kickoff_at, fixture.home_team_id, fixture.away_team_id,
       origin.provider_home_team_name, origin.provider_away_team_name
  FROM (SELECT DISTINCT ON (provider_match_id) *
          FROM football.product_provider_fixture_observations
         WHERE provider_code = %(provider)s AND provider_match_id ~ '^[0-9]+$'
         ORDER BY provider_match_id, observed_at DESC, observation_id DESC) latest
  LEFT JOIN (football.match_provider_mappings mapping
             JOIN football.providers p ON p.id = mapping.provider_id AND p.code = %(origin)s
             JOIN football.product_fixtures fixture ON fixture.fixture_id = mapping.match_id
              AND fixture.identity_status = 'VERIFIED')
    ON mapping.provider_match_id = latest.provider_match_id AND mapping.valid_to IS NULL
   AND mapping.mapping_confidence = 1
  LEFT JOIN LATERAL (
       SELECT provider_home_team_name, provider_away_team_name
         FROM football.product_provider_fixture_observations o
        WHERE o.provider_code = %(origin)s AND o.provider_match_id = latest.provider_match_id
        ORDER BY o.observed_at DESC, o.observation_id DESC LIMIT 1) origin ON true
 WHERE latest.canonical_status = 'FINISHED' AND latest.home_score IS NOT NULL
 ORDER BY latest.provider_match_id
"""

_INDEPENDENT = """
SELECT DISTINCT ON (canonical_fixture_id, provider_code) canonical_fixture_id, provider_code,
       observation_id, kickoff_at, home_score, away_score, result_score_basis
  FROM football.product_provider_fixture_observations
 WHERE canonical_fixture_id = ANY(%s) AND provider_code <> ALL(%s)
   AND canonical_status = 'FINISHED' AND home_score IS NOT NULL
 ORDER BY canonical_fixture_id, provider_code, observed_at DESC, observation_id DESC
"""


def load_records(connection: Connection[Any], policy: Policy) -> tuple[list[Record], set[str]]:
    """Every staged final, and the IDs whose team names contradict API-Football's."""
    rows = connection.execute(
        _FINALS, {"provider": PROVIDER, "origin": FEED_ORIGIN[PROVIDER]}
    ).fetchall()
    fixtures = [row[8] for row in rows if row[8] is not None]
    independent: dict[UUID, list[IndependentValue]] = defaultdict(list)
    for fixture, provider, reference, kickoff, home, away, basis in connection.execute(
        _INDEPENDENT, (fixtures, feed_family(PROVIDER))
    ).fetchall():
        independent[fixture].append(
            IndependentValue(
                provider,
                str(reference),
                policy.relation(PROVIDER, provider),
                DATABASE,
                kickoff,
                "EXACT",
                home,
                away,
                basis=basis,
            )
        )
    records, renamed = [], set()
    for row in rows:
        named = row[12] is None or (
            same_published_name(row[5], row[12]) and same_published_name(row[6], row[13])
        )
        if not named:
            renamed.add(row[0])
        records.append(
            Record(
                provider=PROVIDER,
                subject_kind="PROVIDER_RECORD",
                subject_id=row[0],
                native_id=row[0],
                source_path=f"observed/{row[4]}",
                fixture_id=row[8],
                snapshot_id=row[1],
                kickoff_at=row[9],
                precision="EXACT" if row[9] is not None else None,
                home_goals=row[2],
                away_goals=row[3],
                home_team=row[10],
                away_team=row[11],
                independent=independent.get(row[8], []) if named and row[8] is not None else [],
            )
        )
    return records, renamed


def check(records: list[Record], renamed: set[str], policy: Policy) -> dict[str, list[Finding]]:
    findings: dict[str, list[Finding]] = {}
    for record in records:
        stored = record.stored_score()
        different = tuple(v for v in record.same_event(policy) if v.score() != stored)
        if different:
            findings[record.subject_id] = [
                Finding(
                    CHECK,
                    ("SCORE",),
                    "SUSPECTED",
                    "an independent provider's final differs",
                    field="score",
                    stored=list(stored or ()),
                    independent=different,
                )
            ]
        elif record.subject_id in renamed:
            findings[record.subject_id] = [
                Finding(
                    "NATIVE_ID_TEAMS_DIFFER",
                    ("IDENTITY",),
                    "SUSPECTED",
                    "API-Football names different teams for this match ID",
                    field="teams",
                )
            ]
    return findings


def assess(connection: Connection[Any], *, policy: Policy, actor: str) -> dict[str, Any]:
    """Persist a FULL assessment; writes only provider integrity rows."""

    def body() -> dict[str, Any]:
        watermark = connection.execute("SELECT clock_timestamp()").fetchone()
        assert watermark is not None
        records, renamed = load_records(connection, policy)
        findings = check(records, renamed, policy)
        verified = [
            record
            for record in records
            if record.subject_id not in findings and record.same_event(policy)
        ]
        agreement: dict[str, int] = defaultdict(int)
        for record in verified:
            for value in record.same_event(policy):
                agreement[value.provider] += 1
        latest = connection.execute(
            """SELECT max(observed_at) FROM football.product_provider_fixture_observations
                WHERE provider_code = %s""",
            (PROVIDER,),
        ).fetchone()
        return {
            "records": records,
            "findings": findings,
            "assessed": {record.subject_id for record in records},
            "watermark": watermark[0],
            "operational": Operational(latest_acquired_at=latest[0] if latest else None),
            "source_revision": None,
            "summary": {
                "verified": len(verified),
                "agreement_by_provider": dict(agreement),
                "excluded_same_feed": feed_family(PROVIDER),
            },
        }

    return persisted(
        connection,
        policy,
        body,
        provider=PROVIDER,
        kind=FULL,
        actor=actor,
        population_definition={
            "provider": PROVIDER,
            "subject": "latest staged observation per native match ID that is a scored final",
            "compared_with": "independent providers' finals on the API-Football fixture",
        },
    )
