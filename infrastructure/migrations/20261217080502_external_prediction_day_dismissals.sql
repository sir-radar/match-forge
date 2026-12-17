-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds append-only football.external_prediction_day_dismissals overlay table with FK/CHECK constraints and updates football.external_prediction_effective to hide entries whose latest event for the effective prediction_date is DISMISS while preserving external_predictions and external_prediction_deletions compatibility."}
-- +goose Up

CREATE TABLE IF NOT EXISTS football.external_prediction_day_dismissals (
    event_id uuid PRIMARY KEY DEFAULT uuidv7(),
    prediction_id uuid NOT NULL REFERENCES football.external_predictions(prediction_id),
    dismissed_date date NOT NULL,
    action text NOT NULL CHECK (action IN ('DISMISS', 'RESTORE')),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
    acted_by text NOT NULL CHECK (btrim(acted_by) <> ''),
    acted_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS external_prediction_day_dismissals_latest_idx
    ON football.external_prediction_day_dismissals (prediction_id, dismissed_date, acted_at DESC, event_id DESC);

CREATE INDEX IF NOT EXISTS external_prediction_day_dismissals_date_idx
    ON football.external_prediction_day_dismissals (dismissed_date, acted_at DESC);

CREATE OR REPLACE VIEW football.external_prediction_effective AS
SELECT ep.prediction_id,
    ep.revision_sha256,
    ep.source_code,
    ep.source_page,
    COALESCE(date_corr.corrected_prediction_date, ep.prediction_date) AS prediction_date,
    ep.original_date_text,
    ep.collected_at,
    ep.fixture_id,
    ep.competition_text,
    ep.home_team_text,
    ep.away_team_text,
    COALESCE(market_res.canonical_market_id, ep.market) AS market,
    COALESCE(market_res.canonical_selection, ep.selection) AS selection,
    ep.match_status,
    COALESCE(date_corr.corrected_kickoff_at, ep.source_kickoff_at) AS source_kickoff_at,
    COALESCE(date_corr.corrected_timezone, ep.source_timezone) AS source_timezone,
    ep.provider_code,
    ep.provider_fixture_id,
    ep.mapping_provenance,
    COALESCE(football.external_fixture_representative(association.fixture_id), association.fixture_id) AS effective_fixture_id,
        CASE
            WHEN ((COALESCE(binding.fixture_id,
            CASE
                WHEN (binding.binding_id IS NULL) THEN ep.fixture_id
                ELSE NULL::uuid
            END) IS NULL) AND (context.fixture_id IS NOT NULL)) THEN 'CONTEXTUAL'::text
            ELSE COALESCE(binding.match_status, ep.match_status)
        END AS effective_match_status,
    binding.binding_id,
    COALESCE(( SELECT max(capture.observed_at) AS max
           FROM football.external_prediction_captures capture
          WHERE (capture.prediction_id = ep.prediction_id)), ep.collected_at) AS last_observed_at,
    COALESCE(review.date_status,
        CASE
            WHEN (ep.source_code = ANY (ARRAY['r2bet'::text, 'tips1960'::text])) THEN 'UNKNOWN'::text
            ELSE 'NOT_APPLICABLE'::text
        END) AS date_status
   FROM ((((((football.external_predictions ep
     LEFT JOIN LATERAL ( SELECT dc.corrected_prediction_date,
            dc.corrected_kickoff_at,
            dc.corrected_timezone
           FROM football.external_prediction_date_corrections dc
          WHERE (dc.prediction_id = ep.prediction_id)
          ORDER BY dc.corrected_at DESC, dc.correction_id DESC
         LIMIT 1) date_corr ON (true))
     LEFT JOIN LATERAL ( SELECT r.canonical_market_id,
            r.canonical_selection
           FROM football.external_prediction_market_resolutions r
          WHERE (r.prediction_id = ep.prediction_id)
          ORDER BY r.decided_at DESC, r.resolution_id DESC
         LIMIT 1) market_res ON (true))
     LEFT JOIN LATERAL ( SELECT b.binding_id,
            b.prediction_id,
            b.previous_binding_id,
            b.fixture_id,
            b.mapping_id,
            b.match_status,
            b.evidence,
            b.decided_at
           FROM football.external_prediction_bindings b
          WHERE ((b.prediction_id = ep.prediction_id) AND (NOT (EXISTS ( SELECT 1
                   FROM football.external_prediction_bindings successor
                  WHERE (successor.previous_binding_id = b.binding_id)))))) binding ON (true))
     LEFT JOIN football.external_prediction_context_current context ON ((context.prediction_id = ep.prediction_id)))
     CROSS JOIN LATERAL ( SELECT COALESCE(binding.fixture_id,
                CASE
                    WHEN (binding.binding_id IS NULL) THEN ep.fixture_id
                    ELSE NULL::uuid
                END, context.fixture_id) AS fixture_id) association)
     LEFT JOIN football.external_prediction_date_reviews review ON ((review.prediction_id = ep.prediction_id)))
  WHERE NOT EXISTS (
      SELECT 1
      FROM football.external_prediction_deletions d
      WHERE d.prediction_id = ep.prediction_id
  )
    AND NOT EXISTS (
      SELECT 1
      FROM (
          SELECT dm.action
          FROM football.external_prediction_day_dismissals dm
          WHERE dm.prediction_id = ep.prediction_id
            AND dm.dismissed_date = COALESCE(date_corr.corrected_prediction_date, ep.prediction_date)
          ORDER BY dm.acted_at DESC, dm.event_id DESC
          LIMIT 1
      ) latest_dismissal
      WHERE latest_dismissal.action = 'DISMISS'
  );

-- +goose Down
-- Append-only overlay table and view projection; do not drop historical audit data.
