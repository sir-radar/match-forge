-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds football.canonical_identity_consolidations audit table and drops FK constraints on absorbed/retired/redirected historical columns (product_team_merge_decisions.absorbed_team_id, competition_identity_redirects.competition_id, competition_retirements.competition_id, canonical_competition_aliases.competition_id) so redundant canonical team and competition rows can be physically deleted after dependency transfer."}
-- +goose Up
CREATE TABLE IF NOT EXISTS football.canonical_identity_consolidations (
    consolidation_id uuid PRIMARY KEY DEFAULT uuidv7(),
    batch_id uuid NOT NULL,
    entity_type text NOT NULL CHECK (entity_type IN ('TEAM', 'COMPETITION')),
    deleted_canonical_id uuid NOT NULL,
    surviving_canonical_id uuid NOT NULL,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
    references_transferred jsonb NOT NULL DEFAULT '{}'::jsonb,
    aliases_transferred integer NOT NULL DEFAULT 0 CHECK (aliases_transferred >= 0),
    mappings_transferred integer NOT NULL DEFAULT 0 CHECK (mappings_transferred >= 0),
    verification_result jsonb NOT NULL DEFAULT '{}'::jsonb,
    deleted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (deleted_canonical_id <> surviving_canonical_id),
    UNIQUE (entity_type, deleted_canonical_id)
);

CREATE INDEX IF NOT EXISTS canonical_identity_consolidations_survivor_idx
    ON football.canonical_identity_consolidations (entity_type, surviving_canonical_id);

-- +goose StatementBegin
DO $$
DECLARE
    rec record;
BEGIN
    FOR rec IN
        SELECT c.conrelid::regclass::text AS tbl, c.conname
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
        WHERE c.contype = 'f'
          AND (
              (c.conrelid = 'football.product_team_merge_decisions'::regclass AND a.attname IN ('absorbed_team_id', 'survivor_team_id'))
              OR (c.conrelid = 'football.team_identity_admissions'::regclass AND a.attname IN ('team_id', 'target_team_id'))
              OR (c.conrelid = 'football.competition_identity_redirects'::regclass AND a.attname = 'competition_id')
              OR (c.conrelid = 'football.competition_retirements'::regclass AND a.attname = 'competition_id')
              OR (c.conrelid = 'football.canonical_competition_aliases'::regclass AND a.attname = 'competition_id')
          )
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I', rec.tbl, rec.conname);
    END LOOP;
END
$$;
-- +goose StatementEnd

-- +goose Down
DROP TABLE IF EXISTS football.canonical_identity_consolidations;
