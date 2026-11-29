-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the read-only helper native_contradiction_explained_by and lets product_team_merge_decisions record ProductTeamContinuityMergeV1 merges beside ProductTeamMergeV1: the contract CHECK accepts both and the validation trigger requires evidence of the row's own contract with a passed gate and thresholds. The previous build writes only ProductTeamMergeV1 rows with V1 evidence, which still pass; no row changes."}
-- +goose Up

-- V3 R08_ID: APPROVE_PRODUCT_TEAM_CONTINUITY_MERGE_V1 (29 November 2026). One club
-- recorded under two IDs over consecutive periods shares no stored match, so its
-- merge carries continuity evidence instead of paired fixtures. Every other guard
-- (identity fence, ordering, no chains, append-only) is unchanged.
ALTER TABLE football.product_team_merge_decisions
    DROP CONSTRAINT product_team_merge_decisions_contract_check,
    ADD CONSTRAINT product_team_merge_decisions_contract_check
        CHECK (contract IN ('ProductTeamMergeV1', 'ProductTeamContinuityMergeV1'));

-- SCOPE_DUPLICATE_CAUSED_CONTRADICTIONS_V1: an open team-mapping contradiction is
-- explained by a candidate pair when every side whose provider team mapping
-- disagrees with the candidate fixture is exactly that pair, and at least one is.
-- +goose StatementBegin
CREATE FUNCTION football.native_contradiction_explained_by(
    native_provider text, native_id text, team_a uuid, team_b uuid
) RETURNS boolean LANGUAGE sql STABLE AS $$
    WITH contradiction AS (
        SELECT f.home_team_id, f.away_team_id, obs.provider_home_team_id,
               obs.provider_away_team_id, p.id AS provider_id
        FROM football.native_identity_states s
        JOIN football.product_provider_mapping_decisions d
          ON d.decision_id = s.open_contradiction_id
        JOIN football.product_fixtures f ON f.fixture_id = d.candidate_fixture_id
        JOIN football.providers p ON p.code = s.provider_code
        JOIN LATERAL (
            SELECT o.provider_home_team_id, o.provider_away_team_id
            FROM football.product_provider_fixture_observations o
            WHERE o.provider_code = s.provider_code AND o.provider_match_id = s.provider_match_id
            ORDER BY o.observed_at DESC LIMIT 1) obs ON true
        WHERE s.provider_code = native_provider AND s.provider_match_id = native_id
    ), sides AS (
        SELECT side.team, m.team_id AS mapped, m.effective_team_id AS effective
        FROM contradiction c
        CROSS JOIN LATERAL (VALUES (c.provider_home_team_id, c.home_team_id),
                                   (c.provider_away_team_id, c.away_team_id)) side(native, team)
        LEFT JOIN football.product_effective_team_mappings m
          ON m.provider_id = c.provider_id AND m.provider_team_id = side.native
         AND m.valid_to IS NULL
    ), classified AS (
        SELECT team IN (team_a, team_b)
                   AND (mapped IN (team_a, team_b) OR effective IN (team_a, team_b))
                   AND team IS DISTINCT FROM mapped AS pair_side,
               effective IS DISTINCT FROM team
                   AND football.product_team_merge_at(effective, statement_timestamp())
                       IS DISTINCT FROM football.product_team_merge_at(team, statement_timestamp())
                   AS disagrees
        FROM sides
    )
    SELECT coalesce(bool_or(pair_side), false)
           AND NOT coalesce(bool_or(disagrees AND NOT pair_side), false)
    FROM classified
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.validate_product_team_merge() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_absorbed football.product_team_merge_decisions;
    reversed football.product_team_merge_decisions;
