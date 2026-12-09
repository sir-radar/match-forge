-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Expands football.competition_identity_redirects.rule to allow provisional_canonical_match_v1 and fixtureless_duplicate_copy_v1, adds a partial unique index preventing duplicate active competition provider mappings for the same provider, native ID and scope, and updates football.rehome_competition_batch so retiring a redirected copy closes or repoints open provider mappings to the root, migrates official_source_scopes and product_context_capabilities, and clears derived standings on the retired copy."}
-- +goose Up

ALTER TABLE football.competition_identity_redirects
    DROP CONSTRAINT IF EXISTS competition_identity_redirects_rule_check;

ALTER TABLE football.competition_identity_redirects
    ADD CONSTRAINT competition_identity_redirects_rule_check
    CHECK (rule IN (
        'crosswalk_successor_v1',
        'schedule_corroborated_competition_v1',
        'provisional_canonical_match_v1',
        'fixtureless_duplicate_copy_v1'
    ));

CREATE UNIQUE INDEX IF NOT EXISTS competition_provider_mappings_active_unique
    ON football.competition_provider_mappings (
        provider_id, provider_competition_id, provider_competition_scope
    )
    WHERE valid_to IS NULL;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.rehome_competition_batch(redirect uuid, batch_size integer)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE
    copy_id uuid;
    root_id uuid;
    fixtures uuid[];
    history uuid[];
    remaining bigint;
    retired boolean := false;
    closed_at timestamptz;
    mapped_rec record;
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
    IF remaining = 0 THEN
        UPDATE football.official_source_scopes
        SET competition_id = root_id, updated_at = clock_timestamp()
        WHERE competition_id = copy_id;

        INSERT INTO football.product_context_capabilities (
            competition_id, provider, resource, status, observed_at, source_snapshot_id
        )
        SELECT root_id, provider, resource, status, observed_at, source_snapshot_id
        FROM football.product_context_capabilities
        WHERE competition_id = copy_id
        ON CONFLICT (competition_id, provider, resource) DO NOTHING;
        DELETE FROM football.product_context_capabilities WHERE competition_id = copy_id;

        DELETE FROM football.product_standings WHERE competition_id = copy_id;

        closed_at := clock_timestamp();
        FOR mapped_rec IN
            UPDATE football.competition_provider_mappings
            SET valid_to = closed_at
            WHERE competition_id = copy_id AND valid_to IS NULL
            RETURNING provider_id, provider_competition_id, provider_competition_scope,
                      first_seen_at, last_seen_at, mapping_method, mapping_confidence,
                      source_snapshot_id
        LOOP
            IF NOT EXISTS (
                SELECT 1 FROM football.competition_provider_mappings existing
                WHERE existing.provider_id = mapped_rec.provider_id
                  AND existing.provider_competition_id = mapped_rec.provider_competition_id
                  AND existing.provider_competition_scope = mapped_rec.provider_competition_scope
                  AND existing.valid_to IS NULL
            ) THEN
                INSERT INTO football.competition_provider_mappings (
                    competition_id, provider_id, provider_competition_id,
                    provider_competition_scope, valid_from, first_seen_at, last_seen_at,
                    mapping_method, mapping_confidence, source_snapshot_id
                ) VALUES (
                    root_id, mapped_rec.provider_id, mapped_rec.provider_competition_id,
                    mapped_rec.provider_competition_scope, closed_at,
                    mapped_rec.first_seen_at, mapped_rec.last_seen_at,
                    mapped_rec.mapping_method, mapped_rec.mapping_confidence,
                    mapped_rec.source_snapshot_id
                );
            END IF;
        END LOOP;

        IF NOT football.product_competition_retired(copy_id) THEN
            INSERT INTO football.competition_retirements (competition_id, redirect_id)
            VALUES (copy_id, redirect);
            retired := true;
        END IF;
    END IF;
    RETURN jsonb_build_object('fixtures', to_jsonb(fixtures), 'history', cardinality(history),
                              'remaining', remaining, 'retired', retired);
END;
$$;
-- +goose StatementEnd

-- +goose Down
DROP INDEX IF EXISTS football.competition_provider_mappings_active_unique;
ALTER TABLE football.competition_identity_redirects
    DROP CONSTRAINT IF EXISTS competition_identity_redirects_rule_check;
ALTER TABLE football.competition_identity_redirects
    ADD CONSTRAINT competition_identity_redirects_rule_check
    CHECK (rule IN ('crosswalk_successor_v1', 'schedule_corroborated_competition_v1'));
