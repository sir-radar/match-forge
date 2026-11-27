-- matchforge-release: {"effect":"BEHAVIOR_CHANGE","previous_build_compatible":false,"reason":"Previous settlement workers can insert PENDING or an unproven replacement after a final. These writes must fail after migration. First settlement, normal ingestion and report writes remain compatible."}
-- +goose Up

ALTER TABLE football.external_prediction_refresh_work
    ADD COLUMN verification_reason text,
    ADD COLUMN failure_count integer NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    ADD COLUMN retry_at timestamptz NOT NULL DEFAULT '-infinity';

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.sync_run_lanes(sync_type text, parameters jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN sync_type='EXTERNAL_PREDICTION_SETTLEMENT' AND parameters->>'pending_only'='true'
            THEN ARRAY['EXTERNAL_SETTLEMENT_QUEUE']
        WHEN sync_type IN ('MANUAL_BACKUP','STORAGE_LIFECYCLE')
            THEN football.sync_run_lanes(sync_type)||ARRAY['EXTERNAL_SETTLEMENT_QUEUE']
        WHEN sync_type='EXTERNAL_PREDICTIONS' AND nullif(parameters->>'source','') IS NOT NULL
            THEN ARRAY['EXTERNAL_SOURCE:' || (parameters->>'source')]
        WHEN sync_type='OFFICIAL_SOURCES' AND nullif(parameters->>'official_scope','') IS NOT NULL
            THEN ARRAY['OFFICIAL_SOURCE:' || (parameters->>'source') || '/' || (parameters->>'official_scope')]
        WHEN sync_type='OFFICIAL_SOURCES'
            THEN ARRAY['OFFICIAL_SOURCES:' || coalesce(nullif(parameters->>'source_operation',''), 'catalog')]
        ELSE football.sync_run_lanes(sync_type)
    END
$$;
-- +goose StatementEnd

CREATE INDEX external_settlement_pending_idx
    ON football.external_prediction_refresh_work (retry_at, requested_at, prediction_id)
    WHERE generation>completed_generation;

-- A notification is a wakeup only. The durable queue is checked again on
-- startup and periodically if a listener is disconnected.
-- +goose StatementBegin
CREATE FUNCTION football.notify_external_settlement_ready() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('matchforge_external_settlement', '');
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER external_settlement_work_created
    AFTER INSERT ON football.external_prediction_refresh_work
    FOR EACH ROW WHEN (NEW.generation>NEW.completed_generation)
    EXECUTE FUNCTION football.notify_external_settlement_ready();
CREATE TRIGGER external_settlement_work_requested
    AFTER UPDATE ON football.external_prediction_refresh_work
    FOR EACH ROW WHEN (OLD.generation=OLD.completed_generation AND NEW.generation>NEW.completed_generation)
    EXECUTE FUNCTION football.notify_external_settlement_ready();

CREATE INDEX external_accepted_result_idx ON football.external_prediction_result_revisions
    (prediction_id, revision_sequence DESC NULLS LAST, settled_at DESC, result_revision_id DESC)
    WHERE settlement_state IN ('WON','LOST','VOID');

CREATE VIEW football.external_prediction_accepted_results AS
SELECT DISTINCT ON (prediction_id) *
FROM football.external_prediction_result_revisions
WHERE settlement_state IN ('WON','LOST','VOID')
ORDER BY prediction_id, revision_sequence DESC NULLS LAST, settled_at DESC, result_revision_id DESC;

CREATE OR REPLACE VIEW football.external_prediction_current_results AS
SELECT * FROM football.external_prediction_accepted_results
UNION ALL
SELECT result.*
FROM football.external_prediction_latest_results result
JOIN football.external_prediction_refresh_work work USING (prediction_id)
WHERE result.settlement_state='PENDING' AND work.generation=work.completed_generation
  AND NOT EXISTS (
      SELECT 1 FROM football.external_prediction_accepted_results accepted
      WHERE accepted.prediction_id=result.prediction_id
  );

-- Verification changes have their own event. The accepted revision stays fixed.
-- +goose StatementBegin
CREATE FUNCTION football.stage_external_settlement_verification() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.stage_product_events(jsonb_build_array(jsonb_build_object(
        'scope','predictions','entity_type','prediction','entity_id',NEW.prediction_id,
        'changes',jsonb_build_array('settlement_verification'),'invalidates',jsonb_build_array('predictions'))));
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER external_settlement_verification_changed
    AFTER UPDATE ON football.external_prediction_refresh_work
    FOR EACH ROW WHEN (NEW.verification_reason IS DISTINCT FROM OLD.verification_reason)
    EXECUTE FUNCTION football.stage_external_settlement_verification();

-- A correction must refer to the same verified occurrence as the accepted
-- result and the current eligible canonical history decision.
-- +goose StatementBegin
CREATE FUNCTION football.external_settlement_correction_source(
    prediction_key uuid, accepted_key uuid, home smallint, away smallint
) RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT snapshot.id
    FROM football.external_prediction_effective prediction
    JOIN football.external_prediction_accepted_results accepted USING (prediction_id)
    JOIN football.product_fixtures fixture ON fixture.fixture_id=prediction.effective_fixture_id
    LEFT JOIN LATERAL football.official_result_in_force(fixture.fixture_id) official
        ON (official.home_score,official.away_score)=(home,away)
    LEFT JOIN LATERAL football.product_eligible_fixture_history_at(
        statement_timestamp(), ARRAY[fixture.fixture_id]
    ) history ON (history.home_goals,history.away_goals)=(home,away)
        AND (history.home_team_id,history.away_team_id,history.kickoff_at)
            =(fixture.home_team_id,fixture.away_team_id,fixture.kickoff_at)
    JOIN football.source_snapshots snapshot
        ON snapshot.id=coalesce(official.source_snapshot_id,history.source_snapshot_id)
        AND snapshot.status='validated' AND snapshot.acquired_at<=statement_timestamp()
    WHERE prediction.prediction_id=prediction_key AND accepted.result_revision_id=accepted_key
      AND prediction.effective_match_status IN ('MATCHED','CONTEXTUAL')
      AND prediction.date_status IN ('VERIFIED','NOT_APPLICABLE')
      AND fixture.identity_status='VERIFIED' AND fixture.status='FINISHED'
      AND fixture.result_score_basis IN ('REGULATION_90','UNKNOWN')
      AND (fixture.home_score,fixture.away_score)=(home,away)
      AND (accepted.home_score,accepted.away_score) IS DISTINCT FROM (home,away)
      AND NOT EXISTS (
          SELECT 1 FROM football.product_result_quarantines quarantine
          WHERE quarantine.fixture_id=fixture.fixture_id AND quarantine.released_at IS NULL
      )
      AND (official.source_snapshot_id IS NOT NULL OR (
          fixture.kickoff_at<statement_timestamp() AND NOT EXISTS (
              SELECT 1 FROM football.product_source_result_conflicts conflict
              WHERE conflict.canonical_match_id=fixture.fixture_id
          )
      ))
      AND coalesce(accepted.evidence->>'result_fixture_id',
          (SELECT context.fixture_id::text FROM football.external_prediction_context_matches context
           WHERE context.prediction_id=prediction_key
             AND context.context_match_id::text=accepted.evidence->>'context_match_id'),
          (SELECT binding.fixture_id::text FROM football.external_prediction_bindings binding
           WHERE binding.prediction_id=prediction_key AND binding.decided_at<=accepted.settled_at
           ORDER BY binding.decided_at DESC,binding.binding_id DESC LIMIT 1),
          prediction.fixture_id::text
      )=fixture.fixture_id::text
      AND accepted.evidence->>'fixture_association' IS DISTINCT FROM 'VERIFIED_PROVIDER_ONLY'
$$;
-- +goose StatementEnd

-- Serialize writers even when a caller bypasses the application work queue.
-- Previous append-only guards still protect UPDATE, DELETE and TRUNCATE.
-- +goose StatementBegin
CREATE FUNCTION football.guard_external_settlement_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    accepted football.external_prediction_result_revisions%ROWTYPE;
    latest football.external_prediction_result_revisions%ROWTYPE;
    correction jsonb := NEW.evidence->'correction';
    snapshot_id uuid;
    selection_won boolean;
BEGIN
    PERFORM 1 FROM football.external_predictions WHERE prediction_id=NEW.prediction_id FOR NO KEY UPDATE;
    SELECT * INTO latest FROM football.external_prediction_latest_results WHERE prediction_id=NEW.prediction_id;
    IF NEW.previous_result_revision_id IS DISTINCT FROM latest.result_revision_id
       OR NEW.revision_sequence IS DISTINCT FROM coalesce(latest.revision_sequence,0)+1
       OR NEW.settled_at<latest.settled_at THEN
        RAISE EXCEPTION 'external settlement revision must extend the current sequence'
            USING ERRCODE='23514';
    END IF;
    SELECT * INTO accepted FROM football.external_prediction_accepted_results
        WHERE prediction_id=NEW.prediction_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    IF NEW.settlement_state NOT IN ('WON','LOST') OR NEW.settlement_state=accepted.settlement_state
       OR NEW.fixture_status<>'FINISHED' OR NEW.score_basis<>'REGULATION_90' THEN
        RAISE EXCEPTION 'accepted external settlement requires an outcome-changing correction'
            USING ERRCODE='23514';
    END IF;

    snapshot_id := football.external_settlement_correction_source(
        NEW.prediction_id, accepted.result_revision_id, NEW.home_score, NEW.away_score
    );
    -- Verify the requested outcome against the immutable selection. A worker
    -- cannot use a real score-only correction to fabricate an outcome change.
    SELECT CASE market||':'||selection
        WHEN 'RESULT_1X2:HOME_WIN' THEN NEW.home_score>NEW.away_score
        WHEN 'RESULT_1X2:DRAW' THEN NEW.home_score=NEW.away_score
        WHEN 'RESULT_1X2:AWAY_WIN' THEN NEW.away_score>NEW.home_score
        WHEN 'DOUBLE_CHANCE:HOME_OR_DRAW' THEN NEW.home_score>=NEW.away_score
        WHEN 'DOUBLE_CHANCE:DRAW_OR_AWAY' THEN NEW.away_score>=NEW.home_score
        WHEN 'TOTAL_GOALS:TOTAL_OVER_1_5' THEN NEW.home_score+NEW.away_score>1
        WHEN 'TOTAL_GOALS:TOTAL_OVER_2_5' THEN NEW.home_score+NEW.away_score>2
        WHEN 'TOTAL_GOALS:TOTAL_UNDER_2_5' THEN NEW.home_score+NEW.away_score<=2
        WHEN 'TOTAL_GOALS:TOTAL_UNDER_3_5' THEN NEW.home_score+NEW.away_score<=3
        WHEN 'BTTS:BTTS_YES' THEN NEW.home_score>0 AND NEW.away_score>0
    END INTO selection_won
    FROM football.external_predictions WHERE prediction_id=NEW.prediction_id;

    IF snapshot_id IS NULL
       OR selection_won IS DISTINCT FROM (NEW.settlement_state='WON')
       OR correction->>'source_snapshot_id' IS DISTINCT FROM snapshot_id::text
       OR correction->>'accepted_result_revision_id' IS DISTINCT FROM accepted.result_revision_id::text
       OR correction->>'previous_state' IS DISTINCT FROM accepted.settlement_state
       OR correction->'previous_score' IS DISTINCT FROM jsonb_build_array(accepted.home_score,accepted.away_score)
       OR correction->>'previous_score_basis' IS DISTINCT FROM accepted.score_basis THEN
        RAISE EXCEPTION 'external settlement correction lacks verified canonical evidence'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER external_settlement_transition
    BEFORE INSERT ON football.external_prediction_result_revisions
    FOR EACH ROW EXECUTE FUNCTION football.guard_external_settlement_transition();

-- Operational census reads the same accepted projection as the API. Legacy
-- regressions and repeated final outcomes are retained as audit evidence.
CREATE VIEW football.external_settlement_integrity AS
SELECT prediction.prediction_id,prediction.prediction_date,prediction.source_code,
    accepted.result_revision_id AS accepted_revision_id,accepted.settlement_state AS accepted_state,
    latest.result_revision_id AS latest_revision_id,latest.settlement_state AS latest_state,
    coalesce(work.generation>work.completed_generation,false) AS queued,
    work.requested_at,work.failure_count,work.verification_reason,
    CASE
        WHEN accepted.prediction_id IS NOT NULL AND latest.settlement_state='PENDING'
            THEN 'LEGACY_FINAL_TO_PENDING'
        WHEN work.verification_reason IS NOT NULL THEN 'VERIFICATION_NEEDED'
        WHEN accepted.prediction_id IS NOT NULL THEN 'FINAL'
        WHEN work.generation>work.completed_generation THEN 'QUEUED'
        ELSE 'PENDING'
    END AS disposition
FROM football.external_predictions prediction
LEFT JOIN football.external_prediction_accepted_results accepted USING (prediction_id)
LEFT JOIN football.external_prediction_latest_results latest USING (prediction_id)
LEFT JOIN football.external_prediction_refresh_work work USING (prediction_id);

CREATE INDEX product_comparison_first_published_idx
    ON football.product_read_reports (scope_id,registered_at,input_sha256)
    WHERE report_kind='COMPARISON' AND horizon='LATEST';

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
        JOIN football.product_prematch_forecasts forecast
          ON forecast.forecast_id=(input.manifest->>'forecast_id')::uuid
         AND forecast.payload_sha256=input.manifest->>'forecast_payload_sha256'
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

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    RAISE EXCEPTION 'accepted settlement protections must stay in force; roll forward';
END $$;
-- +goose StatementEnd
