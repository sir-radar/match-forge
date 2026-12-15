-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds football.canonical_competition_aliases with a guard trigger and an AFTER INSERT/UPDATE trigger that queues the competition's prediction days in external_context_pending_days. Existing tables, constraints and previous-build reads and writes are unchanged."}
-- +goose Up

-- Verified names of a canonical competition in any language, the competition
-- counterpart of football.canonical_team_aliases. An alias names one existing
-- competition; it never merges two. country_key is the route segment of the
-- competition's country ('' for international competitions).
CREATE TABLE football.canonical_competition_aliases (
    alias_id uuid PRIMARY KEY DEFAULT uuidv7(),
    competition_id uuid NOT NULL REFERENCES football.competitions (id),
    alias_name text NOT NULL CHECK (btrim(alias_name) <> ''),
    normalized_name text NOT NULL CHECK (btrim(normalized_name) <> ''),
    country_key text NOT NULL,
    language text CHECK (language IS NULL OR language ~ '^[a-z]{2}$'),
    alias_kind text NOT NULL CHECK (
        alias_kind IN (
            'HISTORICAL_NAME',
            'RENAME',
            'ABBREVIATION',
            'SPONSOR_NAME',
            'MULTILINGUAL',
            'PROVIDER_LABEL'
        )
    ),
    provider_code text CHECK (provider_code IS NULL OR btrim(provider_code) <> ''),
    confidence text NOT NULL CHECK (confidence IN ('CONFIRMED', 'CORROBORATED')),
    provenance text NOT NULL CHECK (btrim(provenance) <> ''),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evidence) = 'object'),
    active boolean NOT NULL DEFAULT true,
    recorded_by text NOT NULL CHECK (btrim(recorded_by) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    retired_at timestamptz,
    retirement_reason text CHECK (btrim(retirement_reason) <> ''),
    CHECK (active = (retired_at IS NULL)),
    CHECK ((retired_at IS NULL) = (retirement_reason IS NULL))
);

-- One name in one country names one competition for a given source.
CREATE UNIQUE INDEX canonical_competition_aliases_active_uniq
    ON football.canonical_competition_aliases
        (country_key, normalized_name, coalesce(provider_code, ''))
    WHERE active;

CREATE INDEX canonical_competition_aliases_competition_idx
    ON football.canonical_competition_aliases (competition_id)
    WHERE active;

-- +goose StatementBegin
CREATE FUNCTION football.guard_canonical_competition_alias() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'competition aliases are retired, never deleted';
    END IF;
    IF NOT OLD.active OR NEW.active
       OR (to_jsonb(NEW) - 'active' - 'retired_at' - 'retirement_reason')
          IS DISTINCT FROM
          (to_jsonb(OLD) - 'active' - 'retired_at' - 'retirement_reason') THEN
        RAISE EXCEPTION 'a competition alias changes only by its retirement';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION football.enqueue_external_context_competition_aliases() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO football.external_context_pending_days (kickoff_day)
    SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
    FROM (
        SELECT DISTINCT football.product_competition_root(competition_id) AS root FROM changed
    ) alias
    CROSS JOIN LATERAL (
        SELECT alias.root AS competition_id
        UNION
        SELECT r.competition_id FROM football.competition_identity_redirects r
        WHERE r.root_competition_id = alias.root AND r.reversed_at IS NULL
    ) member
    JOIN football.product_fixtures f ON f.competition_id = member.competition_id
    CROSS JOIN (
        SELECT min(prediction_date) - 2 AS first_day, max(prediction_date) + 3 AS end_day
        FROM football.external_predictions
    ) bounds
    WHERE f.kickoff_at >= bounds.first_day::timestamp AT TIME ZONE 'UTC'
      AND f.kickoff_at < bounds.end_day::timestamp AT TIME ZONE 'UTC'
    ORDER BY 1
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER guard_canonical_competition_alias
    BEFORE UPDATE OR DELETE ON football.canonical_competition_aliases
    FOR EACH ROW EXECUTE FUNCTION football.guard_canonical_competition_alias();

CREATE TRIGGER enqueue_external_context_competition_aliases_insert
    AFTER INSERT ON football.canonical_competition_aliases
    REFERENCING NEW TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_external_context_competition_aliases();

CREATE TRIGGER enqueue_external_context_competition_aliases_update
    AFTER UPDATE ON football.canonical_competition_aliases
    REFERENCING NEW TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_external_context_competition_aliases();

-- +goose Down
DROP TABLE football.canonical_competition_aliases;
DROP FUNCTION football.enqueue_external_context_competition_aliases();
DROP FUNCTION football.guard_canonical_competition_alias();
