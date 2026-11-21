"""Run the read-only official source census and write JSON Lines to stdout."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Iterator
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

# Complements the global integrity, fixture duplicate, result recovery,
# history integrity, provider data, and external match audits.
_BASELINE_SQL = """
SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '120s';
SET LOCAL lock_timeout = '2s';
SET LOCAL TIME ZONE 'UTC';

SELECT jsonb_build_object(
    'kind', 'audit_snapshot',
    'audited_at', transaction_timestamp(),
    'database', current_database(),
    'read_only', current_setting('transaction_read_only')::boolean,
    'isolation', current_setting('transaction_isolation'),
    'workload', to_jsonb(stats) - 'datname',
    'database_bytes', pg_database_size(current_database()),
    'limits', jsonb_build_array(
        'Current database state; this is not evidence that a fact was historically knowable',
        'Unassociated external predictions have no authoritative competition or season',
        'Alignment requires verified competition and teams, '
            || 'exact kickoff, and an effective binding',
        'Scoped non-ASCII competition names require the application '
            || 'normalizer; the SQL leaves them unresolved',
        'Competition-season rows count stored product fixtures; '
            || 'history-only eligibility is reported separately',
        'Mapping coverage uses latest arrival; comparisons use latest validated source revision',
        'Score disagreements do not identify the correct report or authorize a repair',
        'Historical conflict events can include corrected observations and unknown score bases',
        'Identity/category and competition completeness need '
            || 'duplicate/identity audits and source verification',
        'Direct forecast counts refer to the target fixture; past-input, '
            || 'standings, form and cache impact need separate attribution',
        'Workload counters are cumulative since stats_reset; sync '
            || 'durations cover runs completed in the previous 24 hours'
    )
)
FROM (
    SELECT datname, numbackends, xact_commit, xact_rollback, blks_read, blks_hit,
           temp_files, temp_bytes, deadlocks, stats_reset
    FROM pg_stat_database WHERE datname = current_database()
) stats;

WITH qualified AS MATERIALIZED (
    SELECT fixture_id FROM football.product_eligible_history_at(transaction_timestamp())
), scoped AS (
    SELECT m.competition_id, m.season_id, f.fixture_id, f.kickoff_at, f.identity_status,
           f.status, f.home_score, f.away_score, f.forecast_availability,
           r.representative_fixture_id, r.resolution_status,
           q.fixture_id IS NOT NULL AS history_eligible,
           CASE WHEN r.resolution_status IS NULL
                     OR r.resolution_status IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                THEN r.representative_fixture_id IS NULL OR r.representative_fixture_id
                    = f.fixture_id
                ELSE false END AS active_representative,
           c.recovery_reason
    FROM football.product_fixtures f
    JOIN football.matches m ON m.id = f.fixture_id
    LEFT JOIN qualified q USING (fixture_id)
    LEFT JOIN football.product_result_recovery_candidates c USING (fixture_id)
    LEFT JOIN football.fixture_identity_resolutions r
        ON r.member_fixture_id = f.fixture_id AND r.active
            AND r.created_at <= transaction_timestamp()
), counts AS (
    SELECT competition_id, season_id, min(kickoff_at) AS earliest_kickoff, max(kickoff_at)
        AS latest_kickoff,
           count(*) AS stored_fixtures,
           count(*) FILTER (WHERE active_representative) AS active_representatives,
           count(*) FILTER (WHERE active_representative AND identity_status = 'VERIFIED')
               AS verified_representatives,
           count(*) FILTER (WHERE active_representative AND identity_status = 'PROVISIONAL')
               AS provisional_representatives,
           count(*) FILTER (WHERE resolution_status = 'DUPLICATE_RESOLVED'
                                 AND representative_fixture_id <> fixture_id) AS duplicate_members,
           count(*) FILTER (WHERE resolution_status IN ('AMBIGUOUS_QUARANTINED',
                                                        'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED'))
               AS quarantined_fixtures,
           count(*) FILTER (WHERE active_representative AND kickoff_at < transaction_timestamp()
                                  AND (status <> 'FINISHED' OR home_score IS NULL
                                      OR away_score IS NULL))
               AS past_kickoff_without_finished_score,
           count(*) FILTER (WHERE recovery_reason = 'OVERDUE_UNFINISHED' AND status <> 'POSTPONED')
               AS overdue_non_postponed,
           count(*) FILTER (WHERE recovery_reason = 'OVERDUE_UNFINISHED' AND status = 'POSTPONED')
               AS overdue_postponed,
           count(*) FILTER (WHERE recovery_reason IS NOT NULL AND identity_status <> 'VERIFIED')
               AS unverified_recovery_candidates,
           count(*) FILTER (WHERE history_eligible) AS eligible_history,
           count(*) FILTER (WHERE recovery_reason = 'HISTORY_UNQUALIFIED')
               AS unqualified_finished_candidates
    FROM scoped GROUP BY competition_id, season_id
), availability_counts AS (
    SELECT competition_id, season_id, forecast_availability, count(*) AS fixtures
    FROM scoped WHERE active_representative AND kickoff_at >= transaction_timestamp()
    GROUP BY competition_id, season_id, forecast_availability
), availability AS (
    SELECT competition_id, season_id,
           jsonb_object_agg(forecast_availability, fixtures) AS upcoming_forecast_availability
    FROM availability_counts GROUP BY competition_id, season_id
)
SELECT evidence FROM (
    SELECT to_jsonb(counts) || jsonb_build_object(
        'kind', 'competition_season', 'competition', c.name, 'country', c.country,
        'season_start', s.start_date, 'season_end', s.end_date,
        'upcoming_forecast_availability', COALESCE(a.upcoming_forecast_availability, '{}'::jsonb)
    ) AS evidence
    FROM counts
    LEFT JOIN football.product_competitions c USING (competition_id)
    LEFT JOIN football.seasons s ON s.id = counts.season_id
    LEFT JOIN availability a ON (a.competition_id, a.season_id) = (counts.competition_id,
        counts.season_id)
    UNION ALL
    SELECT jsonb_build_object(
        'kind', 'history_only_competition_season', 'competition_id', m.competition_id,
        'season_id', m.season_id, 'eligible_history_without_product_fixture', count(*)
    )
    FROM qualified q JOIN football.matches m ON m.id = q.fixture_id
    WHERE NOT EXISTS (SELECT 1 FROM football.product_fixtures f WHERE f.fixture_id = q.fixture_id)
    GROUP BY m.competition_id, m.season_id
) records
ORDER BY evidence->>'kind', evidence->>'competition_id', evidence->>'season_id';

