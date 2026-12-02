-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Changes the external prediction projection and queues affected predictions through the existing worker triggers. The migration itself rewrites no rows. Existing prediction, binding, settlement, fixture and identity decision writers keep their prior inputs and constraints. Trigger bodies insert work rows after later identity changes."}
-- +goose Up

-- Only a proven same occurrence can carry an external pick. Older resolution
-- rows can also redirect a stale schedule and are retained for that purpose.
-- +goose StatementBegin
CREATE FUNCTION football.external_fixture_representative(member_fixture uuid) RETURNS uuid
LANGUAGE sql STABLE STRICT AS $$
    SELECT r.representative_fixture_id
    FROM football.fixture_identity_resolutions r
    JOIN football.product_effective_fixtures member ON member.fixture_id=r.member_fixture_id
    JOIN football.product_effective_fixtures target ON target.fixture_id=r.representative_fixture_id
    JOIN football.matches member_match ON member_match.id=member.fixture_id
    JOIN football.matches target_match ON target_match.id=target.fixture_id
    WHERE r.member_fixture_id=member_fixture AND r.active
      AND r.resolution_status='DUPLICATE_RESOLVED'
      AND r.created_at<=statement_timestamp()
      AND target.identity_status='VERIFIED'
      AND member.kickoff_at=target.kickoff_at
      AND member_match.season_id=target_match.season_id
      AND football.product_competition_root(member.competition_id)
          =football.product_competition_root(target.competition_id)
      AND ((member.home_team_id,member.away_team_id)=(target.home_team_id,target.away_team_id)
           OR r.resolution_version IN ('ProductFixtureSameEventV1',
                                       'ProductFixtureSameEventV2','ProductFixtureSameEventV3'))
      AND NOT EXISTS (
          SELECT 1 FROM football.fixture_identity_resolutions other
          WHERE other.member_fixture_id=target.fixture_id AND other.active
            AND (other.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
                 OR other.representative_fixture_id<>other.member_fixture_id)
      )
$$;
-- +goose StatementEnd

-- Keep original prediction and mapping references. Use the accepted fixture
-- resolution for current readers, and leave the as-accepted settlement evidence intact.
CREATE OR REPLACE VIEW football.external_prediction_effective AS
    SELECT ep.*,coalesce(football.external_fixture_representative(association.fixture_id),
                       association.fixture_id)
            AS effective_fixture_id,
        CASE WHEN coalesce(binding.fixture_id,
                CASE WHEN binding.binding_id IS NULL THEN ep.fixture_id END) IS NULL
              AND context.fixture_id IS NOT NULL THEN 'CONTEXTUAL'
             ELSE coalesce(binding.match_status,ep.match_status) END AS effective_match_status,
        binding.binding_id,
        coalesce((SELECT max(capture.observed_at) FROM football.external_prediction_captures capture
            WHERE capture.prediction_id=ep.prediction_id),ep.collected_at) AS last_observed_at,
        coalesce(review.date_status,CASE WHEN ep.source_code IN ('r2bet','tips1960')
            THEN 'UNKNOWN' ELSE 'NOT_APPLICABLE' END) AS date_status
    FROM football.external_predictions ep
    LEFT JOIN LATERAL (
        SELECT b.* FROM football.external_prediction_bindings b
        WHERE b.prediction_id=ep.prediction_id AND NOT EXISTS (
            SELECT 1 FROM football.external_prediction_bindings successor
            WHERE successor.previous_binding_id=b.binding_id)
    ) binding ON true
    LEFT JOIN football.external_prediction_context_current context
        ON context.prediction_id=ep.prediction_id
    CROSS JOIN LATERAL (
        SELECT coalesce(binding.fixture_id,CASE WHEN binding.binding_id IS NULL THEN ep.fixture_id END,
                        context.fixture_id) AS fixture_id
    ) association
    LEFT JOIN football.external_prediction_date_reviews review ON review.prediction_id=ep.prediction_id;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_resolution() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE prediction uuid; changed_fixtures uuid[];
