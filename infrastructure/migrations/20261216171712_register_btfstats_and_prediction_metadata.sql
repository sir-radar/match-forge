-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Registers btfstats in external_prediction_sources and external_source_settings (CONFIGURING/inactive) and adds nullable source_odds, source_bookmaker, source_published_at, and provider_metadata columns to football.external_predictions. Existing queries and previous builds are unaffected."}
-- +goose Up
ALTER TABLE football.external_predictions
    ADD COLUMN IF NOT EXISTS source_odds numeric(10,4),
    ADD COLUMN IF NOT EXISTS source_bookmaker text,
    ADD COLUMN IF NOT EXISTS source_published_at timestamptz,
    ADD COLUMN IF NOT EXISTS provider_metadata jsonb;

INSERT INTO football.external_prediction_sources
    (source_code, name, base_url, public_predictions, prediction_date_available, login_required,
     paid_content, automated_access_status, adapter_status, known_issues, checked_at)
VALUES
    ('btfstats', 'BTFStats', 'https://www.btfstats.com', true, true, false, true,
     'REVIEW_REQUIRED', 'IMPLEMENTED',
     'Public JSON /ajax/matchesData.php?date=YYYY-MM-DD (allowed in robots.txt); /terms requires licence from info@btfstats.com for copying/transmission. Kept CONFIGURING until personal-use permission/activation is confirmed.',
     statement_timestamp())
ON CONFLICT (source_code) DO NOTHING;

INSERT INTO football.external_source_settings (source_code, lifecycle, engine)
VALUES ('btfstats', 'CONFIGURING', 'CUSTOM')
ON CONFLICT (source_code) DO NOTHING;

-- +goose Down
-- Keep independently managed registry, qualification evidence, and captures.
SELECT 1;
