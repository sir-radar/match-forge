-- Operating audit only. Use the configured DSN and retain output outside Git.
-- Usage: psql "$DATABASE_URL" -Xw -P pager=off -f scripts/identity/global-data-integrity-census.sql
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '120s';
SET LOCAL lock_timeout = '2s';
SET LOCAL TIME ZONE 'UTC';
SELECT transaction_timestamp() AS audited_at, current_setting('transaction_read_only') AS read_only;

\echo === Native fixture and resource evidence, all retained dates ===
WITH latest AS (
    SELECT DISTINCT ON (provider_code, provider_match_id) *
    FROM football.product_provider_fixture_observations
    ORDER BY provider_code, provider_match_id, observed_at DESC, observation_id DESC
),
binding AS (
    SELECT p.code, m.provider_match_id, count(*) AS bindings
    FROM football.match_provider_mappings m JOIN football.providers p ON p.id = m.provider_id
    WHERE m.valid_to IS NULL
    GROUP BY 1, 2
)
SELECT provider_code, count(*) AS natives,
       count(*) FILTER (WHERE b.bindings IS NULL) AS no_active_binding,
       count(*) FILTER (WHERE b.bindings > 1) AS multiple_active_bindings,
       count(*) FILTER (WHERE canonical_fixture_id IS NULL) AS no_observed_fixture,
       count(*) FILTER (WHERE canonical_fixture_id IS NULL AND canonical_status = 'FINISHED'
                        AND home_score IS NOT NULL AND away_score IS NOT NULL) AS unlinked_final_report,
       min(kickoff_at)::date AS first_kickoff, max(kickoff_at)::date AS last_kickoff
FROM latest l LEFT JOIN binding b ON (b.code, b.provider_match_id) = (l.provider_code, l.provider_match_id)
GROUP BY 1 ORDER BY 1;
SELECT provider_code, resource_type, availability_status, count(*) AS observations,
       count(DISTINCT provider_match_id) AS natives,
       count(DISTINCT canonical_fixture_id) AS observed_fixtures,
       min(observed_at)::date AS first_seen, max(observed_at)::date AS last_seen
FROM football.product_provider_resource_observations
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
SELECT p.code, r.resource_type, count(DISTINCT r.competition_key) AS competitions,
       count(DISTINCT (r.competition_key,r.season_key)) AS competition_seasons,
       min(r.season_key) AS first_season, max(r.season_key) AS last_season
FROM football.provider_resource_coverage r JOIN football.providers p ON p.id = r.provider_id
GROUP BY 1, 2 ORDER BY 1, 2;

\echo === Retained history acquisition status ===
SELECT provider_code, status, count(*) AS competition_seasons,
       count(DISTINCT provider_competition_id) AS native_competitions,
       count(*) FILTER (WHERE source_snapshot_id IS NOT NULL) AS with_snapshot,
       min(season_label) AS first_season, max(season_label) AS last_season
FROM football.product_provider_history_scopes GROUP BY 1, 2 ORDER BY 1, 2;
-- This is the legacy API-Football history-attempt ledger.
SELECT last_status, count(*) AS competition_seasons,
       count(DISTINCT provider_competition_id) AS native_competitions,
       min(season) AS first_season, max(season) AS last_season
FROM football.product_history_sync_attempts GROUP BY 1 ORDER BY 1;

SELECT provider_code, status,
       CASE WHEN last_error ~ '^[A-Z][A-Z_]{2,70}$' THEN last_error
            WHEN last_error IS NULL THEN '(none)'
            WHEN last_error ~ '429|Retry-After' THEN 'RATE_LIMIT_OR_COOLDOWN_TEXT'
            ELSE 'OTHER_TEXT' END AS reason,
       count(*) AS competition_seasons
FROM football.product_provider_history_scopes GROUP BY 1, 2, 3 ORDER BY 1, 2, 4 DESC;

