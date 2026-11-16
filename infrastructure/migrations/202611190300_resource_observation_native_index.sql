-- +goose Up
-- Linking a provider match rewrites its retained resource observations by
-- (provider_code, provider_match_id). Without an index each link scanned the whole
-- table (about 0.5-1.5 s at 400k rows), which dominated identity re-evaluation.
CREATE INDEX product_provider_resource_native_idx
    ON football.product_provider_resource_observations (provider_code, provider_match_id);

-- +goose Down
DROP INDEX football.product_provider_resource_native_idx;
