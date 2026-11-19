-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Wake existing external refresh work when relevant alias or season facts change, and include all open contextual policy versions on canonical resolution changes. Applying the migration does not enqueue or change data."}
-- +goose Up

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_external_context_changed_evidence() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='product_team_aliases' THEN
        WITH teams AS MATERIALIZED (
            SELECT DISTINCT x.team_id
            FROM changed_new n JOIN changed_old o USING (provider_code,provider_team_id)
            CROSS JOIN LATERAL (VALUES (o.team_id),(n.team_id)) x(team_id)
            WHERE (o.team_id,o.normalized_name,o.country)
                IS DISTINCT FROM (n.team_id,n.normalized_name,n.country)
        ), bounds AS (
            SELECT min(prediction_date)-2 AS first_day,max(prediction_date)+3 AS end_day
            FROM football.external_predictions
        )
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM teams t JOIN football.product_fixtures f ON f.home_team_id=t.team_id
        CROSS JOIN bounds b
        WHERE f.kickoff_at>=b.first_day::timestamp AT TIME ZONE 'UTC'
          AND f.kickoff_at<b.end_day::timestamp AT TIME ZONE 'UTC'
        UNION
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM teams t JOIN football.product_fixtures f ON f.away_team_id=t.team_id
        CROSS JOIN bounds b
        WHERE f.kickoff_at>=b.first_day::timestamp AT TIME ZONE 'UTC'
          AND f.kickoff_at<b.end_day::timestamp AT TIME ZONE 'UTC'
        ORDER BY 1 ON CONFLICT DO NOTHING;
    ELSE
        INSERT INTO football.external_context_pending_days (kickoff_day)
        SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date
        FROM changed_new n JOIN changed_old o USING (id)
        JOIN football.matches m ON m.season_id=n.id
        JOIN football.product_fixtures f ON f.fixture_id=m.id
        WHERE (o.start_date,o.end_date) IS DISTINCT FROM (n.start_date,n.end_date)
          AND EXISTS (
              SELECT 1 FROM football.external_predictions p
              WHERE p.prediction_date BETWEEN (f.kickoff_at AT TIME ZONE 'UTC')::date-2
                                          AND (f.kickoff_at AT TIME ZONE 'UTC')::date+2
          )
        ORDER BY 1 ON CONFLICT DO NOTHING;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER enqueue_external_context_alias_update AFTER UPDATE ON football.product_team_aliases
    REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_external_context_changed_evidence();
CREATE TRIGGER enqueue_external_context_season_update AFTER UPDATE ON football.seasons
    REFERENCING OLD TABLE AS changed_old NEW TABLE AS changed_new
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_external_context_changed_evidence();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_resolution() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE prediction uuid; identity_changed boolean; changed_fixtures uuid[];
BEGIN
    identity_changed := CASE WHEN TG_OP='UPDATE' THEN
        (OLD.active OR NEW.active) AND
        (OLD.active,OLD.member_fixture_id,OLD.representative_fixture_id,OLD.resolution_status)
            IS DISTINCT FROM
        (NEW.active,NEW.member_fixture_id,NEW.representative_fixture_id,NEW.resolution_status)
        ELSE coalesce(NEW.active,OLD.active,false) END;
    changed_fixtures := CASE TG_OP
        WHEN 'INSERT' THEN ARRAY[NEW.member_fixture_id,NEW.representative_fixture_id]
        WHEN 'DELETE' THEN ARRAY[OLD.member_fixture_id,OLD.representative_fixture_id]
        ELSE ARRAY[OLD.member_fixture_id,OLD.representative_fixture_id,
                   NEW.member_fixture_id,NEW.representative_fixture_id] END;

    IF NOT identity_changed THEN RETURN coalesce(NEW,OLD); END IF;

    FOR prediction IN
        WITH days AS MATERIALIZED (
            SELECT (kickoff_at AT TIME ZONE 'UTC')::date AS day
            FROM football.product_fixtures WHERE fixture_id=ANY(changed_fixtures)
            UNION
            SELECT (kickoff_at AT TIME ZONE 'UTC')::date
            FROM football.product_provider_fixture_observations WHERE canonical_fixture_id=ANY(changed_fixtures)
        )
        SELECT c.prediction_id FROM football.external_prediction_context_current c
        WHERE c.candidate_fixture_ids && changed_fixtures OR c.fixture_id=ANY(changed_fixtures)
        UNION
        SELECT ep.prediction_id FROM days
        JOIN football.external_prediction_effective ep
          ON ep.prediction_date BETWEEN days.day-2 AND days.day+2
        JOIN football.external_prediction_context_current c USING (prediction_id)
        LEFT JOIN football.external_prediction_latest_results r USING (prediction_id)
        WHERE ep.effective_match_status<>'MATCHED' AND c.basis='POLICY'
          AND c.classification IN ('UNMATCHED','NEEDS_REVIEW')
          AND coalesce(r.settlement_state,'PENDING')='PENDING'
        ORDER BY 1
    LOOP PERFORM football.enqueue_external_prediction_refresh(prediction); END LOOP;
    RETURN coalesce(NEW,OLD);
