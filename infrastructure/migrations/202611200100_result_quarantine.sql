-- +goose Up
-- Keep a disputed final out of forecast-eligible history and settlement.
--
-- Measured on the operating database (2026-11-17, read-only): 20 FotMob fixtures
-- published a final that FotMob later revised. In eight FotMob-only fixtures the
-- first final was premature (for example 0-3, then 0-4, then 3-5) and fixture and
-- history kept it. Fixture 2d810f18 has FotMob 0-2 then 0-1 while API-Football
-- moved 0-1 then 0-2. None of these has an independent provider confirming either
-- value, so neither score is used until the providers agree.
--
-- A fixture is disputed when it is FINISHED at REGULATION_90 and some provider's
-- latest regulation-time final differs from the fixture's score. Detection runs
-- on every finished observation and every fixture result change, so it covers all
-- providers and competitions. An automatic quarantine is released only once every
-- provider's latest final equals the fixture score; an operator hold is released
-- only by an operator. Rows are never deleted, and history decisions stay
-- append-only, so earlier knowledge cutoffs keep the value they saw.

CREATE TABLE football.product_result_quarantines (
    quarantine_id uuid PRIMARY KEY DEFAULT uuidv7(),
    fixture_id uuid NOT NULL REFERENCES football.matches(id),
    reason text NOT NULL CHECK (reason IN ('PROVIDER_FINAL_DISAGREEMENT', 'OPERATOR_HOLD')),
    evidence jsonb NOT NULL,
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    released_at timestamptz,
    release_reason text,
    CHECK ((released_at IS NULL) = (release_reason IS NULL)),
    CHECK (release_reason IS NULL OR release_reason <> '')
);
CREATE UNIQUE INDEX product_result_quarantines_active_idx
    ON football.product_result_quarantines (fixture_id, reason) WHERE released_at IS NULL;
CREATE INDEX product_result_quarantines_fixture_idx
    ON football.product_result_quarantines (fixture_id, opened_at DESC);
CREATE TRIGGER product_result_quarantine_publication
    BEFORE INSERT OR UPDATE OR DELETE ON football.product_result_quarantines
    FOR EACH STATEMENT EXECUTE FUNCTION football.check_worker_publication();

-- +goose StatementBegin
CREATE FUNCTION football.forbid_result_quarantine_rewrite() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.released_at IS NOT NULL
       OR (OLD.quarantine_id, OLD.fixture_id, OLD.reason, OLD.evidence, OLD.opened_at)
          IS DISTINCT FROM (NEW.quarantine_id, NEW.fixture_id, NEW.reason, NEW.evidence, NEW.opened_at) THEN
        RAISE EXCEPTION 'result quarantines are append-only; only an open row may be released'
            USING ERRCODE = '55000';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER product_result_quarantine_append_only
    BEFORE UPDATE OR DELETE ON football.product_result_quarantines
    FOR EACH ROW EXECUTE FUNCTION football.forbid_result_quarantine_rewrite();

-- Latest regulation-time final per provider that disagrees with the finished fixture.
CREATE VIEW football.product_result_disputes AS
SELECT fixture.fixture_id, fixture.home_score, fixture.away_score,
       jsonb_agg(jsonb_build_object(
           'provider', latest.provider_code, 'provider_match_id', latest.provider_match_id,
           'home', latest.home_score, 'away', latest.away_score,
           'snapshot_id', latest.source_snapshot_id, 'observed_at', latest.observed_at)
           ORDER BY latest.provider_code) AS disagreeing_finals
FROM football.product_fixtures fixture
JOIN LATERAL (
    SELECT DISTINCT ON (o.provider_code) o.provider_code, o.provider_match_id,
           o.home_score, o.away_score, o.source_snapshot_id, o.observed_at
    FROM football.product_provider_fixture_observations o
    WHERE o.canonical_fixture_id = fixture.fixture_id
      AND o.canonical_status = 'FINISHED' AND o.result_score_basis = 'REGULATION_90'
    ORDER BY o.provider_code, o.last_fetched_at DESC, o.observed_at DESC, o.observation_id DESC
) latest ON (latest.home_score, latest.away_score)
            IS DISTINCT FROM (fixture.home_score, fixture.away_score)
WHERE fixture.status = 'FINISHED' AND fixture.result_score_basis = 'REGULATION_90'
GROUP BY fixture.fixture_id, fixture.home_score, fixture.away_score;

