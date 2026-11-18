-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Resolves canonical-team merges in history decisions, form and fixture team identity, and re-records history when a merge is recorded. No merge exists yet, so no row changes on release. Declared DATA_MUTATION because the functions contain INSERT and trigger DDL."}
-- +goose Up
-- Wire ProductTeamMergeV1 into the readers that select a team's history.
-- Approved: docs/evidence/owner-decision-approve-team-merge-contract-2026-11-17.json.
--
-- * product_fixture_team_at, which forecasts, context reports and interpretations
--   use to name a fixture's teams at a cutoff, now resolves through the merge in
--   force at that cutoff.
-- * record_product_history_decisions records the merged team ID, so
--   product_eligible_team_history_at finds an absorbed club's history under its
--   survivor from the decision on. Earlier decisions are kept, so an earlier cutoff
--   sees the identities it saw.
-- * product_official_team_results_at (form) covers every ID merged into a team.
-- * Recording a merge or its reversal re-records history for both IDs, in the
--   same transaction.
--
-- Until a merge decision exists every function returns exactly what it did.

-- +goose StatementBegin
-- The team itself and every ID merged into it at knowledge_time.
CREATE FUNCTION football.product_team_merge_members_at(team_key uuid, knowledge_time timestamptz)
RETURNS uuid[] LANGUAGE sql STABLE AS $$
    SELECT array_append(COALESCE(array_agg(DISTINCT d.absorbed_team_id), '{}'), team_key)
    FROM football.product_team_merge_decisions d
    WHERE d.survivor_team_id = team_key AND d.disposition = 'MERGED' AND d.decided_at <= knowledge_time
      AND (football.product_team_merge_current(d.absorbed_team_id, knowledge_time)).decision_id
          = d.decision_id
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- A fixture that an active resolution hides behind another representative.
CREATE FUNCTION football.product_fixture_is_duplicate_member(fixture_key uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions resolution
        WHERE resolution.member_fixture_id = fixture_key AND resolution.active
          AND (resolution.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
               OR resolution.representative_fixture_id <> fixture_key))
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_fixture_team_at(fixture_key uuid, source_team uuid, knowledge_time timestamptz)
RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT football.product_team_merge_at(
        CASE WHEN count(DISTINCT effective) = 1 THEN (array_agg(DISTINCT effective))[1]
             ELSE source_team END,
        knowledge_time)
    FROM (
        SELECT football.product_team_identity_at(m.id, knowledge_time) effective
        FROM football.team_provider_mappings m
        JOIN football.match_provider_mappings f ON f.provider_id = m.provider_id
        WHERE f.match_id = fixture_key AND m.team_id = source_team
          AND m.created_at <= knowledge_time AND f.created_at <= knowledge_time
    ) identities
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_official_team_results_at(
    knowledge_time timestamptz, team_keys uuid[], before_kickoff timestamptz, per_team integer
) RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, status text, home_goals smallint, away_goals smallint,
    score_basis text, known_at timestamptz
) LANGUAGE sql STABLE AS $$
    -- Each requested team also covers the IDs merged into it at knowledge_time, and
    -- every returned team ID is the one it stood for then. Duplicate copies left by a
    -- merge are DUPLICATE_RESOLVED members and stay excluded below.
    SELECT DISTINCT ON (candidate.fixture_id)
           candidate.fixture_id, candidate.competition_id,
           football.product_team_merge_at(candidate.home_team_id, knowledge_time),
           football.product_team_merge_at(candidate.away_team_id, knowledge_time),
           candidate.kickoff_at, candidate.status,
           candidate.home_score, candidate.away_score, candidate.result_score_basis,
           candidate.updated_at
    FROM unnest(team_keys) AS team(team_id)
    CROSS JOIN LATERAL (
        SELECT side.* FROM (
            (SELECT pf.* FROM football.product_fixtures pf
             WHERE pf.home_team_id = ANY(football.product_team_merge_members_at(team.team_id, knowledge_time))
               AND pf.kickoff_at < before_kickoff
               AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
               AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
             ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
            UNION ALL
            (SELECT pf.* FROM football.product_fixtures pf
             WHERE pf.away_team_id = ANY(football.product_team_merge_members_at(team.team_id, knowledge_time))
               AND pf.kickoff_at < before_kickoff
               AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
               AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
             ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
        ) side
        ORDER BY side.kickoff_at DESC, side.fixture_id LIMIT per_team
    ) candidate
    -- Applied after the per-team limit, exactly as before.
    WHERE per_team > 0 AND NOT football.product_fixture_is_duplicate_member(candidate.fixture_id)
    ORDER BY candidate.fixture_id
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.record_product_history_decisions(fixture_keys uuid[])
 RETURNS void
 LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM football.lock_history_qualification(fixture_keys);
    INSERT INTO football.product_match_history_decisions (
        fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
        home_goals, away_goals, home_xg, away_xg, source_provider_code,
        source_snapshot_id, source_kickoff_precision, eligible, reason, source_known_at)
    SELECT proposed.* FROM (
    SELECT h.fixture_id, h.competition_id,
           football.product_team_merge_at(COALESCE(hm.identity, h.home_team_id), clock_timestamp())
               AS home_team_id,
           football.product_team_merge_at(COALESCE(am.identity, h.away_team_id), clock_timestamp())
               AS away_team_id, h.kickoff_at,
           h.home_goals, h.away_goals, h.home_xg, h.away_xg, h.source_provider_code,
           h.source_snapshot_id, h.source_kickoff_precision,
           s.status = 'validated' AND COALESCE(f.identity_status, 'VERIFIED') = 'VERIFIED'
           AND COALESCE(f.status NOT IN ('AWARDED', 'ABANDONED', 'CANCELLED'), true)
           AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
               WHERE r.member_fixture_id = h.fixture_id AND r.active
                 AND (r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                      OR r.representative_fixture_id <> h.fixture_id))
           AND EXISTS (SELECT 1 FROM football.competition_provider_mappings m
               WHERE m.competition_id = h.competition_id AND m.provider_id = s.provider_id
                 AND m.valid_to IS NULL AND m.mapping_confidence = 1
                 AND football.product_mapping_trusted('competition', m.id, m.competition_id))
           AND COALESCE(hm.trusted, false)
           AND COALESCE(am.trusted, false)
           AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL) AS eligible,
           CASE WHEN EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL)
                THEN 'result quarantine'
                WHEN f.status IN ('AWARDED', 'ABANDONED', 'CANCELLED')
                THEN 'non-played terminal status' ELSE 'ProductIdentityTrustV1' END AS reason, s.acquired_at AS source_known_at
    FROM football.product_team_match_history h
    JOIN football.source_snapshots s ON s.id = h.source_snapshot_id
    LEFT JOIN football.product_fixtures f ON f.fixture_id = h.fixture_id
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.home_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) hm ON true
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.away_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) am ON true
    WHERE h.fixture_id = ANY(fixture_keys)) proposed
    WHERE NOT EXISTS (
        SELECT 1 FROM (SELECT * FROM football.product_match_history_decisions
                      WHERE fixture_id = proposed.fixture_id
                      ORDER BY decided_at DESC, decision_id DESC LIMIT 1) previous
        WHERE (to_jsonb(previous) - 'decision_id' - 'decided_at') = to_jsonb(proposed)
    ) ORDER BY proposed.fixture_id;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.record_product_team_merge_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.record_product_history_decisions(ARRAY(
        SELECT h.fixture_id FROM football.product_team_match_history h
        WHERE h.home_team_id IN (NEW.survivor_team_id, NEW.absorbed_team_id)
           OR h.away_team_id IN (NEW.survivor_team_id, NEW.absorbed_team_id)
        ORDER BY h.fixture_id));
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER record_product_team_merge_change AFTER INSERT
    ON football.product_team_merge_decisions
    FOR EACH ROW EXECUTE FUNCTION football.record_product_team_merge_change();

