-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Appends the owner-authorized science access boundary (AUTHORIZE_SCIENTIFIC_ACCESS_M10_PRE_V1, label cutoff 2025-06-30T23:59:59Z) to the append-only football.science_access_boundaries. No schema change; only the boundary-checked science routines read it."}
-- +goose Up
-- V3 M10_PRE: the owner authorized protected scientific access for data up to and
-- including 30 June 2025 (docs/evidence/owner-decision-scientific-access-2026-11-29.json).
-- Group C, later data and promotion stay unauthorized.
INSERT INTO football.science_access_boundaries (label_cutoff, authorization_reference)
SELECT '2025-06-30T23:59:59Z',
       'AUTHORIZE_SCIENTIFIC_ACCESS_M10_PRE_V1 docs/evidence/owner-decision-scientific-access-2026-11-29.json'
WHERE NOT EXISTS (
    SELECT 1 FROM football.science_access_boundaries
    WHERE authorization_reference LIKE 'AUTHORIZE_SCIENTIFIC_ACCESS_M10_PRE_V1 %'
);

-- +goose Down
-- Recorded authority is immutable; a later decision supersedes it with a new boundary.
SELECT 1;
