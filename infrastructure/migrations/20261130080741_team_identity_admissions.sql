-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds football.team_identity_admissions, the admission ledger of every canonical team (V3 R08_ID prevention). Only the new table is written: every existing product team is recorded CONFIRMED in one set-based insert, and teams absorbed by a merge in force are marked CROSSWALKED; no existing row changes. From then on an owner-defined trigger records every newly inserted product team PROVISIONAL, whichever writer inserts it, and a trigger on product_team_merge_decisions marks an absorbed team CROSSWALKED (and restores it on reversal). The previous build never reads or decides admissions; its inserts are only recorded."}
-- +goose Up

-- V3 R08_ID prevention (AUTHORIZE_PROVISIONAL_TEAM_ADMISSION_V1, 30 November 2026).
-- Each provider minted its own canonical team for a native team ID it had not seen,
-- and nothing checked whether the club already existed. A team is now admitted
-- PROVISIONAL. The team admission resolver either crosswalks it to the existing
-- canonical team its schedule aligns with (schedule_corroborated_crosswalk_v1,
-- applied as a gated, reversible team merge) or, when its fixtures align with no
-- canonical team, CONFIRMS it as a new club. The trigger covers every ingestion
-- pathway, present and future, because every writer inserts football.product_teams.
CREATE TABLE football.team_identity_admissions (
    team_id uuid PRIMARY KEY REFERENCES football.teams (id),
    state text NOT NULL CHECK (state IN ('PROVISIONAL', 'CONFIRMED', 'CROSSWALKED')),
    -- The inserting runtime (application_name, which every runtime sets to its service).
    pathway text NOT NULL CHECK (pathway <> ''),
    admitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    decided_at timestamptz,
    rule text CHECK (rule <> ''),
    target_team_id uuid REFERENCES football.teams (id),
    -- Validated by the guard trigger, not a foreign key, so the merge table keeps
    -- its own append-only TRUNCATE guard.
    merge_decision_id uuid,
    -- The state a crosswalk replaced, restored when its merge is reversed.
    prior_state text CHECK (prior_state IN ('PROVISIONAL', 'CONFIRMED')),
    reason text,
    evidence jsonb,
    evidence_sha256 football.sha256_hex,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((state = 'PROVISIONAL') = (decided_at IS NULL)),
    CHECK ((state = 'CROSSWALKED') = (target_team_id IS NOT NULL)),
    CHECK ((state = 'CROSSWALKED') = (merge_decision_id IS NOT NULL)),
    CHECK ((state = 'CROSSWALKED') = (prior_state IS NOT NULL)),
    CHECK (target_team_id IS DISTINCT FROM team_id),
    CHECK (state = 'PROVISIONAL'
           OR (rule IS NOT NULL AND evidence IS NOT NULL AND evidence_sha256 IS NOT NULL))
);

CREATE INDEX team_identity_admissions_due
    ON football.team_identity_admissions (next_attempt_at, team_id)
    WHERE state = 'PROVISIONAL';

-- Every team that exists today is canonical as before; duplicates among them are
-- settled by the standing team identity reconciliation, not by admission.
INSERT INTO football.team_identity_admissions (
    team_id, state, pathway, admitted_at, decided_at, rule, reason, evidence, evidence_sha256
)
SELECT t.team_id, 'CONFIRMED', 'pre-admission-ledger', t.updated_at, clock_timestamp(),
       'PRE_ADMISSION_LEDGER_V1', 'Existed before the admission ledger.',
       '{"rule": "PRE_ADMISSION_LEDGER_V1"}'::jsonb,
       encode(sha256(convert_to('{"rule": "PRE_ADMISSION_LEDGER_V1"}', 'UTF8')), 'hex')
FROM football.product_teams t;

