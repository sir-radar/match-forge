-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Previous builds still write the same fixture and observation rows through the same triggers and read the same representative view. Score changes for duplicate members now also stage valid public fixture events."}
-- +goose Up
-- Public fixture lists expose each eligible row. Internal readers still use representatives.
CREATE VIEW football.product_visible_fixtures AS
SELECT f.fixture_id,
       COALESCE(competition.competition_id, f.competition_id) AS competition_id,
       f.home_team_id, f.away_team_id, f.kickoff_at, f.status,
       f.home_score, f.away_score, f.venue, f.round_name,
       f.forecast_availability, f.updated_at, f.result_score_basis, f.identity_status
FROM football.product_effective_fixtures f
LEFT JOIN LATERAL (
    SELECT min(cm.competition_id::text)::uuid AS competition_id
    FROM football.match_provider_mappings mm
    JOIN football.providers p ON p.id = mm.provider_id
    JOIN football.product_provider_fixture_observations o
      ON o.provider_code = p.code AND o.provider_match_id = mm.provider_match_id
     AND o.canonical_fixture_id = f.fixture_id
    JOIN football.competition_provider_mappings cm
      ON cm.provider_id = p.id AND cm.provider_competition_id = o.provider_competition_id
     AND cm.valid_to IS NULL AND cm.mapping_confidence = 1
     AND football.product_mapping_trusted('competition', cm.id, cm.competition_id)
    WHERE f.identity_status = 'PROVISIONAL'
      AND mm.match_id = f.fixture_id AND mm.valid_to IS NULL
      AND mm.mapping_confidence = 1
    HAVING count(DISTINCT cm.competition_id) = 1
) competition ON true
WHERE (f.identity_status <> 'PROVISIONAL' OR EXISTS (
    SELECT 1 FROM football.match_provider_mappings mapping
    WHERE mapping.match_id = f.fixture_id AND mapping.valid_to IS NULL
));

CREATE OR REPLACE VIEW football.product_serving_fixtures AS
SELECT f.* FROM football.product_visible_fixtures f
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions resolution
    WHERE resolution.member_fixture_id = f.fixture_id AND resolution.active
      AND resolution.resolution_status = 'DUPLICATE_RESOLVED'
      AND resolution.member_fixture_id <> resolution.representative_fixture_id
      AND resolution.created_at <= statement_timestamp()
);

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

-- +goose Down
CREATE OR REPLACE VIEW football.product_serving_fixtures AS
SELECT f.fixture_id,
       COALESCE(competition.competition_id, f.competition_id) AS competition_id,
       f.home_team_id, f.away_team_id, f.kickoff_at, f.status,
       f.home_score, f.away_score, f.venue, f.round_name,
       f.forecast_availability, f.updated_at, f.result_score_basis, f.identity_status
FROM football.product_effective_fixtures f
LEFT JOIN LATERAL (
    SELECT min(cm.competition_id::text)::uuid AS competition_id
    FROM football.match_provider_mappings mm
    JOIN football.providers p ON p.id = mm.provider_id
    JOIN football.product_provider_fixture_observations o
      ON o.provider_code = p.code AND o.provider_match_id = mm.provider_match_id
     AND o.canonical_fixture_id = f.fixture_id
    JOIN football.competition_provider_mappings cm
      ON cm.provider_id = p.id AND cm.provider_competition_id = o.provider_competition_id
     AND cm.valid_to IS NULL AND cm.mapping_confidence = 1
     AND football.product_mapping_trusted('competition', cm.id, cm.competition_id)
    WHERE f.identity_status = 'PROVISIONAL'
      AND mm.match_id = f.fixture_id AND mm.valid_to IS NULL
      AND mm.mapping_confidence = 1
    HAVING count(DISTINCT cm.competition_id) = 1
) competition ON true
WHERE (f.identity_status <> 'PROVISIONAL' OR EXISTS (
    SELECT 1 FROM football.match_provider_mappings mapping
    WHERE mapping.match_id = f.fixture_id AND mapping.valid_to IS NULL
))
AND NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions resolution
    WHERE resolution.member_fixture_id = f.fixture_id AND resolution.active
      AND resolution.resolution_status = 'DUPLICATE_RESOLVED'
      AND resolution.member_fixture_id <> resolution.representative_fixture_id
      AND resolution.created_at <= statement_timestamp()
);


DROP VIEW football.product_visible_fixtures;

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
