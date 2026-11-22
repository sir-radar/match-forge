-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds a nullable declarative extraction mapping to official source scopes and records which mapping each extraction used. Previous builds never read the new columns and their extraction inserts leave the digest NULL, which counts as no mapping. The extraction identity index gains the digest, so a changed mapping is recorded beside an earlier extraction instead of conflicting."}
-- +goose Up
-- Declarative mapping for configurable adapters (HTML or PDF results tables):
-- column headers and date formats only, validated by the API and the worker.
ALTER TABLE football.official_source_scopes ADD COLUMN extraction jsonb;

-- The digest of the mapping an extraction used (NULL or '' for adapters
-- without one), so a changed mapping is recorded beside the earlier extraction.
ALTER TABLE football.official_source_extractions ADD COLUMN settings_sha256 text;
DROP INDEX football.official_source_extractions_identity_idx;
CREATE UNIQUE INDEX official_source_extractions_identity_idx
    ON football.official_source_extractions
    (snapshot_id, adapter, extraction_version, coalesce(kickoff_timezone, ''),
     coalesce(settings_sha256, ''));

-- +goose Down
DROP INDEX football.official_source_extractions_identity_idx;
CREATE UNIQUE INDEX official_source_extractions_identity_idx
    ON football.official_source_extractions
    (snapshot_id, adapter, extraction_version, coalesce(kickoff_timezone, ''));
ALTER TABLE football.official_source_extractions DROP COLUMN settings_sha256;
ALTER TABLE football.official_source_scopes DROP COLUMN extraction;
