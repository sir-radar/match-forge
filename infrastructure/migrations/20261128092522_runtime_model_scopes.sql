-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the immutable market-scoped model scope table and its guards only. Existing registrations, the Champion serving path and every reader are unchanged."}
-- +goose Up
-- V3 M02: which registered model serves or shadows each market family. SHADOW
-- scopes are evaluated but never served. SERVED is reserved for the existing
-- CHAMPION registration on goals, so no scope can promote another model.
CREATE TABLE football.runtime_model_scopes (
    scope_sha256 football.sha256_hex PRIMARY KEY,
    registration_sha256 football.sha256_hex NOT NULL
        REFERENCES football.runtime_model_registrations (registration_sha256),
    market_family text NOT NULL
        CHECK (market_family IN ('match_outcome', 'goals', 'corners', 'cards')),
    competition_id uuid,
    scope_role text NOT NULL CHECK (scope_role IN ('SERVED', 'SHADOW')),
    record_bytes bytea NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (encode(sha256(record_bytes), 'hex') = scope_sha256),
    CHECK (convert_from(record_bytes, 'UTF8')::jsonb->>'contract' IS NOT DISTINCT FROM 'ModelScope'),
    CHECK (convert_from(record_bytes, 'UTF8')::jsonb->>'registration_sha256' IS NOT DISTINCT FROM registration_sha256),
    CHECK (convert_from(record_bytes, 'UTF8')::jsonb->>'market_family' IS NOT DISTINCT FROM market_family),
    CHECK (convert_from(record_bytes, 'UTF8')::jsonb->>'competition_id' IS NOT DISTINCT FROM competition_id::text),
    CHECK (convert_from(record_bytes, 'UTF8')::jsonb->>'scope_role' IS NOT DISTINCT FROM scope_role),
    CHECK (scope_role <> 'SERVED' OR (market_family = 'goals' AND competition_id IS NULL))
);
CREATE UNIQUE INDEX runtime_model_scopes_one_served
    ON football.runtime_model_scopes (market_family) WHERE scope_role = 'SERVED';
CREATE INDEX runtime_model_scopes_resolution_idx
    ON football.runtime_model_scopes (market_family, competition_id, registered_at, scope_sha256);

-- +goose StatementBegin
CREATE FUNCTION football.runtime_model_scope_served_is_champion() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.scope_role = 'SERVED' AND NOT EXISTS (
        SELECT 1 FROM football.runtime_model_registrations
         WHERE registration_sha256 = NEW.registration_sha256 AND lifecycle_state = 'CHAMPION'
    ) THEN
        RAISE EXCEPTION 'only the current CHAMPION registration may be SERVED';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER runtime_model_scopes_served_is_champion
BEFORE INSERT ON football.runtime_model_scopes
FOR EACH ROW EXECUTE FUNCTION football.runtime_model_scope_served_is_champion();
CREATE TRIGGER runtime_model_scopes_immutable
BEFORE UPDATE OR DELETE ON football.runtime_model_scopes
FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER runtime_model_scopes_no_truncate
BEFORE TRUNCATE ON football.runtime_model_scopes
FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose Down
DROP TABLE football.runtime_model_scopes;
DROP FUNCTION football.runtime_model_scope_served_is_champion();
