-- +goose Up
-- P04-01: committed, ordered product events for browser delivery.
-- Statement triggers on the existing publication tables stage one event per
-- changed entity, scope and transaction. A deferred constraint trigger assigns
-- gapless per-scope offsets and entity versions at commit while holding the
-- scope rows, so offsets commit in order. Writers, fences and work owners are
-- unchanged: a rejected or rolled-back write leaves no event.

CREATE TABLE football.product_event_streams (
    scope text PRIMARY KEY CHECK (scope ~ '^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)$'),
    head_offset bigint NOT NULL DEFAULT 0 CHECK (head_offset >= 0),
    -- Every offset at or below this value has been pruned.
    retained_after bigint NOT NULL DEFAULT 0 CHECK (retained_after >= 0 AND retained_after <= head_offset),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
COMMENT ON TABLE football.product_event_streams IS
    'Committed event offset per scope. Locked only at commit by publish_product_events.';

CREATE TABLE football.product_event_entities (
    entity_type text NOT NULL CHECK (entity_type IN ('fixture','sync_run','report','prediction')),
    entity_id uuid NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    PRIMARY KEY (entity_type, entity_id)
);
COMMENT ON TABLE football.product_event_entities IS
    'Monotonic entity version assigned at commit; never pruned so versions never repeat.';

CREATE TABLE football.product_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    change_id uuid NOT NULL DEFAULT gen_random_uuid() UNIQUE,
    schema_version smallint NOT NULL DEFAULT 1 CHECK (schema_version = 1),
    scope text NOT NULL CHECK (scope ~ '^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)$'),
    stream_offset bigint CHECK (stream_offset > 0),
    entity_type text NOT NULL CHECK (entity_type IN ('fixture','sync_run','report','prediction')),
    entity_id uuid NOT NULL,
    entity_version bigint CHECK (entity_version > 0),
    previous_version bigint CHECK (previous_version > 0),
    changes text[] NOT NULL CHECK (cardinality(changes) > 0),
    invalidates text[] NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object'),
    xact xid8 NOT NULL DEFAULT pg_current_xact_id(),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    published_at timestamptz,
    UNIQUE (scope, stream_offset),
    CHECK ((stream_offset IS NULL) = (published_at IS NULL)),
    CHECK ((stream_offset IS NULL) = (entity_version IS NULL))
);
COMMENT ON TABLE football.product_events IS
    'Bounded replay log for browser delivery. Not source evidence; pruned by prune_product_events.';
-- One staged event per entity and scope in a transaction; repeated writes merge.
CREATE UNIQUE INDEX product_events_staged ON football.product_events (xact, scope, entity_type, entity_id)
    WHERE stream_offset IS NULL;

-- +goose StatementBegin
CREATE FUNCTION football.product_event_merge(left_values text[], right_values text[])
RETURNS text[] LANGUAGE sql IMMUTABLE AS $$
    SELECT COALESCE(array_agg(DISTINCT value ORDER BY value), '{}')
    FROM unnest(left_values || right_values) value
$$;
-- +goose StatementEnd
CREATE AGGREGATE football.product_event_union(text[]) (
    SFUNC = football.product_event_merge, STYPE = text[], INITCOND = '{}'
);
CREATE AGGREGATE football.product_event_payload(jsonb) (
    SFUNC = jsonb_concat, STYPE = jsonb, INITCOND = '{}'
);

-- +goose StatementBegin
CREATE FUNCTION football.product_event_day_scope(kickoff timestamptz)
RETURNS text LANGUAGE sql STABLE AS $$
    SELECT 'fixtures:' || to_char(kickoff AT TIME ZONE 'Africa/Lagos', 'YYYY-MM-DD')
$$;
-- +goose StatementEnd

-- items: [{scope, entity_type, entity_id, changes[], invalidates[], payload{}}].
-- +goose StatementBegin
CREATE FUNCTION football.stage_product_events(items jsonb)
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

