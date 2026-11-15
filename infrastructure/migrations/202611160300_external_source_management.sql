-- +goose Up
CREATE TABLE football.external_source_settings (
    source_code text PRIMARY KEY REFERENCES football.external_prediction_sources(source_code),
    lifecycle text NOT NULL CHECK (lifecycle IN (
        'DRAFT','CONFIGURING','CUSTOM_ADAPTER_REQUIRED','ACTIVE','PAUSED','RETIRED'
    )),
    engine text NOT NULL CHECK (engine IN ('DECLARATIVE','CUSTOM','MANUAL','UNAVAILABLE')),
    candidate_version integer,
    approved_version integer,
    rights_review text,
    reviewed_at timestamptz,
    schedule_hour integer CHECK (schedule_hour BETWEEN 0 AND 23),
    CHECK (lifecycle <> 'ACTIVE' OR engine <> 'DECLARATIVE' OR approved_version IS NOT NULL)
);

CREATE TABLE football.external_source_versions (
    source_code text NOT NULL REFERENCES football.external_source_settings(source_code),
    version integer NOT NULL CHECK (version > 0),
    configuration jsonb NOT NULL CHECK (jsonb_typeof(configuration) = 'object'),
    origin text NOT NULL CHECK (origin IN ('DETECTED','OWNER','RESTORED')),
    evidence text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (source_code, version)
);

ALTER TABLE football.external_source_settings
    ADD FOREIGN KEY (source_code,candidate_version)
        REFERENCES football.external_source_versions(source_code,version),
    ADD FOREIGN KEY (source_code,approved_version)
        REFERENCES football.external_source_versions(source_code,version);

CREATE TABLE football.external_source_reviews (
    review_id uuid PRIMARY KEY DEFAULT uuidv7(),
    source_code text NOT NULL REFERENCES football.external_source_settings(source_code),
    configuration_version integer,
    sync_run_id uuid UNIQUE,
    operation text NOT NULL CHECK (operation IN ('INSPECT','TEST')),
    prediction_date date,
    status text NOT NULL CHECK (status IN (
        'CANDIDATE','CUSTOM_ADAPTER_REQUIRED','PASSED','FAILED'
    )),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (source_code,configuration_version)
        REFERENCES football.external_source_versions(source_code,version),
    CHECK ((operation='TEST') = (prediction_date IS NOT NULL))
);
CREATE INDEX external_source_review_history_idx
    ON football.external_source_reviews(source_code,recorded_at DESC,review_id DESC);
CREATE INDEX external_source_version_tests_idx
    ON football.external_source_reviews(source_code,configuration_version,prediction_date)
    WHERE operation='TEST';

CREATE TABLE football.external_source_lifecycle_events (
    event_id uuid PRIMARY KEY DEFAULT uuidv7(),
    source_code text NOT NULL REFERENCES football.external_source_settings(source_code),
    action text NOT NULL,
    configuration_version integer,
    reason text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (source_code,configuration_version)
        REFERENCES football.external_source_versions(source_code,version)
);
CREATE INDEX external_source_lifecycle_history_idx
    ON football.external_source_lifecycle_events(source_code,recorded_at DESC,event_id DESC);

INSERT INTO football.external_source_settings(source_code,lifecycle,engine)
SELECT source_code,
    CASE WHEN source_code='manual_import' THEN 'ACTIVE'
         WHEN source_code IN ('r2bet','tips1960','slybet','matchoutlook')
            AND adapter_status='ENABLED' THEN 'ACTIVE'
         ELSE 'PAUSED' END,
    CASE WHEN source_code='manual_import' THEN 'MANUAL'
         WHEN source_code IN ('r2bet','tips1960','slybet','matchoutlook') THEN 'CUSTOM'
         ELSE 'UNAVAILABLE' END
FROM football.external_prediction_sources;

ALTER TABLE football.external_prediction_collection_attempts
    ADD COLUMN configuration_version integer,
    ADD COLUMN elapsed_ms integer CHECK (elapsed_ms >= 0),
    ADD COLUMN requests integer CHECK (requests >= 0),
    ADD COLUMN response_bytes bigint CHECK (response_bytes >= 0),
    ADD COLUMN pages integer CHECK (pages >= 0),
    ADD COLUMN detected integer CHECK (detected >= 0),
    ADD COLUMN accepted integer CHECK (accepted >= 0),
    ADD COLUMN rejected jsonb CHECK (jsonb_typeof(rejected) = 'object'),
    ADD COLUMN duplicates integer CHECK (duplicates >= 0),
    ADD COLUMN conflicts integer CHECK (conflicts >= 0),
    ADD COLUMN sync_run_id uuid,
    ADD FOREIGN KEY (source_code,configuration_version)
        REFERENCES football.external_source_versions(source_code,version);
CREATE UNIQUE INDEX external_collection_sync_attempt_idx
    ON football.external_prediction_collection_attempts(source_code,prediction_date,sync_run_id)
    WHERE sync_run_id IS NOT NULL;

-- +goose StatementBegin
DO $$ DECLARE name text; BEGIN
    FOREACH name IN ARRAY ARRAY['external_source_versions','external_source_reviews',
        'external_source_lifecycle_events'] LOOP
        EXECUTE format('CREATE TRIGGER external_immutable BEFORE UPDATE OR DELETE ON football.%I
            FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable()',name);
        EXECUTE format('CREATE TRIGGER external_no_truncate BEFORE TRUNCATE ON football.%I
            FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable()',name);
        EXECUTE format('CREATE TRIGGER external_publication BEFORE INSERT ON football.%I
            FOR EACH STATEMENT EXECUTE FUNCTION football.check_worker_publication()',name);
    END LOOP;
END $$;
-- +goose StatementEnd

-- +goose Down
ALTER TABLE football.external_prediction_collection_attempts
    DROP COLUMN configuration_version, DROP COLUMN elapsed_ms, DROP COLUMN requests,
    DROP COLUMN response_bytes, DROP COLUMN pages, DROP COLUMN detected, DROP COLUMN accepted,
    DROP COLUMN rejected, DROP COLUMN duplicates, DROP COLUMN conflicts, DROP COLUMN sync_run_id;
DROP TABLE football.external_source_lifecycle_events, football.external_source_reviews;
ALTER TABLE football.external_source_settings
    DROP CONSTRAINT external_source_settings_source_code_candidate_version_fkey,
    DROP CONSTRAINT external_source_settings_source_code_approved_version_fkey;
DROP TABLE football.external_source_versions, football.external_source_settings;
