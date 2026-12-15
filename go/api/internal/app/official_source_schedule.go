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
	// officialInspectionsPerTick bounds automatic inspections started per tick.
	// New candidates are inspected without a click; unresolved ones are re-inspected
	// when a newer repair engine is deployed and otherwise on their backoff.
	officialInspectionsPerTick = 2
)

// officialDueInspection selects scopes inspection could move forward, oldest
// first. Scopes an Admin rejected or retired are never inspected automatically.
// A scope is due when it was never inspected, when a newer repair engine ($2)
// may fix it, or when its backoff (next_attempt_at, written by the inspection
// from its unchanged-failure count) has passed. Older inspections without a
// backoff are retried weekly. A scope is inspected automatically at most once per
// daily slot, however many builds are deployed that day.
var officialDueInspection = `SELECT s.publisher_code, s.scope_code
	FROM football.official_source_scopes s
	WHERE s.status IN ('DISCOVERED','INSPECTION_REQUIRED','ACCESS_RESTRICTED','ADAPTER_REQUIRED',
		'MAPPING_REQUIRED','EXTRACTABLE')
	  AND (s.inspected_at IS NULL
		OR ($2 <> '' AND s.inspection->>'engine' IS DISTINCT FROM $2)
		OR coalesce((s.inspection->>'next_attempt_at')::timestamptz,
			s.inspected_at + interval '7 days') <= statement_timestamp())
	  AND NOT EXISTS (SELECT 1 FROM football.product_sync_run_lane_claims c
		WHERE c.lane = 'OFFICIAL_SOURCE:' || s.publisher_code || '/' || s.scope_code)
	  AND NOT EXISTS (SELECT 1 FROM football.product_sync_runs r
		WHERE r.sync_type='OFFICIAL_SOURCES' AND r.parameters->>'source_operation'='inspect'
		  AND r.parameters->>'source'=s.publisher_code AND r.parameters->>'official_scope'=s.scope_code
		  AND r.requested_at >= ` + officialDailySlot("statement_timestamp()") + `)
	ORDER BY s.inspected_at NULLS FIRST, s.publisher_code, s.scope_code
	LIMIT $1`

// officialDailySlot is the opening of the daily official cycle at or before at (a
// timestamptz expression): 07:00 Africa/Lagos, which is 06:00 UTC all year. Matches
// in the Americas have ended by then, and the nightly result retrieval ran before it.
func officialDailySlot(at string) string {
	return `((date_trunc('day', (` + at + ` AT TIME ZONE 'UTC') - interval '6 hours') + interval '6 hours') AT TIME ZONE 'UTC')`
}

// officialRepairEngineFiles are the Python modules whose digest identifies the
// repair engine; football.product.official_source_repair.engine_digest hashes the
// same files in the same order.
var officialRepairEngineFiles = []string{
	"official_source_repair.py", "official_formats.py", "official_sources.py", "external_source_http.py",
	"official_source_browser.py",
}

// officialRepairEngineDigest identifies the repair engine this build carries, or
// "" when the files cannot be read (then only backoff decides).
func officialRepairEngineDigest(repoRoot string) string {
	digest := sha256.New()
	for _, name := range officialRepairEngineFiles {
		payload, err := os.ReadFile(filepath.Join(repoRoot, "python", "football", "src", "football", "product", name))
		if err != nil {
			return ""
		}
		digest.Write(payload)
	}
	return hex.EncodeToString(digest.Sum(nil))
}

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
	if err = rows.Err(); err != nil {
		return nil, err
	}
	return runner.dueOfficialInspections(ctx, requests, officialRepairEngineDigest(runner.repoRoot))
}

func (runner *CommandSyncRunner) dueOfficialInspections(ctx context.Context, requests []SyncRequest, engine string) ([]SyncRequest, error) {
	rows, err := runner.pool.Query(ctx, officialDueInspection, officialInspectionsPerTick, engine)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		request := SyncRequest{Type: SyncOfficialSources, ExternalOperation: "inspect", Initiator: officialSourceScheduleInitiator}
		if err = rows.Scan(&request.ExternalSource, &request.OfficialScope); err != nil {
			return nil, err
		}
		requests = append(requests, request)
	}
	return requests, rows.Err()
}
