-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Registers statarea in external_prediction_sources and external_source_settings as an active custom external prediction source. Existing tables, constraints, and running builds are unaffected."}
-- +goose Up
INSERT INTO football.external_prediction_sources
    (source_code, name, base_url, public_predictions, prediction_date_available, login_required,
     paid_content, automated_access_status, adapter_status, known_issues, checked_at)
VALUES
    ('statarea', 'Statarea', 'https://www.statarea.com/predictions', true, true, false, false,
     'ALLOWED_RESEARCH', 'IMPLEMENTED',
     'Server-rendered PHP daily and historical date listings (/predictions/date/YYYY-MM-DD/competition) with main tips and 11 published probability columns.',
     statement_timestamp())
ON CONFLICT (source_code) DO NOTHING;

INSERT INTO football.external_source_settings (source_code, lifecycle, engine)
VALUES
    ('statarea', 'ACTIVE', 'CUSTOM')
ON CONFLICT (source_code) DO NOTHING;

-- +goose Down
-- Keep independently managed registry, qualification evidence, and captures.
SELECT 1;