END;
$$;
-- +goose StatementEnd


-- +goose Down
DROP TRIGGER enqueue_external_context_season_update ON football.seasons;
DROP TRIGGER enqueue_external_context_alias_update ON football.product_team_aliases;
DROP FUNCTION football.enqueue_external_context_changed_evidence();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_resolution() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE prediction uuid; member uuid; identity_changed boolean; changed_fixtures uuid[];
BEGIN
    member := coalesce(NEW.member_fixture_id,OLD.member_fixture_id);
    identity_changed := CASE WHEN TG_OP='UPDATE' THEN
        (OLD.active OR NEW.active) AND
        (OLD.active,OLD.member_fixture_id,OLD.representative_fixture_id,OLD.resolution_status)
            IS DISTINCT FROM
        (NEW.active,NEW.member_fixture_id,NEW.representative_fixture_id,NEW.resolution_status)
        ELSE coalesce(NEW.active,OLD.active,false) END;
    changed_fixtures := CASE TG_OP
        WHEN 'INSERT' THEN ARRAY[NEW.member_fixture_id,NEW.representative_fixture_id]
        WHEN 'DELETE' THEN ARRAY[OLD.member_fixture_id,OLD.representative_fixture_id]
        ELSE ARRAY[OLD.member_fixture_id,OLD.representative_fixture_id,
                   NEW.member_fixture_id,NEW.representative_fixture_id] END;

    FOR prediction IN
        WITH days AS MATERIALIZED (
            SELECT (kickoff_at AT TIME ZONE 'UTC')::date AS day
            FROM football.product_fixtures WHERE identity_changed
              AND fixture_id=ANY(changed_fixtures)
            UNION
            SELECT (kickoff_at AT TIME ZONE 'UTC')::date
            FROM football.product_provider_fixture_observations WHERE identity_changed
              AND canonical_fixture_id=ANY(changed_fixtures)
        )
        SELECT c.prediction_id FROM football.external_prediction_context_current c
        WHERE c.candidate_fixture_ids @> ARRAY[member] OR c.fixture_id=member
        UNION
        SELECT ep.prediction_id FROM days
        JOIN football.external_prediction_effective ep
          ON ep.prediction_date BETWEEN days.day-2 AND days.day+2
        JOIN football.external_prediction_context_current c USING (prediction_id)
        LEFT JOIN football.external_prediction_latest_results r USING (prediction_id)
        WHERE ep.effective_match_status<>'MATCHED' AND c.basis='POLICY'
          AND c.classification IN ('UNMATCHED','NEEDS_REVIEW')
          AND c.policy_version IN ('EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V1',
                                   'EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V2')
          AND coalesce(r.settlement_state,'PENDING')='PENDING'
        ORDER BY 1
    LOOP PERFORM football.enqueue_external_prediction_refresh(prediction); END LOOP;
    RETURN coalesce(NEW,OLD);
END;
$$;
-- +goose StatementEnd
