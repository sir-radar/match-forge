-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "All previous provider qualification predicates remain intact. An official result can qualify through the already-registered exact fixture crosswalk, validated snapshot and matching applied or in-flight official observation. Previous writer and readers retain the same storage and function interfaces."}
-- +goose Up
-- +goose StatementBegin
CREATE FUNCTION football.product_history_fixture_conflicts(
    fixture_key uuid, kickoff timestamptz, home_team uuid, away_team uuid
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM football.product_team_match_history existing
        WHERE existing.fixture_id <> fixture_key AND existing.kickoff_at = kickoff
          AND (existing.home_team_id IN (home_team, away_team)
               OR existing.away_team_id IN (home_team, away_team))
          AND NOT EXISTS (
              SELECT 1 FROM football.fixture_identity_resolutions resolution
              WHERE resolution.member_fixture_id = existing.fixture_id AND resolution.active
                AND resolution.resolution_status = 'DUPLICATE_RESOLVED'
                AND resolution.representative_fixture_id = fixture_key)
    )
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_product_history_fixture_identity() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF football.product_history_fixture_conflicts(
        NEW.fixture_id,NEW.kickoff_at,NEW.home_team_id,NEW.away_team_id
    ) THEN
        RAISE EXCEPTION 'unresolved canonical fixture identity conflict at team/timestamp';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.official_history_identity_verified(
    fixture_key uuid, snapshot_key uuid, kickoff timestamptz, home smallint, away smallint
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1
          FROM football.source_snapshots s
          JOIN football.providers p ON p.id=s.provider_id
          JOIN football.product_provider_fixture_observations o
            ON o.source_snapshot_id=s.id AND o.provider_code=p.code
          JOIN football.match_provider_mappings m
            ON (m.provider_id,m.provider_match_id,m.match_id)
             = (p.id,o.provider_match_id,o.canonical_fixture_id)
          JOIN football.product_provider_mapping_decisions d
            ON (d.provider_code,d.provider_match_id,d.candidate_fixture_id)
             = (p.code,m.provider_match_id,m.match_id)
           AND d.source_snapshot_id=m.source_snapshot_id
         WHERE s.id=snapshot_key AND s.status='validated' AND left(p.code,9)='official_'
           AND o.canonical_fixture_id=fixture_key AND o.kickoff_at=kickoff
           AND m.match_id IN (SELECT f.fixture_id FROM football.product_fixtures f
                              WHERE f.fixture_id=fixture_key AND f.kickoff_at=kickoff
                                AND f.status='FINISHED' AND f.result_score_basis='REGULATION_90'
                                AND (f.home_score,f.away_score)=(home,away))
           AND o.provider_status='OFFICIAL_FINAL' AND o.result_score_basis='REGULATION_90'
           AND (o.home_score,o.away_score)=(home,away)
           AND m.mapping_method='explicit_crosswalk' AND m.mapping_confidence=1
           AND m.valid_to IS NULL AND m.valid_from<=statement_timestamp()
           AND d.disposition='AUTO_ACCEPTED' AND d.evidence ? 'corroborating_mapping_id'
           AND (current_setting('matchforge.official_result_writer',true)='on'
                OR EXISTS (SELECT 1 FROM football.official_result_applications app
                           WHERE app.fixture_id=fixture_key AND app.source_snapshot_id=s.id
                             AND (app.home_score,app.away_score)=(home,away)))
    )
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
           AND (football.official_history_identity_verified(
                    h.fixture_id,h.source_snapshot_id,h.kickoff_at,h.home_goals,h.away_goals)
                OR (EXISTS (SELECT 1 FROM football.competition_provider_mappings m
                     WHERE m.competition_id = h.competition_id AND m.provider_id = s.provider_id
                       AND m.valid_to IS NULL AND m.mapping_confidence = 1
                       AND football.product_mapping_trusted('competition', m.id, m.competition_id))
                    AND COALESCE(hm.trusted, false)
                    AND COALESCE(am.trusted, false)))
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

-- +goose Down
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_product_history_fixture_identity() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM football.product_team_match_history existing
        WHERE existing.fixture_id <> NEW.fixture_id AND existing.kickoff_at = NEW.kickoff_at
          AND (existing.home_team_id IN (NEW.home_team_id, NEW.away_team_id)
               OR existing.away_team_id IN (NEW.home_team_id, NEW.away_team_id))
          AND NOT EXISTS (
              SELECT 1 FROM football.fixture_identity_resolutions resolution
              WHERE resolution.member_fixture_id = existing.fixture_id AND resolution.active
                AND resolution.resolution_status = 'DUPLICATE_RESOLVED'
                AND resolution.representative_fixture_id = NEW.fixture_id)
    ) THEN
        RAISE EXCEPTION 'unresolved canonical fixture identity conflict at team/timestamp';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

DROP FUNCTION football.product_history_fixture_conflicts(uuid,timestamptz,uuid,uuid);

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
DROP FUNCTION football.official_history_identity_verified(uuid,uuid,timestamptz,smallint,smallint);
