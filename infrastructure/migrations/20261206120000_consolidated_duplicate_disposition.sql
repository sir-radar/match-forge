-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Inserts the disposition rule CONSOLIDATED_DUPLICATE_V1 into football.resolution_disposition_rules (docs/architecture/provider-integrity-center.md, Governed deletion). No table, trigger, function or existing row changes. The previous build never records this rule and reads dispositions only through the existing view, so it is unaffected."}
-- +goose Up

-- A fixture record consolidated into its survivor by a governed duplicate decision.
-- Its references (mappings, forecasts, external predictions, results) route to the
-- survivor, so the record leaves the open review lists and waits for a governed
-- deletion. Deleting it still needs its own rule, manifest and owner confirmation;
-- reversing the decision reopens the case with NEW_EVIDENCE_REOPEN_V1.
INSERT INTO football.resolution_disposition_rules
    (rule, disposition, required_evidence, description)
VALUES
    ('CONSOLIDATED_DUPLICATE_V1', 'TERMINAL_REJECTED',
     ARRAY['survivor_id', 'identity_proof', 'references_migrated_sha256'],
     'The record is a duplicate of a served survivor. A governed identity decision '
     'hides it, and every reference it held is routed to the survivor.');

-- +goose Down
ALTER TABLE football.resolution_disposition_rules
    DISABLE TRIGGER resolution_disposition_rules_append_only;
DELETE FROM football.resolution_disposition_rules WHERE rule = 'CONSOLIDATED_DUPLICATE_V1';
ALTER TABLE football.resolution_disposition_rules
    ENABLE TRIGGER resolution_disposition_rules_append_only;
