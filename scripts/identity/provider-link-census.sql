-- Read-only census of FotMob/PitchAPI provider links and stuck verified fixtures.
--
-- Usage: psql "$DATABASE_URL" -X -f scripts/identity/provider-link-census.sql
-- Runs in one REPEATABLE READ READ ONLY snapshot and writes nothing.
-- Evidence: docs/evidence/global-identity-recovery-investigation-2026-11-16.md
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH latest AS MATERIALIZED (
SELECT DISTINCT ON (provider_code, provider_match_id) *
FROM football.product_provider_fixture_observations
WHERE provider_code IN ('fotmob','pitchapi')
ORDER BY provider_code, provider_match_id, observed_at DESC, observation_id DESC),
ent AS MATERIALIZED (
SELECT l.*, p.id provider_id,
  (SELECT cm.competition_id FROM football.competition_provider_mappings cm JOIN football.product_competitions c ON c.competition_id=cm.competition_id
    WHERE cm.provider_id=p.id AND cm.provider_competition_id=l.provider_competition_id AND cm.valid_to IS NULL AND cm.mapping_confidence=1
      AND c.metadata_status='VERIFIED' AND football.product_mapping_trusted('competition', cm.id, cm.competition_id) LIMIT 1) comp,
  (SELECT tm.effective_team_id FROM football.product_effective_team_mappings tm WHERE tm.provider_id=p.id AND tm.provider_team_id=l.provider_home_team_id AND tm.valid_to IS NULL AND football.product_mapping_trusted('team', tm.id, tm.effective_team_id) LIMIT 1) home,
  (SELECT tm.effective_team_id FROM football.product_effective_team_mappings tm WHERE tm.provider_id=p.id AND tm.provider_team_id=l.provider_away_team_id AND tm.valid_to IS NULL AND football.product_mapping_trusted('team', tm.id, tm.effective_team_id) LIMIT 1) away,
  (SELECT f.identity_status FROM football.match_provider_mappings mm JOIN football.product_fixtures f ON f.fixture_id=mm.match_id
    WHERE mm.provider_id=p.id AND mm.provider_match_id=l.provider_match_id AND mm.valid_to IS NULL LIMIT 1) bound_status
FROM latest l JOIN football.providers p ON p.code=l.provider_code
WHERE l.canonical_fixture_id IS NULL AND l.kickoff_at < now()),
cls AS (
SELECT e.*, CASE WHEN e.kickoff_at >= now()-interval '30 days' THEN 'recent_30d' ELSE 'older' END win,
 (SELECT count(*) FROM football.product_effective_fixtures f WHERE e.comp IS NOT NULL AND f.identity_status='VERIFIED'
    AND f.competition_id=e.comp AND f.home_team_id=e.home AND f.away_team_id=e.away
    AND f.kickoff_at BETWEEN e.kickoff_at-interval '7 days' AND e.kickoff_at+interval '7 days') twins
FROM ent e)
-- Unlinked natives that kicked off, by the first identity gate they fail.
SELECT provider_code, win,
  CASE WHEN comp IS NULL THEN 'competition_unverified_or_unmapped'
       WHEN home IS NULL OR away IS NULL THEN 'team_mapping_untrusted'
       WHEN bound_status='PROVISIONAL' THEN 'bound_provisional'
       WHEN bound_status IS NOT NULL THEN 'bound_'||bound_status
       ELSE 'unbound_entities_ok' END blocker,
  count(*) n, count(*) FILTER (WHERE canonical_status='FINISHED' AND home_score IS NOT NULL) finished,
  count(*) FILTER (WHERE twins=0) twins0, count(*) FILTER (WHERE twins=1) twins1, count(*) FILTER (WHERE twins>1) twins_many
FROM cls GROUP BY 1,2,3 ORDER BY 1,2,4 DESC;
WITH s AS (
 SELECT f.fixture_id, f.status, f.kickoff_at, f.competition_id,
  array(SELECT p.code FROM football.match_provider_mappings m JOIN football.providers p ON p.id=m.provider_id WHERE m.match_id=f.fixture_id AND m.valid_to IS NULL AND m.mapping_confidence=1 ORDER BY 1) providers,
  (SELECT r.outcome FROM football.product_result_recovery_state r WHERE r.fixture_id=f.fixture_id AND r.provider_code='api_football') af_outcome
 FROM football.product_effective_fixtures f
 WHERE f.identity_status='VERIFIED' AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','INTERRUPTED','SUSPENDED')
   AND f.kickoff_at < now()-interval '3 hours')
-- Verified fixtures over three hours past kickoff and not final, by bound providers.
SELECT array_to_string(providers,'+') providers, count(*) n,
  count(*) FILTER (WHERE kickoff_at>=now()-interval '30 days') last30,
  count(*) FILTER (WHERE status<>'SCHEDULED') live_like
FROM s GROUP BY 1 ORDER BY 2 DESC;
WITH s AS (
 SELECT f.fixture_id,(SELECT r.outcome FROM football.product_result_recovery_state r WHERE r.fixture_id=f.fixture_id AND r.provider_code='api_football') o
 FROM football.product_effective_fixtures f
 WHERE f.identity_status='VERIFIED' AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','INTERRUPTED','SUSPENDED')
   AND f.kickoff_at < now()-interval '3 hours'
   AND EXISTS (SELECT 1 FROM football.match_provider_mappings m JOIN football.providers p ON p.id=m.provider_id AND p.code='api_football' WHERE m.match_id=f.fixture_id AND m.valid_to IS NULL))
SELECT coalesce(o,'NO_STATE') api_football_recovery_outcome, count(*) FROM s GROUP BY 1 ORDER BY 2 DESC;
COMMIT;
