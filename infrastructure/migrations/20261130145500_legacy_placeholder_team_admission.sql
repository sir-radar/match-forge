-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds football.reopen_legacy_team_admission, the owner-defined routine that returns a provider-minted placeholder team recorded CONFIRMED before the admission ledger to PROVISIONAL, so the existing team admission and team identity reconciliation settle it by schedule corroboration (V3 R08_ID, REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1). The guard admits that one transition only inside the routine. The migration changes no row; the previous build never calls the routine."}
-- +goose Up

-- V3 R08_ID (REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1, 30 November 2026). FotMob and
-- PitchAPI minted a provider-scoped canonical team for each native team they had not
-- seen. The admission ledger recorded every team existing on 30 November CONFIRMED,
-- so about 1,960 such placeholders, which carry about 24,000 provider fixtures,
-- never reached schedule corroboration. The routine reopens one placeholder at a
-- time; the caller proves the team ID is the provider-scoped identity of the native
-- (a UUIDv5 the database cannot compute) and the routine refuses any team another
-- provider or a trusted mapping vouches for.
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.guard_team_identity_admission() RETURNS trigger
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
            OR (OLD.state = 'CROSSWALKED' AND NEW.state = OLD.prior_state)
            OR (OLD.state = 'CONFIRMED' AND NEW.state = 'PROVISIONAL'
                AND OLD.rule = 'PRE_ADMISSION_LEDGER_V1'
                AND coalesce(current_setting('matchforge.reopen_legacy_team_admission', true), '')
                    = 'on')) THEN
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

CREATE FUNCTION football.reopen_legacy_team_admission(
    team uuid, provider text, native text, reopen_evidence jsonb
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    PERFORM football.acquire_transaction_lock(20, 'product-identity-admission', false, true);
    -- Exactly one native of exactly one provider names the team, by the provider's
    -- own minting method, and nothing trusted vouches for it.
    IF NOT EXISTS (
        SELECT 1 FROM football.team_provider_mappings m
        JOIN football.providers p ON p.id = m.provider_id
        WHERE m.team_id = team AND p.code = provider AND m.provider_team_id = native
          AND m.valid_to IS NULL AND m.mapping_method = 'deterministic')
       OR EXISTS (
        SELECT 1 FROM football.team_provider_mappings m
        JOIN football.providers p ON p.id = m.provider_id
        WHERE m.team_id = team AND m.valid_to IS NULL
          AND (p.code <> provider OR m.provider_team_id <> native
               OR football.product_mapping_trusted('team', m.id, m.team_id))) THEN
        RETURN false;
    END IF;
    PERFORM set_config('matchforge.reopen_legacy_team_admission', 'on', true);
    UPDATE football.team_identity_admissions
    SET state = 'PROVISIONAL', decided_at = NULL, rule = NULL, evidence_sha256 = NULL,
        reason = 'LEGACY_PLACEHOLDER_REOPENED',
        evidence = jsonb_build_object(
            'decision', 'REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1', 'provider', provider,
            'provider_team_id', native, 'reopened_from', jsonb_build_object(
                'state', state, 'rule', rule, 'decided_at', decided_at,
                'evidence_sha256', evidence_sha256)) || reopen_evidence,
        next_attempt_at = clock_timestamp()
    WHERE team_id = team AND state = 'CONFIRMED' AND rule = 'PRE_ADMISSION_LEDGER_V1'
      AND pathway = 'pre-admission-ledger';
    PERFORM set_config('matchforge.reopen_legacy_team_admission', 'off', true);
    RETURN FOUND;
END;
$$;
-- +goose StatementEnd
REVOKE ALL ON FUNCTION football.reopen_legacy_team_admission(uuid, text, text, jsonb) FROM PUBLIC;

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.team_identity_admissions
               WHERE evidence->>'decision' = 'REOPEN_LEGACY_PLACEHOLDER_TEAMS_V1') THEN
        RAISE EXCEPTION 'legacy placeholder teams were reopened; roll forward';
    END IF;
END $$;
CREATE OR REPLACE FUNCTION football.guard_team_identity_admission() RETURNS trigger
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
-- +goose StatementEnd
DROP FUNCTION football.reopen_legacy_team_admission(uuid, text, text, jsonb);
