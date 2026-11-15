-- +goose Up
-- +goose StatementBegin
CREATE FUNCTION football.notify_external_source_sync() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.sync_type='EXTERNAL_PREDICTIONS' AND OLD.status IS DISTINCT FROM NEW.status THEN
        PERFORM pg_notify('matchforge_external_source_sync',NEW.run_id::text);
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER external_source_sync_changed AFTER UPDATE OF status ON football.product_sync_runs
    FOR EACH ROW EXECUTE FUNCTION football.notify_external_source_sync();

-- +goose Down
DROP TRIGGER external_source_sync_changed ON football.product_sync_runs;
DROP FUNCTION football.notify_external_source_sync();
