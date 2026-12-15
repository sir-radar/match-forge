-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds append-only football.market_alias_overrides and football.external_prediction_market_resolutions tables with CHECK/FK constraints, updates football.external_prediction_effective view to project resolved market/selection while preserving external_predictions immutability, and inserts/updates football.market_catalogue external support flags. Existing reads and writes remain compatible."}
-- +goose Up

CREATE TABLE IF NOT EXISTS football.market_alias_overrides (
    override_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    raw_label text NOT NULL CHECK (btrim(raw_label) <> ''),
    normalized_key text NOT NULL CHECK (btrim(normalized_key) <> ''),
    provider_code text,
    canonical_market_id text NOT NULL REFERENCES football.market_catalogue(market_id),
    canonical_selection text NOT NULL CHECK (btrim(canonical_selection) <> ''),
    action text NOT NULL DEFAULT 'MAP' CHECK (action IN ('MAP', 'REJECT_UNSUPPORTED')),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    actor text NOT NULL DEFAULT 'admin' CHECK (btrim(actor) <> ''),
    previous_override_id uuid REFERENCES football.market_alias_overrides(override_id),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS market_alias_overrides_active_uidx
    ON football.market_alias_overrides (normalized_key, COALESCE(provider_code, ''))
    WHERE active;

CREATE TABLE IF NOT EXISTS football.external_prediction_market_resolutions (
    resolution_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    prediction_id uuid NOT NULL REFERENCES football.external_predictions(prediction_id),
    previous_resolution_id uuid REFERENCES football.external_prediction_market_resolutions(resolution_id),
    original_market text NOT NULL,
    original_selection text NOT NULL,
    canonical_market_id text NOT NULL,
    canonical_selection text NOT NULL,
    basis text NOT NULL CHECK (basis IN ('AUTO_TAXONOMY', 'ALIAS_OVERRIDE', 'ADMIN_RECTIFICATION')),
    approved_immutable boolean NOT NULL DEFAULT false,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evidence) = 'object'),
    decided_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS external_prediction_market_resolutions_latest_idx
    ON football.external_prediction_market_resolutions (prediction_id, decided_at DESC, resolution_id DESC);

CREATE OR REPLACE VIEW football.external_prediction_effective AS
SELECT ep.prediction_id,
    ep.revision_sha256,
    ep.source_code,
    ep.source_page,
    ep.prediction_date,
    ep.original_date_text,
    ep.collected_at,
    ep.fixture_id,
    ep.competition_text,
    ep.home_team_text,
    ep.away_team_text,
    COALESCE(market_res.canonical_market_id, ep.market) AS market,
    COALESCE(market_res.canonical_selection, ep.selection) AS selection,
    ep.match_status,
    ep.source_kickoff_at,
    ep.source_timezone,
    ep.provider_code,
    ep.provider_fixture_id,
    ep.mapping_provenance,
    COALESCE(football.external_fixture_representative(association.fixture_id), association.fixture_id) AS effective_fixture_id,
        CASE
            WHEN COALESCE(binding.fixture_id,
            CASE
                WHEN binding.binding_id IS NULL THEN ep.fixture_id
                ELSE NULL::uuid
            END) IS NULL AND context.fixture_id IS NOT NULL THEN 'CONTEXTUAL'::text
            ELSE COALESCE(binding.match_status, ep.match_status)
        END AS effective_match_status,
    binding.binding_id,
    COALESCE(( SELECT max(capture.observed_at) AS max
           FROM football.external_prediction_captures capture
          WHERE capture.prediction_id = ep.prediction_id), ep.collected_at) AS last_observed_at,
    COALESCE(review.date_status,
        CASE
            WHEN ep.source_code = ANY (ARRAY['r2bet'::text, 'tips1960'::text]) THEN 'UNKNOWN'::text
            ELSE 'NOT_APPLICABLE'::text
        END) AS date_status
   FROM football.external_predictions ep
     LEFT JOIN LATERAL ( SELECT r.canonical_market_id,
            r.canonical_selection
           FROM football.external_prediction_market_resolutions r
          WHERE r.prediction_id = ep.prediction_id
          ORDER BY r.decided_at DESC, r.resolution_id DESC
         LIMIT 1) market_res ON true
     LEFT JOIN LATERAL ( SELECT b.binding_id,
            b.prediction_id,
            b.previous_binding_id,
            b.fixture_id,
            b.mapping_id,
            b.match_status,
            b.evidence,
            b.decided_at
           FROM football.external_prediction_bindings b
          WHERE b.prediction_id = ep.prediction_id AND NOT (EXISTS ( SELECT 1
                   FROM football.external_prediction_bindings successor
                  WHERE successor.previous_binding_id = b.binding_id))) binding ON true
     LEFT JOIN football.external_prediction_context_current context ON context.prediction_id = ep.prediction_id
     CROSS JOIN LATERAL ( SELECT COALESCE(binding.fixture_id,
                CASE
                    WHEN binding.binding_id IS NULL THEN ep.fixture_id
                    ELSE NULL::uuid
                END, context.fixture_id) AS fixture_id) association
     LEFT JOIN football.external_prediction_date_reviews review ON review.prediction_id = ep.prediction_id;

