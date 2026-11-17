-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Replaces the external context resolution trigger function so resolution-only changes also wake legacy unmatched predictions; no rows change on release. Declared DATA_MUTATION because the function body contains UPDATE and INSERT."}
-- +goose Up

-- Older matchers could omit both member and representative from an unmatched
-- prediction. A resolution-only change must also wake those open policy rows
-- on the affected dates, without backfilling the wider prediction catalogue.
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

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_external_context_resolution() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE prediction uuid;
BEGIN
    FOR prediction IN SELECT DISTINCT c.prediction_id FROM football.external_prediction_context_current c
        WHERE c.candidate_fixture_ids @> ARRAY[coalesce(NEW.member_fixture_id,OLD.member_fixture_id)]
           OR c.fixture_id=coalesce(NEW.member_fixture_id,OLD.member_fixture_id)
        ORDER BY 1
    LOOP PERFORM football.enqueue_external_prediction_refresh(prediction); END LOOP;
    RETURN coalesce(NEW,OLD);
END;
$$;
-- +goose StatementEnd
