-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds pure IMMUTABLE function football.external_market_slot, replaces the market-level unique constraint on football.external_predictions with a slot-scoped unique index external_predictions_source_page_collected_market_slot_uidx, and partitions football.external_prediction_current and football.external_prediction_current_scoped by (source_code, fixture, market, slot). Old builds insert at most one row per market so their writes remain valid; table columns, triggers, and single-slot conflict behavior are unchanged."}
-- +goose Up

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_market_slot(market text, selection text)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT CASE
        WHEN market IN ('TOTAL_GOALS', 'RESULT_GOALS', 'DOUBLE_CHANCE_GOALS') THEN
            coalesce(substring(selection FROM '([0-9]+_[0-9]+)$'), '')
        WHEN market = 'TEAM_GOALS' THEN
            CASE
                WHEN selection ~ '^(HOME|AWAY)_(OVER|UNDER)_[0-9]+_[0-9]+$' THEN
                    split_part(selection, '_', 1) || '_' || substring(selection FROM '([0-9]+_[0-9]+)$')
                ELSE ''
            END
        WHEN market IN ('CLEAN_SHEET', 'TEAM_TO_SCORE') THEN
            CASE
                WHEN selection ~ '^(HOME|AWAY)_(YES|NO)$' THEN split_part(selection, '_', 1)
                ELSE ''
            END
        WHEN market = 'GOALS_BTTS' THEN
            coalesce((regexp_match(selection, '^(?:OVER|UNDER)_([0-9]+_[0-9]+)_(?:YES|NO)$'))[1], '')
        ELSE ''
    END
$$;
-- +goose StatementEnd

ALTER TABLE football.external_predictions
    DROP CONSTRAINT external_predictions_source_code_source_page_collected_at_h_key;

CREATE UNIQUE INDEX external_predictions_source_page_collected_market_slot_uidx
    ON football.external_predictions (
        source_code,
        source_page,
        collected_at,
        home_team_text,
        away_team_text,
        market,
        football.external_market_slot(market, selection)
    );

