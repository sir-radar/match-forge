-- matchforge-release: {"effect":"DATA_MUTATION","previous_build_compatible":true,"reason":"Registers two inactive source codes and changes only unconfigured adapter-required settings. Existing source, prediction and attempt writes keep the same tables and constraints. Both sources stay inactive until qualification."}
-- +goose Up
INSERT INTO football.external_prediction_sources
    (source_code,name,base_url,public_predictions,prediction_date_available,login_required,
     paid_content,automated_access_status,adapter_status,checked_at)
VALUES
    ('freepickz_com','FreePickz','https://freepickz.com',true,true,false,false,
     'REVIEW_REQUIRED','NOT_IMPLEMENTED',statement_timestamp()),
    ('freesupertips_eu','FreeSuperTips','https://freesupertips.eu',true,true,false,false,
     'REVIEW_REQUIRED','NOT_IMPLEMENTED',statement_timestamp())
ON CONFLICT (source_code) DO NOTHING;

INSERT INTO football.external_source_settings (source_code,lifecycle,engine)
VALUES ('freepickz_com','CONFIGURING','CUSTOM'), ('freesupertips_eu','CONFIGURING','CUSTOM')
ON CONFLICT (source_code) DO UPDATE SET lifecycle='CONFIGURING', engine='CUSTOM'
WHERE external_source_settings.lifecycle='CUSTOM_ADAPTER_REQUIRED'
  AND external_source_settings.engine='DECLARATIVE'
  AND external_source_settings.candidate_version IS NULL
  AND external_source_settings.approved_version IS NULL;

-- +goose Down
-- Keep the independently managed registry, qualification evidence and captures.
SELECT 1;
