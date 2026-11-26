-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Previous builds still update fixture and observation rows through the same triggers. Only score-only events for already excluded duplicate members are omitted; representative and membership events keep their existing shape and ordering."}
-- +goose Up
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.stage_product_events(items jsonb)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF items IS NULL OR jsonb_array_length(items) = 0
       OR current_setting('matchforge.product_events', true) = 'off' THEN
        RETURN;
    END IF;
    INSERT INTO football.product_events AS e (scope, entity_type, entity_id, changes, invalidates, payload)
    SELECT staged.scope, staged.entity_type, staged.entity_id,
           football.product_event_union(staged.changes),
           football.product_event_union(staged.invalidates),
           football.product_event_payload(staged.payload)
    FROM (
        SELECT item->>'scope' AS scope, item->>'entity_type' AS entity_type,
               (item->>'entity_id')::uuid AS entity_id,
               ARRAY(SELECT jsonb_array_elements_text(item->'changes')) AS changes,
               ARRAY(SELECT jsonb_array_elements_text(COALESCE(item->'invalidates', '[]'))) AS invalidates,
               COALESCE(item->'payload', '{}') AS payload
        FROM jsonb_array_elements(items) item
    ) staged
    -- Serving already excludes these members. Their observations still update
    -- the provider fixture, but there is no public score to refresh.
    WHERE (
        staged.entity_type = 'fixture'
        AND staged.scope ~ '^fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}$'
        AND cardinality(staged.changes) > 0
        AND staged.changes <@ ARRAY['status', 'score', 'live', 'freshness']
        AND jsonb_typeof(staged.payload) = 'object'
        AND EXISTS (
            SELECT 1
            FROM football.fixture_identity_resolutions resolution
            WHERE resolution.member_fixture_id = staged.entity_id
              AND resolution.active
              AND resolution.resolution_status = 'DUPLICATE_RESOLVED'
              AND resolution.representative_fixture_id <> staged.entity_id
        )
    ) IS NOT TRUE
    GROUP BY staged.scope, staged.entity_type, staged.entity_id
    ON CONFLICT (xact, scope, entity_type, entity_id) WHERE stream_offset IS NULL DO UPDATE SET
        changes = football.product_event_merge(e.changes, EXCLUDED.changes),
        invalidates = football.product_event_merge(e.invalidates, EXCLUDED.invalidates),
        payload = e.payload || EXCLUDED.payload;
END;
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.stage_product_events(items jsonb)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF items IS NULL OR jsonb_array_length(items) = 0
       OR current_setting('matchforge.product_events', true) = 'off' THEN
        RETURN;
    END IF;
    INSERT INTO football.product_events AS e (scope, entity_type, entity_id, changes, invalidates, payload)
    SELECT staged.scope, staged.entity_type, staged.entity_id,
           football.product_event_union(staged.changes),
           football.product_event_union(staged.invalidates),
           football.product_event_payload(staged.payload)
    FROM (
        SELECT item->>'scope' AS scope, item->>'entity_type' AS entity_type,
               (item->>'entity_id')::uuid AS entity_id,
               ARRAY(SELECT jsonb_array_elements_text(item->'changes')) AS changes,
               ARRAY(SELECT jsonb_array_elements_text(COALESCE(item->'invalidates', '[]'))) AS invalidates,
               COALESCE(item->'payload', '{}') AS payload
        FROM jsonb_array_elements(items) item
    ) staged
    GROUP BY staged.scope, staged.entity_type, staged.entity_id
    ON CONFLICT (xact, scope, entity_type, entity_id) WHERE stream_offset IS NULL DO UPDATE SET
        changes = football.product_event_merge(e.changes, EXCLUDED.changes),
        invalidates = football.product_event_merge(e.invalidates, EXCLUDED.invalidates),
        payload = e.payload || EXCLUDED.payload;
END;
$$;
-- +goose StatementEnd
