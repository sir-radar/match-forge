-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Registers soccervital, soccervital_ai, and predictz in external_prediction_sources and external_source_settings (inactive until qualified), and registers soccervital in football.providers. Existing tables, constraints, and running builds are unaffected."}
-- +goose Up
INSERT INTO football.external_prediction_sources
    (source_code, name, base_url, public_predictions, prediction_date_available, login_required,
     paid_content, automated_access_status, adapter_status, known_issues, checked_at)
VALUES
    ('soccervital', 'SoccerVital', 'https://www.soccervital.com', true, true, false, false,
     'REVIEW_REQUIRED', 'NOT_IMPLEMENTED',
     'Established mathematical predictions (1X2, Double Chance, O/U 2.5, Correct Score); date window -30..+2 days.',
     statement_timestamp()),
    ('soccervital_ai', 'SoccerVital AI (Beta)', 'https://www.soccervital.com/livescores/', true, true, false, false,
     'REVIEW_REQUIRED', 'NOT_IMPLEMENTED',
     'Separate beta AI prediction model on /livescores/ match pages; governed independently from mathematical model.',
     statement_timestamp()),
    ('predictz', 'PredictZ', 'https://www.predictz.com', true, true, false, false,
     'REVIEW_REQUIRED', 'NOT_IMPLEMENTED',
     'Server-rendered daily and /all-games/ listings; secondary markets are derived from predicted scoreline.',
     statement_timestamp())
ON CONFLICT (source_code) DO NOTHING;

INSERT INTO football.external_source_settings (source_code, lifecycle, engine)
VALUES
    ('soccervital', 'CONFIGURING', 'CUSTOM'),
    ('soccervital_ai', 'CONFIGURING', 'CUSTOM'),
    ('predictz', 'CONFIGURING', 'CUSTOM')
ON CONFLICT (source_code) DO NOTHING;

INSERT INTO football.providers (code, name, source_type)
VALUES ('soccervital', 'SoccerVital', 'http_api')
ON CONFLICT (code) DO NOTHING;

-- +goose Down
-- Keep independently managed registry, qualification evidence, and captures.
SELECT 1;