CREATE OR REPLACE VIEW football.external_prediction_current AS
    WITH observed AS MATERIALIZED (
        SELECT ep.*, football.external_market_slot(ep.market, ep.selection) AS market_slot
        FROM football.external_prediction_effective ep
    ),
    ranked AS (
        SELECT ep.*,
            row_number() OVER (
                PARTITION BY source_code, coalesce(effective_fixture_id, prediction_id), market, market_slot
                ORDER BY last_observed_at DESC, prediction_id DESC
            ) AS revision_rank,
            min(selection) OVER (
                PARTITION BY source_code, coalesce(effective_fixture_id, prediction_id), market, market_slot, last_observed_at
            )
                IS DISTINCT FROM
            max(selection) OVER (
                PARTITION BY source_code, coalesce(effective_fixture_id, prediction_id), market, market_slot, last_observed_at
            )
                AS source_revision_conflict
        FROM observed ep
    ), chosen AS (SELECT * FROM ranked WHERE revision_rank = 1),
    last_other AS (
        SELECT chosen.prediction_id, max(other.last_observed_at) AS observed_at
        FROM chosen
        LEFT JOIN observed other
          ON other.source_code = chosen.source_code
         AND coalesce(other.effective_fixture_id, other.prediction_id) =
             coalesce(chosen.effective_fixture_id, chosen.prediction_id)
         AND other.market = chosen.market
         AND other.market_slot = chosen.market_slot
         AND other.selection <> chosen.selection
        GROUP BY chosen.prediction_id
    )
    SELECT chosen.prediction_id, chosen.revision_sha256, chosen.source_code, chosen.source_page,
        chosen.prediction_date, chosen.original_date_text, chosen.collected_at, chosen.fixture_id,
        chosen.competition_text, chosen.home_team_text, chosen.away_team_text, chosen.market,
        chosen.selection, chosen.match_status, chosen.source_kickoff_at, chosen.source_timezone,
        chosen.provider_code, chosen.provider_fixture_id, chosen.mapping_provenance,
        chosen.effective_fixture_id, chosen.effective_match_status, chosen.binding_id,
        chosen.last_observed_at, chosen.date_status, chosen.revision_rank,
        chosen.source_revision_conflict,
        coalesce((
            SELECT min(capture.observed_at)
            FROM football.external_prediction_captures capture
            WHERE capture.prediction_id = chosen.prediction_id
              AND capture.observed_at > coalesce(last_other.observed_at, '-infinity'::timestamptz)
        ), chosen.collected_at) AS revision_started_at
    FROM chosen
    JOIN last_other USING (prediction_id);

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_prediction_current_scoped(scope uuid[])
RETURNS SETOF football.external_prediction_current LANGUAGE sql STABLE ROWS 200 AS $$
    WITH fixtures AS MATERIALIZED (
        SELECT DISTINCT ep.effective_fixture_id
        FROM football.external_prediction_effective ep
        WHERE ep.prediction_id = ANY(scope) AND ep.effective_fixture_id IS NOT NULL
    ), observed AS MATERIALIZED (
        SELECT ep.*, football.external_market_slot(ep.market, ep.selection) AS market_slot
        FROM football.external_prediction_effective ep
        WHERE ep.prediction_id = ANY(scope || ARRAY(
            SELECT peer.prediction_id FROM fixtures
            CROSS JOIN LATERAL football.external_fixture_prediction_ids(fixtures.effective_fixture_id)
                AS peer(prediction_id)
        ))
    ), ranked AS (
        SELECT ep.*,
            row_number() OVER latest AS revision_rank,
            first_value(ep.selection) OVER latest AS current_selection,
            min(ep.selection) OVER observation IS DISTINCT FROM max(ep.selection) OVER observation
                AS source_revision_conflict
        FROM observed ep
        WINDOW latest AS (
            PARTITION BY ep.source_code, coalesce(ep.effective_fixture_id, ep.prediction_id), ep.market, ep.market_slot
            ORDER BY ep.last_observed_at DESC, ep.prediction_id DESC
        ), observation AS (
            PARTITION BY ep.source_code, coalesce(ep.effective_fixture_id, ep.prediction_id),
                ep.market, ep.market_slot, ep.last_observed_at
        )
    ), compared AS (
        SELECT ranked.*,
            max(last_observed_at) FILTER (WHERE selection <> current_selection) OVER (
                PARTITION BY source_code, coalesce(effective_fixture_id, prediction_id), market, market_slot
            ) AS other_observed_at
        FROM ranked
    )
    SELECT prediction_id, revision_sha256, source_code, source_page, prediction_date, original_date_text,
        collected_at, fixture_id, competition_text, home_team_text, away_team_text, market, selection,
        match_status, source_kickoff_at, source_timezone, provider_code, provider_fixture_id,
        mapping_provenance, effective_fixture_id, effective_match_status, binding_id, last_observed_at,
        date_status, revision_rank, source_revision_conflict,
        coalesce((
            SELECT min(capture.observed_at) FROM football.external_prediction_captures capture
            WHERE capture.prediction_id = compared.prediction_id
              AND capture.observed_at > coalesce(compared.other_observed_at, '-infinity'::timestamptz)
        ), collected_at) AS revision_started_at
    FROM compared WHERE revision_rank = 1 AND prediction_id = ANY(scope)
