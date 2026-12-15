-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds football.product_teams.origin_country, copies every row's current country into it, and fills it on insert (and on a later first country) by trigger, so the previous build's inserts keep working unchanged. A later change of country leaves it as it is. No country, ID, alias, mapping or admission row changes; identity readers in the new build read origin_country, which equals today's country for every existing row."}
-- +goose Up

-- The country a team's ID was derived from, kept apart from the country shown to
-- users. OpenFootball and football-data.co.uk IDs are stable_id("team", provider,
-- native, country), and identity admission, native continuity and identity corrections
-- re-derive them from this value; correcting the displayed country (a club first filed
-- under World) must not change it.
ALTER TABLE football.product_teams ADD COLUMN origin_country text;

COMMENT ON COLUMN football.product_teams.origin_country IS
    'Country the team ID was derived from (identity_trust.origin_id). Correcting the displayed country (country) leaves it unchanged.';

-- +goose StatementBegin
CREATE FUNCTION football.keep_product_team_origin_country() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- The first known country is the origin; a later correction of country keeps it.
    IF TG_OP = 'UPDATE' THEN
        NEW.origin_country := coalesce(NEW.origin_country, OLD.origin_country, NEW.country);
    ELSE
        NEW.origin_country := coalesce(NEW.origin_country, NEW.country);
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER keep_product_team_origin_country
    BEFORE INSERT OR UPDATE OF country ON football.product_teams
    FOR EACH ROW EXECUTE FUNCTION football.keep_product_team_origin_country();

UPDATE football.product_teams SET origin_country = country
WHERE origin_country IS NULL AND country IS NOT NULL;

-- +goose Down
DROP TRIGGER keep_product_team_origin_country ON football.product_teams;
DROP FUNCTION football.keep_product_team_origin_country();
ALTER TABLE football.product_teams DROP COLUMN origin_country;
