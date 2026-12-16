-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds NOT NULL DEFAULT '' stage, group_name, and season_label columns to football.product_standings and replaces UNIQUE (competition_id, position) with UNIQUE (competition_id, stage, group_name, position) while preserving PRIMARY KEY (competition_id, team_id). Existing writes using ON CONFLICT (competition_id, team_id) without the new columns continue to succeed with empty-string defaults; multi-group competitions can now store distinct group-scoped ranks."}
-- +goose Up

ALTER TABLE football.product_standings
    ADD COLUMN stage text NOT NULL DEFAULT '',
    ADD COLUMN group_name text NOT NULL DEFAULT '',
    ADD COLUMN season_label text NOT NULL DEFAULT '';

ALTER TABLE football.product_standings
    DROP CONSTRAINT product_standings_competition_id_position_key;

ALTER TABLE football.product_standings
    ADD CONSTRAINT product_standings_scope_position_key
    UNIQUE (competition_id, stage, group_name, position);

-- +goose Down

ALTER TABLE football.product_standings
    DROP CONSTRAINT product_standings_scope_position_key;

ALTER TABLE football.product_standings
    ADD CONSTRAINT product_standings_competition_id_position_key
    UNIQUE (competition_id, position);

ALTER TABLE football.product_standings
    DROP COLUMN season_label,
    DROP COLUMN group_name,
    DROP COLUMN stage;