BEGIN
    IF TG_OP='UPDATE' AND (OLD.active,OLD.member_fixture_id,OLD.representative_fixture_id,OLD.resolution_status)
        IS NOT DISTINCT FROM
        (NEW.active,NEW.member_fixture_id,NEW.representative_fixture_id,NEW.resolution_status) THEN
        RETURN NEW;
    END IF;
    IF NOT coalesce(NEW.active,false) AND NOT coalesce(OLD.active,false) THEN
        RETURN coalesce(NEW,OLD);
    END IF;
    changed_fixtures := CASE TG_OP
        WHEN 'INSERT' THEN ARRAY[NEW.member_fixture_id,NEW.representative_fixture_id]
        WHEN 'DELETE' THEN ARRAY[OLD.member_fixture_id,OLD.representative_fixture_id]
        ELSE ARRAY[OLD.member_fixture_id,OLD.representative_fixture_id,
                   NEW.member_fixture_id,NEW.representative_fixture_id] END;

    FOR prediction IN
        SELECT context.prediction_id FROM football.external_prediction_context_current context
        WHERE context.candidate_fixture_ids && changed_fixtures OR context.fixture_id=ANY(changed_fixtures)
        UNION
        SELECT ep.prediction_id FROM football.external_predictions ep
        WHERE ep.fixture_id=ANY(changed_fixtures)
        UNION
        SELECT binding.prediction_id FROM football.external_prediction_bindings binding
        WHERE binding.fixture_id=ANY(changed_fixtures)
          AND NOT EXISTS (SELECT 1 FROM football.external_prediction_bindings successor
                          WHERE successor.previous_binding_id=binding.binding_id)
        ORDER BY 1
    LOOP PERFORM football.enqueue_external_prediction_refresh(prediction); END LOOP;

    INSERT INTO football.external_context_pending_days (kickoff_day)
    SELECT days.day FROM (
        SELECT (kickoff_at AT TIME ZONE 'UTC')::date AS day FROM football.product_fixtures
        WHERE fixture_id=ANY(changed_fixtures)
        UNION
        SELECT (kickoff_at AT TIME ZONE 'UTC')::date FROM football.product_provider_fixture_observations
        WHERE canonical_fixture_id=ANY(changed_fixtures)
    ) days
    WHERE EXISTS (SELECT 1 FROM football.external_predictions ep
                  WHERE ep.prediction_date BETWEEN days.day-2 AND days.day+2)
    ORDER BY days.day ON CONFLICT (kickoff_day) DO NOTHING;
    RETURN coalesce(NEW,OLD);
END;
$$;

CREATE FUNCTION football.enqueue_external_context_identity_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE teams uuid[] := '{}'; competitions uuid[] := '{}';
BEGIN
    IF TG_TABLE_NAME='product_team_merge_decisions' THEN
        teams := ARRAY[NEW.absorbed_team_id,NEW.survivor_team_id];
    ELSIF TG_TABLE_NAME='competition_identity_redirects' THEN
        -- Only the redirected competition's fixtures acquire a new effective name.
        competitions := ARRAY[NEW.competition_id];
    ELSIF NEW.entity_type='team' AND NEW.disposition IN ('CROSSWALK','REVOKED') THEN
        SELECT ARRAY[mapping.team_id,NEW.canonical_id] INTO teams
        FROM football.team_provider_mappings mapping WHERE mapping.id=NEW.mapping_id;
    ELSE
        RETURN NEW;
    END IF;

    INSERT INTO football.external_context_pending_days (kickoff_day)
    WITH days AS (
        SELECT (kickoff_at AT TIME ZONE 'UTC')::date AS day FROM football.product_fixtures
        WHERE home_team_id=ANY(teams) OR away_team_id=ANY(teams)
            OR competition_id=ANY(competitions)
    )
    SELECT DISTINCT days.day FROM days
    WHERE EXISTS (SELECT 1 FROM football.external_predictions ep
                  WHERE ep.prediction_date BETWEEN days.day-2 AND days.day+2)
    ORDER BY days.day ON CONFLICT (kickoff_day) DO NOTHING;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.enqueue_external_context_identity_change() FROM PUBLIC;

CREATE TRIGGER enqueue_external_context_team_merge AFTER INSERT ON football.product_team_merge_decisions
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_external_context_identity_change();
CREATE TRIGGER enqueue_external_context_team_admission AFTER INSERT ON football.product_identity_admissions
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_external_context_identity_change();
CREATE TRIGGER enqueue_external_context_competition_redirect AFTER INSERT OR UPDATE
    ON football.competition_identity_redirects
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_external_context_identity_change();

