-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds the effective native identity state and reconciliation outcome tables, a trigger that maintains the state from each new mapping decision, and a backfill of one state row per native (about 156,000 rows, 18 s read-only on the operating database). Mapping decisions stay append-only and unchanged; the previous build's decision inserts succeed and only also maintain the new row."}
-- +goose Up

-- V3 R08_ID: a native's effective identity state, separate from its immutable
-- mapping decisions. Readers used "the latest decision", so a later admission
-- review could hide an open contradiction. The effective state applies an
-- explicit precedence instead:
--   * an acceptance (AUTO_ACCEPTED, MANUAL_ACCEPTED) closes earlier contradictions;
--   * a contradiction stays effective until a later acceptance or a reconciliation
--     outcome closes it; a later REVIEW_REQUIRED never hides it;
--   * otherwise the latest decision is effective.
-- The state is recomputed from history, so insertion order and replays agree.

CREATE TABLE football.identity_reconciliation_outcomes (
    outcome_id uuid PRIMARY KEY DEFAULT uuidv7(),
    semantic_sha256 football.sha256_hex NOT NULL UNIQUE,
    provider_code text NOT NULL CHECK (provider_code <> ''),
    provider_match_id text NOT NULL CHECK (provider_match_id <> ''),
    contradiction_decision_id uuid NOT NULL
        REFERENCES football.product_provider_mapping_decisions (decision_id),
    outcome text NOT NULL CHECK (outcome IN ('CLOSED', 'REOPENED')),
    rule text NOT NULL CHECK (rule <> ''),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX identity_reconciliation_outcomes_case_idx
    ON football.identity_reconciliation_outcomes (contradiction_decision_id, created_at DESC, outcome_id DESC);

CREATE TRIGGER identity_reconciliation_outcomes_append_only
    BEFORE UPDATE OR DELETE ON football.identity_reconciliation_outcomes
    FOR EACH ROW EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

CREATE TABLE football.native_identity_states (
    provider_code text NOT NULL,
    provider_match_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('ACCEPTED', 'REVIEW_REQUIRED', 'CONTRADICTED', 'RECONCILED')),
    effective_decision_id uuid NOT NULL
        REFERENCES football.product_provider_mapping_decisions (decision_id),
    latest_decision_id uuid NOT NULL
        REFERENCES football.product_provider_mapping_decisions (decision_id),
    open_contradiction_id uuid
        REFERENCES football.product_provider_mapping_decisions (decision_id),
    reason text NOT NULL,
    candidate_fixture_id uuid,
    observed_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (provider_code, provider_match_id),
    CHECK ((state = 'CONTRADICTED') = (open_contradiction_id IS NOT NULL))
);

CREATE INDEX native_identity_states_state_idx
    ON football.native_identity_states (state, provider_code, observed_at DESC);

