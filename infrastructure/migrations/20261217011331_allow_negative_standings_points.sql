-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Drops points >= 0 check constraints on product_standings and product_standings_snapshot_entries so points deductions (negative totals) can be stored; previous build only writes non-negative points and reads smallint, which remains compatible."}
-- +goose Up
ALTER TABLE football.product_standings
    DROP CONSTRAINT IF EXISTS product_standings_points_check;

ALTER TABLE football.product_standings_snapshot_entries
    DROP CONSTRAINT IF EXISTS product_standings_snapshot_entries_points_check;

-- +goose Down
ALTER TABLE football.product_standings_snapshot_entries
    ADD CONSTRAINT product_standings_snapshot_entries_points_check CHECK (points >= 0);

ALTER TABLE football.product_standings
    ADD CONSTRAINT product_standings_points_check CHECK (points >= 0);

