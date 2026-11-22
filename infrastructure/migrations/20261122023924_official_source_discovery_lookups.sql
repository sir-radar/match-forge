-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "New discovery checkpoint table. Previous builds never read or write it."}
-- +goose Up
-- One row per competition name official-source discovery has looked up. A name
-- answered (FOUND or NO_MATCH) is answered again from its kept evidence until the
-- cache expires; a FAILED name waits until next_attempt_at. Discovery therefore
-- resumes where it stopped without repeating requests. The evidence files are
-- immutable; this table is the mutable checkpoint that points to them.
CREATE TABLE football.official_source_discovery_lookups (
    name_key text PRIMARY KEY CHECK (name_key ~ '^[a-z0-9]+( [a-z0-9]+)*$'),
    name text NOT NULL CHECK (btrim(name) <> ''),
    status text NOT NULL CHECK (status IN ('FOUND','NO_MATCH','FAILED')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    reason_code text CHECK (reason_code ~ '^[A-Z][A-Z0-9_]*$'),
    http_status integer CHECK (http_status BETWEEN 100 AND 599),
    evidence_path text CHECK (evidence_path ~ '^raw/official-sources/discovery/'),
    evidence_form text CHECK (evidence_form IN ('WIKIDATA_SPARQL','WIKIDATA_ACTION_API')),
    looked_up_at timestamptz,
    next_attempt_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK ((evidence_path IS NULL) = (evidence_form IS NULL)),
    CHECK ((evidence_path IS NULL) = (looked_up_at IS NULL)),
    CHECK (status = 'FAILED' OR evidence_path IS NOT NULL)
);
CREATE INDEX official_source_discovery_lookups_retry_idx
    ON football.official_source_discovery_lookups (next_attempt_at) WHERE next_attempt_at IS NOT NULL;

-- +goose Down
DROP TABLE football.official_source_discovery_lookups;