$$;
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_prediction_current_scoped(scope uuid[])
RETURNS SETOF football.external_prediction_current LANGUAGE sql STABLE ROWS 200 AS $$
    WITH fixtures AS MATERIALIZED (
        SELECT DISTINCT ep.effective_fixture_id
        FROM football.external_prediction_effective ep
        WHERE ep.prediction_id=ANY(scope) AND ep.effective_fixture_id IS NOT NULL
    ), observed AS MATERIALIZED (
        SELECT ep.* FROM football.external_prediction_effective ep
        WHERE ep.prediction_id=ANY(scope||ARRAY(
            SELECT peer.prediction_id FROM fixtures
            CROSS JOIN LATERAL football.external_fixture_prediction_ids(fixtures.effective_fixture_id)
                AS peer(prediction_id)
        ))
    ), ranked AS (
        SELECT ep.*,
            row_number() OVER latest AS revision_rank,
            first_value(ep.selection) OVER latest AS current_selection,
            min(ep.selection) OVER observation IS DISTINCT FROM max(ep.selection) OVER observation
                AS source_revision_conflict
        FROM observed ep
        WINDOW latest AS (
            PARTITION BY ep.source_code,coalesce(ep.effective_fixture_id,ep.prediction_id),ep.market
            ORDER BY ep.last_observed_at DESC,ep.prediction_id DESC
        ), observation AS (
            PARTITION BY ep.source_code,coalesce(ep.effective_fixture_id,ep.prediction_id),
                ep.market,ep.last_observed_at
        )
    ), compared AS (
        SELECT ranked.*,
            max(last_observed_at) FILTER (WHERE selection<>current_selection) OVER (
                PARTITION BY source_code,coalesce(effective_fixture_id,prediction_id),market
            ) AS other_observed_at
        FROM ranked
    )
    SELECT prediction_id,revision_sha256,source_code,source_page,prediction_date,original_date_text,
        collected_at,fixture_id,competition_text,home_team_text,away_team_text,market,selection,
        match_status,source_kickoff_at,source_timezone,provider_code,provider_fixture_id,
        mapping_provenance,effective_fixture_id,effective_match_status,binding_id,last_observed_at,
        date_status,revision_rank,source_revision_conflict,
        coalesce((
            SELECT min(capture.observed_at) FROM football.external_prediction_captures capture
            WHERE capture.prediction_id=compared.prediction_id
              AND capture.observed_at>coalesce(compared.other_observed_at,'-infinity'::timestamptz)
        ),collected_at) AS revision_started_at
    FROM compared WHERE revision_rank=1 AND prediction_id=ANY(scope)
$$;
-- +goose StatementEnd

ALTER TABLE football.external_predictions
    DROP CONSTRAINT external_predictions_source_code_source_page_collected_at_h_key;

CREATE UNIQUE INDEX external_predictions_source_page_collected_market_slot_uidx
    ON football.external_predictions (
        source_code,
        source_page,
        collected_at,
        home_team_text,
        away_team_text,
        market,
        football.external_market_slot(market, selection)
    );

CREATE OR REPLACE VIEW football.external_prediction_current AS
    WITH observed AS MATERIALIZED (SELECT * FROM football.external_prediction_effective),
    ranked AS (
        SELECT ep.*,
            row_number() OVER (PARTITION BY source_code,coalesce(effective_fixture_id,prediction_id),market
                ORDER BY last_observed_at DESC,prediction_id DESC) AS revision_rank,
            min(selection) OVER (PARTITION BY source_code,coalesce(effective_fixture_id,prediction_id),market,last_observed_at)
                IS DISTINCT FROM
            max(selection) OVER (PARTITION BY source_code,coalesce(effective_fixture_id,prediction_id),market,last_observed_at)
                AS source_revision_conflict
        FROM observed ep
    ), chosen AS (SELECT * FROM ranked WHERE revision_rank=1),
    last_other AS (
        SELECT chosen.prediction_id,max(other.last_observed_at) AS observed_at
        FROM chosen LEFT JOIN observed other ON other.source_code=chosen.source_code
            AND coalesce(other.effective_fixture_id,other.prediction_id)=
                coalesce(chosen.effective_fixture_id,chosen.prediction_id)
            AND other.market=chosen.market AND other.selection<>chosen.selection
        GROUP BY chosen.prediction_id
    )
    SELECT chosen.*,
        coalesce((SELECT min(capture.observed_at) FROM football.external_prediction_captures capture
            WHERE capture.prediction_id=chosen.prediction_id
              AND capture.observed_at>coalesce(last_other.observed_at,'-infinity'::timestamptz)),
            chosen.collected_at) AS revision_started_at
    FROM chosen JOIN last_other USING(prediction_id);

DROP INDEX football.external_predictions_source_page_collected_market_slot_uidx;
ALTER TABLE football.external_predictions
    ADD CONSTRAINT external_predictions_source_code_source_page_collected_at_h_key
    UNIQUE (source_code, source_page, collected_at, home_team_text, away_team_text, market);

DROP FUNCTION football.external_market_slot(text, text);
