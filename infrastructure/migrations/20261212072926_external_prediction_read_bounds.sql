-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Replaces football.public_comparison_source with an equivalent body that looks its forecast up by key, adds two read-only functions and one non-unique index on football.external_prediction_context_matches. Results, writes, constraints and triggers are unchanged."}
-- +goose Up

-- External Predictions reads cost one lookup per shown row, however many
-- forecasts and predictions are stored.

-- The current association of one prediction. The only existing index led by
-- prediction_id covers just the first link of each chain.
CREATE INDEX external_context_prediction_idx
    ON football.external_prediction_context_matches (prediction_id);

-- OFFSET 0 keeps the forecast condition inside the lineage view. As a plain join
-- it could not reach the view's UNION ALL, so every call scanned all forecasts
-- and all fixture successors.
--
-- A usable comparison keeps the pre-match forecast selected when it was first
-- published. Unevaluated selections still pick up newly available evidence.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.public_comparison_source(prediction_key uuid)
RETURNS jsonb LANGUAGE sql STABLE SET timezone='UTC' AS $$
    SELECT coalesce(published.manifest,jsonb_build_object(
        'prediction_id',ep.prediction_id,'market',ep.market,'selection',ep.selection,
        'fixture_id',ep.effective_fixture_id,'binding_id',ep.binding_id,'date_status',ep.date_status,
        'forecast_id',candidate.forecast_id,'forecast_payload_sha256',candidate.payload_sha256,
        'probabilities',candidate.probabilities
    ) || CASE WHEN candidate.forecast_id IS NOT NULL THEN '{}'::jsonb ELSE jsonb_build_object(
        'unavailable_reason',CASE
            WHEN ep.market='UNMAPPED' THEN 'MARKET_UNSUPPORTED'
            WHEN ep.effective_fixture_id IS NULL THEN 'NO_VERIFIED_FIXTURE_LINK'
            WHEN fixture.identity_status IS DISTINCT FROM 'VERIFIED' THEN 'FIXTURE_IDENTITY_UNVERIFIED'
            WHEN ep.date_status NOT IN ('VERIFIED','NOT_APPLICABLE') THEN 'SOURCE_DATE_UNVERIFIED'
            ELSE 'NO_PREMATCH_FORECAST'
        END
    ) END)
    FROM football.external_prediction_effective ep
    LEFT JOIN football.product_fixtures fixture ON fixture.fixture_id=ep.effective_fixture_id
    LEFT JOIN LATERAL (
        SELECT input.manifest
        FROM football.product_read_reports report
        CROSS JOIN LATERAL (
            SELECT convert_from(report.input_bytes,'UTF8')::jsonb->'source_manifest' AS manifest,
                   convert_from(report.record_bytes,'UTF8')::jsonb AS result
        ) input
        CROSS JOIN LATERAL (
            SELECT prematch.forecast_id,prematch.fixture_id
            FROM football.product_prematch_forecasts prematch
            WHERE prematch.forecast_id=(input.manifest->>'forecast_id')::uuid
              AND prematch.payload_sha256=input.manifest->>'forecast_payload_sha256'
            OFFSET 0
        ) forecast
        WHERE report.report_kind='COMPARISON' AND report.horizon='LATEST'
          AND report.scope_id=ep.prediction_id
          AND input.manifest->>'fixture_id'=forecast.fixture_id::text
          AND input.result->>'forecast_id'=forecast.forecast_id::text
          AND input.result->>'prediction_id'=ep.prediction_id::text
          AND input.result->>'agreement' IN ('AGREES','WEAK_SUPPORT','DISAGREES')
          AND jsonb_typeof(input.result->'matchforge_probability')='number'
        ORDER BY report.registered_at,report.input_sha256
        LIMIT 1
    ) published ON true
    LEFT JOIN LATERAL (
        SELECT forecast_id,payload_sha256,probabilities
        FROM football.product_prematch_forecasts
        WHERE fixture_id=ep.effective_fixture_id AND fixture.identity_status='VERIFIED'
          AND ep.date_status IN ('VERIFIED','NOT_APPLICABLE')
          AND published.manifest IS NULL
        ORDER BY created_at DESC,forecast_id DESC
        LIMIT 1
    ) candidate ON true
    WHERE ep.prediction_id=prediction_key
$$;
-- +goose StatementEnd

