-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds nullable provider metadata columns to football.recommendation_odds_quotes and a new append-only football.odds_provider_request_usage table for durable monthly budget tracking; existing reads and writes remain compatible."}
-- +goose Up

ALTER TABLE football.recommendation_odds_quotes
    ADD COLUMN IF NOT EXISTS provider_event_id text,
    ADD COLUMN IF NOT EXISTS provider_quote_id text,
    ADD COLUMN IF NOT EXISTS market_period text,
    ADD COLUMN IF NOT EXISTS quote_closed_at timestamptz;

CREATE TABLE IF NOT EXISTS football.odds_provider_request_usage (
    usage_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    provider text NOT NULL,
    usage_month date NOT NULL,
    scope text NOT NULL,
    request_units integer NOT NULL CHECK (request_units >= 0),
    http_requests integer NOT NULL DEFAULT 1 CHECK (http_requests >= 0),
    status text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS odds_provider_request_usage_month_idx
    ON football.odds_provider_request_usage (provider, usage_month, recorded_at);

-- +goose Down
DROP TABLE IF EXISTS football.odds_provider_request_usage;

ALTER TABLE football.recommendation_odds_quotes
    DROP COLUMN IF EXISTS quote_closed_at,
    DROP COLUMN IF EXISTS market_period,
    DROP COLUMN IF EXISTS provider_quote_id,
    DROP COLUMN IF EXISTS provider_event_id;
