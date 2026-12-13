package app

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
)

const officialSourceScheduleInitiator = "OFFICIAL_SOURCE_SCHEDULE"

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

// reconcileOfficialCatalog runs on the operational schedule tick and reseeds the
// registry when this build carries a new catalog. It contacts no publisher: the daily
// Full Sync discovers, inspects and acquires, and an operator can at any time.
func (application *App) reconcileOfficialCatalog(ctx context.Context) {
	runner, ok := application.syncRunner.(*CommandSyncRunner)
	if !ok {
		return
	}
	due, err := runner.officialCatalogDue(ctx, officialCatalogDigest(runner.repoRoot))
	if err == nil && due {
		_, err = runner.Start(ctx, SyncRequest{Type: SyncOfficialSources, ExternalOperation: "reconcile", Initiator: officialSourceScheduleInitiator})
	}
	if err != nil && !errors.Is(err, errSyncAlreadyRunning) && ctx.Err() == nil {
		application.logger.Warn("reconcile official source catalog", "error", err)
	}
}

func (runner *CommandSyncRunner) officialCatalogDue(ctx context.Context, catalogDigest string) (bool, error) {
	var ready, due bool
	if err := runner.pool.QueryRow(ctx, `SELECT to_regclass('football.official_source_settings') IS NOT NULL`).Scan(&ready); err != nil || !ready {
		return false, err
	}
	// A failed reconcile is retried after 30 minutes rather than on every tick.
	err := runner.pool.QueryRow(ctx, `SELECT $1<>'' AND catalog_sha256 IS DISTINCT FROM $1 AND NOT EXISTS (
			SELECT 1 FROM football.product_sync_runs WHERE sync_type='OFFICIAL_SOURCES'
			  AND parameters->>'source_operation'='reconcile'
			  AND requested_at > statement_timestamp() - interval '30 minutes')
		FROM football.official_source_settings`, catalogDigest).Scan(&due)
	return due, err
}
