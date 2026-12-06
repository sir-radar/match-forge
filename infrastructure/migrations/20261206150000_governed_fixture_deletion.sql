-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Governed physical deletion of consolidated duplicate fixtures (#883; docs/architecture/provider-integrity-center.md, Governed deletion). Inserts the disposition rule PROVIDER_INTEGRITY_DELETION_V1, adds the append-only football.resolution_disposition_transitions table seeded with the allowed (previous rule, next rule) pairs, replaces validate_resolution_case_disposition() so each disposition is checked against the previous rule and a PROVIDER_INTEGRITY_DELETION_V1 deletion must cite an owner DELETION_MANIFEST confirmation of its manifest_sha256, and adds the append-only football.deleted_fixtures tombstones with live_fixture_id() a trigger that refuses to recreate a deleted fixture, and football.fixture_deletion_manifests, where prepared manifests await the owner's confirmation. Every existing disposition chain still validates: the seeded pairs reproduce today's transitions. No existing row changes and no fixture is deleted; the previous build never records the new rule and never inserts a tombstoned fixture."}
-- +goose Up

INSERT INTO football.resolution_disposition_rules
    (rule, disposition, required_evidence, description)
VALUES
    ('PROVIDER_INTEGRITY_DELETION_V1', 'DELETED',
     ARRAY['manifest_sha256', 'backup_id', 'rehearsal_receipt_sha256',
           'verification_assessment_id', 'dependency_check_sha256', 'incident_id',
           'standing_authorization', 'owner_manifest_confirmation'],
     'A proven-invalid or consolidated duplicate record was physically removed by an '
     'owner-confirmed, rehearsed deletion manifest after a verified backup. Its mutable '
     'references were moved to the survivor first; append-only evidence is never removed.');

-- The allowed next rule for each previous rule; '' is a case's first disposition.
CREATE TABLE football.resolution_disposition_transitions (
    from_rule text NOT NULL,
    to_rule text NOT NULL REFERENCES football.resolution_disposition_rules (rule),
    PRIMARY KEY (from_rule, to_rule),
    CHECK (from_rule = '' OR from_rule <> to_rule)
);

INSERT INTO football.resolution_disposition_transitions (from_rule, to_rule) VALUES
    ('', 'REVIEWED_INVALID_RECORD_V1'),
    ('', 'REASSESSMENT_EXHAUSTED_V1'),
    ('', 'CONSOLIDATED_DUPLICATE_V1'),
    ('REVIEWED_INVALID_RECORD_V1', 'NEW_EVIDENCE_REOPEN_V1'),
    ('REVIEWED_INVALID_RECORD_V1', 'PROVIDER_INTEGRITY_DELETION_V1'),
    ('CONSOLIDATED_DUPLICATE_V1', 'NEW_EVIDENCE_REOPEN_V1'),
    ('CONSOLIDATED_DUPLICATE_V1', 'PROVIDER_INTEGRITY_DELETION_V1'),
    ('REASSESSMENT_EXHAUSTED_V1', 'NEW_EVIDENCE_REOPEN_V1'),
    ('REASSESSMENT_EXHAUSTED_V1', 'APPROVED_DELETION_MANIFEST_V1'),
    ('APPROVED_DELETION_MANIFEST_V1', 'NEW_EVIDENCE_REOPEN_V1'),
    ('PROVIDER_INTEGRITY_DELETION_V1', 'NEW_EVIDENCE_REOPEN_V1'),
    ('NEW_EVIDENCE_REOPEN_V1', 'REVIEWED_INVALID_RECORD_V1'),
    ('NEW_EVIDENCE_REOPEN_V1', 'REASSESSMENT_EXHAUSTED_V1'),
    ('NEW_EVIDENCE_REOPEN_V1', 'CONSOLIDATED_DUPLICATE_V1');

CREATE TRIGGER resolution_disposition_transitions_append_only BEFORE UPDATE OR DELETE
    ON football.resolution_disposition_transitions FOR EACH ROW
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER resolution_disposition_transitions_no_truncate BEFORE TRUNCATE
    ON football.resolution_disposition_transitions FOR EACH STATEMENT
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.validate_resolution_case_disposition() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    rule_row football.resolution_disposition_rules%ROWTYPE;
    previous football.resolution_case_dispositions%ROWTYPE;
BEGIN
    NEW.recorded_at := clock_timestamp();
    SELECT * INTO rule_row FROM football.resolution_disposition_rules WHERE rule = NEW.rule;
    IF rule_row.disposition <> NEW.disposition THEN
        RAISE EXCEPTION 'rule % records %, not %', NEW.rule, rule_row.disposition,
            NEW.disposition USING ERRCODE = 'check_violation';
    END IF;
    IF NOT NEW.evidence ?& rule_row.required_evidence THEN
        RAISE EXCEPTION 'rule % requires evidence %', NEW.rule, rule_row.required_evidence
            USING ERRCODE = 'check_violation';
    END IF;
    -- Serialize each case's chain so two writers cannot both read the same latest row.
    PERFORM pg_advisory_xact_lock(hashtextextended('resolution-case:' || NEW.case_key, 0));
    IF NEW.supersedes IS NULL THEN
        IF NOT EXISTS (SELECT 1 FROM football.resolution_disposition_transitions
                       WHERE from_rule = '' AND to_rule = NEW.rule) THEN
            RAISE EXCEPTION 'a case''s first disposition cannot be %', NEW.rule
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    -- The superseded row must already exist: a row cannot supersede itself or a row
    -- inserted later in the same statement, which would skip every check below.
    SELECT * INTO previous FROM football.resolution_case_dispositions
    WHERE disposition_id = NEW.supersedes;
    IF NOT FOUND OR NEW.supersedes = NEW.disposition_id THEN
        RAISE EXCEPTION 'disposition % does not supersede an existing disposition',
            NEW.supersedes USING ERRCODE = 'check_violation';
    END IF;
    IF previous.case_key <> NEW.case_key THEN
        RAISE EXCEPTION 'disposition % belongs to another case', NEW.supersedes
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM football.resolution_disposition_transitions
                   WHERE from_rule = previous.rule AND to_rule = NEW.rule) THEN
        RAISE EXCEPTION 'case % cannot move from % to %', NEW.case_key,
            previous.rule, NEW.rule USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.disposition = 'DELETED' AND NEW.reconstruction <> previous.reconstruction THEN
        RAISE EXCEPTION 'a deletion keeps the receipt of the record it removes'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.rule = 'PROVIDER_INTEGRITY_DELETION_V1' AND NOT EXISTS (
        SELECT 1 FROM football.owner_confirmations c
        WHERE c.subject_kind = 'DELETION_MANIFEST'
          AND c.confirmation_id::text = NEW.evidence->>'owner_manifest_confirmation'
          AND c.subject_sha256 = NEW.evidence->>'manifest_sha256'
    ) THEN
        RAISE EXCEPTION 'a governed deletion needs the owner''s confirmation of manifest %',
            NEW.evidence->>'manifest_sha256' USING ERRCODE = 'MFP03';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

