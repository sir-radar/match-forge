-- Reproduce the PostgreSQL error using the documented pre-apply dump.
-- Run only in a new isolated cluster, through its local Unix socket:
-- psql -Xw -U postgres -d gir_audit -f reproduce-history-only-candidate-fk.sql
-- Every probe is rolled back.
\set ON_ERROR_STOP on
BEGIN;
DO $rehearsal$
DECLARE
    candidate uuid;
    snapshot_key uuid;
    fk_name text;
    candidate_keys constant uuid[] := ARRAY[
      '74b9b8c7-ac0b-59d5-a2b9-3a7960c84c30','a449674d-88ee-5a37-8465-bedacdaf9ff7',
      '51395f7f-780b-51c2-8dd2-afba7b6ea57f','e12d95a2-4476-55db-8a03-fc3dfb415ba3']::uuid[];
BEGIN
    IF current_database() <> 'gir_audit' OR inet_server_addr() IS NOT NULL THEN
        RAISE EXCEPTION 'use the disposable gir_audit database via its local Unix socket';
    END IF;
    FOREACH candidate IN ARRAY candidate_keys LOOP
        SELECT s.source_snapshot_id INTO STRICT snapshot_key
        FROM football.product_eligible_fixture_history_at('2026-11-16 05:46:36+00', ARRAY[candidate]) s
        WHERE s.source_kickoff_precision='EXACT'
          AND NOT EXISTS (SELECT 1 FROM football.product_fixtures p WHERE p.fixture_id=s.fixture_id);
        BEGIN
            INSERT INTO football.product_provider_mapping_decisions
              (semantic_sha256,provider_code,provider_match_id,candidate_fixture_id,disposition,
               reason,evidence,source_snapshot_id,observed_at)
            VALUES (encode(sha256(convert_to(candidate::text, 'UTF8')), 'hex'),
                    'fotmob','isolated-audit-fk-repro',
                    candidate,'CONTRADICTORY','isolated FK reproduction','{}',snapshot_key,now());
            RAISE EXCEPTION 'candidate % unexpectedly accepted', candidate;
        EXCEPTION WHEN foreign_key_violation THEN
            GET STACKED DIAGNOSTICS fk_name = CONSTRAINT_NAME;
            IF fk_name <> 'product_provider_mapping_decisions_candidate_fixture_id_fkey' THEN
                RAISE;
            END IF;
            RAISE NOTICE 'reproduced % on candidate %',fk_name,candidate;
        END;
    END LOOP;
END
$rehearsal$;
ROLLBACK;
