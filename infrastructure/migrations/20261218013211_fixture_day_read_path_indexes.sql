-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds non-unique partial serving index on product_provider_fixture_observations and replaces product_team_identity_at correlated NOT EXISTS with equivalent LIMIT 1 lookup preserving exact return signature and semantics."}
-- +goose Up
CREATE INDEX IF NOT EXISTS product_provider_fixture_serving_obs_idx
    ON football.product_provider_fixture_observations (
        canonical_fixture_id,
        canonical_status,
        match_minute DESC NULLS LAST,
        observed_at DESC,
        observation_id DESC
    )
    WHERE canonical_fixture_id IS NOT NULL;

CREATE OR REPLACE FUNCTION football.product_team_identity_at(
    mapping_key uuid,
    knowledge_time timestamp with time zone
) RETURNS uuid
LANGUAGE sql
STABLE
AS $function$
    SELECT a.canonical_id
    FROM (
        SELECT canonical_id, disposition, source_observed_at
        FROM football.product_identity_admissions
        WHERE entity_type = 'team'
          AND mapping_id = mapping_key
          AND decided_at <= knowledge_time
        ORDER BY decided_at DESC, decision_id DESC
        LIMIT 1
    ) a
    WHERE a.source_observed_at <= knowledge_time
      AND a.disposition IN ('ORIGIN_ANCHOR', 'CROSSWALK')
$function$;

-- +goose Down
DROP INDEX IF EXISTS football.product_provider_fixture_serving_obs_idx;

CREATE OR REPLACE FUNCTION football.product_team_identity_at(
    mapping_key uuid,
    knowledge_time timestamp with time zone
) RETURNS uuid
LANGUAGE sql
STABLE
AS $function$
    SELECT a.canonical_id FROM football.product_identity_admissions a
    WHERE a.entity_type = 'team' AND a.mapping_id = mapping_key
      AND a.decided_at <= knowledge_time AND a.source_observed_at <= knowledge_time
      AND a.disposition IN ('ORIGIN_ANCHOR', 'CROSSWALK')
      AND NOT EXISTS (SELECT 1 FROM football.product_identity_admissions later
          WHERE later.entity_type = 'team' AND later.mapping_id = mapping_key
            AND later.decided_at <= knowledge_time
            AND (later.decided_at, later.decision_id) > (a.decided_at, a.decision_id))
$function$;