-- +goose Down
-- Only while no merge has been recorded; recorded merges need a forward repair.
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions) THEN
        RAISE EXCEPTION 'team merge decisions exist; they require a forward repair';
    END IF;
END $$;
-- +goose StatementEnd
DROP TRIGGER record_product_team_merge_change ON football.product_team_merge_decisions;
DROP FUNCTION football.record_product_team_merge_change();
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.record_product_history_decisions(fixture_keys uuid[])
 RETURNS void
 LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM football.lock_history_qualification(fixture_keys);
    INSERT INTO football.product_match_history_decisions (
        fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
        home_goals, away_goals, home_xg, away_xg, source_provider_code,
        source_snapshot_id, source_kickoff_precision, eligible, reason, source_known_at)
    SELECT proposed.* FROM (
    SELECT h.fixture_id, h.competition_id, COALESCE(hm.identity, h.home_team_id) AS home_team_id,
           COALESCE(am.identity, h.away_team_id) AS away_team_id, h.kickoff_at,
           h.home_goals, h.away_goals, h.home_xg, h.away_xg, h.source_provider_code,
           h.source_snapshot_id, h.source_kickoff_precision,
           s.status = 'validated' AND COALESCE(f.identity_status, 'VERIFIED') = 'VERIFIED'
           AND COALESCE(f.status NOT IN ('AWARDED', 'ABANDONED', 'CANCELLED'), true)
           AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
               WHERE r.member_fixture_id = h.fixture_id AND r.active
                 AND (r.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
                      OR r.representative_fixture_id <> h.fixture_id))
           AND EXISTS (SELECT 1 FROM football.competition_provider_mappings m
               WHERE m.competition_id = h.competition_id AND m.provider_id = s.provider_id
                 AND m.valid_to IS NULL AND m.mapping_confidence = 1
                 AND football.product_mapping_trusted('competition', m.id, m.competition_id))
           AND COALESCE(hm.trusted, false)
           AND COALESCE(am.trusted, false)
           AND NOT EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL) AS eligible,
           CASE WHEN EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = h.fixture_id AND q.released_at IS NULL)
                THEN 'result quarantine'
                WHEN f.status IN ('AWARDED', 'ABANDONED', 'CANCELLED')
                THEN 'non-played terminal status' ELSE 'ProductIdentityTrustV1' END AS reason, s.acquired_at AS source_known_at
    FROM football.product_team_match_history h
    JOIN football.source_snapshots s ON s.id = h.source_snapshot_id
    LEFT JOIN football.product_fixtures f ON f.fixture_id = h.fixture_id
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.home_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) hm ON true
    LEFT JOIN LATERAL (
        SELECT CASE WHEN count(DISTINCT effective.identity) = 1
                    THEN min(effective.identity::text)::uuid END AS identity,
               count(DISTINCT effective.identity) = 1 AND bool_and(
                   football.product_mapping_trusted('team', mapping.id, effective.identity)) AS trusted
        FROM football.team_provider_mappings mapping
        CROSS JOIN LATERAL (SELECT COALESCE(
            football.product_team_identity_at(mapping.id, clock_timestamp()),
            mapping.team_id) AS identity) effective
        WHERE mapping.team_id = h.away_team_id AND mapping.provider_id = s.provider_id
          AND (mapping.valid_to IS NULL OR EXISTS (
              SELECT 1 FROM football.product_identity_admissions admission
              WHERE admission.entity_type='team' AND admission.mapping_id=mapping.id
                AND admission.corrects_decision_id IS NOT NULL
                AND admission.disposition='CROSSWALK'
                AND admission.reason='REPLACED_NATIVE_MAPPING_CORRECTED'
                AND admission.canonical_id=effective.identity
                AND NOT EXISTS(SELECT 1 FROM football.product_identity_admissions later
                  WHERE later.entity_type='team' AND later.mapping_id=mapping.id
                    AND (later.decided_at,later.decision_id)>
                        (admission.decided_at,admission.decision_id))))
    ) am ON true
    WHERE h.fixture_id = ANY(fixture_keys)) proposed
    WHERE NOT EXISTS (
        SELECT 1 FROM (SELECT * FROM football.product_match_history_decisions
                      WHERE fixture_id = proposed.fixture_id
                      ORDER BY decided_at DESC, decision_id DESC LIMIT 1) previous
        WHERE (to_jsonb(previous) - 'decision_id' - 'decided_at') = to_jsonb(proposed)
    ) ORDER BY proposed.fixture_id;