-- Every prediction whose effective fixture can be fixture_key: associated with it
-- directly or with a fixture it succeeds. This is a superset, read from indexes;
-- callers still compare effective_fixture_id.
-- +goose StatementBegin
CREATE FUNCTION football.external_fixture_prediction_ids(fixture_key uuid)
RETURNS SETOF uuid LANGUAGE sql STABLE PARALLEL SAFE ROWS 20 AS $$
    WITH members AS MATERIALIZED (
        SELECT array_append(ARRAY(
            SELECT successor.member_fixture_id FROM football.product_fixture_successors successor
            WHERE successor.successor_fixture_id=fixture_key
        ),fixture_key) AS fixture_ids
    )
    SELECT prediction.prediction_id FROM football.external_predictions prediction
    WHERE prediction.fixture_id=ANY((SELECT fixture_ids FROM members)::uuid[])
    UNION
    SELECT binding.prediction_id FROM football.external_prediction_bindings binding
    WHERE binding.fixture_id=ANY((SELECT fixture_ids FROM members)::uuid[])
    UNION
    SELECT context.prediction_id FROM football.external_prediction_context_matches context
    WHERE context.fixture_id=ANY((SELECT fixture_ids FROM members)::uuid[])
$$;
-- +goose StatementEnd

-- football.external_prediction_current for the given predictions only. The view
-- ranks every stored prediction before any filter applies; here only the given
-- predictions and those sharing their fixtures are ranked. Both must return the
-- same rows; tests/integration/test_migration_20261212072926.py compares them.
-- +goose StatementBegin
CREATE FUNCTION football.external_prediction_current_scoped(scope uuid[])
RETURNS SETOF football.external_prediction_current LANGUAGE sql STABLE ROWS 200 AS $$
    WITH fixtures AS MATERIALIZED (
        SELECT DISTINCT ep.effective_fixture_id
        FROM football.external_prediction_effective ep
        WHERE ep.prediction_id=ANY(scope) AND ep.effective_fixture_id IS NOT NULL
    ), observed AS MATERIALIZED (
        SELECT ep.* FROM football.external_prediction_effective ep
        WHERE ep.prediction_id=ANY(scope||ARRAY(
            SELECT peer.prediction_id FROM fixtures
            CROSS JOIN LATERAL football.external_fixture_prediction_ids(fixtures.effective_fixture_id)
                AS peer(prediction_id)
        ))
    ), ranked AS (
        SELECT ep.*,
            row_number() OVER latest AS revision_rank,
            first_value(ep.selection) OVER latest AS current_selection,
            min(ep.selection) OVER observation IS DISTINCT FROM max(ep.selection) OVER observation
                AS source_revision_conflict
        FROM observed ep
        WINDOW latest AS (
            PARTITION BY ep.source_code,coalesce(ep.effective_fixture_id,ep.prediction_id),ep.market
            ORDER BY ep.last_observed_at DESC,ep.prediction_id DESC
        ), observation AS (
            PARTITION BY ep.source_code,coalesce(ep.effective_fixture_id,ep.prediction_id),
                ep.market,ep.last_observed_at
        )
    ), compared AS (
        SELECT ranked.*,
            max(last_observed_at) FILTER (WHERE selection<>current_selection) OVER (
                PARTITION BY source_code,coalesce(effective_fixture_id,prediction_id),market
            ) AS other_observed_at
        FROM ranked
    )
    SELECT prediction_id,revision_sha256,source_code,source_page,prediction_date,original_date_text,
        collected_at,fixture_id,competition_text,home_team_text,away_team_text,market,selection,
        match_status,source_kickoff_at,source_timezone,provider_code,provider_fixture_id,
        mapping_provenance,effective_fixture_id,effective_match_status,binding_id,last_observed_at,
        date_status,revision_rank,source_revision_conflict,
        coalesce((
            SELECT min(capture.observed_at) FROM football.external_prediction_captures capture
            WHERE capture.prediction_id=compared.prediction_id
              AND capture.observed_at>coalesce(compared.other_observed_at,'-infinity'::timestamptz)
        ),collected_at) AS revision_started_at
    FROM compared WHERE revision_rank=1 AND prediction_id=ANY(scope)
$$;
-- +goose StatementEnd

-- +goose Down
-- The comparison body returns the same values as before, so it stays.
DROP FUNCTION football.external_prediction_current_scoped(uuid[]);
DROP FUNCTION football.external_fixture_prediction_ids(uuid);
DROP INDEX football.external_context_prediction_idx;
