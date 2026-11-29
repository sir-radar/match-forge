-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds a read model holding each native's latest mapping decision, a trigger that upserts it from every new decision, and a backfill of one row per native (about 156,000 rows from 3.9 million decisions). Mapping decisions stay append-only and unchanged; the previous build's decision inserts succeed and only also maintain the new row through an owner-defined (SECURITY DEFINER) trigger function, so the scoped worker role needs no write grant; the previous build never reads it. The backfill blocks decision inserts for about 15 s."}
-- +goose Up

-- V3 R12: the Resolution overview's fixtures section found each native's latest
-- decision with a recursive skip-scan over 3.9 million decisions: 156,477 index
-- probes, about 700,000 buffer reads, 7.7 s warm and 13 s cold, the whole cost
-- of a cold overview. This read model keeps that latest decision per native, so
-- the section reads 156,000 narrow rows instead.
--
-- "Latest" is the order every reader already uses: observed_at DESC, then
-- decision_id DESC. The upsert keeps a row only for a strictly later decision,
-- so the result does not depend on insertion or commit order. The row is written
-- in the decision's own transaction, so any snapshot sees both or neither.
CREATE TABLE football.native_latest_mapping_decisions (
    provider_code text NOT NULL,
    provider_match_id text NOT NULL,
    decision_id uuid NOT NULL
        REFERENCES football.product_provider_mapping_decisions (decision_id),
    disposition text NOT NULL,
    reason text NOT NULL,
    candidate_fixture_id uuid,
    source_snapshot_id uuid NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (provider_code, provider_match_id)
);

-- +goose StatementBegin
-- Owner-defined with a fixed search_path (ADR 0006): the scoped runtime roles
-- insert decisions but have no write grant on the read model.
CREATE FUNCTION football.record_native_latest_mapping_decision() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.native_latest_mapping_decisions AS latest (
        provider_code, provider_match_id, decision_id, disposition, reason,
        candidate_fixture_id, source_snapshot_id, observed_at)
    VALUES (NEW.provider_code, NEW.provider_match_id, NEW.decision_id, NEW.disposition,
            NEW.reason, NEW.candidate_fixture_id, NEW.source_snapshot_id, NEW.observed_at)
    ON CONFLICT (provider_code, provider_match_id) DO UPDATE
       SET decision_id = EXCLUDED.decision_id, disposition = EXCLUDED.disposition,
           reason = EXCLUDED.reason, candidate_fixture_id = EXCLUDED.candidate_fixture_id,
           source_snapshot_id = EXCLUDED.source_snapshot_id, observed_at = EXCLUDED.observed_at
     WHERE (EXCLUDED.observed_at, EXCLUDED.decision_id) > (latest.observed_at, latest.decision_id);
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER record_native_latest_mapping_decision
    AFTER INSERT ON football.product_provider_mapping_decisions
    FOR EACH ROW EXECUTE FUNCTION football.record_native_latest_mapping_decision();

-- Backfill after the trigger exists: CREATE TRIGGER holds a lock that blocks
-- concurrent decision inserts until this transaction commits, so none is missed.
-- DISTINCT ON reads product_provider_mapping_latest_idx in order.
INSERT INTO football.native_latest_mapping_decisions (
    provider_code, provider_match_id, decision_id, disposition, reason,
    candidate_fixture_id, source_snapshot_id, observed_at)
SELECT DISTINCT ON (provider_code, provider_match_id)
       provider_code, provider_match_id, decision_id, disposition, reason,
       candidate_fixture_id, source_snapshot_id, observed_at
FROM football.product_provider_mapping_decisions
ORDER BY provider_code, provider_match_id, observed_at DESC, decision_id DESC
ON CONFLICT (provider_code, provider_match_id) DO NOTHING;

ANALYZE football.native_latest_mapping_decisions;

-- +goose Down
DROP TRIGGER record_native_latest_mapping_decision ON football.product_provider_mapping_decisions;
DROP FUNCTION football.record_native_latest_mapping_decision();
DROP TABLE football.native_latest_mapping_decisions;
