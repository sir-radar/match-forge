BEGIN READ ONLY;
SELECT 'captured_at', now()::text, NULL::bigint;
SELECT 'fixtures_by_identity_status', identity_status||'/'||status, count(*) FROM football.product_fixtures GROUP BY 2 ORDER BY 2;
SELECT 'active_duplicate_resolutions', 'members', count(*) FROM football.fixture_identity_resolutions WHERE active AND representative_fixture_id<>member_fixture_id;
SELECT 'active_bindings', p.code, count(*) FROM football.match_provider_mappings m JOIN football.providers p ON p.id=m.provider_id WHERE m.valid_to IS NULL GROUP BY 2 ORDER BY 2;
SELECT 'fixtures_with_multiple_active_bindings_same_provider', p.code, count(*) FROM (SELECT match_id, provider_id FROM football.match_provider_mappings WHERE valid_to IS NULL GROUP BY 1,2 HAVING count(*)>1) x JOIN football.providers p ON p.id=x.provider_id GROUP BY 2;
SELECT 'native_bound_to_multiple_fixtures', p.code, count(*) FROM (SELECT provider_id, provider_match_id FROM football.match_provider_mappings WHERE valid_to IS NULL GROUP BY 1,2 HAVING count(DISTINCT match_id)>1) x JOIN football.providers p ON p.id=x.provider_id GROUP BY 2;
SELECT 'overdue_served', status||'/'||identity_status, count(*) FROM football.product_effective_fixtures f
 WHERE kickoff_at < now()-interval '3 hours' AND status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED','POSTPONED')
   AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r WHERE r.member_fixture_id=f.fixture_id AND r.active AND r.representative_fixture_id<>r.member_fixture_id)
 GROUP BY 2 ORDER BY 2;
SELECT 'verified_live_over_6h', 'count', count(*) FROM football.product_effective_fixtures f
 WHERE identity_status='VERIFIED' AND status IN ('LIVE','HALF_TIME') AND kickoff_at < now()-interval '6 hours'
   AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r WHERE r.member_fixture_id=f.fixture_id AND r.active AND r.representative_fixture_id<>r.member_fixture_id);
SELECT 'finished_missing_score', 'count', count(*) FROM football.product_fixtures WHERE status='FINISHED' AND (home_score IS NULL OR away_score IS NULL);
SELECT 'external_settlement_state', coalesce(settlement_state::text,'NONE'), count(*) FROM football.external_prediction_effective e LEFT JOIN football.external_prediction_current_results r USING (prediction_id) GROUP BY 2 ORDER BY 2;
SELECT 'external_result_revisions', 'count', count(*) FROM football.external_prediction_result_revisions;
SELECT 'forecast_refresh_work', CASE WHEN completed_generation>=generation THEN 'done' ELSE 'pending' END, count(*) FROM football.product_forecast_refresh_work GROUP BY 2 ORDER BY 2;
SELECT 'resolution_review_events', 'count', count(*) FROM football.resolution_review_events;
SELECT 'identity_ingestion_conflicts', 'count', count(*) FROM football.fixture_identity_ingestion_conflicts;
ROLLBACK;