WITH competition_mapping AS MATERIALIZED (
    SELECT cm.*, c.metadata_status = 'VERIFIED' AND cm.mapping_confidence = 1
               AND football.product_mapping_trusted('competition', cm.id, cm.competition_id)
                   AS trusted
    FROM football.competition_provider_mappings cm
    LEFT JOIN football.product_competitions c USING (competition_id)
    WHERE cm.valid_to IS NULL AND (cm.valid_from IS NULL
        OR cm.valid_from <= transaction_timestamp())
), scoped_native AS (
    SELECT DISTINCT provider_id, provider_competition_id
    FROM competition_mapping WHERE provider_competition_scope <> ''
), team_mapping AS MATERIALIZED (
    SELECT tm.*, football.product_team_merge_at(tm.effective_team_id, transaction_timestamp())
        AS merged_team_id,
           tm.mapping_confidence = 1
               AND football.product_mapping_trusted('team', tm.id, tm.effective_team_id) AS trusted
    FROM football.product_effective_team_mappings tm
    WHERE tm.valid_to IS NULL AND (tm.valid_from IS NULL
        OR tm.valid_from <= transaction_timestamp())
), retained AS MATERIALIZED (
    SELECT o.provider_code, o.provider_match_id, o.provider_competition_id,
        o.provider_competition_name,
           o.observation_id, o.source_snapshot_id, o.canonical_fixture_id,
           o.provider_home_team_id, o.provider_away_team_id, o.kickoff_at, o.canonical_status,
           o.result_score_basis, o.home_score, o.away_score, o.observed_at, o.source_updated_at,
           p.id AS provider_id,
           ss.provider_id = p.id AND ss.status = 'validated'
               AND ss.acquired_at <= transaction_timestamp()
               AND (o.source_updated_at IS NULL OR o.source_updated_at <= o.observed_at)
                   AS valid_revision
    FROM football.product_provider_fixture_observations o
    LEFT JOIN football.providers p ON p.code = o.provider_code
    JOIN football.source_snapshots ss ON ss.id = o.source_snapshot_id
    WHERE o.observed_at <= transaction_timestamp()
), latest_arrival AS (
    SELECT DISTINCT ON (provider_code, provider_match_id) *
    FROM retained
    ORDER BY provider_code, provider_match_id, observed_at DESC, observation_id DESC
), latest_revision AS (
    -- Use the authoritative provider clock when supplied, as current external results do.
    -- Select across statuses and score bases, so older finals cannot supersede a newer state.
    SELECT DISTINCT ON (provider_code, provider_match_id) *
    FROM retained WHERE valid_revision
    ORDER BY provider_code, provider_match_id, COALESCE(source_updated_at, observed_at) DESC,
             observed_at DESC, observation_id DESC
), selected AS (
    SELECT *, false AS source_revision FROM latest_arrival
    UNION ALL
    SELECT *, true AS source_revision FROM latest_revision
), mapped AS MATERIALIZED (
    SELECT o.*, COALESCE(observed.competition_id, bound.competition_id,
                         CASE WHEN cm.trusted THEN cm.competition_id END) AS competition_id,
           COALESCE(observed.season_id, bound.season_id) AS season_id,
           cm.provider_competition_scope AS mapped_competition_scope,
           CASE WHEN cm.id IS NULL AND sn.provider_id IS NOT NULL THEN 'SCOPE_UNRESOLVED'
                WHEN cm.id IS NULL THEN 'MISSING'
                WHEN cm.trusted IS TRUE THEN 'TRUSTED' ELSE 'UNTRUSTED' END AS competition_mapping,
           CASE WHEN hm.id IS NULL THEN 'MISSING'
                WHEN hm.trusted THEN 'TRUSTED' ELSE 'UNTRUSTED' END AS home_mapping,
           CASE WHEN am.id IS NULL THEN 'MISSING'
                WHEN am.trusted THEN 'TRUSTED' ELSE 'UNTRUSTED' END AS away_mapping,
           mm.id AS binding_id, bound.id AS bound_fixture_id,
           COALESCE(r.representative_fixture_id, bound.id) AS representative_id,
           cm.competition_id AS mapped_competition_id,
           hm.merged_team_id AS mapped_home_team_id,
           am.merged_team_id AS mapped_away_team_id,
           mm.mapping_confidence = 1
               AND mm.mapping_method IN ('deterministic', 'explicit_crosswalk', 'manual')
               AND (r.resolution_status IS NULL OR r.resolution_status IN ('UNIQUE',
                   'DUPLICATE_RESOLVED'))
               AND (o.canonical_fixture_id IS NULL OR o.canonical_fixture_id = bound.id
                   OR o.canonical_fixture_id = r.representative_fixture_id)
               AS exact_binding
    FROM selected o
    LEFT JOIN competition_mapping cm ON cm.provider_id = o.provider_id
        AND cm.provider_competition_id = o.provider_competition_id
        -- For ASCII names this is the application competition_scope() rule.
        -- Non-ASCII text stays unresolved because SQL does not apply the exact Unicode fold.
        AND (cm.provider_competition_scope = '' OR (
            octet_length(o.provider_competition_name) = char_length(o.provider_competition_name)
            AND cm.provider_competition_scope = trim(regexp_replace(
                lower(o.provider_competition_name COLLATE "C"), '[^a-z0-9]+', ' ', 'g'))))
    LEFT JOIN scoped_native sn ON sn.provider_id = o.provider_id
        AND sn.provider_competition_id = o.provider_competition_id
    LEFT JOIN team_mapping hm ON hm.provider_id = o.provider_id
        AND hm.provider_team_id = o.provider_home_team_id
    LEFT JOIN team_mapping am ON am.provider_id = o.provider_id
        AND am.provider_team_id = o.provider_away_team_id
    LEFT JOIN football.match_provider_mappings mm ON mm.provider_id = o.provider_id
        AND mm.provider_match_id = o.provider_match_id AND mm.valid_to IS NULL
        AND (mm.valid_from IS NULL OR mm.valid_from <= transaction_timestamp())
    LEFT JOIN football.matches observed ON observed.id = o.canonical_fixture_id
    LEFT JOIN football.matches bound ON bound.id = mm.match_id
    LEFT JOIN football.fixture_identity_resolutions r
        ON r.member_fixture_id = bound.id AND r.active AND r.created_at <= transaction_timestamp()
), coverage AS (
    SELECT provider_code, provider_competition_id, mapped_competition_scope, competition_id,
        season_id,
           count(*) AS latest_native_observations, min(kickoff_at) AS earliest_kickoff,
           max(kickoff_at) AS latest_kickoff,
           count(*) FILTER (WHERE competition_mapping = 'MISSING') AS competition_mapping_missing,
           count(*) FILTER (WHERE competition_mapping = 'UNTRUSTED')
               AS competition_mapping_untrusted,
           count(*) FILTER (WHERE competition_mapping = 'SCOPE_UNRESOLVED')
               AS competition_scope_unresolved,
           count(*) FILTER (WHERE provider_home_team_id IS NULL OR provider_away_team_id IS NULL)
               AS native_team_ids_missing,
           count(*) FILTER (WHERE (provider_home_team_id IS NOT NULL AND home_mapping = 'MISSING')
                                 OR (provider_away_team_id IS NOT NULL AND away_mapping
                                     = 'MISSING'))
               AS team_mapping_missing,
           count(*) FILTER (WHERE home_mapping = 'UNTRUSTED' OR away_mapping = 'UNTRUSTED')
               AS team_mapping_untrusted,
           count(*) FILTER (WHERE binding_id IS NULL) AS native_binding_missing
    FROM mapped WHERE NOT source_revision
    GROUP BY provider_code, provider_competition_id, mapped_competition_scope, competition_id,
        season_id
), compared AS MATERIALIZED (
    SELECT o.*, f.competition_id AS fixture_competition_id, m.season_id AS fixture_season_id,
           f.home_team_id AS fixture_home_team_id, f.away_team_id AS fixture_away_team_id,
           f.kickoff_at AS fixture_kickoff_at, f.status AS fixture_status,
           f.result_score_basis AS fixture_score_basis,
           f.home_score AS fixture_home_score, f.away_score AS fixture_away_score
    FROM mapped o
    JOIN football.product_effective_fixtures f ON f.fixture_id = o.representative_id
    JOIN football.matches m ON m.id = f.fixture_id
    WHERE o.source_revision AND o.exact_binding AND o.competition_mapping = 'TRUSTED'
      AND o.home_mapping = 'TRUSTED' AND o.away_mapping = 'TRUSTED' AND f.identity_status
          = 'VERIFIED'
), aligned_scores AS (
    SELECT * FROM compared
    WHERE mapped_competition_id = fixture_competition_id
      AND (mapped_home_team_id, mapped_away_team_id) = (fixture_home_team_id, fixture_away_team_id)
      AND kickoff_at = fixture_kickoff_at
      AND canonical_status = 'FINISHED' AND result_score_basis = 'REGULATION_90'
      AND home_score IS NOT NULL AND away_score IS NOT NULL AND observed_at >= kickoff_at
), disagreements AS (
    SELECT fixture_competition_id AS competition_id, fixture_season_id AS season_id,
           representative_id AS fixture_id, kickoff_at,
           fixture_status, fixture_score_basis, fixture_home_score, fixture_away_score,
           jsonb_agg(jsonb_build_object(
               'provider', provider_code, 'native_match_id', provider_match_id,
               'observation_id', observation_id, 'source_snapshot_id', source_snapshot_id,
               'binding_id', binding_id, 'observed_at', observed_at, 'source_updated_at',
                   source_updated_at,
               'home_score', home_score, 'away_score', away_score
           ) ORDER BY provider_code, provider_match_id) AS provider_reports
    FROM aligned_scores
    GROUP BY fixture_competition_id, fixture_season_id, representative_id, kickoff_at,
             fixture_status, fixture_score_basis, fixture_home_score, fixture_away_score
    HAVING count(DISTINCT (home_score, away_score)) > 1
        OR bool_or(fixture_status = 'FINISHED' AND fixture_score_basis = 'REGULATION_90'
                   AND (home_score, away_score) <> (fixture_home_score, fixture_away_score))
), binding_mismatches AS (
    SELECT provider_code, provider_match_id, competition_id, season_id,
           observation_id, source_snapshot_id, binding_id, canonical_fixture_id,
           bound_fixture_id, representative_id, observed_at
    FROM mapped
    WHERE source_revision AND canonical_fixture_id IS NOT NULL AND bound_fixture_id IS NOT NULL
      AND canonical_fixture_id NOT IN (bound_fixture_id, representative_id)
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions prior
          WHERE prior.member_fixture_id = mapped.canonical_fixture_id
            AND prior.active AND prior.created_at <= transaction_timestamp()
            AND prior.resolution_status = 'DUPLICATE_RESOLVED'
            AND prior.representative_fixture_id = mapped.representative_id
      )
), identity_mismatches AS (
    SELECT provider_code, provider_match_id, fixture_competition_id AS competition_id,
           fixture_season_id AS season_id, representative_id AS fixture_id, observation_id,
           source_snapshot_id, binding_id, observed_at, source_updated_at, provider_competition_id,
           provider_home_team_id, provider_away_team_id, mapped_competition_id,
           mapped_home_team_id, mapped_away_team_id, fixture_home_team_id, fixture_away_team_id,
           kickoff_at, fixture_kickoff_at, canonical_status, fixture_status,
           array_remove(ARRAY[
               CASE WHEN mapped_competition_id <> fixture_competition_id THEN 'COMPETITION' END,
               CASE WHEN (mapped_home_team_id, mapped_away_team_id) = (fixture_away_team_id,
                   fixture_home_team_id)
                    THEN 'REVERSED_TEAMS'
                    WHEN (mapped_home_team_id, mapped_away_team_id) <> (fixture_home_team_id,
                        fixture_away_team_id)
                    THEN 'DIFFERENT_TEAMS' END,
               CASE WHEN kickoff_at <> fixture_kickoff_at THEN 'KICKOFF' END,
               CASE WHEN canonical_status = 'FINISHED' AND observed_at < kickoff_at
                   THEN 'FINAL_BEFORE_KICKOFF' END
           ], NULL) AS differences
    FROM compared
)
SELECT evidence FROM (
    SELECT 1 AS section, to_jsonb(coverage) || '{"kind":"provider_mapping_coverage"}'::jsonb
        AS evidence
    FROM coverage
    UNION ALL
    SELECT 2, to_jsonb(disagreements) || jsonb_build_object(
        'kind', 'confirmed_disagreement', 'category', 'REGULATION_SCORE_DISAGREEMENT',
        'resolution_eligibility', 'REVIEW', 'blocker', 'Correct regulation score is unverified',
        'history_currently_eligible', q.fixture_id IS NOT NULL,
        'history_source_snapshot_id', q.source_snapshot_id,
        'direct_forecasts', (SELECT count(*) FROM football.product_forecasts pf
                             WHERE pf.fixture_id = disagreements.fixture_id),
        'external_bindings', (SELECT count(*) FROM football.external_prediction_bindings b
                              WHERE b.fixture_id = disagreements.fixture_id),
        'context_refresh_pending',
            EXISTS (SELECT 1 FROM football.product_context_report_refresh_work w
                                           WHERE w.fixture_id = disagreements.fixture_id
                                             AND w.generation > w.completed_generation)
    )
    FROM disagreements
    LEFT JOIN football.product_eligible_history_at(transaction_timestamp()) q USING (fixture_id)
    UNION ALL
    SELECT 3, to_jsonb(binding_mismatches) || jsonb_build_object(
        'kind', 'suspected_contradiction', 'category', 'NATIVE_BINDING_CHANGED',
        'resolution_eligibility', 'REVIEW', 'blocker',
            'Historical observation may predate legitimate rebinding'
    )
    FROM binding_mismatches
    UNION ALL
    SELECT 4, to_jsonb(mismatch) || jsonb_build_object(
        'kind', 'suspected_contradiction', 'category', 'TRUSTED_NATIVE_FACTS_DIFFER',
        'source_revision_decision_id', decision.decision_id,
        'source_revision_decided_at', decision.created_at,
        'source_revision_disposition', decision.disposition, 'source_revision_reason',
            decision.reason,
        'resolution_eligibility', 'REVIEW',
        'blocker', 'Verify fixture identity, category or schedule revision against source evidence'
    )
    FROM identity_mismatches mismatch
    LEFT JOIN LATERAL (
        SELECT d.decision_id, d.disposition, d.reason, d.created_at
        FROM football.product_provider_mapping_decisions d
        WHERE d.provider_code = mismatch.provider_code AND d.provider_match_id
            = mismatch.provider_match_id
          AND d.source_snapshot_id = mismatch.source_snapshot_id
          AND d.observed_at <= transaction_timestamp() AND d.created_at <= transaction_timestamp()
        ORDER BY d.created_at DESC, d.decision_id DESC LIMIT 1
    ) decision ON true
    WHERE cardinality(mismatch.differences) > 0
) records
ORDER BY section, evidence->>'competition_id', evidence->>'season_id',
         evidence->>'provider_code', evidence->>'provider_competition_id',
             evidence->>'mapped_competition_scope',
         evidence->>'provider_match_id',
         evidence->>'fixture_id';

