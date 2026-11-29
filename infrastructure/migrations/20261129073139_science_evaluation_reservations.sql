-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds an empty append-only football.science_evaluation_reservations table and the boundary-checked football.reserve_science_evaluation() routine. No existing table, view or function changes and no runtime calls it, so every build keeps working."}
-- +goose Up
-- V3 M10_PRE: a protected evaluation is reserved exactly once per target and
-- preregistration, against an authorized science access boundary (M15). The table is
-- append-only and the unique key makes a repeated evaluation impossible. It stays
-- empty until the separate scientific authorization records a boundary.
CREATE TABLE football.science_evaluation_reservations (
    reservation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target text NOT NULL CHECK (btrim(target) <> ''),
    preregistration_id text NOT NULL CHECK (btrim(preregistration_id) <> ''),
    manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest) = 'object'),
    boundary_id bigint NOT NULL REFERENCES football.science_access_boundaries (boundary_id),
    reserved_by text NOT NULL DEFAULT session_user,
    reserved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (target, preregistration_id)
);

CREATE TRIGGER science_evaluation_reservations_immutable
BEFORE UPDATE OR DELETE ON football.science_evaluation_reservations
FOR EACH ROW EXECUTE FUNCTION football.guard_multi_model_immutable();
CREATE TRIGGER science_evaluation_reservations_no_truncate
BEFORE TRUNCATE ON football.science_evaluation_reservations
FOR EACH STATEMENT EXECUTE FUNCTION football.guard_multi_model_immutable();

-- +goose StatementBegin
CREATE FUNCTION football.reserve_science_evaluation(
    target_name text, preregistration text, manifest_hash text, manifest_body jsonb,
    data_until timestamptz
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    boundary record;
    reserved bigint;
BEGIN
    SELECT boundary_id, label_cutoff INTO boundary FROM football.science_access_boundaries
    ORDER BY boundary_id DESC LIMIT 1;
    IF boundary.boundary_id IS NULL THEN
        RAISE EXCEPTION 'no scientific access boundary is authorized (M10_PRE)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF data_until > boundary.label_cutoff THEN
        RAISE EXCEPTION 'the evaluation data window must not follow the access boundary %',
            boundary.label_cutoff USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO football.science_evaluation_reservations
        (target, preregistration_id, manifest_sha256, manifest, boundary_id)
    VALUES (target_name, preregistration, manifest_hash, manifest_body, boundary.boundary_id)
    RETURNING reservation_id INTO reserved;
    RETURN reserved;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.reserve_science_evaluation(text, text, text, jsonb, timestamptz)
    FROM PUBLIC;

-- +goose Down
DROP FUNCTION football.reserve_science_evaluation(text, text, text, jsonb, timestamptz);
DROP TABLE football.science_evaluation_reservations;