-- One row per physically deleted fixture: where its identity now lives. Readers and
-- writers that meet a deleted ID follow live_fixture_id() to the survivor; the trigger
-- below refuses to recreate one.
CREATE TABLE football.deleted_fixtures (
    fixture_id uuid PRIMARY KEY,
    successor_fixture_id uuid NOT NULL,
    case_key text NOT NULL CHECK (case_key <> ''),
    manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    disposition_id uuid NOT NULL,
    deleted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (fixture_id <> successor_fixture_id)
);
CREATE INDEX deleted_fixtures_successor ON football.deleted_fixtures (successor_fixture_id);

CREATE TRIGGER deleted_fixtures_append_only BEFORE UPDATE OR DELETE
    ON football.deleted_fixtures FOR EACH ROW
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER deleted_fixtures_no_truncate BEFORE TRUNCATE
    ON football.deleted_fixtures FOR EACH STATEMENT
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

-- +goose StatementBegin
-- The fixture a deleted ID now lives on, following successive deletions; the ID itself
-- when it was never deleted.
CREATE FUNCTION football.live_fixture_id(p_fixture uuid) RETURNS uuid
LANGUAGE sql STABLE STRICT SET search_path = pg_catalog AS $$
    WITH RECURSIVE chain(fixture_id, depth) AS (
        SELECT p_fixture, 0
        UNION ALL
        SELECT d.successor_fixture_id, chain.depth + 1
        FROM chain JOIN football.deleted_fixtures d ON d.fixture_id = chain.fixture_id
        WHERE chain.depth < 16
    )
    SELECT fixture_id FROM chain ORDER BY depth DESC LIMIT 1
$$;
-- +goose StatementEnd
GRANT EXECUTE ON FUNCTION football.live_fixture_id(uuid) TO PUBLIC;

-- +goose StatementBegin
CREATE FUNCTION football.refuse_deleted_fixture() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    v_successor uuid;
BEGIN
    SELECT successor_fixture_id INTO v_successor FROM football.deleted_fixtures
    WHERE fixture_id = NEW.id;
    IF FOUND THEN
        RAISE EXCEPTION 'fixture % was deleted as a duplicate of %', NEW.id, v_successor
            USING ERRCODE = 'MFD01', HINT = 'Write to football.live_fixture_id() instead.';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER matches_refuse_deleted_fixture BEFORE INSERT ON football.matches
    FOR EACH ROW EXECUTE FUNCTION football.refuse_deleted_fixture();

