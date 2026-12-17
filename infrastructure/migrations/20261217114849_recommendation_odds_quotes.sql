-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds new append-only recommendation_odds_quotes table and indexes for prospective decision-time bookmaker quote capture; existing tables, reads, and writes are untouched."}
-- +goose Up

CREATE TABLE football.recommendation_odds_quotes (
    quote_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures(fixture_id) ON DELETE CASCADE,
    matchday_date date NOT NULL,
    provider text NOT NULL,
    bookmaker_key text NOT NULL,
    bookmaker_name text NOT NULL,
    market_id text NOT NULL,
    selection_key text NOT NULL,
    quote_status text NOT NULL CHECK (quote_status IN ('AVAILABLE', 'MISSING', 'UNAVAILABLE', 'STALE', 'UNSUPPORTED')),
    decimal_odds double precision,
    quote_observed_at timestamptz,
    captured_at timestamptz NOT NULL,
    capture_bucket_utc timestamptz NOT NULL,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (
        fixture_id,
        provider,
        bookmaker_key,
        market_id,
        selection_key,
        capture_bucket_utc
    )
);

CREATE INDEX recommendation_odds_quotes_matchday_idx
    ON football.recommendation_odds_quotes (matchday_date, provider, quote_status);

CREATE INDEX recommendation_odds_quotes_fixture_idx
    ON football.recommendation_odds_quotes (fixture_id, captured_at);

-- +goose Down
DROP TABLE IF EXISTS football.recommendation_odds_quotes;