-- +goose StatementBegin
CREATE FUNCTION football.native_identity_state_of(native_provider text, native_id text)
RETURNS TABLE (
    state text, effective_decision_id uuid, latest_decision_id uuid,
    open_contradiction_id uuid, reason text, candidate_fixture_id uuid, observed_at timestamptz
) LANGUAGE plpgsql STABLE AS $$
DECLARE latest record; contradiction record; acceptance record; outcome text;
BEGIN
    -- Each lookup is an ordered probe of product_provider_mapping_latest_idx.
    SELECT d.decision_id, d.disposition, d.reason, d.candidate_fixture_id, d.observed_at
      INTO latest FROM football.product_provider_mapping_decisions d
     WHERE d.provider_code = native_provider AND d.provider_match_id = native_id
     ORDER BY d.observed_at DESC, d.decision_id DESC LIMIT 1;
    IF latest.decision_id IS NULL THEN
        RETURN;
    END IF;
    SELECT d.decision_id, d.reason, d.candidate_fixture_id, d.observed_at
      INTO contradiction FROM football.product_provider_mapping_decisions d
     WHERE d.provider_code = native_provider AND d.provider_match_id = native_id
       AND d.disposition = 'CONTRADICTORY'
     ORDER BY d.observed_at DESC, d.decision_id DESC LIMIT 1;
    IF contradiction.decision_id IS NOT NULL THEN
        SELECT d.decision_id, d.observed_at INTO acceptance
          FROM football.product_provider_mapping_decisions d
         WHERE d.provider_code = native_provider AND d.provider_match_id = native_id
           AND d.disposition IN ('AUTO_ACCEPTED', 'MANUAL_ACCEPTED')
         ORDER BY d.observed_at DESC, d.decision_id DESC LIMIT 1;
        SELECT o.outcome INTO outcome FROM football.identity_reconciliation_outcomes o
         WHERE o.contradiction_decision_id = contradiction.decision_id
         ORDER BY o.created_at DESC, o.outcome_id DESC LIMIT 1;
        IF (acceptance.decision_id IS NULL
            OR (acceptance.observed_at, acceptance.decision_id)
               < (contradiction.observed_at, contradiction.decision_id))
           AND coalesce(outcome, 'REOPENED') = 'REOPENED' THEN
            RETURN QUERY SELECT 'CONTRADICTED'::text, contradiction.decision_id,
                latest.decision_id, contradiction.decision_id, contradiction.reason,
                contradiction.candidate_fixture_id, contradiction.observed_at;
            RETURN;
        END IF;
    END IF;
    RETURN QUERY SELECT
        CASE WHEN latest.disposition IN ('AUTO_ACCEPTED', 'MANUAL_ACCEPTED') THEN 'ACCEPTED'
             WHEN latest.disposition = 'CONTRADICTORY' THEN 'RECONCILED'
             ELSE 'REVIEW_REQUIRED' END,
        latest.decision_id, latest.decision_id, NULL::uuid, latest.reason,
        latest.candidate_fixture_id, latest.observed_at;
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.refresh_native_identity_state(native_provider text, native_id text)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE computed record;
BEGIN
    -- The state row lock serializes concurrent refreshes of one native; the
    -- recomputation after it reads every decision committed before the lock.
    PERFORM 1 FROM football.native_identity_states
     WHERE provider_code = native_provider AND provider_match_id = native_id FOR UPDATE;
    IF NOT FOUND THEN
        SELECT * INTO computed FROM football.native_identity_state_of(native_provider, native_id);
        IF computed.state IS NULL THEN
            RETURN;
        END IF;
        INSERT INTO football.native_identity_states (
            provider_code, provider_match_id, state, effective_decision_id, latest_decision_id,
            open_contradiction_id, reason, candidate_fixture_id, observed_at)
        VALUES (native_provider, native_id, computed.state, computed.effective_decision_id,
                computed.latest_decision_id, computed.open_contradiction_id, computed.reason,
                computed.candidate_fixture_id, computed.observed_at)
        ON CONFLICT (provider_code, provider_match_id) DO NOTHING;
        PERFORM 1 FROM football.native_identity_states
         WHERE provider_code = native_provider AND provider_match_id = native_id FOR UPDATE;
    END IF;
    SELECT * INTO computed FROM football.native_identity_state_of(native_provider, native_id);
    UPDATE football.native_identity_states s
       SET state = computed.state, effective_decision_id = computed.effective_decision_id,
           latest_decision_id = computed.latest_decision_id,
           open_contradiction_id = computed.open_contradiction_id, reason = computed.reason,
           candidate_fixture_id = computed.candidate_fixture_id,
           observed_at = computed.observed_at, updated_at = clock_timestamp()
     WHERE s.provider_code = native_provider AND s.provider_match_id = native_id
       AND (s.state, s.effective_decision_id, s.latest_decision_id, s.open_contradiction_id)
           IS DISTINCT FROM (computed.state, computed.effective_decision_id,
                             computed.latest_decision_id, computed.open_contradiction_id);
