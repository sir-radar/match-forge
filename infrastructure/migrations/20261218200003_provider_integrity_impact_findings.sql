-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Extends provider_integrity_findings.subject_kind for downstream IMPACT subjects and adds nullable impact_status and incident_id columns with a partial index. Existing rows and previous-build writes are unaffected."}
-- +goose Up

-- Provider Integrity Center, section 6 Downstream impact (docs/architecture/provider-integrity-center.md, PR 15).
ALTER TABLE football.provider_integrity_findings
    DROP CONSTRAINT provider_integrity_findings_subject_kind_check;

ALTER TABLE football.provider_integrity_findings
    ADD CONSTRAINT provider_integrity_findings_subject_kind_check
        CHECK (subject_kind IN (
            'MATCH_MAPPING', 'PROVIDER_RECORD',
            'FORECAST', 'MODEL_ARTIFACT', 'DATASET', 'STANDINGS',
            'READ_REPORT', 'SETTLEMENT', 'STATISTIC'
        ));

ALTER TABLE football.provider_integrity_findings
    ADD COLUMN impact_status text
        CHECK (impact_status IS NULL OR impact_status IN (
            'NOT_AFFECTED', 'EXPOSED', 'INPUT_CONFIRMED',
            'DAMAGE_CONFIRMED', 'REMEDIATED', 'ISOLATED'
        )),
    ADD COLUMN incident_id uuid REFERENCES football.provider_integrity_incidents (incident_id);

CREATE INDEX provider_integrity_findings_incident
    ON football.provider_integrity_findings (incident_id, impact_status)
    WHERE incident_id IS NOT NULL;

-- +goose Down
DROP INDEX IF EXISTS football.provider_integrity_findings_incident;
DELETE FROM football.provider_integrity_findings
 WHERE subject_kind NOT IN ('MATCH_MAPPING', 'PROVIDER_RECORD')
    OR impact_status IS NOT NULL
    OR incident_id IS NOT NULL;
ALTER TABLE football.provider_integrity_findings
    DROP COLUMN IF EXISTS incident_id,
    DROP COLUMN IF EXISTS impact_status;
ALTER TABLE football.provider_integrity_findings
    DROP CONSTRAINT provider_integrity_findings_subject_kind_check;
ALTER TABLE football.provider_integrity_findings
    ADD CONSTRAINT provider_integrity_findings_subject_kind_check
        CHECK (subject_kind IN ('MATCH_MAPPING', 'PROVIDER_RECORD'));
