-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the journal and owner-defined routines that move a redirected competition copy's product fixtures and history rows to its root competition in bounded batches (V3 R08_ID, COMP-01), and the retirement record that hides a fully moved copy from the public competition list. The migration itself moves nothing: the standing team identity reconciliation calls football.rehome_competition_batch, a few hundred rows per transaction, so the existing history-decision and fixture triggers record lineage and enqueue refreshes as for any other change. No existing row changes; the previous build never calls the routines."}
-- +goose Up

-- One row per moved product row. A reversal moves it back and stamps reversed_at.
CREATE TABLE football.competition_fixture_moves (
    move_id uuid PRIMARY KEY DEFAULT uuidv7(),
    redirect_id uuid NOT NULL
        REFERENCES football.competition_identity_redirects (redirect_id),
    relation text NOT NULL CHECK (relation IN ('product_fixtures', 'product_team_match_history')),
    fixture_id uuid NOT NULL,
    from_competition_id uuid NOT NULL,
    to_competition_id uuid NOT NULL,
    moved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reversed_at timestamptz,
    CHECK (from_competition_id <> to_competition_id)
);
CREATE UNIQUE INDEX competition_fixture_moves_active
    ON football.competition_fixture_moves (relation, fixture_id) WHERE reversed_at IS NULL;
CREATE INDEX competition_fixture_moves_redirect
    ON football.competition_fixture_moves (redirect_id) WHERE reversed_at IS NULL;

-- A copy whose product rows have all moved is retired: kept for lineage and its
-- provider mappings, hidden from the public competition list.
CREATE TABLE football.competition_retirements (
    retirement_id uuid PRIMARY KEY DEFAULT uuidv7(),
    competition_id uuid NOT NULL REFERENCES football.product_competitions (competition_id),
    redirect_id uuid NOT NULL
        REFERENCES football.competition_identity_redirects (redirect_id),
    retired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reversed_at timestamptz
);
CREATE UNIQUE INDEX competition_retirements_active
    ON football.competition_retirements (competition_id) WHERE reversed_at IS NULL;

-- +goose StatementBegin
CREATE FUNCTION football.product_competition_retired(competition uuid) RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT EXISTS (SELECT 1 FROM football.competition_retirements r
                   WHERE r.competition_id = competition AND r.reversed_at IS NULL)
$$;

-- Journal rows are never deleted; one changes only once, when it is reversed.
CREATE FUNCTION football.guard_competition_rehoming_journal() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, football AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'competition rehoming journals are append-only';
    END IF;
    IF OLD.reversed_at IS NOT NULL OR NEW.reversed_at IS NULL
       OR (to_jsonb(NEW) - 'reversed_at') IS DISTINCT FROM (to_jsonb(OLD) - 'reversed_at') THEN
        RAISE EXCEPTION 'a competition rehoming row changes only by its reversal';
    END IF;
    RETURN NEW;
END;
$$;

-- Moves at most batch_size product fixtures of one redirected copy, with their
-- history rows, then history-only rows, to the root competition. Rows waiting in
-- the same-event queue are left for a later batch, so the resolver never sees a
-- fixture change competition mid-assessment. Moved fixtures are queued for the
-- same-event resolver. When nothing is left the copy is retired.
CREATE FUNCTION football.rehome_competition_batch(redirect uuid, batch_size integer)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    copy_id uuid;
    root_id uuid;
    fixtures uuid[];
    history uuid[];
    remaining bigint;
    retired boolean := false;
BEGIN
    PERFORM football.acquire_transaction_lock(20, 'product-identity-admission', false, true);
    SELECT r.competition_id, r.root_competition_id INTO copy_id, root_id
    FROM football.competition_identity_redirects r
    WHERE r.redirect_id = redirect AND r.reversed_at IS NULL;
    IF copy_id IS NULL THEN
        RAISE EXCEPTION 'redirect % is not active', redirect;
    END IF;
    SELECT coalesce(array_agg(f.fixture_id), '{}') INTO fixtures FROM (
        SELECT f.fixture_id FROM football.product_fixtures f
        WHERE f.competition_id = copy_id
          AND NOT EXISTS (SELECT 1 FROM football.fixture_same_event_pending p
                          WHERE p.fixture_id = f.fixture_id)
        ORDER BY f.fixture_id
        LIMIT greatest(1, least(batch_size, 1000))
        FOR UPDATE OF f SKIP LOCKED) f;
    -- History rows of those fixtures, plus rows whose fixture is not under the copy_id
    -- (history-only, or already moved), within the same bound.
    SELECT coalesce(array_agg(h.fixture_id), '{}') INTO history FROM (
        SELECT h.fixture_id FROM football.product_team_match_history h
        WHERE h.competition_id = copy_id
          AND (h.fixture_id = ANY(fixtures)
               OR NOT EXISTS (SELECT 1 FROM football.product_fixtures f
                              WHERE f.fixture_id = h.fixture_id AND f.competition_id = copy_id))
        ORDER BY h.fixture_id
        LIMIT greatest(1, least(batch_size, 1000)) + cardinality(fixtures)
        FOR UPDATE OF h SKIP LOCKED) h;
    INSERT INTO football.competition_fixture_moves (
        redirect_id, relation, fixture_id, from_competition_id, to_competition_id)
    SELECT redirect, 'product_fixtures', id, copy_id, root_id FROM unnest(fixtures) id
    UNION ALL
    SELECT redirect, 'product_team_match_history', id, copy_id, root_id FROM unnest(history) id;
    UPDATE football.product_fixtures SET competition_id = root_id, updated_at = clock_timestamp()
    WHERE fixture_id = ANY(fixtures) AND competition_id = copy_id;
    UPDATE football.product_team_match_history SET competition_id = root_id
    WHERE fixture_id = ANY(history) AND competition_id = copy_id;
    INSERT INTO football.fixture_same_event_pending (fixture_id)
    SELECT unnest(fixtures) ON CONFLICT (fixture_id) DO NOTHING;
    SELECT (SELECT count(*) FROM football.product_fixtures WHERE competition_id = copy_id)
         + (SELECT count(*) FROM football.product_team_match_history WHERE competition_id = copy_id)
    INTO remaining;
    IF remaining = 0 AND NOT football.product_competition_retired(copy_id) THEN
        INSERT INTO football.competition_retirements (competition_id, redirect_id)
        VALUES (copy_id, redirect);
        retired := true;
    END IF;
    RETURN jsonb_build_object('fixtures', to_jsonb(fixtures), 'history', cardinality(history),
                              'remaining', remaining, 'retired', retired);