\echo === Lifecycle and qualification candidates ===
WITH bound AS (
    SELECT m.match_id, array_agg(DISTINCT p.code ORDER BY p.code) AS providers
    FROM football.match_provider_mappings m JOIN football.providers p ON p.id = m.provider_id
    WHERE m.valid_to IS NULL AND m.mapping_confidence = 1
    GROUP BY 1
), scored AS (
    SELECT DISTINCT canonical_fixture_id, result_score_basis
    FROM football.product_provider_fixture_observations
    WHERE canonical_status = 'FINISHED' AND home_score IS NOT NULL AND away_score IS NOT NULL
    UNION
    SELECT m.match_id, o.result_score_basis
    FROM football.product_provider_fixture_observations o
    JOIN football.providers p ON p.code = o.provider_code
    JOIN football.match_provider_mappings m ON m.provider_id = p.id
        AND m.provider_match_id = o.provider_match_id AND m.valid_to IS NULL
        AND m.mapping_confidence = 1
    WHERE o.canonical_status = 'FINISHED' AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
), retained AS (
    SELECT canonical_fixture_id, bool_or(result_score_basis = 'REGULATION_90') AS has_90
    FROM scored GROUP BY 1
)
SELECT c.recovery_reason, c.identity_status, c.status,
       coalesce(array_to_string(b.providers,'+'),'(none)') AS providers,
       count(*) AS fixtures, min(c.kickoff_at)::date AS earliest,
       count(*) FILTER (WHERE r.canonical_fixture_id IS NOT NULL) AS retained_final_report,
       count(*) FILTER (WHERE r.has_90) AS retained_regulation_report
FROM football.product_result_recovery_candidates c
LEFT JOIN bound b ON b.match_id = c.fixture_id
LEFT JOIN retained r ON r.canonical_fixture_id = c.fixture_id
GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;

SELECT f.identity_status, f.status, count(*) AS fixture_rows,
       count(*) FILTER (WHERE m.id IS NULL) AS no_match_registration,
       count(*) FILTER (WHERE m.id IS NOT NULL
           AND (s.start_date IS NULL OR s.end_date IS NULL)) AS no_full_season_range,
       count(*) FILTER (WHERE s.start_date IS NOT NULL AND s.end_date IS NOT NULL
           AND f.kickoff_at::date NOT BETWEEN s.start_date AND s.end_date) AS outside_recorded_range,
       count(*) FILTER (WHERE nullif(btrim(f.round_name),'') IS NULL) AS no_round_label
FROM football.product_fixtures f
LEFT JOIN football.matches m ON m.id = f.fixture_id
LEFT JOIN football.seasons s ON s.id = m.season_id
GROUP BY 1, 2 ORDER BY 1, 2;

SELECT identity_status, forecast_availability, count(*) AS future_fixtures
FROM football.product_effective_fixtures
WHERE kickoff_at >= transaction_timestamp()
GROUP BY 1, 2 ORDER BY 1, 2;
SELECT resolution_status, count(*) AS active_member_records,
       count(DISTINCT representative_fixture_id) AS representatives
FROM football.fixture_identity_resolutions WHERE active GROUP BY 1 ORDER BY 1;

\echo === Recorded recovery and operations ===
SELECT provider_code, outcome, count(*) AS fixture_provider_states,
       sum(attempts) AS accumulated_attempts,
       count(*) FILTER (WHERE next_check_at <= transaction_timestamp()) AS due_timestamp
FROM football.product_result_recovery_state WHERE purpose = 'RECOVERY'
GROUP BY 1, 2 ORDER BY 1, 2;
SELECT provider_code, window_date, requests_used, remaining_requests,
       historical_requests_used, exhausted, last_error ~ '429' AS last_error_mentions_429
FROM football.provider_request_budgets ORDER BY 1, 2;
SELECT sync_type, status, count(*) AS runs, max(requested_at) AS last_requested,
       max(heartbeat_at) AS last_heartbeat
FROM football.product_sync_runs
GROUP BY 1, 2 ORDER BY 1, 2;
SELECT split_part(scope, ':', 1) AS scope_kind, count(*) AS events,
       count(*) FILTER (WHERE published_at IS NULL) AS pending, max(published_at) AS last_published
FROM football.product_events GROUP BY 1 ORDER BY 1;

\echo === Current external decisions and settlement ===
SELECT coalesce(c.policy_version,'(none)') AS policy,
       coalesce(c.classification,p.effective_match_status) AS association,
       p.date_status, coalesce(r.settlement_state,'(none)') AS result, count(*) AS predictions
FROM football.external_prediction_current p
LEFT JOIN football.external_prediction_context_current c USING (prediction_id)
LEFT JOIN football.external_prediction_current_results r USING (prediction_id)
GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;