CREATE TRIGGER enqueue_external_context_native_outcome AFTER INSERT
    ON football.identity_reconciliation_outcomes
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_external_fixture_evidence_observation();

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_external_schedule_proof() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
DECLARE fixture_ids uuid[];
BEGIN
    IF TG_TABLE_NAME='native_identity_states' THEN
        IF TG_OP='UPDATE' THEN
            IF (OLD.state,OLD.candidate_fixture_id)
                IS NOT DISTINCT FROM (NEW.state,NEW.candidate_fixture_id)
                OR (OLD.state<>'ACCEPTED' AND NEW.state<>'ACCEPTED') THEN
                RETURN NEW;
            END IF;
            fixture_ids := ARRAY[OLD.candidate_fixture_id,NEW.candidate_fixture_id];
        ELSIF NEW.state='ACCEPTED' THEN
            fixture_ids := ARRAY[NEW.candidate_fixture_id];
        END IF;
    ELSE
        SELECT ARRAY[native.candidate_fixture_id] INTO fixture_ids
        FROM football.native_identity_states native
        WHERE native.provider_code=NEW.provider_code
          AND native.provider_match_id=NEW.provider_match_id AND native.state='ACCEPTED'
          AND native.candidate_fixture_id=NEW.canonical_fixture_id;
    END IF;

    IF fixture_ids IS NULL THEN
        RETURN NEW;
    END IF;

    INSERT INTO football.external_context_pending_days (kickoff_day)
    SELECT DISTINCT (prior.kickoff_at AT TIME ZONE 'UTC')::date
    FROM football.product_fixtures fixture
    JOIN football.product_provider_fixture_observations prior
        ON prior.canonical_fixture_id=fixture.fixture_id
        AND prior.provider_code=NEW.provider_code AND prior.provider_match_id=NEW.provider_match_id
        AND prior.kickoff_at<>fixture.kickoff_at
    WHERE fixture.fixture_id=ANY(fixture_ids) AND fixture.identity_status='VERIFIED'
      AND EXISTS (
          SELECT 1 FROM football.external_predictions ep
          WHERE ep.prediction_date BETWEEN
              (prior.kickoff_at AT TIME ZONE 'UTC')::date-2
              AND (prior.kickoff_at AT TIME ZONE 'UTC')::date+2
      )
    ORDER BY 1 ON CONFLICT (kickoff_day) DO NOTHING;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.enqueue_external_schedule_proof() FROM PUBLIC;
CREATE TRIGGER enqueue_external_schedule_native_identity
    AFTER INSERT OR UPDATE OF state,candidate_fixture_id ON football.native_identity_states
    FOR EACH ROW EXECUTE FUNCTION football.enqueue_external_schedule_proof();
CREATE TRIGGER enqueue_external_schedule_observation
    AFTER INSERT ON football.product_provider_fixture_observations
    FOR EACH ROW WHEN (NEW.canonical_fixture_id IS NOT NULL)
    EXECUTE FUNCTION football.enqueue_external_schedule_proof();

-- +goose Down
DROP TRIGGER enqueue_external_schedule_observation ON football.product_provider_fixture_observations;
DROP TRIGGER enqueue_external_schedule_native_identity ON football.native_identity_states;
DROP FUNCTION football.enqueue_external_schedule_proof();
DROP TRIGGER enqueue_external_context_native_outcome ON football.identity_reconciliation_outcomes;
DROP TRIGGER enqueue_external_context_competition_redirect ON football.competition_identity_redirects;
DROP TRIGGER enqueue_external_context_team_admission ON football.product_identity_admissions;
DROP TRIGGER enqueue_external_context_team_merge ON football.product_team_merge_decisions;
DROP FUNCTION football.enqueue_external_context_identity_change();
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

CREATE OR REPLACE VIEW football.external_prediction_effective AS
    SELECT ep.*,coalesce(binding.fixture_id,
            CASE WHEN binding.binding_id IS NULL THEN ep.fixture_id END,
            context.fixture_id) AS effective_fixture_id,
        CASE WHEN coalesce(binding.fixture_id,
                CASE WHEN binding.binding_id IS NULL THEN ep.fixture_id END) IS NULL
              AND context.fixture_id IS NOT NULL THEN 'CONTEXTUAL'
             ELSE coalesce(binding.match_status,ep.match_status) END AS effective_match_status,
        binding.binding_id,
        coalesce((SELECT max(capture.observed_at) FROM football.external_prediction_captures capture
            WHERE capture.prediction_id=ep.prediction_id),ep.collected_at) AS last_observed_at,
        coalesce(review.date_status,CASE WHEN ep.source_code IN ('r2bet','tips1960')
            THEN 'UNKNOWN' ELSE 'NOT_APPLICABLE' END) AS date_status
    FROM football.external_predictions ep
    LEFT JOIN LATERAL (
        SELECT b.* FROM football.external_prediction_bindings b
        WHERE b.prediction_id=ep.prediction_id AND NOT EXISTS (
            SELECT 1 FROM football.external_prediction_bindings successor
            WHERE successor.previous_binding_id=b.binding_id)
    ) binding ON true
    LEFT JOIN football.external_prediction_context_current context
        ON context.prediction_id=ep.prediction_id
    LEFT JOIN football.external_prediction_date_reviews review ON review.prediction_id=ep.prediction_id;

DROP FUNCTION football.external_fixture_representative(uuid);
