-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Preserves all existing rejection checks for previously supported markets while adding deterministic outcome verification in guard_external_settlement_transition() for CORRECT_SCORE, DOUBLE_CHANCE:HOME_OR_AWAY, BTTS:BTTS_NO, and .5 TOTAL_GOALS lines; writes from the previous build remain compatible."}
-- +goose Up

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_external_settlement_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    accepted football.external_prediction_result_revisions%ROWTYPE;
    latest football.external_prediction_result_revisions%ROWTYPE;
    correction jsonb := NEW.evidence->'correction';
    snapshot_id uuid;
    selection_won boolean;
BEGIN
    PERFORM 1 FROM football.external_predictions WHERE prediction_id=NEW.prediction_id FOR NO KEY UPDATE;
    SELECT * INTO latest FROM football.external_prediction_latest_results WHERE prediction_id=NEW.prediction_id;
    IF NEW.previous_result_revision_id IS DISTINCT FROM latest.result_revision_id
       OR NEW.revision_sequence IS DISTINCT FROM coalesce(latest.revision_sequence,0)+1
       OR NEW.settled_at<latest.settled_at THEN
        RAISE EXCEPTION 'external settlement revision must extend the current sequence'
            USING ERRCODE='23514';
    END IF;
    SELECT * INTO accepted FROM football.external_prediction_accepted_results
        WHERE prediction_id=NEW.prediction_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    IF NEW.settlement_state NOT IN ('WON','LOST') OR NEW.settlement_state=accepted.settlement_state
       OR NEW.fixture_status<>'FINISHED' OR NEW.score_basis<>'REGULATION_90' THEN
        RAISE EXCEPTION 'accepted external settlement requires an outcome-changing correction'
            USING ERRCODE='23514';
    END IF;

    snapshot_id := football.external_settlement_correction_source(
        NEW.prediction_id, accepted.result_revision_id, NEW.home_score, NEW.away_score
    );
    -- Verify the requested outcome against the immutable selection. A worker
    -- cannot use a real score-only correction to fabricate an outcome change.
    SELECT CASE
        WHEN market = 'RESULT_1X2' AND selection = 'HOME_WIN' THEN NEW.home_score > NEW.away_score
        WHEN market = 'RESULT_1X2' AND selection = 'DRAW' THEN NEW.home_score = NEW.away_score
        WHEN market = 'RESULT_1X2' AND selection = 'AWAY_WIN' THEN NEW.away_score > NEW.home_score
        WHEN market = 'DOUBLE_CHANCE' AND selection = 'HOME_OR_DRAW' THEN NEW.home_score >= NEW.away_score
        WHEN market = 'DOUBLE_CHANCE' AND selection = 'DRAW_OR_AWAY' THEN NEW.away_score >= NEW.home_score
        WHEN market = 'DOUBLE_CHANCE' AND selection = 'HOME_OR_AWAY' THEN NEW.home_score <> NEW.away_score
        WHEN market = 'TOTAL_GOALS' AND selection ~ '^TOTAL_OVER_[0-9]+_5$'
            THEN NEW.home_score + NEW.away_score > split_part(selection, '_', 3)::int
        WHEN market = 'TOTAL_GOALS' AND selection ~ '^TOTAL_UNDER_[0-9]+_5$'
            THEN NEW.home_score + NEW.away_score <= split_part(selection, '_', 3)::int
        WHEN market = 'BTTS' AND selection = 'BTTS_YES' THEN NEW.home_score > 0 AND NEW.away_score > 0
        WHEN market = 'BTTS' AND selection = 'BTTS_NO' THEN NEW.home_score = 0 OR NEW.away_score = 0
        WHEN market = 'CORRECT_SCORE' AND selection ~ '^SCORE_[0-9]+_[0-9]+$'
            THEN NEW.home_score = split_part(selection, '_', 2)::int
                 AND NEW.away_score = split_part(selection, '_', 3)::int
    END INTO selection_won
    FROM football.external_predictions WHERE prediction_id=NEW.prediction_id;

    IF snapshot_id IS NULL
       OR selection_won IS DISTINCT FROM (NEW.settlement_state='WON')
       OR correction->>'source_snapshot_id' IS DISTINCT FROM snapshot_id::text
       OR correction->>'accepted_result_revision_id' IS DISTINCT FROM accepted.result_revision_id::text
       OR correction->>'previous_state' IS DISTINCT FROM accepted.settlement_state
       OR correction->'previous_score' IS DISTINCT FROM jsonb_build_array(accepted.home_score,accepted.away_score)
       OR correction->>'previous_score_basis' IS DISTINCT FROM accepted.score_basis THEN
        RAISE EXCEPTION 'external settlement correction lacks verified canonical evidence'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose Down

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_external_settlement_transition() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    accepted football.external_prediction_result_revisions%ROWTYPE;
    latest football.external_prediction_result_revisions%ROWTYPE;
    correction jsonb := NEW.evidence->'correction';
    snapshot_id uuid;
    selection_won boolean;