-- The conflict ledger records events as observed, including legitimate revisions.
-- Group events by fixture and keep them separate from current score conflicts.
SELECT jsonb_build_object(
    'kind', 'historical_conflict_evidence', 'category', 'RECORDED_RESULT_CONFLICT',
    'fixture_id', m.id, 'competition_id', m.competition_id, 'season_id', m.season_id,
    'resolution_eligibility', 'REVIEW', 'blocker',
        'Historical reports require revision and score-basis review',
    'events', jsonb_agg(to_jsonb(c) - 'canonical_match_id' ORDER BY c.detected_at, c.conflict_id)
)
FROM football.product_source_result_conflicts c
JOIN football.matches m ON m.id = c.canonical_match_id
GROUP BY m.id, m.competition_id, m.season_id
ORDER BY m.competition_id, m.season_id, m.id;

SELECT jsonb_build_object(
    'kind', 'confirmed_disagreement', 'category', 'CURRENT_SCORE_HISTORY_MISMATCH',
    'fixture_id', f.fixture_id, 'competition_id', m.competition_id, 'season_id', m.season_id,
    'history_currently_eligible', true, 'history_source_snapshot_id', h.source_snapshot_id,
    'history_provider', h.source_provider_code, 'history_known_at', h.known_at,
    'history_score', jsonb_build_array(h.home_goals, h.away_goals),
    'current_fixture_score', jsonb_build_array(f.home_score, f.away_score),
    'fixture_updated_at', f.updated_at, 'resolution_eligibility', 'REVIEW',
    'blocker', 'Different current records may reflect a correction awaiting qualification'
)
FROM football.product_eligible_history_at(transaction_timestamp()) h
JOIN football.product_fixtures f USING (fixture_id)
JOIN football.matches m ON m.id = f.fixture_id
WHERE f.identity_status = 'VERIFIED' AND f.status = 'FINISHED' AND f.result_score_basis
    = 'REGULATION_90'
  AND (f.home_score, f.away_score) <> (h.home_goals, h.away_goals)
