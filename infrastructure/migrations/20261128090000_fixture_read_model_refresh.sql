-- +goose Up
-- V3 G1 role split: only the owner may refresh a materialized view, so workers
-- refresh the fixture read model through this owner-defined function.
-- +goose StatementBegin
CREATE FUNCTION football.refresh_fixture_read_model() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    REFRESH MATERIALIZED VIEW football.fixture_read_model;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.refresh_fixture_read_model() FROM PUBLIC;

-- +goose Down
DROP FUNCTION football.refresh_fixture_read_model();
