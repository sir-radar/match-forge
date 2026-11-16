-- +goose Up
-- Scoped competition mappings. Some providers reuse one native competition ID for
-- several real competitions and tell them apart only by the competition name: FotMob
-- 147 carries Serie C Groups A, B and C, 8944 National League North and South, 8947
-- four non-league divisions. A scoped mapping binds (provider competition ID,
-- normalized provider competition name) to one canonical competition.
--
-- An empty scope keeps today's meaning: every name under the native ID. One native ID
-- is either unscoped or scoped at any moment, never both, so a lookup by
-- (ID, scope IN ('', name)) returns at most one mapping.

ALTER TABLE football.competition_provider_mappings
    ADD COLUMN provider_competition_scope text NOT NULL DEFAULT ''
        CHECK (provider_competition_scope ~ '^([a-z0-9]+( [a-z0-9]+)*)?$');

COMMENT ON COLUMN football.competition_provider_mappings.provider_competition_scope IS
    'Normalized provider competition name this mapping is limited to; empty for every name under the native ID.';

ALTER TABLE football.competition_provider_mappings
    DROP CONSTRAINT competition_provider_mappings_provider_id_provider_competi_excl;

ALTER TABLE football.competition_provider_mappings
    ADD CONSTRAINT competition_provider_mappings_scope_excl EXCLUDE USING gist (
        provider_id WITH =,
        provider_competition_id WITH =,
        provider_competition_scope WITH =,
        tstzrange(valid_from, valid_to, '[)') WITH &&
    );

-- Mapping history keeps the scope, so a historical competition binding stays exact.
ALTER TABLE football.provider_mapping_history ADD COLUMN IF NOT EXISTS provider_competition_scope text;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.capture_provider_mapping_state(
    subject text, action text, state jsonb, canonical_field text, native_field text
) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    captured_at timestamptz := clock_timestamp();
    knowledge_time timestamptz;
BEGIN
    SELECT greatest(captured_at, snapshot.acquired_at,
                    (state->>'first_seen_at')::timestamptz,
                    (state->>'created_at')::timestamptz,
                    (SELECT max(h.known_at) FROM football.provider_mapping_history h
                     WHERE h.subject_type = subject AND h.mapping_id = (state->>'id')::uuid))
    INTO knowledge_time FROM football.source_snapshots snapshot
    WHERE snapshot.id = (state->>'source_snapshot_id')::uuid
      AND snapshot.provider_id = (state->>'provider_id')::uuid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'mapping history requires its registered source snapshot';
    END IF;
    INSERT INTO football.provider_mapping_history (
        subject_type, mapping_id, canonical_id, provider_id, provider_entity_id,
        provider_competition_id, valid_from, valid_to, first_seen_at, mapping_created_at,
        mapping_method, mapping_confidence, source_snapshot_id, operation, recorded_at, known_at,
        provider_competition_scope
    ) VALUES (
        subject, (state->>'id')::uuid, (state->>canonical_field)::uuid,
        (state->>'provider_id')::uuid, state->>native_field,
        CASE WHEN subject = 'season' THEN state->>'provider_competition_id' END,
        (state->>'valid_from')::timestamptz, (state->>'valid_to')::timestamptz,
        (state->>'first_seen_at')::timestamptz, (state->>'created_at')::timestamptz,
        state->>'mapping_method', (state->>'mapping_confidence')::double precision,
        (state->>'source_snapshot_id')::uuid, action, captured_at, knowledge_time,
        CASE WHEN subject = 'competition' THEN state->>'provider_competition_scope' END
    );
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.reject_mixed_competition_scope() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM football.competition_provider_mappings other
        WHERE other.id <> NEW.id
          AND other.provider_id = NEW.provider_id
          AND other.provider_competition_id = NEW.provider_competition_id
          AND (other.provider_competition_scope = '') <> (NEW.provider_competition_scope = '')
          AND tstzrange(other.valid_from, other.valid_to, '[)')
              && tstzrange(NEW.valid_from, NEW.valid_to, '[)')
    ) THEN
        RAISE EXCEPTION 'provider competition % cannot be scoped and unscoped at the same time',
            NEW.provider_competition_id;
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER competition_mapping_scope_not_mixed
    BEFORE INSERT OR UPDATE ON football.competition_provider_mappings
    FOR EACH ROW EXECUTE FUNCTION football.reject_mixed_competition_scope();

CREATE INDEX competition_provider_mappings_active_scope_idx
    ON football.competition_provider_mappings (provider_id, provider_competition_id, provider_competition_scope)
    WHERE valid_to IS NULL;

-- +goose Down
DROP INDEX football.competition_provider_mappings_active_scope_idx;
DROP TRIGGER competition_mapping_scope_not_mixed ON football.competition_provider_mappings;
DROP FUNCTION football.reject_mixed_competition_scope();
ALTER TABLE football.competition_provider_mappings
    DROP CONSTRAINT competition_provider_mappings_scope_excl;
-- Down fails while scoped rows exist: remove or close them under review first.
ALTER TABLE football.competition_provider_mappings
    ADD CONSTRAINT competition_provider_mappings_provider_id_provider_competi_excl
    EXCLUDE USING gist (
        provider_id WITH =,
        provider_competition_id WITH =,
        tstzrange(valid_from, valid_to, '[)') WITH &&
    );
ALTER TABLE football.competition_provider_mappings DROP COLUMN provider_competition_scope;
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.capture_provider_mapping_state(
    subject text, action text, state jsonb, canonical_field text, native_field text
) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    captured_at timestamptz := clock_timestamp();
    knowledge_time timestamptz;
BEGIN
    SELECT greatest(captured_at, snapshot.acquired_at,
                    (state->>'first_seen_at')::timestamptz,
                    (state->>'created_at')::timestamptz,
                    (SELECT max(h.known_at) FROM football.provider_mapping_history h
                     WHERE h.subject_type = subject AND h.mapping_id = (state->>'id')::uuid))
    INTO knowledge_time FROM football.source_snapshots snapshot
    WHERE snapshot.id = (state->>'source_snapshot_id')::uuid
      AND snapshot.provider_id = (state->>'provider_id')::uuid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'mapping history requires its registered source snapshot';
    END IF;
    INSERT INTO football.provider_mapping_history (
        subject_type, mapping_id, canonical_id, provider_id, provider_entity_id,
        provider_competition_id, valid_from, valid_to, first_seen_at, mapping_created_at,
        mapping_method, mapping_confidence, source_snapshot_id, operation, recorded_at, known_at
    ) VALUES (
        subject, (state->>'id')::uuid, (state->>canonical_field)::uuid,
        (state->>'provider_id')::uuid, state->>native_field,
        CASE WHEN subject = 'season' THEN state->>'provider_competition_id' END,
        (state->>'valid_from')::timestamptz, (state->>'valid_to')::timestamptz,
        (state->>'first_seen_at')::timestamptz, (state->>'created_at')::timestamptz,
        state->>'mapping_method', (state->>'mapping_confidence')::double precision,
        (state->>'source_snapshot_id')::uuid, action, captured_at, knowledge_time
    );
END;
$$;
-- +goose StatementEnd
-- provider_mapping_history.provider_competition_scope is kept: history is append-only.