BEGIN
    -- One writer at a time, so two merges cannot form a chain concurrently. A merge
    -- is an identity decision, so it takes the ordered exclusive identity fence that
    -- identity admissions and history qualification already share.
    PERFORM football.acquire_transaction_lock(20, 'product-identity-admission', false, true);
    IF NEW.decided_at > clock_timestamp() + interval '1 minute' THEN
        RAISE EXCEPTION 'team merge decision cannot be dated in the future';
    END IF;
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions d
               WHERE d.decided_at > NEW.decided_at
                 AND NEW.absorbed_team_id IN (d.absorbed_team_id, d.survivor_team_id)) THEN
        RAISE EXCEPTION 'team merge decision cannot precede a recorded decision for that team';
    END IF;
    current_absorbed := football.product_team_merge_current(NEW.absorbed_team_id, 'infinity');
    IF NEW.disposition = 'REVERSED' THEN
        SELECT * INTO reversed FROM football.product_team_merge_decisions
        WHERE decision_id = NEW.reverses_decision_id;
        IF reversed.disposition IS DISTINCT FROM 'MERGED'
           OR reversed.decision_id IS DISTINCT FROM current_absorbed.decision_id
           OR (reversed.survivor_team_id, reversed.absorbed_team_id)
              IS DISTINCT FROM (NEW.survivor_team_id, NEW.absorbed_team_id) THEN
            RAISE EXCEPTION 'reversal must name the merge in force for the same pair';
        END IF;
        RETURN NEW;
    END IF;
    IF current_absorbed.disposition = 'MERGED' THEN
        RAISE EXCEPTION 'absorbed team is already merged; reverse that merge first';
    END IF;
    IF (football.product_team_merge_current(NEW.survivor_team_id, 'infinity')).disposition = 'MERGED' THEN
        RAISE EXCEPTION 'survivor team is itself absorbed; merge into its survivor instead';
    END IF;
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions d
               WHERE d.survivor_team_id = NEW.absorbed_team_id AND d.disposition = 'MERGED'
                 AND (football.product_team_merge_current(d.absorbed_team_id, 'infinity')).decision_id
                     = d.decision_id) THEN
        RAISE EXCEPTION 'absorbed team is a survivor of another merge; chains are not allowed';
    END IF;
    IF NEW.evidence->>'contract' IS DISTINCT FROM NEW.contract
       OR jsonb_typeof(NEW.evidence->'gate') IS DISTINCT FROM 'object'
       OR (NEW.evidence->'gate'->>'passed') IS DISTINCT FROM 'true'
       OR jsonb_typeof(NEW.evidence->'thresholds') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'team merge requires evidence of its own contract with a passed gate and its thresholds';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- +goose Down
DROP FUNCTION football.native_contradiction_explained_by(text, text, uuid, uuid);
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions
               WHERE contract = 'ProductTeamContinuityMergeV1') THEN
        RAISE EXCEPTION 'continuity merge decisions are recorded; roll forward';
    END IF;
END $$;
-- +goose StatementEnd
ALTER TABLE football.product_team_merge_decisions
    DROP CONSTRAINT product_team_merge_decisions_contract_check,
    ADD CONSTRAINT product_team_merge_decisions_contract_check
        CHECK (contract = 'ProductTeamMergeV1');
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.validate_product_team_merge() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_absorbed football.product_team_merge_decisions;
    reversed football.product_team_merge_decisions;
BEGIN
    -- One writer at a time, so two merges cannot form a chain concurrently. A merge
    -- is an identity decision, so it takes the ordered exclusive identity fence that
    -- identity admissions and history qualification already share.
    PERFORM football.acquire_transaction_lock(20, 'product-identity-admission', false, true);
    IF NEW.decided_at > clock_timestamp() + interval '1 minute' THEN
        RAISE EXCEPTION 'team merge decision cannot be dated in the future';
    END IF;
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions d
               WHERE d.decided_at > NEW.decided_at
                 AND NEW.absorbed_team_id IN (d.absorbed_team_id, d.survivor_team_id)) THEN
        RAISE EXCEPTION 'team merge decision cannot precede a recorded decision for that team';
    END IF;
    current_absorbed := football.product_team_merge_current(NEW.absorbed_team_id, 'infinity');
    IF NEW.disposition = 'REVERSED' THEN
        SELECT * INTO reversed FROM football.product_team_merge_decisions
        WHERE decision_id = NEW.reverses_decision_id;
        IF reversed.disposition IS DISTINCT FROM 'MERGED'
           OR reversed.decision_id IS DISTINCT FROM current_absorbed.decision_id
           OR (reversed.survivor_team_id, reversed.absorbed_team_id)
              IS DISTINCT FROM (NEW.survivor_team_id, NEW.absorbed_team_id) THEN
            RAISE EXCEPTION 'reversal must name the merge in force for the same pair';
        END IF;
        RETURN NEW;
    END IF;
    IF current_absorbed.disposition = 'MERGED' THEN
        RAISE EXCEPTION 'absorbed team is already merged; reverse that merge first';
    END IF;
    IF (football.product_team_merge_current(NEW.survivor_team_id, 'infinity')).disposition = 'MERGED' THEN
        RAISE EXCEPTION 'survivor team is itself absorbed; merge into its survivor instead';
    END IF;
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions d
               WHERE d.survivor_team_id = NEW.absorbed_team_id AND d.disposition = 'MERGED'
                 AND (football.product_team_merge_current(d.absorbed_team_id, 'infinity')).decision_id
                     = d.decision_id) THEN
        RAISE EXCEPTION 'absorbed team is a survivor of another merge; chains are not allowed';
    END IF;
    IF NEW.evidence->>'contract' IS DISTINCT FROM 'ProductTeamMergeV1'
       OR jsonb_typeof(NEW.evidence->'gate') IS DISTINCT FROM 'object'
       OR (NEW.evidence->'gate'->>'passed') IS DISTINCT FROM 'true'
       OR jsonb_typeof(NEW.evidence->'thresholds') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'team merge requires ProductTeamMergeV1 evidence with a passed gate and its thresholds';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd
