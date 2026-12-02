-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Uses the retained fixture evidence in the existing correction guard. Previous builds can still insert first settlements and same-fixture verified corrections. A missing recorded contextual association cannot authorize a correction via an older binding."}
-- +goose Up

-- Use the original fixture identity for all accepted settlement checks, including
-- revisions that predate the explicit result fixture field.
-- +goose StatementBegin
CREATE FUNCTION football.external_settlement_accepted_fixture(
    prediction_key uuid, revision_evidence jsonb, acceptance_time timestamptz, imported_fixture_id uuid
) RETURNS text LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN revision_evidence->>'fixture_association'='VERIFIED_PROVIDER_ONLY' THEN NULL
        WHEN revision_evidence->>'result_fixture_id' IS NOT NULL
            THEN revision_evidence->>'result_fixture_id'
        WHEN revision_evidence->>'context_match_id' IS NOT NULL THEN (
            SELECT context.fixture_id::text
            FROM football.external_prediction_context_matches context
            WHERE context.prediction_id=prediction_key
              AND context.context_match_id::text=revision_evidence->>'context_match_id'
        )
        WHEN revision_evidence->>'binding_id' IS NOT NULL THEN (
            SELECT binding.fixture_id::text
            FROM football.external_prediction_bindings binding
            WHERE binding.prediction_id=prediction_key
              AND binding.binding_id::text=revision_evidence->>'binding_id'
        )
        WHEN revision_evidence->>'native_match_id' IS NOT NULL THEN NULL
        ELSE coalesce((
            SELECT binding.fixture_id::text FROM football.external_prediction_bindings binding
            WHERE binding.prediction_id=prediction_key AND binding.decided_at<=acceptance_time
            ORDER BY binding.decided_at DESC,binding.binding_id DESC LIMIT 1
        ),imported_fixture_id::text)
    END
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_settlement_correction_source(
    prediction_key uuid, accepted_key uuid, home smallint, away smallint
) RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT snapshot.id
    FROM football.external_prediction_effective prediction
    JOIN football.external_prediction_accepted_results accepted USING (prediction_id)
    JOIN football.product_fixtures fixture ON fixture.fixture_id=prediction.effective_fixture_id
    LEFT JOIN LATERAL football.official_result_in_force(fixture.fixture_id) official
        ON (official.home_score,official.away_score)=(home,away)
    LEFT JOIN LATERAL football.product_eligible_fixture_history_at(
        statement_timestamp(), ARRAY[fixture.fixture_id]
    ) history ON (history.home_goals,history.away_goals)=(home,away)
        AND (history.home_team_id,history.away_team_id,history.kickoff_at)
            =(fixture.home_team_id,fixture.away_team_id,fixture.kickoff_at)
    JOIN football.source_snapshots snapshot
        ON snapshot.id=coalesce(official.source_snapshot_id,history.source_snapshot_id)
        AND snapshot.status='validated' AND snapshot.acquired_at<=statement_timestamp()
    WHERE prediction.prediction_id=prediction_key AND accepted.result_revision_id=accepted_key
      AND prediction.effective_match_status IN ('MATCHED','CONTEXTUAL')
      AND prediction.date_status IN ('VERIFIED','NOT_APPLICABLE')
      AND fixture.identity_status='VERIFIED' AND fixture.status='FINISHED'
      AND fixture.result_score_basis IN ('REGULATION_90','UNKNOWN')
      AND (fixture.home_score,fixture.away_score)=(home,away)
      AND (accepted.home_score,accepted.away_score) IS DISTINCT FROM (home,away)
      AND NOT EXISTS (
          SELECT 1 FROM football.product_result_quarantines quarantine
          WHERE quarantine.fixture_id=fixture.fixture_id AND quarantine.released_at IS NULL
      )
      AND (official.source_snapshot_id IS NOT NULL OR (
          fixture.kickoff_at<statement_timestamp() AND NOT EXISTS (
              SELECT 1 FROM football.product_source_result_conflicts conflict
              WHERE conflict.canonical_match_id=fixture.fixture_id
          )
      ))
      AND football.external_settlement_accepted_fixture(
          prediction_key,accepted.evidence,accepted.settled_at,prediction.fixture_id
      )=fixture.fixture_id::text
$$;
-- +goose StatementEnd

-- +goose Down

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.external_settlement_correction_source(
    prediction_key uuid, accepted_key uuid, home smallint, away smallint
) RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT snapshot.id
    FROM football.external_prediction_effective prediction
    JOIN football.external_prediction_accepted_results accepted USING (prediction_id)
    JOIN football.product_fixtures fixture ON fixture.fixture_id=prediction.effective_fixture_id
    LEFT JOIN LATERAL football.official_result_in_force(fixture.fixture_id) official
        ON (official.home_score,official.away_score)=(home,away)
    LEFT JOIN LATERAL football.product_eligible_fixture_history_at(
        statement_timestamp(), ARRAY[fixture.fixture_id]
    ) history ON (history.home_goals,history.away_goals)=(home,away)
        AND (history.home_team_id,history.away_team_id,history.kickoff_at)
            =(fixture.home_team_id,fixture.away_team_id,fixture.kickoff_at)
    JOIN football.source_snapshots snapshot
        ON snapshot.id=coalesce(official.source_snapshot_id,history.source_snapshot_id)
        AND snapshot.status='validated' AND snapshot.acquired_at<=statement_timestamp()
    WHERE prediction.prediction_id=prediction_key AND accepted.result_revision_id=accepted_key
      AND prediction.effective_match_status IN ('MATCHED','CONTEXTUAL')
      AND prediction.date_status IN ('VERIFIED','NOT_APPLICABLE')
      AND fixture.identity_status='VERIFIED' AND fixture.status='FINISHED'
      AND fixture.result_score_basis IN ('REGULATION_90','UNKNOWN')
      AND (fixture.home_score,fixture.away_score)=(home,away)
      AND (accepted.home_score,accepted.away_score) IS DISTINCT FROM (home,away)
      AND NOT EXISTS (
          SELECT 1 FROM football.product_result_quarantines quarantine
          WHERE quarantine.fixture_id=fixture.fixture_id AND quarantine.released_at IS NULL
      )
      AND (official.source_snapshot_id IS NOT NULL OR (
          fixture.kickoff_at<statement_timestamp() AND NOT EXISTS (
              SELECT 1 FROM football.product_source_result_conflicts conflict
              WHERE conflict.canonical_match_id=fixture.fixture_id
          )
      ))
      AND coalesce(accepted.evidence->>'result_fixture_id',
          (SELECT context.fixture_id::text FROM football.external_prediction_context_matches context
           WHERE context.prediction_id=prediction_key
             AND context.context_match_id::text=accepted.evidence->>'context_match_id'),
          (SELECT binding.fixture_id::text FROM football.external_prediction_bindings binding
           WHERE binding.prediction_id=prediction_key AND binding.decided_at<=accepted.settled_at
           ORDER BY binding.decided_at DESC,binding.binding_id DESC LIMIT 1),
          prediction.fixture_id::text
      )=fixture.fixture_id::text
      AND accepted.evidence->>'fixture_association' IS DISTINCT FROM 'VERIFIED_PROVIDER_ONLY'
$$;
-- +goose StatementEnd

DROP FUNCTION football.external_settlement_accepted_fixture(uuid,jsonb,timestamptz,uuid);