-- A prepared deletion manifest: the exact fixtures and rows per table, its backup and
-- its rolled-back rehearsal. The owner confirms manifest_sha256 in Admin
-- (owner_confirmations); the executor deletes only fixtures whose fresh plan still
-- equals the confirmed one.
CREATE TABLE football.fixture_deletion_manifests (
    manifest_sha256 text PRIMARY KEY CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest) = 'object'),
    summary jsonb NOT NULL CHECK (jsonb_typeof(summary) = 'object'),
    backup_id text NOT NULL CHECK (backup_id <> ''),
    backup_sha256 text NOT NULL CHECK (backup_sha256 ~ '^[0-9a-f]{64}$'),
    rehearsal jsonb NOT NULL CHECK (jsonb_typeof(rehearsal) = 'object'),
    rehearsal_receipt_sha256 text NOT NULL CHECK (rehearsal_receipt_sha256 ~ '^[0-9a-f]{64}$'),
    status text NOT NULL CHECK (status IN ('AWAITING_OWNER', 'EXECUTING', 'EXECUTED', 'SUPERSEDED')),
    prepared_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    execution jsonb,
    executed_at timestamptz
);
CREATE INDEX fixture_deletion_manifests_status ON football.fixture_deletion_manifests (status, prepared_at DESC);

-- +goose Down

DROP TABLE football.fixture_deletion_manifests;

DROP TRIGGER matches_refuse_deleted_fixture ON football.matches;
DROP FUNCTION football.refuse_deleted_fixture();
DROP FUNCTION football.live_fixture_id(uuid);
DROP TABLE football.deleted_fixtures;

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.validate_resolution_case_disposition() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    rule_row football.resolution_disposition_rules%ROWTYPE;
    previous football.resolution_case_dispositions%ROWTYPE;
BEGIN
    NEW.recorded_at := clock_timestamp();
    SELECT * INTO rule_row FROM football.resolution_disposition_rules WHERE rule = NEW.rule;
    IF rule_row.disposition <> NEW.disposition THEN
        RAISE EXCEPTION 'rule % records %, not %', NEW.rule, rule_row.disposition,
            NEW.disposition USING ERRCODE = 'check_violation';
    END IF;
    IF NOT NEW.evidence ?& rule_row.required_evidence THEN
        RAISE EXCEPTION 'rule % requires evidence %', NEW.rule, rule_row.required_evidence
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('resolution-case:' || NEW.case_key, 0));
    IF NEW.supersedes IS NULL THEN
        IF NEW.disposition NOT IN ('TERMINAL_REJECTED', 'TERMINAL_IRRECOVERABLE') THEN
            RAISE EXCEPTION 'a case''s first disposition must be terminal'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    SELECT * INTO previous FROM football.resolution_case_dispositions
    WHERE disposition_id = NEW.supersedes;
    IF NOT FOUND OR NEW.supersedes = NEW.disposition_id THEN
        RAISE EXCEPTION 'disposition % does not supersede an existing disposition',
            NEW.supersedes USING ERRCODE = 'check_violation';
    END IF;
    IF previous.case_key <> NEW.case_key THEN
        RAISE EXCEPTION 'disposition % belongs to another case', NEW.supersedes
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT (
        (previous.disposition = 'TERMINAL_REJECTED' AND NEW.disposition = 'REOPENED')
        OR (previous.disposition = 'TERMINAL_IRRECOVERABLE'
            AND NEW.disposition IN ('DELETED', 'REOPENED'))
        OR (previous.disposition = 'DELETED' AND NEW.disposition = 'REOPENED')
        OR (previous.disposition = 'REOPENED'
            AND NEW.disposition IN ('TERMINAL_REJECTED', 'TERMINAL_IRRECOVERABLE'))
    ) THEN
        RAISE EXCEPTION 'case % cannot move from % to %', NEW.case_key,
            previous.disposition, NEW.disposition USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.disposition = 'DELETED' AND NEW.reconstruction <> previous.reconstruction THEN
        RAISE EXCEPTION 'a deletion keeps the irrecoverable receipt it removes'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

DROP TABLE football.resolution_disposition_transitions;
-- The rule table is append-only; only this rollback, before any case used the rule,
-- removes the row it added.
ALTER TABLE football.resolution_disposition_rules DISABLE TRIGGER resolution_disposition_rules_append_only;
DELETE FROM football.resolution_disposition_rules WHERE rule = 'PROVIDER_INTEGRITY_DELETION_V1';
ALTER TABLE football.resolution_disposition_rules ENABLE TRIGGER resolution_disposition_rules_append_only;