-- Runs at commit. Scope rows are locked in scope order and entity versions in
-- entity order, after every other lock the transaction took, and held only for
-- the commit. A later offset therefore cannot commit before an earlier one.
-- +goose StatementBegin
CREATE FUNCTION football.publish_product_events()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_xact xid8 := pg_current_xact_id();
    scopes text[];
BEGIN
    -- The trigger fires once per staged row; the first firing publishes them
    -- all, so later firings return without rescanning the staged rows.
    IF current_setting('matchforge.product_events_staged', true) IS DISTINCT FROM 'on' THEN
        RETURN NULL;
    END IF;
    PERFORM set_config('matchforge.product_events_staged', 'off', true);
    SELECT array_agg(DISTINCT scope ORDER BY scope) INTO scopes
    FROM football.product_events WHERE xact = current_xact AND stream_offset IS NULL;
    IF scopes IS NULL THEN
        RETURN NULL;
    END IF;
    INSERT INTO football.product_event_streams (scope)
    SELECT scope FROM unnest(scopes) scope ORDER BY scope
    ON CONFLICT (scope) DO NOTHING;
    PERFORM 1 FROM football.product_event_streams
    WHERE scope = ANY (scopes) ORDER BY scope FOR UPDATE;

    INSERT INTO football.product_event_entities AS version (entity_type, entity_id, version)
    SELECT DISTINCT entity_type, entity_id, 1 FROM football.product_events
    WHERE xact = current_xact AND stream_offset IS NULL
    ORDER BY entity_type, entity_id
    ON CONFLICT (entity_type, entity_id) DO UPDATE SET version = version.version + 1;

    -- Offsets continue from each locked head in staging order.
    UPDATE football.product_events event
    SET stream_offset = stream.head_offset + staged.position,
        entity_version = version.version,
        previous_version = NULLIF(version.version - 1, 0),
        published_at = clock_timestamp()
    FROM (
        SELECT event_id, row_number() OVER (PARTITION BY scope ORDER BY event_id) AS position
        FROM football.product_events WHERE xact = current_xact AND stream_offset IS NULL
    ) staged, football.product_event_streams stream, football.product_event_entities version
    WHERE event.event_id = staged.event_id
      AND stream.scope = event.scope
      AND version.entity_type = event.entity_type AND version.entity_id = event.entity_id;

    UPDATE football.product_event_streams stream
    SET head_offset = (SELECT max(stream_offset) FROM football.product_events WHERE scope = stream.scope),
        updated_at = clock_timestamp()
    WHERE stream.scope = ANY (scopes);

    -- A wake-up hint only; readers replay from the table.
    PERFORM pg_notify('matchforge_product_events',
        CASE WHEN length(array_to_string(scopes, ',')) <= 7000 THEN array_to_string(scopes, ',') ELSE '*' END);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
-- Marks the transaction as having staged events, once per statement.
-- +goose StatementBegin
CREATE FUNCTION football.mark_product_events_staged()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM set_config('matchforge.product_events_staged', 'on', true);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER mark_product_events_staged
    AFTER INSERT ON football.product_events
    FOR EACH STATEMENT EXECUTE FUNCTION football.mark_product_events_staged();
CREATE CONSTRAINT TRIGGER publish_product_events
    AFTER INSERT ON football.product_events
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION football.publish_product_events();

-- Canonical fixture changes. A kickoff that moves days publishes in both days.
-- +goose StatementBegin
CREATE FUNCTION football.stage_fixture_insert_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
        'scope', football.product_event_day_scope(created.kickoff_at),
        'entity_type', 'fixture', 'entity_id', created.fixture_id,
        'changes', jsonb_build_array('created'), 'invalidates', jsonb_build_array('fixture'),
        'payload', jsonb_build_object('status', created.status, 'home_score', created.home_score,
            'away_score', created.away_score, 'score_basis', created.result_score_basis,
            'kickoff_at', created.kickoff_at))))
    FROM created;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_fixture_insert_events AFTER INSERT ON football.product_fixtures
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_fixture_insert_events();

