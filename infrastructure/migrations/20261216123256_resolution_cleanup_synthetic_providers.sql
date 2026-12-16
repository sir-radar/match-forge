-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Removes unreferenced synthetic test-leakage provider_* team_provider_mappings, empty-name unreferenced teams, and synthetic provider rows that have zero fixtures, admissions, aliases, or observations."}
-- +goose Up

DELETE FROM football.team_provider_mappings m
USING football.providers p
WHERE m.provider_id = p.id
  AND p.code ~ '^provider_(?:sprint2_)?[0-9a-f]{32}$'
  AND NOT EXISTS (
      SELECT 1 FROM football.product_identity_admissions a
      WHERE a.entity_type = 'team' AND a.mapping_id = m.id
  )
  AND NOT EXISTS (
      SELECT 1 FROM football.product_fixtures f
      WHERE f.home_team_id = m.team_id OR f.away_team_id = m.team_id
  );

DELETE FROM football.product_teams t
WHERE btrim(coalesce(t.name, '')) = ''
  AND NOT EXISTS (
      SELECT 1 FROM football.product_fixtures f
      WHERE f.home_team_id = t.team_id OR f.away_team_id = t.team_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM football.team_provider_mappings m
      WHERE m.team_id = t.team_id
  )
  AND NOT EXISTS (
      SELECT 1 FROM football.product_team_aliases a
      WHERE a.team_id = t.team_id
  );

DELETE FROM football.providers p
WHERE p.code ~ '^provider_(?:sprint2_)?[0-9a-f]{32}$'
  AND NOT EXISTS (SELECT 1 FROM football.team_provider_mappings m WHERE m.provider_id = p.id)
  AND NOT EXISTS (SELECT 1 FROM football.competition_provider_mappings c WHERE c.provider_id = p.id)
  AND NOT EXISTS (SELECT 1 FROM football.match_provider_mappings mm WHERE mm.provider_id = p.id)
  AND NOT EXISTS (SELECT 1 FROM football.source_snapshots s WHERE s.provider_id = p.id);

-- +goose Down
-- Synthetic test-leakage cleanup; down migration intentionally omitted.
SELECT 1;
