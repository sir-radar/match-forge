-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds new append-only recommendation_decision_snapshots and recommendation_decision_settlements tables and indexes; existing tables, reads, and writes are untouched."}
-- +goose Up

CREATE TABLE football.recommendation_decision_snapshots (
    snapshot_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    strategy_id text NOT NULL,
    policy_version bigint NOT NULL,
    threshold_pct double precision NOT NULL,
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures(fixture_id) ON DELETE CASCADE,
    kickoff_at timestamptz NOT NULL,
    matchday_date date NOT NULL,
    matchday_timezone text NOT NULL,
    decision_at timestamptz NOT NULL,
    forecast_id uuid NOT NULL,
    model_id text NOT NULL,
    model_version text NOT NULL,
    provenance_key text NOT NULL,
    feature_key text NOT NULL,
    market_id text NOT NULL,
    selection_key text NOT NULL,
    raw_probability double precision NOT NULL,
    calibrated_probability double precision,
    calibration_version text,
    alignment_json jsonb,
    contradiction_json jsonb,
    odds_provider text,
    decimal_odds double precision,
    odds_observed_at timestamptz,
    decision_status text NOT NULL CHECK (decision_status IN ('SELECTED', 'REJECTED')),
    ranking_position integer,
    rejection_reason text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (
        strategy_id,
        policy_version,
        fixture_id,
        forecast_id,
        model_id,
        model_version,
        market_id,
        selection_key
    )
);

CREATE INDEX recommendation_decision_snapshots_matchday_idx
    ON football.recommendation_decision_snapshots (matchday_date, strategy_id);

CREATE INDEX recommendation_decision_snapshots_fixture_idx
    ON football.recommendation_decision_snapshots (fixture_id, decision_at);

CREATE TABLE football.recommendation_decision_settlements (
    snapshot_id uuid PRIMARY KEY REFERENCES football.recommendation_decision_snapshots(snapshot_id) ON DELETE CASCADE,
    settlement_outcome text NOT NULL CHECK (settlement_outcome IN ('FULL_WIN', 'FULL_LOSS', 'HALF_WIN', 'HALF_LOSS', 'PUSH', 'VOID')),
    home_score smallint,
    away_score smallint,
    result_score_basis text NOT NULL,
    realized_return double precision,
    settled_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- +goose Down
DROP TABLE IF EXISTS football.recommendation_decision_settlements;
DROP TABLE IF EXISTS football.recommendation_decision_snapshots;