-- +goose StatementBegin
CREATE FUNCTION football.stage_fixture_update_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.stage_product_events((WITH changed AS (
        SELECT after.*, before.kickoff_at AS previous_kickoff_at,
               array_remove(ARRAY[
                   CASE WHEN after.kickoff_at IS DISTINCT FROM before.kickoff_at THEN 'kickoff' END,
                   CASE WHEN after.status IS DISTINCT FROM before.status THEN 'status' END,
                   CASE WHEN (after.home_score, after.away_score, after.result_score_basis)
                        IS DISTINCT FROM (before.home_score, before.away_score, before.result_score_basis)
                        THEN 'score' END,
                   CASE WHEN after.identity_status IS DISTINCT FROM before.identity_status THEN 'identity' END,
                   CASE WHEN (after.competition_id, after.home_team_id, after.away_team_id, after.venue,
                              after.round_name, after.forecast_availability)
                        IS DISTINCT FROM (before.competition_id, before.home_team_id, before.away_team_id,
                              before.venue, before.round_name, before.forecast_availability)
                        THEN 'details' END
               ], NULL) AS changes
        FROM after JOIN before USING (fixture_id)
    ), scoped AS (
        SELECT football.product_event_day_scope(kickoff_at) AS scope, * FROM changed
        WHERE cardinality(changes) > 0
        UNION
        SELECT football.product_event_day_scope(previous_kickoff_at), * FROM changed
        WHERE cardinality(changes) > 0
    )
    SELECT jsonb_agg(jsonb_build_object(
        'scope', scoped.scope, 'entity_type', 'fixture', 'entity_id', scoped.fixture_id,
        'changes', to_jsonb(scoped.changes),
        'invalidates', CASE WHEN scoped.changes && ARRAY['status','score']
            THEN jsonb_build_array('fixture','live') ELSE jsonb_build_array('fixture') END,
        'payload', jsonb_build_object('status', scoped.status, 'home_score', scoped.home_score,
            'away_score', scoped.away_score, 'score_basis', scoped.result_score_basis,
            'kickoff_at', scoped.kickoff_at)))
    FROM scoped));
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_fixture_update_events AFTER UPDATE ON football.product_fixtures
    REFERENCING OLD TABLE AS before NEW TABLE AS after
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_fixture_update_events();

-- Provider live observations. A new semantic observation is a live change. A
-- refresh that only extends stale_after is a freshness change, published only
-- for in-play fixtures whose served status and score it matches.
-- +goose StatementBegin
CREATE FUNCTION football.stage_live_observation_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
            'scope', football.product_event_day_scope(fixture.kickoff_at),
            'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
            'changes', jsonb_build_array('live'), 'invalidates', jsonb_build_array('fixture','live'))))
        FROM created JOIN football.product_fixtures fixture ON fixture.fixture_id = created.canonical_fixture_id;
        RETURN NULL;
    END IF;
    PERFORM football.stage_product_events((WITH moved AS (
        SELECT before.canonical_fixture_id AS fixture_id FROM before JOIN after USING (observation_id)
        WHERE before.canonical_fixture_id IS DISTINCT FROM after.canonical_fixture_id
        UNION
        SELECT after.canonical_fixture_id FROM before JOIN after USING (observation_id)
        WHERE before.canonical_fixture_id IS DISTINCT FROM after.canonical_fixture_id
    ), refreshed AS (
        SELECT after.canonical_fixture_id AS fixture_id, max(after.stale_after) AS stale_after,
               max(after.last_fetched_at) AS last_fetched_at
        FROM before JOIN after USING (observation_id)
        JOIN football.product_fixtures fixture ON fixture.fixture_id = after.canonical_fixture_id
        WHERE before.canonical_fixture_id IS NOT DISTINCT FROM after.canonical_fixture_id
          AND after.stale_after > before.stale_after
          AND after.canonical_status IN ('LIVE','HALF_TIME','INTERRUPTED','SUSPENDED')
          AND after.canonical_status = fixture.status
          AND (after.home_score, after.away_score) IS NOT DISTINCT FROM (fixture.home_score, fixture.away_score)
        GROUP BY after.canonical_fixture_id
    )
    SELECT jsonb_agg(item) FROM (
        SELECT jsonb_build_object('scope', football.product_event_day_scope(fixture.kickoff_at),
            'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
            'changes', jsonb_build_array('live'), 'invalidates', jsonb_build_array('fixture','live')) AS item
        FROM moved JOIN football.product_fixtures fixture USING (fixture_id)
        UNION ALL
        SELECT jsonb_build_object('scope', football.product_event_day_scope(fixture.kickoff_at),
            'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
            'changes', jsonb_build_array('freshness'), 'invalidates', jsonb_build_array(),
            'payload', jsonb_build_object('stale_after', refreshed.stale_after,
                'last_fetched_at', refreshed.last_fetched_at))
        FROM refreshed JOIN football.product_fixtures fixture USING (fixture_id)
    ) items));
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_live_observation_insert_events AFTER INSERT ON football.product_provider_fixture_observations
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_live_observation_events();
CREATE TRIGGER stage_live_observation_update_events AFTER UPDATE ON football.product_provider_fixture_observations
    REFERENCING OLD TABLE AS before NEW TABLE AS after
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_live_observation_events();

