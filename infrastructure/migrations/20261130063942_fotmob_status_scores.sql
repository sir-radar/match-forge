-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": false, "reason": "Adds product_fixtures_unplayed_score_check (SCHEDULED, POSTPONED and CANCELLED fixtures have no score), reinterprets retained FotMob PP/Ab observations as POSTPONED/ABANDONED, nulls placeholder scores on unplayed observations and fixtures, and re-derives the status of fixtures that only FotMob PP/Ab codes made CANCELLED. The previous build writes FotMob and PitchAPI placeholder 0-0 scores on SCHEDULED, POSTPONED and CANCELLED fixtures; those updates and inserts are refused by the new check, so it is fenced."}
-- +goose Up
-- V3 lifecycle census LC-01/LC-02 (#521). FotMob's reason codes PP (postponed)
-- and Ab (abandoned) were read as CANCELLED, which is terminal, and unplayed
-- matches carried FotMob's and PitchAPI's placeholder 0-0 scores. Every repair
-- below follows retained provider observations; it runs through the ordinary
-- product_fixtures triggers, so product_fixture_effects journals each change.
LOCK TABLE football.product_fixtures, football.product_provider_fixture_observations
    IN SHARE ROW EXCLUSIVE MODE;

-- An unplayed match has no score. ABANDONED, SUSPENDED and INTERRUPTED matches
-- keep the score reached in play; AWARDED keeps the awarded score.
ALTER TABLE football.product_fixtures
    ADD CONSTRAINT product_fixtures_unplayed_score_check
    CHECK (status NOT IN ('SCHEDULED', 'POSTPONED', 'CANCELLED')
           OR (home_score IS NULL AND away_score IS NULL)) NOT VALID;

-- Retained observations, read as the corrected adapters read the same payloads.
UPDATE football.product_provider_fixture_observations
   SET canonical_status = CASE provider_status WHEN 'PP' THEN 'POSTPONED' ELSE 'ABANDONED' END
 WHERE provider_code = 'fotmob' AND provider_status IN ('PP', 'Ab')
   AND canonical_status = 'CANCELLED';
UPDATE football.product_provider_fixture_observations
   SET home_score = NULL, away_score = NULL
 WHERE canonical_status IN ('SCHEDULED', 'POSTPONED', 'CANCELLED')
   AND home_score IS NOT NULL;

-- Fixtures that only FotMob's PP/Ab codes cancelled: no retained observation
-- of them says CANCELLED any more. The latest observation decides, except
-- that a later state at another kickoff is not this fixture's state: the
-- schedule revision path owns kickoff moves, so the slot stays POSTPONED.
-- A later FotMob final is applied only where the canonical history writer
-- already admitted that same final from the same provider for this fixture.
WITH candidates AS (
    SELECT fixture.fixture_id, fixture.kickoff_at, fixture.updated_at
      FROM football.product_fixtures fixture
     WHERE fixture.status = 'CANCELLED'
       AND EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                    WHERE o.canonical_fixture_id = fixture.fixture_id
                      AND o.provider_code = 'fotmob' AND o.provider_status IN ('PP', 'Ab'))
       AND NOT EXISTS (SELECT 1 FROM football.product_provider_fixture_observations o
                        WHERE o.canonical_fixture_id = fixture.fixture_id
                          AND o.canonical_status = 'CANCELLED')
), latest AS (
    SELECT DISTINCT ON (o.canonical_fixture_id)
           o.canonical_fixture_id AS fixture_id, o.provider_code, o.canonical_status,
           o.kickoff_at, o.home_score, o.away_score, o.result_score_basis,
           coalesce(o.source_updated_at, o.observed_at) AS known_at
      FROM football.product_provider_fixture_observations o
      JOIN candidates ON candidates.fixture_id = o.canonical_fixture_id
     ORDER BY o.canonical_fixture_id, o.observed_at DESC, o.observation_id DESC
), decided AS (
    SELECT candidates.fixture_id, candidates.updated_at, latest.known_at,
           CASE
               WHEN latest.canonical_status = 'FINISHED' AND EXISTS (
                    SELECT 1 FROM football.product_team_match_history history
                     WHERE history.fixture_id = candidates.fixture_id
                       AND history.source_provider_code = latest.provider_code
                       AND (history.home_goals, history.away_goals)
                           = (latest.home_score, latest.away_score))
                   THEN 'FINISHED'
               WHEN latest.canonical_status IN ('ABANDONED', 'AWARDED', 'POSTPONED')
                    OR (latest.canonical_status = 'SCHEDULED'
                        AND latest.kickoff_at = candidates.kickoff_at)
                   THEN latest.canonical_status
               ELSE 'POSTPONED'
           END AS status,
           latest.home_score, latest.away_score, latest.result_score_basis
      FROM candidates JOIN latest USING (fixture_id)
)
UPDATE football.product_fixtures fixture
   SET status = decided.status,
       home_score = CASE WHEN decided.status IN ('FINISHED', 'ABANDONED', 'AWARDED')
                         THEN decided.home_score END,
       away_score = CASE WHEN decided.status IN ('FINISHED', 'ABANDONED', 'AWARDED')
                         THEN decided.away_score END,
       result_score_basis = CASE WHEN decided.status = 'FINISHED'
                                 THEN decided.result_score_basis
                                 ELSE fixture.result_score_basis END,
       updated_at = greatest(decided.updated_at, decided.known_at)
  FROM decided
 WHERE fixture.fixture_id = decided.fixture_id AND fixture.status = 'CANCELLED';

-- Placeholder scores left on fixtures that were not played.
UPDATE football.product_fixtures
   SET home_score = NULL, away_score = NULL
 WHERE status IN ('SCHEDULED', 'POSTPONED', 'CANCELLED')
   AND (home_score IS NOT NULL OR away_score IS NOT NULL);

ALTER TABLE football.product_fixtures VALIDATE CONSTRAINT product_fixtures_unplayed_score_check;

-- +goose Down
ALTER TABLE football.product_fixtures DROP CONSTRAINT product_fixtures_unplayed_score_check;