END;
$$;

-- Moves a batch of a redirect's moved rows back to the copy; the redirect itself
-- can be reversed only once nothing it moved is still moved.
CREATE FUNCTION football.reverse_competition_rehoming(redirect uuid, batch_size integer)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    moved integer;
    returned uuid[];
BEGIN
    PERFORM football.acquire_transaction_lock(20, 'product-identity-admission', false, true);
    UPDATE football.competition_retirements SET reversed_at = clock_timestamp()
    WHERE redirect_id = redirect AND reversed_at IS NULL;
    WITH batch AS (
        UPDATE football.competition_fixture_moves m SET reversed_at = clock_timestamp()
        WHERE m.move_id IN (SELECT move_id FROM football.competition_fixture_moves
                            WHERE redirect_id = redirect AND reversed_at IS NULL
                            ORDER BY move_id LIMIT greatest(1, least(batch_size, 1000)))
        RETURNING m.relation, m.fixture_id, m.from_competition_id, m.to_competition_id
    ), fixtures AS (
        UPDATE football.product_fixtures f
        SET competition_id = b.from_competition_id, updated_at = clock_timestamp()
        FROM batch b
        WHERE b.relation = 'product_fixtures' AND f.fixture_id = b.fixture_id
          AND f.competition_id = b.to_competition_id
        RETURNING f.fixture_id
    ), history AS (
        UPDATE football.product_team_match_history h SET competition_id = b.from_competition_id
        FROM batch b
        WHERE b.relation = 'product_team_match_history' AND h.fixture_id = b.fixture_id
          AND h.competition_id = b.to_competition_id
        RETURNING h.fixture_id
    )
    SELECT (SELECT count(*) FROM batch),
           (SELECT coalesce(array_agg(fixture_id), '{}') FROM fixtures)
    INTO moved, returned;
    INSERT INTO football.fixture_same_event_pending (fixture_id)
    SELECT unnest(returned) ON CONFLICT (fixture_id) DO NOTHING;
    RETURN moved;
END;
$$;

-- A redirect is reversed only after its moves are.
CREATE OR REPLACE FUNCTION football.reverse_competition_redirect(redirect uuid, reason text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM football.competition_fixture_moves
               WHERE redirect_id = redirect AND reversed_at IS NULL) THEN
        RAISE EXCEPTION 'reverse the competition rehoming of this redirect first';
    END IF;
    UPDATE football.competition_identity_redirects
    SET reversed_at = clock_timestamp(), reversal_reason = reason
    WHERE redirect_id = redirect AND reversed_at IS NULL;
    RETURN FOUND;
END;
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.rehome_competition_batch(uuid, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.reverse_competition_rehoming(uuid, integer) FROM PUBLIC;

CREATE TRIGGER guard_competition_fixture_moves
    BEFORE UPDATE OR DELETE ON football.competition_fixture_moves
    FOR EACH ROW EXECUTE FUNCTION football.guard_competition_rehoming_journal();
CREATE TRIGGER guard_competition_fixture_moves_truncate
    BEFORE TRUNCATE ON football.competition_fixture_moves
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_competition_rehoming_journal();
CREATE TRIGGER guard_competition_retirements
    BEFORE UPDATE OR DELETE ON football.competition_retirements
    FOR EACH ROW EXECUTE FUNCTION football.guard_competition_rehoming_journal();
CREATE TRIGGER guard_competition_retirements_truncate
    BEFORE TRUNCATE ON football.competition_retirements
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_competition_rehoming_journal();

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.competition_fixture_moves) THEN
        RAISE EXCEPTION 'competition fixtures were moved; roll forward';
    END IF;
END $$;
CREATE OR REPLACE FUNCTION football.reverse_competition_redirect(redirect uuid, reason text) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    UPDATE football.competition_identity_redirects
    SET reversed_at = clock_timestamp(), reversal_reason = reason
    WHERE redirect_id = redirect AND reversed_at IS NULL
    RETURNING true
$$;
-- +goose StatementEnd
DROP TRIGGER guard_competition_retirements_truncate ON football.competition_retirements;
DROP TRIGGER guard_competition_retirements ON football.competition_retirements;
DROP TRIGGER guard_competition_fixture_moves_truncate ON football.competition_fixture_moves;
DROP TRIGGER guard_competition_fixture_moves ON football.competition_fixture_moves;
DROP FUNCTION football.reverse_competition_rehoming(uuid, integer);
DROP FUNCTION football.rehome_competition_batch(uuid, integer);
DROP FUNCTION football.guard_competition_rehoming_journal();
DROP FUNCTION football.product_competition_retired(uuid);
DROP TABLE football.competition_retirements;
DROP TABLE football.competition_fixture_moves;
