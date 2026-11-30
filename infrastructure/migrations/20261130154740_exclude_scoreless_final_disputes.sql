-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Existing builds can still store scoreless provider observations and scored finals. The existing quarantine trigger only considers provider finals with complete scores; the migration does not constrain provider observation writes or rewrite stored results."}
-- +goose Up

CREATE OR REPLACE VIEW football.product_result_disputes AS
 SELECT fixture.fixture_id,
    fixture.home_score,
    fixture.away_score,
    jsonb_agg(jsonb_build_object('provider', latest.provider_code, 'provider_match_id', latest.provider_match_id, 'home', latest.home_score, 'away', latest.away_score, 'snapshot_id', latest.source_snapshot_id, 'observed_at', latest.observed_at) ORDER BY latest.provider_code) AS disagreeing_finals
   FROM football.product_fixtures fixture
     JOIN LATERAL ( SELECT DISTINCT ON (o.provider_code) o.provider_code,
            o.provider_match_id,
            o.home_score,
            o.away_score,
            o.source_snapshot_id,
            o.observed_at
           FROM football.product_provider_fixture_observations o
          WHERE o.canonical_fixture_id = fixture.fixture_id
            AND o.canonical_status = 'FINISHED' AND o.result_score_basis = 'REGULATION_90'
            AND o.home_score IS NOT NULL AND o.away_score IS NOT NULL
          ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC, o.observation_id DESC) latest ON latest.home_score IS DISTINCT FROM fixture.home_score OR latest.away_score IS DISTINCT FROM fixture.away_score
  WHERE fixture.status = 'FINISHED'::text AND fixture.result_score_basis = 'REGULATION_90'::text
    -- An applied official result in force is not disputed by secondary finals.
    AND NOT EXISTS (SELECT 1 FROM football.official_result_in_force(fixture.fixture_id) official
                    WHERE (official.home_score, official.away_score)
                          = (fixture.home_score, fixture.away_score))
  GROUP BY fixture.fixture_id, fixture.home_score, fixture.away_score;

-- +goose Down

CREATE OR REPLACE VIEW football.product_result_disputes AS
 SELECT fixture.fixture_id,
    fixture.home_score,
    fixture.away_score,
    jsonb_agg(jsonb_build_object('provider', latest.provider_code, 'provider_match_id', latest.provider_match_id, 'home', latest.home_score, 'away', latest.away_score, 'snapshot_id', latest.source_snapshot_id, 'observed_at', latest.observed_at) ORDER BY latest.provider_code) AS disagreeing_finals
   FROM football.product_fixtures fixture
     JOIN LATERAL ( SELECT DISTINCT ON (o.provider_code) o.provider_code,
            o.provider_match_id,
            o.home_score,
            o.away_score,
            o.source_snapshot_id,
            o.observed_at
           FROM football.product_provider_fixture_observations o
          WHERE o.canonical_fixture_id = fixture.fixture_id AND o.canonical_status = 'FINISHED'::text AND o.result_score_basis = 'REGULATION_90'::text
          ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC, o.observation_id DESC) latest ON latest.home_score IS DISTINCT FROM fixture.home_score OR latest.away_score IS DISTINCT FROM fixture.away_score
  WHERE fixture.status = 'FINISHED'::text AND fixture.result_score_basis = 'REGULATION_90'::text
    -- An applied official result in force is not disputed by secondary finals.
    AND NOT EXISTS (SELECT 1 FROM football.official_result_in_force(fixture.fixture_id) official
                    WHERE (official.home_score, official.away_score)
                          = (fixture.home_score, fixture.away_score))
  GROUP BY fixture.fixture_id, fixture.home_score, fixture.away_score;