-- Match resources: events, statistics, lineups and other details. A refresh
-- that changes only last_fetched_at publishes nothing.
-- +goose StatementBegin
CREATE FUNCTION football.product_resource_change(resource_type text)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN resource_type IN ('NORMALIZED_EVENTS','EVENTS') THEN
            jsonb_build_object('changes', jsonb_build_array('events'), 'invalidates', jsonb_build_array('fixture','live'))
        WHEN resource_type IN ('NORMALIZED_STATISTICS','STATISTICS','SHOTS','MOMENTUM','PLAYER_RATINGS') THEN
            jsonb_build_object('changes', jsonb_build_array('statistics'), 'invalidates', jsonb_build_array('live'))
        WHEN resource_type LIKE '%LINEUPS' THEN
            jsonb_build_object('changes', jsonb_build_array('lineups'), 'invalidates', jsonb_build_array('context'))
        ELSE jsonb_build_object('changes', jsonb_build_array('resource'), 'invalidates', jsonb_build_array('live','context'))
    END
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE FUNCTION football.stage_resource_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM football.stage_product_events(jsonb_agg(
            football.product_resource_change(created.resource_type) || jsonb_build_object(
                'scope', football.product_event_day_scope(fixture.kickoff_at),
                'entity_type', 'fixture', 'entity_id', fixture.fixture_id)))
        FROM created JOIN football.product_fixtures fixture ON fixture.fixture_id = created.canonical_fixture_id;
        RETURN NULL;
    END IF;
    PERFORM football.stage_product_events((
        SELECT jsonb_agg(football.product_resource_change(changed.resource_type) || jsonb_build_object(
            'scope', football.product_event_day_scope(fixture.kickoff_at),
            'entity_type', 'fixture', 'entity_id', fixture.fixture_id))
        FROM (
            SELECT after.resource_type, after.canonical_fixture_id AS fixture_id
            FROM before JOIN after USING (resource_observation_id)
            WHERE (after.canonical_fixture_id, after.availability_status, after.payload, after.observed_at)
                  IS DISTINCT FROM (before.canonical_fixture_id, before.availability_status, before.payload, before.observed_at)
            UNION
            SELECT before.resource_type, before.canonical_fixture_id
            FROM before JOIN after USING (resource_observation_id)
            WHERE before.canonical_fixture_id IS DISTINCT FROM after.canonical_fixture_id
        ) changed JOIN football.product_fixtures fixture USING (fixture_id)));
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_resource_insert_events AFTER INSERT ON football.product_provider_resource_observations
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_resource_events();
CREATE TRIGGER stage_resource_update_events AFTER UPDATE ON football.product_provider_resource_observations
    REFERENCING OLD TABLE AS before NEW TABLE AS after
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_resource_events();

