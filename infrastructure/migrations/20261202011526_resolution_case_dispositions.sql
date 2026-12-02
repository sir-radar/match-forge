-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds two new append-only tables, their validation and append-only triggers and a terminal-case view, and inserts the four disposition rules into the new rule table. No existing table, trigger, function or row changes. The previous build neither reads nor writes these objects, so its writes are unaffected; the new build excludes terminal cases from open Resolution Center counts, and there are none until a rule records one."}
-- +goose Up

-- Terminal disposition of Resolution Center cases. An open case is actionable
-- quarantine, reassessed by its category's reconciler. A case leaves it only through
-- a registered rule whose required evidence is present, with a receipt that is enough
-- to reconstruct the subject. Nothing here deletes data: DELETED records that a
-- separately approved manifest removed the subject, and any terminal case reopens.
CREATE TABLE football.resolution_disposition_rules (
    rule text PRIMARY KEY CHECK (rule ~ '^[A-Z][A-Z0-9_]*_V[0-9]+$'),
    disposition text NOT NULL CHECK (disposition IN (
        'TERMINAL_REJECTED', 'TERMINAL_IRRECOVERABLE', 'DELETED', 'REOPENED')),
    required_evidence text[] NOT NULL CHECK (cardinality(required_evidence) > 0),
    description text NOT NULL CHECK (length(description) BETWEEN 1 AND 2000)
);

INSERT INTO football.resolution_disposition_rules
    (rule, disposition, required_evidence, description)
VALUES
    ('REVIEWED_INVALID_RECORD_V1', 'TERMINAL_REJECTED',
     ARRAY['contradicting_source', 'checked_alternatives'],
     'The record is proven not to describe a real football event or entity. A named, '
     'retained authoritative source contradicts it, and every candidate it could be '
     'was checked and rejected.'),
    ('REASSESSMENT_EXHAUSTED_V1', 'TERMINAL_IRRECOVERABLE',
     ARRAY['reassessments', 'recovery_paths_tried', 'missing_evidence'],
     'The case sat in actionable quarantine, its automated reassessment ran without '
     'resolving it, every recovery path was tried, and the evidence that would resolve '
     'it is named and unobtainable.'),
    ('APPROVED_DELETION_MANIFEST_V1', 'DELETED',
     ARRAY['manifest_sha256', 'backup_id', 'rehearsal_receipt_sha256', 'owner_confirmation'],
     'An owner-confirmed deletion manifest, rehearsed on a restored copy after a verified '
     'backup, removed the irrecoverable subject.'),
    ('NEW_EVIDENCE_REOPEN_V1', 'REOPENED',
     ARRAY['new_evidence'],
     'New evidence makes the case actionable again; it returns to quarantine.');

CREATE TABLE football.resolution_case_dispositions (
    disposition_id uuid PRIMARY KEY DEFAULT uuidv7(),
    -- Missing-data and migration cases keep their own review dispositions.
    case_key text NOT NULL CHECK (length(case_key) BETWEEN 3 AND 256
                                  AND case_key ~ '^[a-z_]+:.'
                                  AND case_key !~ '^(resource|dataset|parity|stage):'),
    disposition text NOT NULL CHECK (disposition IN (
        'TERMINAL_REJECTED', 'TERMINAL_IRRECOVERABLE', 'DELETED', 'REOPENED')),
    rule text NOT NULL REFERENCES football.resolution_disposition_rules (rule),
    actor text NOT NULL CHECK (length(actor) BETWEEN 1 AND 128),
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 2000),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    evidence_sha256 football.sha256_hex NOT NULL,
    -- What was disposed of and where it came from, enough to rebuild it.
    reconstruction jsonb CHECK (
        reconstruction IS NULL
        OR (jsonb_typeof(reconstruction) = 'object'
            AND jsonb_typeof(reconstruction -> 'subjects') = 'array'
            AND jsonb_array_length(reconstruction -> 'subjects') > 0)),
    -- Each case's dispositions form one chain: a root, then one successor per row.
    supersedes uuid UNIQUE REFERENCES football.resolution_case_dispositions (disposition_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((disposition = 'REOPENED') = (reconstruction IS NULL)),
    CHECK (disposition NOT IN ('REOPENED', 'DELETED') OR supersedes IS NOT NULL)
);

CREATE UNIQUE INDEX resolution_case_disposition_root
    ON football.resolution_case_dispositions (case_key) WHERE supersedes IS NULL;
CREATE INDEX resolution_case_disposition_case
    ON football.resolution_case_dispositions (case_key);

-- +goose StatementBegin
CREATE FUNCTION football.validate_resolution_case_disposition() RETURNS trigger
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
        IF NEW.disposition NOT IN ('TERMINAL_REJECTED', 'TERMINAL_IRRECOVERABLE') THEN
            RAISE EXCEPTION 'a case''s first disposition must be terminal'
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

CREATE TRIGGER resolution_case_dispositions_validate BEFORE INSERT
    ON football.resolution_case_dispositions FOR EACH ROW
    EXECUTE FUNCTION football.validate_resolution_case_disposition();
CREATE TRIGGER resolution_case_dispositions_append_only BEFORE UPDATE OR DELETE
    ON football.resolution_case_dispositions FOR EACH ROW
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER resolution_case_dispositions_no_truncate BEFORE TRUNCATE
    ON football.resolution_case_dispositions FOR EACH STATEMENT
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER resolution_disposition_rules_append_only BEFORE UPDATE OR DELETE
    ON football.resolution_disposition_rules FOR EACH ROW
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();
CREATE TRIGGER resolution_disposition_rules_no_truncate BEFORE TRUNCATE
    ON football.resolution_disposition_rules FOR EACH STATEMENT
    EXECUTE FUNCTION football.reject_dependency_lineage_mutation();

-- Cases whose latest disposition, as of the reading transaction, is terminal; they
-- leave the open Resolution Center lists. The time bound matches History.
CREATE VIEW football.resolution_terminal_cases AS
SELECT d.case_key, d.disposition, d.rule, d.reason, d.disposition_id, d.recorded_at
FROM football.resolution_case_dispositions d
WHERE d.disposition <> 'REOPENED'
  AND d.recorded_at <= transaction_timestamp()
  AND NOT EXISTS (SELECT 1 FROM football.resolution_case_dispositions n
                  WHERE n.supersedes = d.disposition_id
                    AND n.recorded_at <= transaction_timestamp());

-- +goose Down

DROP VIEW football.resolution_terminal_cases;
DROP TABLE football.resolution_case_dispositions;
DROP FUNCTION football.validate_resolution_case_disposition();
DROP TABLE football.resolution_disposition_rules;
