package app

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
)

const (
	officialSourceScheduleInitiator = "OFFICIAL_SOURCE_SCHEDULE"
	// officialScheduleConcurrency bounds scheduled official acquisitions running at
	// once. Each scope still holds its own lane, so one scope never runs twice.
	officialScheduleConcurrency = 3
)

// officialCatalogDigest identifies the seed catalog this build carries.
func officialCatalogDigest(repoRoot string) string {
	payload, err := os.ReadFile(filepath.Join(repoRoot, "config", "official-source-catalog.json"))
	if err != nil {
		return ""
	}
	digest := sha256.Sum256(payload)
	return hex.EncodeToString(digest[:])
}

// enqueueOfficialSourceSchedule runs on the operational schedule tick, with or
// without an open browser: it reseeds the registry when this build carries a new
// catalog, starts due discovery, and starts due acquisitions for ENABLED scopes.
func (application *App) enqueueOfficialSourceSchedule(ctx context.Context) {
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok {
		return
	}
	requests, err := runner.dueOfficialSources(ctx, officialCatalogDigest(runner.repoRoot))
	if err != nil {
		if ctx.Err() == nil {
			application.logger.Warn("read official source schedule", "error", err)
		}
		return
	}
	for _, request := range requests {
		_, err = runner.Start(ctx, request)
		if err != nil && !errors.Is(err, errSyncAlreadyRunning) && ctx.Err() == nil {
			application.logger.Warn("enqueue official source job", "operation", request.ExternalOperation,
				"source", request.ExternalSource, "scope", request.OfficialScope, "error", err)
		}
	}
}

func (runner *CommandSyncRunner) dueOfficialSources(ctx context.Context, catalogDigest string) ([]SyncRequest, error) {
	var ready bool
	if err := runner.pool.QueryRow(ctx, `SELECT to_regclass('football.official_source_settings') IS NOT NULL`).Scan(&ready); err != nil || !ready {
		return nil, err
	}
	requests := []SyncRequest{}
	var reconcile, discover bool
	// A failed reconcile is retried after 30 minutes rather than on every tick.
	err := runner.pool.QueryRow(ctx, `SELECT
		$1<>'' AND catalog_sha256 IS DISTINCT FROM $1 AND NOT EXISTS (
			SELECT 1 FROM football.product_sync_runs WHERE sync_type='OFFICIAL_SOURCES'
			  AND parameters->>'source_operation'='reconcile'
			  AND requested_at > statement_timestamp() - interval '30 minutes'),
		discovery_enabled AND NOT EXISTS (
			SELECT 1 FROM football.product_sync_runs WHERE sync_type='OFFICIAL_SOURCES'
			  AND parameters->>'source_operation'='discover'
			  AND requested_at > statement_timestamp() - make_interval(hours => discovery_interval_hours))
		FROM football.official_source_settings`, catalogDigest).Scan(&reconcile, &discover)
	if err != nil {
		return nil, err
	}
	if reconcile {
		requests = append(requests, SyncRequest{Type: SyncOfficialSources, ExternalOperation: "reconcile", Initiator: officialSourceScheduleInitiator})
	}
	if discover {
		requests = append(requests, SyncRequest{Type: SyncOfficialSources, ExternalOperation: "discover", Initiator: officialSourceScheduleInitiator})
	}
	rows, err := runner.pool.Query(ctx, `SELECT s.publisher_code, s.scope_code
		FROM football.official_source_scopes s `+officialScopeRuns+`
		WHERE s.status='ENABLED' AND NOT lane.active AND due.next_due_at <= statement_timestamp()
		ORDER BY due.next_due_at, s.publisher_code, s.scope_code
		LIMIT GREATEST(0, $1 - (SELECT count(*) FROM football.product_sync_run_lane_claims
			WHERE lane LIKE 'OFFICIAL_SOURCE:%'))`, officialScheduleConcurrency)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		request := SyncRequest{Type: SyncOfficialSources, ExternalOperation: "sync", Initiator: officialSourceScheduleInitiator}
		if err = rows.Scan(&request.ExternalSource, &request.OfficialScope); err != nil {
			return nil, err
		}
		requests = append(requests, request)
	}
	return requests, rows.Err()
}