-- New immutable forecasts.
-- +goose StatementBegin
CREATE FUNCTION football.stage_forecast_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
        'scope', football.product_event_day_scope(fixture.kickoff_at),
        'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
        'changes', jsonb_build_array('forecast'), 'invalidates', jsonb_build_array('fixture','forecasts'))))
    FROM created JOIN football.product_fixtures fixture USING (fixture_id);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_forecast_events AFTER INSERT ON football.product_forecasts
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_forecast_events();

-- Result recovery outcomes change the served lifecycle; attempt counters alone do not.
-- +goose StatementBegin
CREATE FUNCTION football.stage_recovery_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
            'scope', football.product_event_day_scope(fixture.kickoff_at),
            'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
            'changes', jsonb_build_array('recovery'), 'invalidates', jsonb_build_array('fixture'))))
        FROM created JOIN football.product_fixtures fixture USING (fixture_id);
        RETURN NULL;
    END IF;
    PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
        'scope', football.product_event_day_scope(fixture.kickoff_at),
        'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
        'changes', jsonb_build_array('recovery'), 'invalidates', jsonb_build_array('fixture'))))
    FROM before JOIN after USING (fixture_id, provider_code, purpose)
    JOIN football.product_fixtures fixture USING (fixture_id)
    WHERE (after.outcome, after.detail) IS DISTINCT FROM (before.outcome, before.detail);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_recovery_insert_events AFTER INSERT ON football.product_result_recovery_state
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_recovery_events();
CREATE TRIGGER stage_recovery_update_events AFTER UPDATE ON football.product_result_recovery_state
    REFERENCING OLD TABLE AS before NEW TABLE AS after
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_recovery_events();

-- Identity resolutions change which fixture is served; both sides are invalidated.
-- +goose StatementBegin
CREATE FUNCTION football.stage_identity_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
        'scope', football.product_event_day_scope(fixture.kickoff_at),
        'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
        'changes', jsonb_build_array('identity'), 'invalidates', jsonb_build_array('fixture'))))
    FROM (
        SELECT member_fixture_id AS fixture_id FROM changed
        UNION SELECT representative_fixture_id FROM changed
    ) affected JOIN football.product_fixtures fixture USING (fixture_id);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_identity_insert_events AFTER INSERT ON football.fixture_identity_resolutions
    REFERENCING NEW TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_identity_events();
CREATE TRIGGER stage_identity_update_events AFTER UPDATE ON football.fixture_identity_resolutions
    REFERENCING NEW TABLE AS changed
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_identity_events();

-- Published read reports, routed to the scope their readers subscribe to.
-- +goose StatementBegin
CREATE FUNCTION football.stage_read_report_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.stage_product_events((SELECT jsonb_agg(item) FROM (
        SELECT jsonb_build_object('scope', football.product_event_day_scope(fixture.kickoff_at),
            'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
            'changes', jsonb_build_array('context'), 'invalidates', jsonb_build_array('context')) AS item
        FROM created JOIN football.product_fixtures fixture ON fixture.fixture_id = created.scope_id
        WHERE created.report_kind = 'CONTEXT'
        UNION ALL
        SELECT jsonb_build_object('scope', football.product_event_day_scope(fixture.kickoff_at),
            'entity_type', 'fixture', 'entity_id', fixture.fixture_id,
            'changes', jsonb_build_array('interpretation'), 'invalidates', jsonb_build_array('interpretation'))
        FROM created JOIN football.product_forecasts forecast ON forecast.forecast_id = created.scope_id
        JOIN football.product_fixtures fixture ON fixture.fixture_id = forecast.fixture_id
        WHERE created.report_kind = 'INTERPRETATION'
        UNION ALL
        SELECT jsonb_build_object('scope', 'reports', 'entity_type', 'report', 'entity_id', created.scope_id,
            'changes', jsonb_build_array(lower(created.report_kind)),
            'invalidates', jsonb_build_array(lower(created.report_kind)))
        FROM created WHERE created.report_kind IN ('PERFORMANCE','MARKET_RELIABILITY')
        UNION ALL
        SELECT jsonb_build_object('scope', 'predictions', 'entity_type', 'prediction', 'entity_id', created.scope_id,
            'changes', jsonb_build_array('comparison'), 'invalidates', jsonb_build_array('predictions'))
        FROM created WHERE created.report_kind = 'COMPARISON'
    ) items));
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_read_report_events AFTER INSERT ON football.product_read_reports
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_read_report_events();