BEGIN
    PERFORM 1 FROM football.external_predictions WHERE prediction_id=NEW.prediction_id FOR NO KEY UPDATE;
    SELECT * INTO latest FROM football.external_prediction_latest_results WHERE prediction_id=NEW.prediction_id;
    IF NEW.previous_result_revision_id IS DISTINCT FROM latest.result_revision_id
       OR NEW.revision_sequence IS DISTINCT FROM coalesce(latest.revision_sequence,0)+1
       OR NEW.settled_at<latest.settled_at THEN
        RAISE EXCEPTION 'external settlement revision must extend the current sequence'
            USING ERRCODE='23514';
    END IF;
    SELECT * INTO accepted FROM football.external_prediction_accepted_results
        WHERE prediction_id=NEW.prediction_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    IF NEW.settlement_state NOT IN ('WON','LOST') OR NEW.settlement_state=accepted.settlement_state
       OR NEW.fixture_status<>'FINISHED' OR NEW.score_basis<>'REGULATION_90' THEN
        RAISE EXCEPTION 'accepted external settlement requires an outcome-changing correction'
            USING ERRCODE='23514';
    END IF;

    snapshot_id := football.external_settlement_correction_source(
        NEW.prediction_id, accepted.result_revision_id, NEW.home_score, NEW.away_score
    );
    SELECT CASE market||':'||selection
        WHEN 'RESULT_1X2:HOME_WIN' THEN NEW.home_score>NEW.away_score
        WHEN 'RESULT_1X2:DRAW' THEN NEW.home_score=NEW.away_score
        WHEN 'RESULT_1X2:AWAY_WIN' THEN NEW.away_score>NEW.home_score
        WHEN 'DOUBLE_CHANCE:HOME_OR_DRAW' THEN NEW.home_score>=NEW.away_score
        WHEN 'DOUBLE_CHANCE:DRAW_OR_AWAY' THEN NEW.away_score>=NEW.home_score
        WHEN 'TOTAL_GOALS:TOTAL_OVER_1_5' THEN NEW.home_score+NEW.away_score>1
        WHEN 'TOTAL_GOALS:TOTAL_OVER_2_5' THEN NEW.home_score+NEW.away_score>2
        WHEN 'TOTAL_GOALS:TOTAL_UNDER_2_5' THEN NEW.home_score+NEW.away_score<=2
        WHEN 'TOTAL_GOALS:TOTAL_UNDER_3_5' THEN NEW.home_score+NEW.away_score<=3
        WHEN 'BTTS:BTTS_YES' THEN NEW.home_score>0 AND NEW.away_score>0
    END INTO selection_won
    FROM football.external_predictions WHERE prediction_id=NEW.prediction_id;

    IF snapshot_id IS NULL
       OR selection_won IS DISTINCT FROM (NEW.settlement_state='WON')
       OR correction->>'source_snapshot_id' IS DISTINCT FROM snapshot_id::text
       OR correction->>'accepted_result_revision_id' IS DISTINCT FROM accepted.result_revision_id::text
       OR correction->>'previous_state' IS DISTINCT FROM accepted.settlement_state
       OR correction->'previous_score' IS DISTINCT FROM jsonb_build_array(accepted.home_score,accepted.away_score)
       OR correction->>'previous_score_basis' IS DISTINCT FROM accepted.score_basis THEN
        RAISE EXCEPTION 'external settlement correction lacks verified canonical evidence'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
