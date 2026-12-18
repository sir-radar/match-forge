-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Seeds EXCLUDED_TOTAL_GOALS, EXCLUDED_HOME_GOALS, and EXCLUDED_AWAY_GOALS into football.market_catalogue and adds min_recommended_odds (default 1.08) to football.market_threshold_global_settings. Previous builds ignore the new column and rows safely."}
-- +goose Up

ALTER TABLE football.market_threshold_global_settings
    ADD COLUMN IF NOT EXISTS min_recommended_odds numeric(6,2) NOT NULL DEFAULT 1.08
    CHECK (min_recommended_odds >= 1.01 AND min_recommended_odds <= 100.00);

INSERT INTO football.market_catalogue (
    market_id,
    display_name,
    category,
    aliases,
    prediction_enabled,
    support_status,
    external_normalization_supported,
    settlement_supported,
    producing_models,
    deprecated,
    inconsistencies,
    updated_at
) VALUES
(
    'EXCLUDED_TOTAL_GOALS',
    'Excluded Number of Goals',
    'GOALS',
    '["excluded_total_goals", "Excluded Number of Goals", "Excluded Goals", "Excluded Total Goals"]'::jsonb,
    true,
    'PREDICTION_ENABLED',
    true,
    true,
    '["transferable-rolling-goals-poisson-v1"]'::jsonb,
    false,
    '[]'::jsonb,
    now()
),
(
    'EXCLUDED_HOME_GOALS',
    'Excluded Number of Goals - Home',
    'GOALS',
    '["excluded_home_goals", "Excluded Number of Goals - Home", "Excluded Goals - Home", "Excluded Home Goals", "Home Excluded Goals"]'::jsonb,
    true,
    'PREDICTION_ENABLED',
    true,
    true,
    '["transferable-rolling-goals-poisson-v1"]'::jsonb,
    false,
    '[]'::jsonb,
    now()
),
(
    'EXCLUDED_AWAY_GOALS',
    'Excluded Number of Goals - Away',
    'GOALS',
    '["excluded_away_goals", "Excluded Number of Goals - Away", "Excluded Goals - Away", "Excluded Away Goals", "Away Excluded Goals"]'::jsonb,
    true,
    'PREDICTION_ENABLED',
    true,
    true,
    '["transferable-rolling-goals-poisson-v1"]'::jsonb,
    false,
    '[]'::jsonb,
    now()
)
ON CONFLICT (market_id) DO UPDATE SET
    display_name = EXCLUDED.display_name,
    category = EXCLUDED.category,
    aliases = EXCLUDED.aliases,
    prediction_enabled = EXCLUDED.prediction_enabled,
    support_status = EXCLUDED.support_status,
    external_normalization_supported = EXCLUDED.external_normalization_supported,
    settlement_supported = EXCLUDED.settlement_supported,
    producing_models = EXCLUDED.producing_models,
    deprecated = EXCLUDED.deprecated,
    inconsistencies = EXCLUDED.inconsistencies,
    updated_at = now();

-- +goose Down

ALTER TABLE football.market_threshold_global_settings
    DROP COLUMN IF EXISTS min_recommended_odds;

DELETE FROM football.market_catalogue m
WHERE m.market_id IN (
    'EXCLUDED_TOTAL_GOALS',
    'EXCLUDED_HOME_GOALS',
    'EXCLUDED_AWAY_GOALS'
)
  AND NOT EXISTS (
      SELECT 1 FROM football.market_threshold_overrides o WHERE o.market_id = m.market_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM football.market_threshold_audit_events a WHERE a.market_id = m.market_id
  );