END;
$$;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE FUNCTION football.refresh_native_identity_state_trigger() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM football.refresh_native_identity_state(NEW.provider_code, NEW.provider_match_id);
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER refresh_native_identity_state_on_decision
    AFTER INSERT ON football.product_provider_mapping_decisions
    FOR EACH ROW EXECUTE FUNCTION football.refresh_native_identity_state_trigger();

CREATE TRIGGER refresh_native_identity_state_on_outcome
    AFTER INSERT ON football.identity_reconciliation_outcomes
    FOR EACH ROW EXECUTE FUNCTION football.refresh_native_identity_state_trigger();

-- Backfill after the triggers exist: CREATE TRIGGER holds a lock that blocks
-- concurrent decision inserts until this transaction commits, so no decision
-- written during the migration is missed.
WITH latest AS (
    SELECT DISTINCT ON (provider_code, provider_match_id)
           provider_code, provider_match_id, decision_id, disposition, reason,
           candidate_fixture_id, observed_at
    FROM football.product_provider_mapping_decisions
    ORDER BY provider_code, provider_match_id, observed_at DESC, decision_id DESC
), contradiction AS (
    SELECT DISTINCT ON (provider_code, provider_match_id)
           provider_code, provider_match_id, decision_id, reason, candidate_fixture_id, observed_at
    FROM football.product_provider_mapping_decisions WHERE disposition = 'CONTRADICTORY'
    ORDER BY provider_code, provider_match_id, observed_at DESC, decision_id DESC
), acceptance AS (
    SELECT DISTINCT ON (provider_code, provider_match_id)
           provider_code, provider_match_id, decision_id, observed_at
    FROM football.product_provider_mapping_decisions
    WHERE disposition IN ('AUTO_ACCEPTED', 'MANUAL_ACCEPTED')
    ORDER BY provider_code, provider_match_id, observed_at DESC, decision_id DESC
), computed AS (
    SELECT l.*, c.decision_id AS contradiction_id, c.reason AS contradiction_reason,
           c.candidate_fixture_id AS contradiction_candidate, c.observed_at AS contradiction_at,
           c.decision_id IS NOT NULL AND (a.decision_id IS NULL
               OR (c.observed_at, c.decision_id) > (a.observed_at, a.decision_id)) AS open
    FROM latest l
    LEFT JOIN contradiction c USING (provider_code, provider_match_id)
    LEFT JOIN acceptance a USING (provider_code, provider_match_id)
)
INSERT INTO football.native_identity_states (
    provider_code, provider_match_id, state, effective_decision_id, latest_decision_id,
    open_contradiction_id, reason, candidate_fixture_id, observed_at)
SELECT provider_code, provider_match_id,
       CASE WHEN open THEN 'CONTRADICTED'
            WHEN disposition IN ('AUTO_ACCEPTED', 'MANUAL_ACCEPTED') THEN 'ACCEPTED'
            WHEN disposition = 'CONTRADICTORY' THEN 'RECONCILED'
            ELSE 'REVIEW_REQUIRED' END,
       CASE WHEN open THEN contradiction_id ELSE decision_id END,
       decision_id,
       CASE WHEN open THEN contradiction_id END,
       CASE WHEN open THEN contradiction_reason ELSE reason END,
       CASE WHEN open THEN contradiction_candidate ELSE candidate_fixture_id END,
       CASE WHEN open THEN contradiction_at ELSE observed_at END
FROM computed
ON CONFLICT (provider_code, provider_match_id) DO NOTHING;

-- +goose Down
DROP TRIGGER refresh_native_identity_state_on_outcome ON football.identity_reconciliation_outcomes;
DROP TRIGGER refresh_native_identity_state_on_decision ON football.product_provider_mapping_decisions;
DROP FUNCTION football.refresh_native_identity_state_trigger();
DROP FUNCTION football.refresh_native_identity_state(text, text);
DROP FUNCTION football.native_identity_state_of(text, text);
DROP TABLE football.native_identity_states;
DROP TABLE football.identity_reconciliation_outcomes;
