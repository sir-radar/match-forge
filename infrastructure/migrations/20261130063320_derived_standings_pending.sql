-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Derived standings (source matchforge_results) were recomputed only by history syncs and official-result application, so identity merges, kickoff repairs and requalification left 247 of 328 derived tables stale (2,342 team rows short of matches). An owner-defined statement trigger on product_match_history_decisions queues each affected competition whose standings are derived; the scheduled fixture reconciliation drains the queue in small batches through the same guarded recalculation official results use. Every currently derived competition is queued once. The previous build never claims, so rows only accumulate until the new build drains them."}
-- +goose Up
CREATE TABLE football.derived_standings_pending (
    competition_id uuid PRIMARY KEY,
    enqueued_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- +goose StatementBegin
CREATE FUNCTION football.enqueue_derived_standings() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
BEGIN
    INSERT INTO football.derived_standings_pending (competition_id)
    SELECT DISTINCT n.competition_id FROM new_decisions n
    WHERE EXISTS (SELECT 1 FROM football.product_standings s
                  WHERE s.competition_id = n.competition_id
                    AND s.source_provider_code = 'matchforge_results')
    ON CONFLICT (competition_id) DO NOTHING;
    RETURN NULL;
END;
$$;

CREATE FUNCTION football.claim_derived_standings(batch_size integer) RETURNS uuid[]
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, football AS $$
    WITH claimed AS (
        DELETE FROM football.derived_standings_pending p
        WHERE p.competition_id IN (
            SELECT competition_id FROM football.derived_standings_pending
            ORDER BY enqueued_at, competition_id
            LIMIT greatest(1, least(batch_size, 200))
            FOR UPDATE SKIP LOCKED)
        RETURNING p.competition_id)
    SELECT coalesce(array_agg(competition_id ORDER BY competition_id), '{}') FROM claimed
$$;
-- +goose StatementEnd

REVOKE ALL ON FUNCTION football.enqueue_derived_standings() FROM PUBLIC;
REVOKE ALL ON FUNCTION football.claim_derived_standings(integer) FROM PUBLIC;

CREATE TRIGGER enqueue_derived_standings
    AFTER INSERT ON football.product_match_history_decisions
    REFERENCING NEW TABLE AS new_decisions
    FOR EACH STATEMENT EXECUTE FUNCTION football.enqueue_derived_standings();

INSERT INTO football.derived_standings_pending (competition_id)
SELECT DISTINCT competition_id FROM football.product_standings
WHERE source_provider_code = 'matchforge_results'
ON CONFLICT (competition_id) DO NOTHING;

-- +goose Down
DROP TRIGGER enqueue_derived_standings ON football.product_match_history_decisions;
DROP FUNCTION football.claim_derived_standings(integer);
DROP FUNCTION football.enqueue_derived_standings();
DROP TABLE football.derived_standings_pending;
