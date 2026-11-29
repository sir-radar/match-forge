-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "product_competitions.source_roles arrays are sets of provider codes, but the history importer appended its code once per imported match (League One held 18,152 copies), so every import rewrote a growing toasted value (2.4 GB of dead TOAST for 120 kB live). A BEFORE trigger now keeps each role array distinct in first-seen order for every writer, which also turns the repeated append into a no-op that the existing skip-unchanged trigger suppresses; the 54 affected rows are rewritten once as distinct sets. Readers see the same set of providers; the previous build's append becomes a no-op."}
-- +goose Up
-- Role arrays are sets: duplicates carry no information. First occurrence order is kept
-- so readers that show the first provider keep showing it.
-- +goose StatementBegin
CREATE FUNCTION football.distinct_source_roles(roles jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE WHEN jsonb_typeof(roles) <> 'object' THEN roles ELSE (
        SELECT coalesce(jsonb_object_agg(key, CASE WHEN jsonb_typeof(value) = 'array' THEN (
                   SELECT coalesce(jsonb_agg(element ORDER BY first_at), '[]'::jsonb)
                   FROM (SELECT element, min(position) AS first_at
                         FROM jsonb_array_elements(value) WITH ORDINALITY AS e(element, position)
                         GROUP BY element) AS distinct_elements)
               ELSE value END), '{}'::jsonb)
        FROM jsonb_each(roles)) END
$$;

CREATE FUNCTION football.normalize_product_competition_source_roles() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.source_roles := football.distinct_source_roles(NEW.source_roles);
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- Named to fire before zz_storage_skip_unchanged_competition, so an append of a role
-- that is already present leaves the row unchanged and is skipped.
CREATE TRIGGER aa_normalize_competition_source_roles
    BEFORE INSERT OR UPDATE OF source_roles ON football.product_competitions
    FOR EACH ROW EXECUTE FUNCTION football.normalize_product_competition_source_roles();

UPDATE football.product_competitions
SET source_roles = football.distinct_source_roles(source_roles)
WHERE source_roles IS DISTINCT FROM football.distinct_source_roles(source_roles);

-- +goose Down
DROP TRIGGER aa_normalize_competition_source_roles ON football.product_competitions;
DROP FUNCTION football.normalize_product_competition_source_roles();
DROP FUNCTION football.distinct_source_roles(jsonb);