\echo === Identity-decision footprint and constraints
-- The decision IDs are UUIDv7. Bound the scan using their timestamp prefix.
-- The first occurrence per native and reason in the window has no prior row here.
WITH edge AS (
    SELECT (lpad(to_hex(floor(extract(epoch FROM (transaction_timestamp()-interval '24 hours'))*1000)::bigint),12,'0')
        ||'70008000000000000000')::uuid AS id
), current_day AS (
    SELECT d.* FROM football.product_provider_mapping_decisions d
    WHERE d.decision_id >= (SELECT id FROM edge) AND d.created_at >= transaction_timestamp()-interval '24 hours'
), compared AS (
    SELECT provider_code,disposition,candidate_fixture_id,evidence,
           lag(disposition) OVER native_reason AS last_disposition,
           lag(candidate_fixture_id) OVER native_reason AS last_candidate,
           lag(evidence) OVER native_reason AS last_evidence
    FROM current_day
    WINDOW native_reason AS (PARTITION BY provider_code,provider_match_id,reason ORDER BY created_at,decision_id)
)
SELECT provider_code,count(*) AS decisions,
       count(*) FILTER (WHERE last_disposition=disposition
                        AND last_candidate IS NOT DISTINCT FROM candidate_fixture_id
                        AND last_evidence=evidence) AS repeated_after_first_in_sample
FROM compared GROUP BY 1 ORDER BY 1;
SELECT c.relname, c.reltuples::bigint AS estimated_rows, pg_total_relation_size(c.oid) AS total_bytes
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'football'
  AND c.relname IN ('product_provider_mapping_decisions','product_provider_resource_observations',
                   'product_provider_fixture_observations','product_team_match_history')
ORDER BY 1;
SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint WHERE conrelid = 'football.product_provider_mapping_decisions'::regclass
  AND contype = 'f' ORDER BY 1;
\echo === PR 269 replacement mappings and native closure check
WITH admissions AS MATERIALIZED (
    SELECT entity_type, provider_code, mapping_id, canonical_id
    FROM football.product_identity_admissions
    WHERE reason LIKE 'ProviderMappingEvidenceV2:%' AND disposition='CROSSWALK'
       AND decided_at BETWEEN '2026-11-16 05:51:00+00' AND '2026-11-16 06:28:00+00'
), replacement AS (
    SELECT a.*, old.id AS old_mapping, old.team_id AS old_canonical, n.valid_to IS NULL AS active
    FROM admissions a
    JOIN football.team_provider_mappings n ON a.entity_type='team' AND n.id=a.mapping_id
    JOIN football.team_provider_mappings old ON old.provider_id=n.provider_id
          AND old.provider_team_id=n.provider_team_id AND old.valid_to=n.valid_from
          AND old.valid_to BETWEEN '2026-11-16 05:51:15+00' AND '2026-11-16 06:27:05+00'
    UNION ALL
    SELECT a.*, old.id, old.competition_id, n.valid_to IS NULL
    FROM admissions a
    JOIN football.competition_provider_mappings n ON a.entity_type='competition' AND n.id=a.mapping_id
    JOIN football.competition_provider_mappings old ON old.provider_id=n.provider_id
          AND old.provider_competition_id=n.provider_competition_id
          AND old.provider_competition_scope IN ('',n.provider_competition_scope)
          AND old.valid_to=n.valid_from
          AND old.valid_to BETWEEN '2026-11-16 05:51:15+00' AND '2026-11-16 06:27:05+00'
)
SELECT provider_code,entity_type,count(DISTINCT old_mapping) AS closures,
       count(*) FILTER (WHERE active) AS active_replacement_pairs,
       count(*) FILTER (WHERE football.product_mapping_trusted(entity_type,old_mapping,old_canonical)) AS old_trusted_now,
       count(*) FILTER (WHERE NOT football.product_mapping_trusted(entity_type,mapping_id,canonical_id)) AS new_not_trusted_now
FROM replacement GROUP BY 1,2 ORDER BY 1,2;

SELECT p.code, count(*) AS closed_native_bindings
FROM football.match_provider_mappings m JOIN football.providers p ON p.id = m.provider_id
WHERE m.valid_to BETWEEN '2026-11-16 05:51:15+00' AND '2026-11-16 06:27:05+00'
GROUP BY 1 ORDER BY 1;
COMMIT;
