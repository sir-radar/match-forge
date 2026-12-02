-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the append-only provider admission decision table, its current-state view and a guard function, inserts one decision that suspends OpenFootball, and adds BEFORE INSERT triggers on source_snapshots, match_provider_mappings and product_team_match_history (and BEFORE UPDATE OF source_provider_code on the last) that refuse new rows attributed to a suspended provider. Existing rows are not changed. The previous build's writes for every other provider are unaffected; its OpenFootball import is refused, which is the intended containment."}
-- +goose Up

-- Governed provider admission. Each row is one decision about whether a provider,
-- or a scope of it, may admit data into production. Decisions are append-only; the
-- latest decision for a (provider, scope) is the current state. Trust is earned by
-- recorded evidence, so a decision always names its reason and evidence.
CREATE TABLE football.provider_admission_decisions (
    decision_id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL REFERENCES football.providers (code),
    -- PROVIDER applies to everything the provider sends; narrower scopes name a
    -- country, competition, season or data type in scope_value.
    scope_kind text NOT NULL DEFAULT 'PROVIDER' CHECK (scope_kind IN (
        'PROVIDER', 'COUNTRY', 'COMPETITION', 'SEASON', 'DATA_TYPE')),
    scope_value text NOT NULL DEFAULT '*' CHECK (
        (scope_kind = 'PROVIDER') = (scope_value = '*')
        AND length(scope_value) BETWEEN 1 AND 256),
    state text NOT NULL CHECK (state IN ('TRUSTED', 'CONDITIONAL', 'RESTRICTED', 'SUSPENDED')),
    -- An approved source revision (for example a Git commit) the provider may be read at.
    approved_revision text CHECK (approved_revision IS NULL OR length(approved_revision) BETWEEN 1 AND 128),
    actor text NOT NULL CHECK (length(actor) BETWEEN 1 AND 128),
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 2000),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object' AND evidence <> '{}'::jsonb),
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX provider_admission_decisions_scope
    ON football.provider_admission_decisions (provider_code, scope_kind, scope_value, decided_at DESC, decision_id DESC);

CREATE TRIGGER provider_admission_decisions_append_only BEFORE UPDATE OR DELETE
    ON football.provider_admission_decisions FOR EACH ROW
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER provider_admission_decisions_no_truncate BEFORE TRUNCATE
    ON football.provider_admission_decisions FOR EACH STATEMENT
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

CREATE VIEW football.provider_admission_current AS
SELECT DISTINCT ON (provider_code, scope_kind, scope_value)
       provider_code, scope_kind, scope_value, state, approved_revision, actor, reason,
       evidence, decision_id, decided_at
FROM football.provider_admission_decisions
ORDER BY provider_code, scope_kind, scope_value, decided_at DESC, decision_id DESC;

-- +goose StatementBegin
CREATE FUNCTION football.reject_suspended_provider_write() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    code text;
BEGIN
    IF TG_ARGV[0] = 'provider_id' THEN
        SELECT p.code INTO code FROM football.providers p WHERE p.id = NEW.provider_id;
    ELSE
        code := NEW.source_provider_code;
    END IF;
    IF EXISTS (SELECT 1 FROM football.provider_admission_current c
               WHERE c.provider_code = code AND c.scope_kind = 'PROVIDER'
                 AND c.state = 'SUSPENDED') THEN
        RAISE EXCEPTION 'provider % is suspended from production admission', code
            USING ERRCODE = 'check_violation',
                  HINT = 'See football.provider_admission_current for the decision and evidence.';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER source_snapshots_provider_admission BEFORE INSERT
    ON football.source_snapshots FOR EACH ROW
    EXECUTE FUNCTION football.reject_suspended_provider_write('provider_id');
CREATE TRIGGER match_provider_mappings_provider_admission BEFORE INSERT
    ON football.match_provider_mappings FOR EACH ROW
    EXECUTE FUNCTION football.reject_suspended_provider_write('provider_id');
CREATE TRIGGER product_team_match_history_provider_admission
    BEFORE INSERT OR UPDATE OF source_provider_code
    ON football.product_team_match_history FOR EACH ROW
    EXECUTE FUNCTION football.reject_suspended_provider_write('source_provider_code');

-- Owner directive AUTHORIZE_COMPREHENSIVE_PROVIDER_DATA_INTEGRITY_REMEDIATION_AND_PREVENTION_V1
-- (2 December 2026) suspends OpenFootball until its reinstatement requirements are met.
INSERT INTO football.provider_admission_decisions
    (provider_code, state, actor, reason, evidence)
SELECT 'openfootball', 'SUSPENDED', 'owner',
       'Suspended pending the OpenFootball integrity investigation, remediation and '
       'reinstatement requirements of the owner directive.',
       jsonb_build_object(
           'owner_directive', 'AUTHORIZE_COMPREHENSIVE_PROVIDER_DATA_INTEGRITY_REMEDIATION_AND_PREVENTION_V1',
           'directive_date', '2026-12-02',
           'known_findings', 'English League One/Two fixtures contradicted by football_data_uk twins; UK summer kickoff offset')
WHERE EXISTS (SELECT 1 FROM football.providers WHERE code = 'openfootball');

-- +goose Down

DROP TRIGGER product_team_match_history_provider_admission ON football.product_team_match_history;
DROP TRIGGER match_provider_mappings_provider_admission ON football.match_provider_mappings;
DROP TRIGGER source_snapshots_provider_admission ON football.source_snapshots;
DROP FUNCTION football.reject_suspended_provider_write();
DROP VIEW football.provider_admission_current;
DROP TABLE football.provider_admission_decisions;
