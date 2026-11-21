-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds nullable publication accounting with an object CHECK, an operational_error flag defaulting to false and an append-only capture evidence table with immutability and publication-fence triggers. No existing row changes; previous builds omit the new columns and never write the new table."}
-- +goose Up
ALTER TABLE football.external_prediction_collection_attempts
    ADD COLUMN publication jsonb CHECK (jsonb_typeof(publication) = 'object'),
    ADD COLUMN operational_error boolean NOT NULL DEFAULT false;

CREATE TABLE football.external_prediction_capture_evidence (
    capture_id uuid PRIMARY KEY REFERENCES football.external_prediction_captures(capture_id),
    collection_attempt_id uuid NOT NULL REFERENCES football.external_prediction_collection_attempts(attempt_id)
        DEFERRABLE INITIALLY DEFERRED,
    original_selection text
);
CREATE INDEX external_capture_evidence_attempt_idx
    ON football.external_prediction_capture_evidence(collection_attempt_id);
CREATE TRIGGER external_immutable BEFORE UPDATE OR DELETE ON football.external_prediction_capture_evidence
    FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER external_no_truncate BEFORE TRUNCATE ON football.external_prediction_capture_evidence
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER external_publication BEFORE INSERT ON football.external_prediction_capture_evidence
    FOR EACH STATEMENT EXECUTE FUNCTION football.check_worker_publication();

-- +goose Down
DROP TABLE football.external_prediction_capture_evidence;
ALTER TABLE football.external_prediction_collection_attempts DROP COLUMN operational_error, DROP COLUMN publication;
