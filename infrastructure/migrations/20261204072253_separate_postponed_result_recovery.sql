-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Narrows the result recovery read view to exclude postponed fixtures and exposes those cases in the broader result inventory. The existing view columns, result recovery state writes and operational fixture writes are unchanged. A previous-build recovery reader stops selecting postponed fixtures immediately."}
-- +goose Up
-- Postponed fixtures stay in the review and identity inventory without becoming
-- result requests. Both reads exclude the same unresolved and obsolete members.
CREATE VIEW football.product_result_recovery_inventory AS
WITH candidate AS (
    SELECT f.fixture_id,'OVERDUE_UNFINISHED'::text AS recovery_reason
    FROM football.product_fixtures f
    WHERE f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
      AND f.kickoff_at < statement_timestamp()-interval '4 hours'
    UNION ALL
    SELECT f.fixture_id,'AWAITING_RESCHEDULE'
    FROM football.product_fixtures f
    WHERE f.status='POSTPONED'
      AND f.kickoff_at < statement_timestamp()-interval '4 hours'
    UNION ALL
    SELECT f.fixture_id,'MISSING_SCORE'
    FROM football.product_fixtures f
    WHERE f.status='FINISHED' AND (f.home_score IS NULL OR f.away_score IS NULL)
    UNION ALL
    SELECT f.fixture_id,
           CASE f.result_score_basis WHEN 'UNKNOWN' THEN 'SCORE_BASIS_UNKNOWN'
                ELSE 'HISTORY_UNQUALIFIED' END
    FROM football.product_fixtures f
    WHERE f.status='FINISHED' AND f.home_score IS NOT NULL AND f.away_score IS NOT NULL
      AND f.result_score_basis IN ('UNKNOWN','REGULATION_90')
      AND NOT EXISTS (
          SELECT 1 FROM football.product_team_match_history h WHERE h.fixture_id=f.fixture_id
      )
)
SELECT f.fixture_id,f.kickoff_at,f.status,f.identity_status,c.recovery_reason
FROM candidate c
JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id=c.fixture_id AND r.active
      AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
           OR r.representative_fixture_id<>c.fixture_id)
);

CREATE OR REPLACE VIEW football.product_result_recovery_candidates AS
SELECT fixture_id,kickoff_at,status,identity_status,recovery_reason
FROM football.product_result_recovery_inventory
WHERE recovery_reason <> 'AWAITING_RESCHEDULE';

-- +goose Down
CREATE OR REPLACE VIEW football.product_result_recovery_candidates AS
WITH candidate AS (
    SELECT f.fixture_id,'OVERDUE_UNFINISHED'::text AS recovery_reason
    FROM football.product_fixtures f
    WHERE f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED','POSTPONED')
      AND f.kickoff_at < statement_timestamp()-interval '4 hours'
    UNION ALL
    SELECT f.fixture_id,'MISSING_SCORE'
    FROM football.product_fixtures f
    WHERE f.status='FINISHED' AND (f.home_score IS NULL OR f.away_score IS NULL)
    UNION ALL
    SELECT f.fixture_id,
           CASE f.result_score_basis WHEN 'UNKNOWN' THEN 'SCORE_BASIS_UNKNOWN'
                ELSE 'HISTORY_UNQUALIFIED' END
    FROM football.product_fixtures f
    WHERE f.status='FINISHED' AND f.home_score IS NOT NULL AND f.away_score IS NOT NULL
      AND f.result_score_basis IN ('UNKNOWN','REGULATION_90')
      AND NOT EXISTS (
          SELECT 1 FROM football.product_team_match_history h WHERE h.fixture_id=f.fixture_id
      )
)
SELECT f.fixture_id,f.kickoff_at,f.status,f.identity_status,c.recovery_reason
FROM candidate c
JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id=c.fixture_id AND r.active
      AND (r.resolution_status NOT IN ('UNIQUE','DUPLICATE_RESOLVED')
           OR r.representative_fixture_id<>c.fixture_id)
);

DROP VIEW football.product_result_recovery_inventory;
