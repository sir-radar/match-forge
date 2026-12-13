-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds a partial index over the active (QUEUED or RUNNING) rows of product_sync_runs (#1216). The sync-run reaper, auto-backfill cancellation, Soccerway manual-scope lookup, result-recovery lookups and the live-sync run counts filtered on those statuses and read the whole 80 MB ledger, about 24% of the operating database's reads on 13 December 2026. The index holds only active rows (7 at the time), so it stays a few pages. Built in the migration transaction because the release agent fences writers while migrating and cannot rehearse NO TRANSACTION migrations. No row or existing object changes."}
-- +goose Up

CREATE INDEX IF NOT EXISTS product_sync_runs_active
    ON football.product_sync_runs (sync_type, requested_at, run_id)
    WHERE status IN ('QUEUED', 'RUNNING');

-- +goose Down

DROP INDEX IF EXISTS football.product_sync_runs_active;