END;
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_official_team_results_at(
    knowledge_time timestamptz, team_keys uuid[], before_kickoff timestamptz, per_team integer
) RETURNS TABLE (
    fixture_id uuid, competition_id uuid, home_team_id uuid, away_team_id uuid,
    kickoff_at timestamptz, status text, home_goals smallint, away_goals smallint,
    score_basis text, known_at timestamptz
) LANGUAGE sql STABLE AS $$
    SELECT DISTINCT ON (candidate.fixture_id)
           candidate.fixture_id, candidate.competition_id, candidate.home_team_id,
           candidate.away_team_id, candidate.kickoff_at, candidate.status,
           candidate.home_score, candidate.away_score, candidate.result_score_basis,
           candidate.updated_at
    FROM unnest(team_keys) AS team(team_id)
    CROSS JOIN LATERAL (
        SELECT side.* FROM (
            (SELECT pf.* FROM football.product_fixtures pf
             WHERE pf.home_team_id = team.team_id AND pf.kickoff_at < before_kickoff
               AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
               AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
             ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
            UNION ALL
            (SELECT pf.* FROM football.product_fixtures pf
             WHERE pf.away_team_id = team.team_id AND pf.kickoff_at < before_kickoff
               AND pf.status IN ('FINISHED', 'AWARDED') AND pf.home_score IS NOT NULL
               AND pf.identity_status = 'VERIFIED' AND pf.updated_at <= knowledge_time
             ORDER BY pf.kickoff_at DESC, pf.fixture_id LIMIT per_team)
        ) side
        ORDER BY side.kickoff_at DESC, side.fixture_id LIMIT per_team
    ) candidate
    WHERE per_team > 0
      AND NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions resolution
        WHERE resolution.member_fixture_id = candidate.fixture_id AND resolution.active
          AND (resolution.resolution_status NOT IN ('UNIQUE', 'DUPLICATE_RESOLVED')
               OR resolution.representative_fixture_id <> candidate.fixture_id))
    ORDER BY candidate.fixture_id
$$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.product_fixture_team_at(fixture_key uuid, source_team uuid, knowledge_time timestamptz)
RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN count(DISTINCT effective) = 1 THEN (array_agg(DISTINCT effective))[1]
                ELSE source_team END
    FROM (
        SELECT football.product_team_identity_at(m.id, knowledge_time) effective
        FROM football.team_provider_mappings m
        JOIN football.match_provider_mappings f ON f.provider_id = m.provider_id
        WHERE f.match_id = fixture_key AND m.team_id = source_team
          AND m.created_at <= knowledge_time AND f.created_at <= knowledge_time
    ) identities
$$;
-- +goose StatementEnd
DROP FUNCTION football.product_fixture_is_duplicate_member(uuid);
DROP FUNCTION football.product_team_merge_members_at(uuid, timestamptz);
