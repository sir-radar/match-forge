-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds a durable queue of fixtures whose kickoff changed, filled by an owner-defined trigger in the changing transaction, and an owner-defined claim routine. The scheduled fixture reconciliation drains it through the same-event resolver, so a corrected kickoff outside the recent sync window (history repairs, provider reschedules) is reassessed automatically instead of waiting for a manual backfill. The previous build never claims; rows only accumulate until the new build drains them."}
-- +goose Up
-- The same-event resolver pairs fixtures at one exact kickoff. Its scheduled pass covers
-- only the recent sync window, so a historical kickoff correction never met its twin.
CREATE TABLE football.fixture_same_event_pending (
    fixture_id uuid PRIMARY KEY,
    enqueued_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_fixture_same_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.fixture_same_event_pending (fixture_id)
    SELECT DISTINCT n.fixture_id FROM changed_new n JOIN changed_old o USING (fixture_id)
    WHERE n.kickoff_at IS DISTINCT FROM o.kickoff_at
    ON CONFLICT (fixture_id) DO NOTHING;
    RETURN NULL;
END;
$$;

-- Claims at most batch_size fixtures for the caller's transaction: a rollback returns
-- them to the queue, concurrent callers skip each other's rows.
CREATE FUNCTION football.claim_fixture_same_event(batch_size integer) RETURNS uuid[]
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    WITH claimed AS (
        DELETE FROM football.fixture_same_event_pending p
        WHERE p.fixture_id IN (
            SELECT fixture_id FROM football.fixture_same_event_pending
            ORDER BY enqueued_at, fixture_id
            LIMIT greatest(1, least(batch_size, 2000))
            FOR UPDATE SKIP LOCKED)
        RETURNING p.fixture_id)
    SELECT coalesce(array_agg(fixture_id ORDER BY fixture_id), '{}') FROM claimed
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.enqueue_fixture_same_event() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.claim_fixture_same_event(integer) FROM PUBLIC;

CREATE TRIGGER enqueue_fixture_same_event
    AFTER UPDATE ON football.product_fixtures
    REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_fixture_same_event();

-- +goose Down
DROP TRIGGER enqueue_fixture_same_event ON football.product_fixtures;
DROP FUNCTION football.claim_fixture_same_event(integer);
DROP FUNCTION football.enqueue_fixture_same_event();
DROP TABLE football.fixture_same_event_pending;
