-- +goose Up
-- Rivalry automation: evidence-anchored team links, review suggestions with a
-- plain-language reason, automatic verification and study tracking events.
-- Still display-only: nothing here is read by forecasting.

ALTER TABLE football.rivalry_team_bindings DROP CONSTRAINT rivalry_team_bindings_method_check;
ALTER TABLE football.rivalry_team_bindings ADD CONSTRAINT rivalry_team_bindings_method_check
    CHECK (method IN ('NAME_COUNTRY', 'NAME_VARIANT_MEETING', 'ADMIN', 'DISCOVERY_SOURCE'));

ALTER TABLE football.rivalry_events DROP CONSTRAINT rivalry_events_subject_type_check;
ALTER TABLE football.rivalry_events ADD CONSTRAINT rivalry_events_subject_type_check
    CHECK (subject_type IN ('RIVALRY', 'BINDING', 'IMPORT', 'DISCOVERY', 'STUDY'));

-- Why a candidate still needs a person, in words an operator can act on.
ALTER TABLE football.rivalry_definitions ADD COLUMN review_hint text
    CHECK (review_hint IS NULL OR length(review_hint) <= 500);

-- A likely team for a club that could not be linked automatically. One row per
-- club and team; a link or rejection decision removes it and, because it then
-- has a binding row, it is never suggested again.
CREATE TABLE football.rivalry_link_suggestions (
    club_key text NOT NULL REFERENCES football.rivalry_clubs (club_key),
    team_id uuid NOT NULL REFERENCES football.product_teams (team_id),
    reason text NOT NULL CHECK (reason IN (
        'NO_RECORDED_MEETING', 'NO_COUNTRY_EVIDENCE', 'TEAM_LINKED_ELSEWHERE', 'SEVERAL_CLUBS_MATCH')),
    explanation text NOT NULL CHECK (explanation <> '' AND length(explanation) <= 500),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    first_seen_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    last_seen_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (club_key, team_id)
);
CREATE INDEX rivalry_link_suggestions_team_idx ON football.rivalry_link_suggestions (team_id);

-- +goose Down
DROP TABLE football.rivalry_link_suggestions;
ALTER TABLE football.rivalry_definitions DROP COLUMN review_hint;
DELETE FROM football.rivalry_team_bindings WHERE method = 'NAME_VARIANT_MEETING';
ALTER TABLE football.rivalry_team_bindings DROP CONSTRAINT rivalry_team_bindings_method_check;
ALTER TABLE football.rivalry_team_bindings ADD CONSTRAINT rivalry_team_bindings_method_check
    CHECK (method IN ('NAME_COUNTRY', 'ADMIN', 'DISCOVERY_SOURCE'));
ALTER TABLE football.rivalry_events DISABLE TRIGGER rivalry_events_immutable;
DELETE FROM football.rivalry_events WHERE subject_type = 'STUDY';
ALTER TABLE football.rivalry_events ENABLE TRIGGER rivalry_events_immutable;
ALTER TABLE football.rivalry_events DROP CONSTRAINT rivalry_events_subject_type_check;
ALTER TABLE football.rivalry_events ADD CONSTRAINT rivalry_events_subject_type_check
    CHECK (subject_type IN ('RIVALRY', 'BINDING', 'IMPORT', 'DISCOVERY'));
