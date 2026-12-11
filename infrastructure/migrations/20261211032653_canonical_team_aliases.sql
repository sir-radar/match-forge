-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds football.canonical_team_aliases and its AFTER INSERT/UPDATE trigger to enqueue affected external prediction dates into external_context_pending_days. Existing tables, constraints, and previous-build reads and writes are unchanged."}
-- +goose Up

CREATE TABLE football.canonical_team_aliases (
    alias_id uuid PRIMARY KEY DEFAULT uuidv7(),
    team_id uuid NOT NULL REFERENCES football.teams (id),
    alias_name text NOT NULL CHECK (btrim(alias_name) <> ''),
    normalized_name text NOT NULL CHECK (btrim(normalized_name) <> ''),
    alias_kind text NOT NULL CHECK (
        alias_kind IN (
            'HISTORICAL_NAME',
            'CLUB_RENAME',
            'ABBREVIATION',
            'SPONSOR_NAME',
            'MULTILINGUAL',
            'TRANSLITERATION',
            'NICKNAME',
            'PROVIDER_LABEL'
        )
    ),
    provider_code text CHECK (provider_code IS NULL OR btrim(provider_code) <> ''),
    country text,
    confidence text NOT NULL CHECK (confidence IN ('CONFIRMED', 'CORROBORATED')),
    provenance text NOT NULL CHECK (btrim(provenance) <> ''),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evidence) = 'object'),
    valid_from date,
    valid_to date,
    active boolean NOT NULL DEFAULT true,
    recorded_by text NOT NULL CHECK (btrim(recorded_by) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from)
);

CREATE UNIQUE INDEX canonical_team_aliases_active_uniq
    ON football.canonical_team_aliases (team_id, normalized_name, coalesce(provider_code, ''))
    WHERE active;

CREATE INDEX canonical_team_aliases_team_active_idx
    ON football.canonical_team_aliases (team_id)
    WHERE active;

CREATE INDEX canonical_team_aliases_name_active_idx
    ON football.canonical_team_aliases (normalized_name)
    WHERE active;

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_external_context_canonical_aliases() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    WITH teams AS MATERIALIZED (
        SELECT DISTINCT member.team_id
        FROM inserted i
        CROSS JOIN LATERAL unnest(football.product_team_merge_members_at(
            football.product_team_merge_at(i.team_id, statement_timestamp()),
            statement_timestamp()
        )) AS member(team_id)
    ), bounds AS (
        SELECT min(prediction_date) - 2 AS first_day,
               max(prediction_date) + 3 AS end_day
        FROM football.external_predictions
    )
    INSERT INTO football.external_context_pending_days (kickoff_day)
    SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
    FROM teams t
    JOIN football.product_fixtures f ON f.home_team_id = t.team_id
    CROSS JOIN bounds b
    WHERE b.first_day IS NOT NULL
      AND f.kickoff_at >= b.first_day::timestamp AT TIME ZONE 'UTC'
      AND f.kickoff_at < b.end_day::timestamp AT TIME ZONE 'UTC'
    UNION
    SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
    FROM teams t
    JOIN football.product_fixtures f ON f.away_team_id = t.team_id
    CROSS JOIN bounds b
    WHERE b.first_day IS NOT NULL
      AND f.kickoff_at >= b.first_day::timestamp AT TIME ZONE 'UTC'
      AND f.kickoff_at < b.end_day::timestamp AT TIME ZONE 'UTC'
    UNION
    SELECT day
    FROM football.external_context_prior_team_dates(ARRAY(SELECT team_id FROM teams))
    ORDER BY 1
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_external_context_canonical_aliases_insert
    AFTER INSERT ON football.canonical_team_aliases
    REFERENCING NEW TABLE AS inserted
    FOR EACH STATEMENT
    EXECUTE FUNCTION football.enqueue_external_context_canonical_aliases();

CREATE TRIGGER enqueue_external_context_canonical_aliases_update
    AFTER UPDATE ON football.canonical_team_aliases
    REFERENCING NEW TABLE AS inserted
    FOR EACH STATEMENT
    EXECUTE FUNCTION football.enqueue_external_context_canonical_aliases();

-- +goose Down
DROP TRIGGER IF EXISTS enqueue_external_context_canonical_aliases_update ON football.canonical_team_aliases;
DROP TRIGGER IF EXISTS enqueue_external_context_canonical_aliases_insert ON football.canonical_team_aliases;
DROP FUNCTION IF EXISTS football.enqueue_external_context_canonical_aliases();
DROP TABLE IF EXISTS football.canonical_team_aliases;
