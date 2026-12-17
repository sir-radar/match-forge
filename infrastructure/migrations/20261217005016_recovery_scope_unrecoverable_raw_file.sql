-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Widens recovery_scope_retirements_reason_check and validate_recovery_scope_retirement() to allow UNRECOVERABLE_RAW_FILE on source_snapshots and source_resources; all existing SYNTHETIC_TEST_LINEAGE inserts and reads behave identically."}
-- +goose Up
ALTER TABLE football.recovery_scope_retirements
    DROP CONSTRAINT recovery_scope_retirements_reason_check,
    ADD CONSTRAINT recovery_scope_retirements_reason_check CHECK (
        reason IN ('SYNTHETIC_TEST_LINEAGE', 'UNRECOVERABLE_RAW_FILE')
    );

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.validate_recovery_scope_retirement()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    observed_path text;
    observed_sha256 text;
    synthetic boolean;
BEGIN
    CASE NEW.registration_table
    WHEN 'source_snapshots' THEN
        SELECT manifest_path, manifest_sha256, football.synthetic_test_snapshot(id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.source_snapshots WHERE id = NEW.registration_id;
    WHEN 'source_resources' THEN
        SELECT provider_path, sha256, football.synthetic_test_snapshot(source_snapshot_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.source_resources WHERE id = NEW.registration_id;
    WHEN 'dataset_versions' THEN
        SELECT manifest_path, manifest_sha256, football.synthetic_test_snapshot(source_snapshot_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.dataset_versions WHERE id = NEW.registration_id;
    WHEN 'dataset_files' THEN
        SELECT file.relative_path, file.physical_sha256,
               football.synthetic_test_snapshot(version.source_snapshot_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.dataset_files AS file
        JOIN football.dataset_versions AS version ON version.id = file.dataset_version_id
        WHERE file.id = NEW.registration_id;
    WHEN 'model_artifacts' THEN
        SELECT manifest_path, manifest_sha256
        INTO observed_path, observed_sha256
        FROM football.model_artifacts WHERE id = NEW.registration_id;
        synthetic := football.synthetic_test_model(NEW.registration_id);
    WHEN 'model_artifact_files' THEN
        SELECT relative_path, physical_sha256, football.synthetic_test_model(model_artifact_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.model_artifact_files WHERE id = NEW.registration_id;
    WHEN 'baseline_forecasts' THEN
        SELECT payload_path, payload_sha256, football.synthetic_test_snapshot(source_snapshot_id)
               AND EXISTS (
                   SELECT 1 FROM football.artifact_retirement_events AS retirement
                   WHERE retirement.object_kind = 'FORECAST'
                     AND retirement.object_id = forecast.id
                     AND retirement.retirement_scope = 'TEST_ONLY_HARD_GATE_EXCLUSION'
                     AND retirement.reason = 'SYNTHETIC_TEST_LINEAGE'
               )
        INTO observed_path, observed_sha256, synthetic
        FROM football.baseline_forecasts AS forecast WHERE id = NEW.registration_id;
    WHEN 'sprint2_evaluation_runs' THEN
        SELECT report_path, report_sha256, football.synthetic_test_snapshot(source_snapshot_id)
               AND EXISTS (
                   SELECT 1 FROM football.artifact_retirement_events AS retirement
                   WHERE retirement.object_kind = 'EVALUATION'
                     AND retirement.object_id = evaluation.id
                     AND retirement.retirement_scope = 'TEST_ONLY_HARD_GATE_EXCLUSION'
                     AND retirement.reason = 'SYNTHETIC_TEST_LINEAGE'
               )
        INTO observed_path, observed_sha256, synthetic
        FROM football.sprint2_evaluation_runs AS evaluation WHERE id = NEW.registration_id;
    END CASE;

    IF observed_path IS NULL THEN
        RAISE EXCEPTION 'recovery-scope retirement target is not registered'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF observed_path <> NEW.registered_path OR observed_sha256 <> NEW.registered_sha256 THEN
        RAISE EXCEPTION 'recovery-scope retirement differs from the registration'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.reason = 'SYNTHETIC_TEST_LINEAGE' AND synthetic IS NOT TRUE THEN
        RAISE EXCEPTION 'recovery-scope retirement target lacks synthetic test lineage'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.reason = 'UNRECOVERABLE_RAW_FILE'
       AND NEW.registration_table NOT IN ('source_snapshots', 'source_resources') THEN
        RAISE EXCEPTION 'unrecoverable raw file retirement only applies to source_snapshots or source_resources'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose Down
ALTER TABLE football.recovery_scope_retirements
    DROP CONSTRAINT recovery_scope_retirements_reason_check,
    ADD CONSTRAINT recovery_scope_retirements_reason_check CHECK (
        reason = 'SYNTHETIC_TEST_LINEAGE'
    );

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.validate_recovery_scope_retirement()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    observed_path text;
    observed_sha256 text;
    synthetic boolean;
BEGIN
    CASE NEW.registration_table
    WHEN 'source_snapshots' THEN
        SELECT manifest_path, manifest_sha256, football.synthetic_test_snapshot(id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.source_snapshots WHERE id = NEW.registration_id;
    WHEN 'source_resources' THEN
        SELECT provider_path, sha256, football.synthetic_test_snapshot(source_snapshot_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.source_resources WHERE id = NEW.registration_id;
    WHEN 'dataset_versions' THEN
        SELECT manifest_path, manifest_sha256, football.synthetic_test_snapshot(source_snapshot_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.dataset_versions WHERE id = NEW.registration_id;
    WHEN 'dataset_files' THEN
        SELECT file.relative_path, file.physical_sha256,
               football.synthetic_test_snapshot(version.source_snapshot_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.dataset_files AS file
        JOIN football.dataset_versions AS version ON version.id = file.dataset_version_id
        WHERE file.id = NEW.registration_id;
    WHEN 'model_artifacts' THEN
        SELECT manifest_path, manifest_sha256
        INTO observed_path, observed_sha256
        FROM football.model_artifacts WHERE id = NEW.registration_id;
        synthetic := football.synthetic_test_model(NEW.registration_id);
    WHEN 'model_artifact_files' THEN
        SELECT relative_path, physical_sha256, football.synthetic_test_model(model_artifact_id)
        INTO observed_path, observed_sha256, synthetic
        FROM football.model_artifact_files WHERE id = NEW.registration_id;
    WHEN 'baseline_forecasts' THEN
        SELECT payload_path, payload_sha256, football.synthetic_test_snapshot(source_snapshot_id)
               AND EXISTS (
                   SELECT 1 FROM football.artifact_retirement_events AS retirement
                   WHERE retirement.object_kind = 'FORECAST'
                     AND retirement.object_id = forecast.id
                     AND retirement.retirement_scope = 'TEST_ONLY_HARD_GATE_EXCLUSION'
                     AND retirement.reason = 'SYNTHETIC_TEST_LINEAGE'
               )
        INTO observed_path, observed_sha256, synthetic
        FROM football.baseline_forecasts AS forecast WHERE id = NEW.registration_id;
    WHEN 'sprint2_evaluation_runs' THEN
        SELECT report_path, report_sha256, football.synthetic_test_snapshot(source_snapshot_id)
               AND EXISTS (
                   SELECT 1 FROM football.artifact_retirement_events AS retirement
                   WHERE retirement.object_kind = 'EVALUATION'
                     AND retirement.object_id = evaluation.id
                     AND retirement.retirement_scope = 'TEST_ONLY_HARD_GATE_EXCLUSION'
                     AND retirement.reason = 'SYNTHETIC_TEST_LINEAGE'
               )
        INTO observed_path, observed_sha256, synthetic
        FROM football.sprint2_evaluation_runs AS evaluation WHERE id = NEW.registration_id;
    END CASE;

    IF observed_path IS NULL THEN
        RAISE EXCEPTION 'recovery-scope retirement target is not registered'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF observed_path <> NEW.registered_path OR observed_sha256 <> NEW.registered_sha256 THEN
        RAISE EXCEPTION 'recovery-scope retirement differs from the registration'
            USING ERRCODE = 'check_violation';
    END IF;
    IF synthetic IS NOT TRUE THEN
        RAISE EXCEPTION 'recovery-scope retirement target lacks synthetic test lineage'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
