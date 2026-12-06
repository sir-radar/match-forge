-- matchforge-release: {"effect":"ADDITIVE_MIGRATION","previous_build_compatible":true,"reason":"Adds two non-unique indexes for result recovery's identity-wake checks (a newer identity admission for a fixture's teams or competition, or a newer active resolution it represents). Without them every recovery selection sequentially scanned fixture_identity_resolutions (750 MB) and product_identity_admissions once per previously checked fixture: 381 s for API-Football in production on 5 December. Every existing read and write behaves exactly as before."}
-- +goose Up
CREATE INDEX fixture_identity_active_representative_idx
    ON football.fixture_identity_resolutions (representative_fixture_id, created_at)
    WHERE active;
CREATE INDEX product_identity_admission_canonical_idx
    ON football.product_identity_admissions (canonical_id, decided_at);

-- +goose Down
DROP INDEX football.product_identity_admission_canonical_idx;
DROP INDEX football.fixture_identity_active_representative_idx;
