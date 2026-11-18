-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Schema only: adds the append-only team merge decision table, its guards and a knowledge-time resolver; no reader uses them and no rows are written. Declared DATA_MUTATION because the trigger event keywords match the release SQL inspector."}
-- +goose Up
-- Canonical-team merge contract (ProductTeamMergeV1), proposed in
-- docs/operations/score-integrity-remediation-plans-2026-11-17.md section 1.
--
-- One real club can hold two canonical team IDs: a historical one (openfootball,
-- Football-Data.co.uk) and an operational one (API-Football, FotMob). A merge
-- decision records that `absorbed_team_id` is the same club as `survivor_team_id`
-- from `decided_at` on. Nothing is deleted or rewritten: team, fixture, history and
-- forecast rows keep the IDs they were written with, and a cutoff before the
-- decision still resolves the absorbed ID to itself. A merge is undone only by a
-- later REVERSED decision that names it.
--
-- This migration adds the contract only. No product reader resolves through it yet;
-- wiring readers, and every apply, need their own owner decisions.
CREATE TABLE football.product_team_merge_decisions (
    decision_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    contract text NOT NULL DEFAULT 'ProductTeamMergeV1' CHECK (contract = 'ProductTeamMergeV1'),
    disposition text NOT NULL CHECK (disposition IN ('MERGED', 'REVERSED')),
    survivor_team_id uuid NOT NULL REFERENCES football.teams (id),
    absorbed_team_id uuid NOT NULL REFERENCES football.teams (id),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    evidence_sha256 text NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),
    approval_reference text NOT NULL CHECK (btrim(approval_reference) <> ''),
    reverses_decision_id uuid REFERENCES football.product_team_merge_decisions (decision_id),
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (survivor_team_id <> absorbed_team_id),
    CHECK ((disposition = 'REVERSED') = (reverses_decision_id IS NOT NULL))
);
CREATE INDEX product_team_merge_absorbed_idx
    ON football.product_team_merge_decisions (absorbed_team_id, decided_at DESC, decision_id DESC);
CREATE INDEX product_team_merge_survivor_idx
    ON football.product_team_merge_decisions (survivor_team_id, decided_at DESC, decision_id DESC);
-- Re-applying the same evidence is a no-op for the caller, never a second row.
CREATE UNIQUE INDEX product_team_merge_retry_idx
    ON football.product_team_merge_decisions (absorbed_team_id, survivor_team_id, evidence_sha256)
    WHERE disposition = 'MERGED';
CREATE UNIQUE INDEX product_team_merge_reversal_idx
    ON football.product_team_merge_decisions (reverses_decision_id)
    WHERE reverses_decision_id IS NOT NULL;

-- +goose StatementBegin
-- The decision in force for an absorbed team at a knowledge time, if any.
CREATE FUNCTION football.product_team_merge_current(team_key uuid, knowledge_time timestamptz)
RETURNS football.product_team_merge_decisions LANGUAGE sql STABLE AS $$
    SELECT d.* FROM football.product_team_merge_decisions d
    WHERE d.absorbed_team_id = team_key AND d.decided_at <= knowledge_time
    ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1
$$;
-- +goose StatementEnd

-- +goose StatementBegin
-- The canonical team a team ID stands for at a knowledge time. Chains are refused at
-- insert, so one step resolves every merge.
CREATE FUNCTION football.product_team_merge_at(team_key uuid, knowledge_time timestamptz)
RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT COALESCE((
        SELECT d.survivor_team_id
        FROM football.product_team_merge_current(team_key, knowledge_time) d
        WHERE d.disposition = 'MERGED'), team_key)
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.validate_product_team_merge() RETURNS trigger LANGUAGE plpgsql AS $$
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

-- +goose StatementBegin
CREATE FUNCTION football.reject_product_team_merge_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'team merge decisions are append-only; record a reversal instead';
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER validate_product_team_merge BEFORE INSERT ON football.product_team_merge_decisions
    FOR EACH ROW EXECUTE FUNCTION football.validate_product_team_merge();
CREATE TRIGGER reject_product_team_merge_change BEFORE UPDATE OR DELETE
    ON football.product_team_merge_decisions
    FOR EACH ROW EXECUTE FUNCTION football.reject_product_team_merge_change();
CREATE TRIGGER reject_product_team_merge_truncate BEFORE TRUNCATE
    ON football.product_team_merge_decisions
    FOR EACH STATEMENT EXECUTE FUNCTION football.reject_product_team_merge_change();

-- +goose Down
-- Only while no decision has been recorded; recorded decisions need a forward repair.
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_team_merge_decisions) THEN
        RAISE EXCEPTION 'team merge decisions exist; they require a forward repair';
    END IF;
END $$;
-- +goose StatementEnd
-- Dependants first: the table's row type is the return type of
-- product_team_merge_current, so the table cannot go before it.
DROP TRIGGER validate_product_team_merge ON football.product_team_merge_decisions;
DROP TRIGGER reject_product_team_merge_change ON football.product_team_merge_decisions;
DROP TRIGGER reject_product_team_merge_truncate ON football.product_team_merge_decisions;
DROP FUNCTION football.validate_product_team_merge();
DROP FUNCTION football.reject_product_team_merge_change();
DROP FUNCTION football.product_team_merge_at(uuid, timestamptz);
DROP FUNCTION football.product_team_merge_current(uuid, timestamptz);
DROP TABLE football.product_team_merge_decisions;