-- Admin sync runs: status and progress, not heartbeats.
-- +goose StatementBegin
CREATE FUNCTION football.stage_sync_run_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
            'scope', 'admin:sync', 'entity_type', 'sync_run', 'entity_id', created.run_id,
            'changes', jsonb_build_array('run_status'), 'invalidates', jsonb_build_array('sync_run'),
            'payload', jsonb_build_object('status', created.status, 'sync_type', created.sync_type))))
        FROM created;
        RETURN NULL;
    END IF;
    PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
        'scope', 'admin:sync', 'entity_type', 'sync_run', 'entity_id', after.run_id,
        'changes', to_jsonb(array_remove(ARRAY[
            CASE WHEN (after.status, after.started_at, after.finished_at, after.error_message)
                 IS DISTINCT FROM (before.status, before.started_at, before.finished_at, before.error_message)
                 THEN 'run_status' END,
            CASE WHEN after.summary IS DISTINCT FROM before.summary THEN 'progress' END], NULL)),
        'invalidates', jsonb_build_array('sync_run'),
        'payload', jsonb_build_object('status', after.status, 'sync_type', after.sync_type))))
    FROM before JOIN after USING (run_id)
    WHERE (after.status, after.started_at, after.finished_at, after.error_message, after.summary)
          IS DISTINCT FROM (before.status, before.started_at, before.finished_at, before.error_message, before.summary);
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_sync_run_insert_events AFTER INSERT ON football.product_sync_runs
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_sync_run_events();
CREATE TRIGGER stage_sync_run_update_events AFTER UPDATE ON football.product_sync_runs
    REFERENCING OLD TABLE AS before NEW TABLE AS after
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_sync_run_events();

-- External predictions: new captures and settlement revisions.
-- +goose StatementBegin
CREATE FUNCTION football.stage_external_prediction_events()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME = 'external_predictions' THEN
        PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
            'scope', 'predictions', 'entity_type', 'prediction', 'entity_id', created.prediction_id,
            'changes', jsonb_build_array('captured'), 'invalidates', jsonb_build_array('predictions'))))
        FROM created;
    ELSE
        PERFORM football.stage_product_events(jsonb_agg(jsonb_build_object(
            'scope', 'predictions', 'entity_type', 'prediction', 'entity_id', created.prediction_id,
            'changes', jsonb_build_array('settlement'), 'invalidates', jsonb_build_array('predictions'),
            'payload', jsonb_build_object('settlement_state', created.settlement_state))))
        FROM created;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER stage_external_prediction_events AFTER INSERT ON football.external_predictions
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_external_prediction_events();
CREATE TRIGGER stage_external_settlement_events AFTER INSERT ON football.external_prediction_result_revisions
    REFERENCING NEW TABLE AS created
    FOR EACH STATEMENT EXECUTE FUNCTION football.stage_external_prediction_events();

-- Retention: delete the oldest published events per scope, never past an
-- event younger than the window, and advance retained_after so readers that
-- resume from a pruned offset get a reset instead of a silent gap.
-- +goose StatementBegin
CREATE FUNCTION football.prune_product_events(retain interval, batch_limit integer)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    stream record;
    cutoff bigint;
    removed bigint := 0;
    deleted bigint;