-- Ledger rows are never deleted, and a decided admission changes only through the
-- transitions below: PROVISIONAL -> CONFIRMED | CROSSWALKED, CONFIRMED -> CROSSWALKED
-- (a merge absorbed it) and CROSSWALKED -> its prior state (that merge was reversed).
-- +goose StatementBegin
CREATE FUNCTION football.guard_team_identity_admission() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, football AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'team identity admissions are append-only';
    END IF;
    IF NEW.team_id IS DISTINCT FROM OLD.team_id
       OR NEW.admitted_at IS DISTINCT FROM OLD.admitted_at
       OR NEW.pathway IS DISTINCT FROM OLD.pathway THEN
        RAISE EXCEPTION 'team identity admission identity is immutable';
    END IF;
    IF OLD.state = NEW.state THEN
        IF OLD.state <> 'PROVISIONAL'
           AND (NEW.rule, NEW.evidence_sha256, NEW.target_team_id, NEW.merge_decision_id)
               IS DISTINCT FROM
               (OLD.rule, OLD.evidence_sha256, OLD.target_team_id, OLD.merge_decision_id) THEN
            RAISE EXCEPTION 'a decided team identity admission is immutable';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT ((OLD.state = 'PROVISIONAL' AND NEW.state IN ('CONFIRMED', 'CROSSWALKED'))
            OR (OLD.state = 'CONFIRMED' AND NEW.state = 'CROSSWALKED')
            OR (OLD.state = 'CROSSWALKED' AND NEW.state = OLD.prior_state)) THEN
        RAISE EXCEPTION 'team identity admission cannot move from % to %', OLD.state, NEW.state;
    END IF;
    IF NEW.state = 'CROSSWALKED' AND NOT EXISTS (
        SELECT 1 FROM football.product_team_merge_decisions d
        WHERE d.decision_id = NEW.merge_decision_id AND d.disposition = 'MERGED'
          AND d.absorbed_team_id = NEW.team_id AND d.survivor_team_id = NEW.target_team_id) THEN
        RAISE EXCEPTION 'a crosswalked admission names the merge that absorbed the team';
    END IF;
    RETURN NEW;
END;
$$;

-- Records each inserted product team PROVISIONAL. Owner-defined because runtimes
-- hold no write grant on the ledger.
CREATE FUNCTION football.admit_product_teams() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.team_identity_admissions (team_id, state, pathway)
    SELECT n.team_id, 'PROVISIONAL',
           coalesce(nullif(current_setting('application_name', true), ''), 'UNDECLARED')
    FROM admitted n
    ON CONFLICT (team_id) DO NOTHING;
    RETURN NULL;
END;
$$;

-- A merge absorbs a team: its admission becomes a crosswalk to the survivor. A
-- reversal of the merge in force restores the state the crosswalk replaced.
CREATE FUNCTION football.follow_team_merge_admission() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    IF NEW.disposition = 'MERGED' THEN
        UPDATE football.team_identity_admissions a
        SET prior_state = a.state, state = 'CROSSWALKED', decided_at = NEW.decided_at,
            target_team_id = NEW.survivor_team_id, merge_decision_id = NEW.decision_id,
            rule = NEW.contract, reason = 'Absorbed by a team merge.',
            evidence = jsonb_build_object('merge_decision_id', NEW.decision_id,
                                          'contract', NEW.contract,
                                          'evidence_sha256', NEW.evidence_sha256),
            evidence_sha256 = NEW.evidence_sha256
        WHERE a.team_id = NEW.absorbed_team_id AND a.state IN ('PROVISIONAL', 'CONFIRMED');
    ELSE
        UPDATE football.team_identity_admissions a
        SET state = a.prior_state,
            decided_at = CASE WHEN a.prior_state = 'PROVISIONAL' THEN NULL ELSE NEW.decided_at END,
            rule = CASE WHEN a.prior_state = 'PROVISIONAL' THEN NULL ELSE 'MERGE_REVERSED' END,
            evidence = CASE WHEN a.prior_state = 'PROVISIONAL' THEN NULL
                            ELSE jsonb_build_object('reversed_decision_id', NEW.reverses_decision_id) END,
            evidence_sha256 = CASE WHEN a.prior_state = 'PROVISIONAL' THEN NULL
                                   ELSE NEW.evidence_sha256 END,
            reason = 'The merge that absorbed it was reversed.',
            target_team_id = NULL, merge_decision_id = NULL, prior_state = NULL,
            next_attempt_at = clock_timestamp()
        WHERE a.team_id = NEW.absorbed_team_id AND a.state = 'CROSSWALKED'
          AND a.merge_decision_id = NEW.reverses_decision_id;
    END IF;
    RETURN NULL;
END;
$$;

