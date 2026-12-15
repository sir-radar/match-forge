-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Inserts per-line Over/Under Goals canonical market rows (TOTAL_GOALS_1_5 through TOTAL_GOALS_5_5) into football.market_catalogue and marks generic TOTAL_GOALS deprecated while preserving the row for foreign-key and historical audit compatibility. No schema structure or constraint is modified."}
-- +goose Up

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
    'TOTAL_GOALS_1_5',
    'Over/Under 1.5 Goals',
    'GOALS',
    '["O/U 1.5", "Over/Under 1.5", "Total Goals 1.5", "over 1.5", "under 1.5", "ov1.5", "o1.5", "+1.5", "u1.5", "-1.5"]'::jsonb,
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
    'TOTAL_GOALS_2_5',
    'Over/Under 2.5 Goals',
    'GOALS',
    '["O/U 2.5", "Over/Under 2.5", "Total Goals 2.5", "over 2.5", "under 2.5", "ov2.5", "o2.5", "+2.5", "u2.5", "-2.5"]'::jsonb,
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
    'TOTAL_GOALS_3_5',
    'Over/Under 3.5 Goals',
    'GOALS',
    '["O/U 3.5", "Over/Under 3.5", "Total Goals 3.5", "over 3.5", "under 3.5", "ov3.5", "o3.5", "+3.5", "u3.5", "-3.5"]'::jsonb,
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
    'TOTAL_GOALS_4_5',
    'Over/Under 4.5 Goals',
    'GOALS',
    '["O/U 4.5", "Over/Under 4.5", "Total Goals 4.5", "over 4.5", "under 4.5", "ov4.5", "o4.5", "+4.5", "u4.5", "-4.5"]'::jsonb,
    true,
    'PREDICTION_ENABLED',
    false,
    false,
    '["transferable-rolling-goals-poisson-v1"]'::jsonb,
    false,
    '[]'::jsonb,
    now()
),
(
    'TOTAL_GOALS_5_5',
    'Over/Under 5.5 Goals',
    'GOALS',
    '["O/U 5.5", "Over/Under 5.5", "Total Goals 5.5", "over 5.5", "under 5.5", "ov5.5", "o5.5", "+5.5", "u5.5", "-5.5"]'::jsonb,
    true,
    'PREDICTION_ENABLED',
    false,
    false,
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

UPDATE football.market_catalogue
SET
    prediction_enabled = false,
    support_status = 'DEPRECATED',
    deprecated = true,
    producing_models = '[]'::jsonb,
    aliases = '["OVER_UNDER", "Over/Under", "Total goals", "O/U", "Goal line"]'::jsonb,
    inconsistencies = '["Superseded by per-line canonical markets TOTAL_GOALS_1_5 through TOTAL_GOALS_5_5; retained for historical alias and audit compatibility."]'::jsonb,
    updated_at = now()
WHERE market_id = 'TOTAL_GOALS';

-- +goose Down

UPDATE football.market_catalogue
SET
    prediction_enabled = true,
    support_status = 'PREDICTION_ENABLED',
    deprecated = false,
    producing_models = '["transferable-rolling-goals-poisson-v1"]'::jsonb,
    aliases = '["OVER_UNDER", "Over/Under", "Total goals", "O/U", "Goal line", "over 1.5", "over 2.5", "ov2.5", "o2.5", "+2.5", "under 2.5", "u2.5", "-2.5", "under 3.5"]'::jsonb,
    inconsistencies = '["External normalization & reliability only support lines 1.5, 2.5, and 3.5; projection supports 0.5-6.5 and Asian lines."]'::jsonb,
    updated_at = now()
WHERE market_id = 'TOTAL_GOALS';

DELETE FROM football.market_catalogue m
WHERE m.market_id IN (
    'TOTAL_GOALS_1_5',
    'TOTAL_GOALS_2_5',
    'TOTAL_GOALS_3_5',
    'TOTAL_GOALS_4_5',
    'TOTAL_GOALS_5_5'
)
  AND NOT EXISTS (
      SELECT 1 FROM football.market_threshold_overrides o WHERE o.market_id = m.market_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM football.market_threshold_audit_events a WHERE a.market_id = m.market_id
  );