BEGIN
    IF retain < interval '1 hour' OR batch_limit < 1 THEN
        RAISE EXCEPTION 'product event retention must be at least one hour with a positive batch';
    END IF;
    FOR stream IN
        SELECT scope, retained_after FROM football.product_event_streams
        WHERE retained_after < head_offset ORDER BY scope
    LOOP
        EXIT WHEN removed >= batch_limit;
        SELECT max(stream_offset) INTO cutoff FROM football.product_events
        WHERE scope = stream.scope
          AND stream_offset > stream.retained_after
          AND stream_offset <= stream.retained_after + (batch_limit - removed)
          AND published_at < clock_timestamp() - retain;
        CONTINUE WHEN cutoff IS NULL;
        DELETE FROM football.product_events
        WHERE scope = stream.scope AND stream_offset > stream.retained_after AND stream_offset <= cutoff;
        GET DIAGNOSTICS deleted = ROW_COUNT;
        UPDATE football.product_event_streams SET retained_after = cutoff WHERE scope = stream.scope;
        removed := removed + deleted;
    END LOOP;
    RETURN removed;
END;
$$;
-- +goose StatementEnd

-- +goose Down
DROP FUNCTION football.prune_product_events(interval, integer);
DROP TRIGGER stage_external_settlement_events ON football.external_prediction_result_revisions;
DROP TRIGGER stage_external_prediction_events ON football.external_predictions;
DROP FUNCTION football.stage_external_prediction_events();
DROP TRIGGER stage_sync_run_update_events ON football.product_sync_runs;
DROP TRIGGER stage_sync_run_insert_events ON football.product_sync_runs;
DROP FUNCTION football.stage_sync_run_events();
DROP TRIGGER stage_read_report_events ON football.product_read_reports;
DROP FUNCTION football.stage_read_report_events();
DROP TRIGGER stage_identity_update_events ON football.fixture_identity_resolutions;
DROP TRIGGER stage_identity_insert_events ON football.fixture_identity_resolutions;
DROP FUNCTION football.stage_identity_events();
DROP TRIGGER stage_recovery_update_events ON football.product_result_recovery_state;
DROP TRIGGER stage_recovery_insert_events ON football.product_result_recovery_state;
DROP FUNCTION football.stage_recovery_events();
DROP TRIGGER stage_forecast_events ON football.product_forecasts;
DROP FUNCTION football.stage_forecast_events();
DROP TRIGGER stage_resource_update_events ON football.product_provider_resource_observations;
DROP TRIGGER stage_resource_insert_events ON football.product_provider_resource_observations;
DROP FUNCTION football.stage_resource_events();
DROP FUNCTION football.product_resource_change(text);
DROP TRIGGER stage_live_observation_update_events ON football.product_provider_fixture_observations;
DROP TRIGGER stage_live_observation_insert_events ON football.product_provider_fixture_observations;
DROP FUNCTION football.stage_live_observation_events();
DROP TRIGGER stage_fixture_update_events ON football.product_fixtures;
DROP FUNCTION football.stage_fixture_update_events();
DROP TRIGGER stage_fixture_insert_events ON football.product_fixtures;
DROP FUNCTION football.stage_fixture_insert_events();
DROP TRIGGER publish_product_events ON football.product_events;
DROP FUNCTION football.publish_product_events();
DROP TRIGGER mark_product_events_staged ON football.product_events;
DROP FUNCTION football.mark_product_events_staged();
DROP FUNCTION football.stage_product_events(jsonb);
DROP FUNCTION football.product_event_day_scope(timestamptz);
DROP AGGREGATE football.product_event_payload(jsonb);
DROP AGGREGATE football.product_event_union(text[]);
DROP FUNCTION football.product_event_merge(text[], text[]);
DROP TABLE football.product_events;
DROP TABLE football.product_event_entities;
DROP TABLE football.product_event_streams;