-- Open or release the automatic quarantine for one fixture. Returns QUARANTINED,
-- RELEASED or UNCHANGED.
-- +goose StatementBegin
CREATE FUNCTION football.refresh_result_quarantine(fixture_key uuid) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE dispute record; open_id uuid;
BEGIN
    SELECT * INTO dispute FROM football.product_result_disputes WHERE fixture_id = fixture_key;
    SELECT quarantine_id INTO open_id FROM football.product_result_quarantines
     WHERE fixture_id = fixture_key AND reason = 'PROVIDER_FINAL_DISAGREEMENT' AND released_at IS NULL;
    IF dispute.fixture_id IS NOT NULL AND open_id IS NULL THEN
        INSERT INTO football.product_result_quarantines (fixture_id, reason, evidence)
        VALUES (fixture_key, 'PROVIDER_FINAL_DISAGREEMENT', jsonb_build_object(
            'fixture_score', jsonb_build_array(dispute.home_score, dispute.away_score),
            'disagreeing_finals', dispute.disagreeing_finals))
        ON CONFLICT (fixture_id, reason) WHERE released_at IS NULL DO NOTHING;
        RETURN CASE WHEN FOUND THEN 'QUARANTINED' ELSE 'UNCHANGED' END;
    ELSIF dispute.fixture_id IS NULL AND open_id IS NOT NULL THEN
        UPDATE football.product_result_quarantines
           SET released_at = clock_timestamp(), release_reason = 'PROVIDERS_AGREE'
         WHERE quarantine_id = open_id AND released_at IS NULL;
        RETURN CASE WHEN FOUND THEN 'RELEASED' ELSE 'UNCHANGED' END;
    END IF;
    RETURN 'UNCHANGED';
END;
$$;
-- +goose StatementEnd

-- Re-decide history for the fixture whenever its quarantine opens or closes.
-- The decision insert also re-queues dependent settlement work.
-- +goose StatementBegin
CREATE FUNCTION football.record_result_quarantine_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM football.product_team_match_history WHERE fixture_id = NEW.fixture_id) THEN
        PERFORM football.acquire_transaction_lock(20, 'product-identity-admission');
        PERFORM football.record_product_history_decision(NEW.fixture_id);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER record_result_quarantine_change
    AFTER INSERT OR UPDATE ON football.product_result_quarantines
    FOR EACH ROW EXECUTE FUNCTION football.record_result_quarantine_change();

-- +goose StatementBegin
CREATE FUNCTION football.detect_result_dispute() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME = 'product_provider_fixture_observations' THEN
        PERFORM football.refresh_result_quarantine(NEW.canonical_fixture_id);
    ELSE
        PERFORM football.refresh_result_quarantine(NEW.fixture_id);
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER detect_result_dispute_observation
    AFTER INSERT ON football.product_provider_fixture_observations
    FOR EACH ROW WHEN (NEW.canonical_fixture_id IS NOT NULL AND NEW.canonical_status = 'FINISHED'
                       AND NEW.result_score_basis = 'REGULATION_90')
    EXECUTE FUNCTION football.detect_result_dispute();
CREATE TRIGGER detect_result_dispute_fixture
    AFTER UPDATE OF status, home_score, away_score, result_score_basis ON football.product_fixtures
    FOR EACH ROW WHEN ((OLD.status, OLD.home_score, OLD.away_score, OLD.result_score_basis)
                       IS DISTINCT FROM (NEW.status, NEW.home_score, NEW.away_score, NEW.result_score_basis))
    EXECUTE FUNCTION football.detect_result_dispute();

-- An open quarantine makes the fixture's history decision ineligible.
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

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_result_quarantines) THEN
        RAISE EXCEPTION 'result quarantines are retained evidence; roll forward';
    END IF;
END $$;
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
           AND COALESCE(am.trusted, false) AS eligible,
           CASE WHEN f.status IN ('AWARDED', 'ABANDONED', 'CANCELLED')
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
DROP TRIGGER detect_result_dispute_fixture ON football.product_fixtures;
DROP TRIGGER detect_result_dispute_observation ON football.product_provider_fixture_observations;
DROP FUNCTION football.detect_result_dispute();
DROP TABLE football.product_result_quarantines;
DROP FUNCTION football.record_result_quarantine_change();
DROP FUNCTION football.refresh_result_quarantine(uuid);
DROP VIEW football.product_result_disputes;
DROP FUNCTION football.forbid_result_quarantine_rewrite();
