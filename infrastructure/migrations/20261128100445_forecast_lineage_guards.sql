-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds a CHECK that every existing forecast satisfies (35,245 of 35,245 on the operating database) and a TRUNCATE guard. Writers already issue forecasts after their cutoffs; readers are unchanged."}
-- +goose Up
-- V3 R11 scientific lineage: a forecast's data cutoff precedes its knowledge
-- cutoff, which precedes its issue time; with the existing issue-before-kickoff
-- guard no cutoff can follow kickoff. Issued forecasts cannot be truncated away.
ALTER TABLE football.product_forecasts
    ADD CONSTRAINT product_forecasts_cutoff_order
    CHECK (football_cutoff <= knowledge_cutoff AND knowledge_cutoff <= created_at);

CREATE TRIGGER product_forecasts_no_truncate
BEFORE TRUNCATE ON football.product_forecasts
FOR EACH STATEMENT EXECUTE FUNCTION football.guard_product_forecast();

-- +goose Down
DROP TRIGGER product_forecasts_no_truncate ON football.product_forecasts;
ALTER TABLE football.product_forecasts DROP CONSTRAINT product_forecasts_cutoff_order;