INSERT INTO football.market_catalogue (
    market_id, display_name, category, aliases, prediction_enabled,
    support_status, external_normalization_supported, settlement_supported,
    producing_models, deprecated, inconsistencies, updated_at
) VALUES
(
    'WIN_BOTH_HALVES',
    'Team to Win Both Halves',
    'HALVES',
    '["HWBH", "AWBH", "Home Win Both Halves", "Away Win Both Halves"]'::jsonb,
    false, 'RECOGNIZED_ONLY', true, true, '[]'::jsonb, false, '[]'::jsonb, now()
),
(
    'YELLOW_CARDS',
    'Yellow Cards Over/Under',
    'CARDS',
    '["Yellow Cards", "Total Yellow Cards"]'::jsonb,
    false, 'RECOGNIZED_ONLY', true, true, '[]'::jsonb, false, '[]'::jsonb, now()
),
(
    'NO_GOAL_SCORER',
    'No Goal Scorer',
    'GOAL_TIMING',
    '["No Goal Scorer", "No Goal"]'::jsonb,
    false, 'RECOGNIZED_ONLY', true, true, '[]'::jsonb, false, '[]'::jsonb, now()
),
(
    'PENALTY_AWARDED',
    'Penalty Awarded',
    'GOAL_TIMING',
    '["Penalty Awarded", "Penalty in Match"]'::jsonb,
    false, 'RECOGNIZED_ONLY', true, false, '[]'::jsonb, false, '[]'::jsonb, now()
)
ON CONFLICT (market_id) DO UPDATE SET
    external_normalization_supported = EXCLUDED.external_normalization_supported,
    settlement_supported = EXCLUDED.settlement_supported,
    updated_at = now();

UPDATE football.market_catalogue
SET external_normalization_supported = true,
    settlement_supported = true,
    updated_at = now()
WHERE market_id IN (
    'DRAW_NO_BET', 'HOME_NO_BET', 'AWAY_NO_BET',
    'FIRST_HALF_RESULT', 'SECOND_HALF_RESULT',
    'FIRST_HALF_TOTALS', 'SECOND_HALF_TOTALS',
    'FIRST_HALF_BTTS', 'SECOND_HALF_BTTS',
    'WIN_EITHER_HALF', 'SCORE_BOTH_HALVES', 'HT_FT', 'HIGHEST_SCORING_HALF',
    'TEAM_GOALS', 'ODD_EVEN_GOALS', 'EXACT_TOTAL_GOALS', 'GOAL_RANGE',
    'CLEAN_SHEET', 'TEAM_TO_SCORE', 'WIN_TO_NIL', 'WINNING_MARGIN',
    'ASIAN_GOAL_HANDICAP', 'EUROPEAN_GOAL_HANDICAP',
    'RESULT_BTTS', 'RESULT_GOALS', 'DOUBLE_CHANCE_BTTS', 'DOUBLE_CHANCE_GOALS', 'GOALS_BTTS',
    'CORNERS_TOTAL', 'CORNERS_TEAM', 'CORNERS_HANDICAP', 'CORNER_1X2', 'CORNERS_RANGE',
    'CARDS_TOTAL', 'CARDS_TEAM', 'RED_CARDS', 'CARDS_HANDICAP'
);

-- +goose Down

CREATE OR REPLACE VIEW football.external_prediction_effective AS
SELECT ep.prediction_id,
    ep.revision_sha256,
    ep.source_code,
    ep.source_page,
    ep.prediction_date,
    ep.original_date_text,
    ep.collected_at,
    ep.fixture_id,
    ep.competition_text,
    ep.home_team_text,
    ep.away_team_text,
    ep.market,
    ep.selection,
    ep.match_status,
    ep.source_kickoff_at,
    ep.source_timezone,
    ep.provider_code,
    ep.provider_fixture_id,
    ep.mapping_provenance,
    COALESCE(football.external_fixture_representative(association.fixture_id), association.fixture_id) AS effective_fixture_id,
        CASE
            WHEN COALESCE(binding.fixture_id,
            CASE
                WHEN binding.binding_id IS NULL THEN ep.fixture_id
                ELSE NULL::uuid
            END) IS NULL AND context.fixture_id IS NOT NULL THEN 'CONTEXTUAL'::text
            ELSE COALESCE(binding.match_status, ep.match_status)
        END AS effective_match_status,
    binding.binding_id,
    COALESCE(( SELECT max(capture.observed_at) AS max
           FROM football.external_prediction_captures capture
          WHERE capture.prediction_id = ep.prediction_id), ep.collected_at) AS last_observed_at,
    COALESCE(review.date_status,
        CASE
            WHEN ep.source_code = ANY (ARRAY['r2bet'::text, 'tips1960'::text]) THEN 'UNKNOWN'::text
            ELSE 'NOT_APPLICABLE'::text
        END) AS date_status
   FROM football.external_predictions ep
     LEFT JOIN LATERAL ( SELECT b.binding_id,
            b.prediction_id,
            b.previous_binding_id,
            b.fixture_id,
            b.mapping_id,
            b.match_status,
            b.evidence,
            b.decided_at
           FROM football.external_prediction_bindings b
          WHERE b.prediction_id = ep.prediction_id AND NOT (EXISTS ( SELECT 1
                   FROM football.external_prediction_bindings successor
                  WHERE successor.previous_binding_id = b.binding_id))) binding ON true
     LEFT JOIN football.external_prediction_context_current context ON context.prediction_id = ep.prediction_id
     CROSS JOIN LATERAL ( SELECT COALESCE(binding.fixture_id,
                CASE
                    WHEN binding.binding_id IS NULL THEN ep.fixture_id
                    ELSE NULL::uuid
                END, context.fixture_id) AS fixture_id) association
     LEFT JOIN football.external_prediction_date_reviews review ON review.prediction_id = ep.prediction_id;

DROP TABLE IF EXISTS football.external_prediction_market_resolutions;
DROP TABLE IF EXISTS football.market_alias_overrides;