-- The resolver's two writes. A decision names its rule and evidence; a deferral
-- keeps the team PROVISIONAL with its reason and the next attempt.
CREATE FUNCTION football.confirm_team_admission(
    team uuid, decision_rule text, decision_reason text, decision_evidence jsonb,
    decision_sha256 text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    PERFORM football.acquire_transaction_lock(20, 'product-identity-admission', false, true);
    UPDATE football.team_identity_admissions
    SET state = 'CONFIRMED', decided_at = clock_timestamp(), rule = decision_rule,
        reason = decision_reason, evidence = decision_evidence,
        evidence_sha256 = decision_sha256, attempts = attempts + 1
    WHERE team_id = team AND state = 'PROVISIONAL';
    RETURN FOUND;
END;
$$;

CREATE FUNCTION football.defer_team_admission(
    team uuid, defer_reason text, defer_evidence jsonb, retry_after interval
) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    UPDATE football.team_identity_admissions
    SET reason = defer_reason, evidence = defer_evidence, attempts = attempts + 1,
        next_attempt_at = clock_timestamp() + greatest(retry_after, interval '5 minutes')
    WHERE team_id = team AND state = 'PROVISIONAL'
    RETURNING true
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.admit_product_teams() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.follow_team_merge_admission() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.confirm_team_admission(uuid, text, text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION football.defer_team_admission(uuid, text, jsonb, interval) FROM PUBLIC;

CREATE TRIGGER guard_team_identity_admission
    BEFORE UPDATE OR DELETE ON football.team_identity_admissions
    FOR EACH ROW EXECUTE FUNCTION football.guard_team_identity_admission();

CREATE TRIGGER guard_team_identity_admission_truncate
    BEFORE TRUNCATE ON football.team_identity_admissions
    FOR EACH STATEMENT EXECUTE FUNCTION football.guard_team_identity_admission();

CREATE TRIGGER admit_product_teams
    AFTER INSERT ON football.product_teams
    REFERENCING NEW TABLE AS admitted
    FOR EACH STATEMENT EXECUTE FUNCTION football.admit_product_teams();

CREATE TRIGGER follow_team_merge_admission
    AFTER INSERT ON football.product_team_merge_decisions
    FOR EACH ROW EXECUTE FUNCTION football.follow_team_merge_admission();

-- Merges already in force: their absorbed teams are crosswalks, not canonical teams.
UPDATE football.team_identity_admissions a
SET prior_state = 'CONFIRMED', state = 'CROSSWALKED', decided_at = d.decided_at,
    target_team_id = d.survivor_team_id, merge_decision_id = d.decision_id, rule = d.contract,
    reason = 'Absorbed by a team merge before the admission ledger.',
    evidence = jsonb_build_object('merge_decision_id', d.decision_id, 'contract', d.contract,
                                  'evidence_sha256', d.evidence_sha256),
    evidence_sha256 = d.evidence_sha256
FROM football.product_team_merge_decisions d
WHERE d.absorbed_team_id = a.team_id AND d.disposition = 'MERGED'
  AND (football.product_team_merge_current(d.absorbed_team_id, 'infinity')).decision_id
      = d.decision_id;

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.team_identity_admissions
               WHERE pathway <> 'pre-admission-ledger' OR rule NOT IN
                     ('PRE_ADMISSION_LEDGER_V1', 'ProductTeamMergeV1', 'ProductTeamContinuityMergeV1')) THEN
        RAISE EXCEPTION 'team admissions were decided after the ledger; roll forward';
    END IF;
END $$;
-- +goose StatementEnd
DROP TRIGGER follow_team_merge_admission ON football.product_team_merge_decisions;
DROP TRIGGER admit_product_teams ON football.product_teams;
DROP TRIGGER guard_team_identity_admission_truncate ON football.team_identity_admissions;
DROP TRIGGER guard_team_identity_admission ON football.team_identity_admissions;
DROP FUNCTION football.defer_team_admission(uuid, text, jsonb, interval);
DROP FUNCTION football.confirm_team_admission(uuid, text, text, jsonb, text);
DROP FUNCTION football.follow_team_merge_admission();
DROP FUNCTION football.admit_product_teams();
DROP FUNCTION football.guard_team_identity_admission();
DROP TABLE football.team_identity_admissions;