ORDER BY m.competition_id, m.season_id, f.fixture_id;

SELECT to_jsonb(coverage) || '{"kind":"provider_history_scope"}'::jsonb
FROM (
    SELECT provider_code, provider_competition_id, season_label, status, attempts,
        source_snapshot_id
    FROM football.product_provider_history_scopes
) coverage
ORDER BY provider_code, provider_competition_id, season_label;

SELECT to_jsonb(counts) || '{"kind":"external_association_coverage"}'::jsonb
FROM (
    SELECT ep.source_code, m.competition_id, m.season_id, ep.effective_match_status, ep.date_status,
           count(*) AS current_predictions,
           count(*) FILTER (WHERE ep.effective_fixture_id IS NULL) AS without_effective_fixture,
           min(ep.prediction_date) AS first_prediction_day, max(ep.prediction_date)
               AS last_prediction_day
    FROM football.external_prediction_current ep
    LEFT JOIN football.matches m ON m.id = ep.effective_fixture_id
    GROUP BY ep.source_code, m.competition_id, m.season_id, ep.effective_match_status,
        ep.date_status
) counts
ORDER BY source_code, competition_id, season_id, effective_match_status, date_status;

SELECT to_jsonb(latency) || '{"kind":"sync_latency"}'::jsonb
FROM (
    SELECT sync_type, status, count(*) AS runs,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM started_at -
               requested_at))
               AS queue_p50_seconds,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - started_at))
               AS runtime_p50_seconds,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at -
               started_at))
               AS runtime_p95_seconds
    FROM football.product_sync_runs
    WHERE finished_at BETWEEN transaction_timestamp() - interval '24 hours'
        AND transaction_timestamp()
      AND started_at IS NOT NULL
    GROUP BY sync_type, status
) latency
ORDER BY sync_type, status;

"""


def baseline_records(connection: psycopg.Connection[Any]) -> Iterator[dict[str, Any]]:
    """Read all census sections from the same bounded snapshot."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("The census requires an idle database connection.")
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(_BASELINE_SQL, prepare=False)
        while True:
            if cursor.description:
                for row in cursor:
                    yield row[0]
            if not cursor.nextset():
                break


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        parser.error("Set DATABASE_URL to the verified census database.")
    with psycopg.connect(database_url, autocommit=True) as connection:
        for record in baseline_records(connection):
            print(json.dumps(record, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
