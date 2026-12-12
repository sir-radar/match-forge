package app

import (
	"context"
	"encoding/json"
	"time"
)

// fullSyncReading is SQL for "a Full Sync is reading this provider itself": the
// provider's own fixture schedule then waits instead of reading the same listings.
// FotMob and PitchAPI differ: their schedules carry live scores, so Full Sync yields.
func fullSyncReading(provider string) string {
	return `EXISTS (
	SELECT 1 FROM football.product_sync_runs
	WHERE sync_type='ALL_DATA' AND status='RUNNING'
	  AND summary @> '{"pipeline":{"stages":[{"steps":[{"name":"` + provider + `","status":"RUNNING"}]}]}}')`
}

// refuseWhileFullSyncReads leaves a SoccerVital sync to the Full Sync already
// reading it. Soccerway has the same check inside its own queue.
func refuseWhileFullSyncReads(ctx context.Context, db rowQuerier, kind SyncType) error {
	if kind != SyncSoccerVital {
		return nil
	}
	var reading bool
	if err := db.QueryRow(ctx, `SELECT `+fullSyncReading("soccervital")).Scan(&reading); err != nil {
		return err
	}
	if reading {
		return errSyncAlreadyRunning
	}
	return nil
}

// fullSyncHoldTypes are the syncs whose schedules wait after repeated access refusals.
var fullSyncHoldTypes = []SyncType{SyncFotMob, SyncPitchAPI}

// fullSyncEnvironment hands Full Sync the access cooldowns its providers' schedules
// observe, so it does not ask a provider that keeps refusing. An unreadable cooldown
// is logged and the provider's own client still stops at the first refusal.
func (runner *CommandSyncRunner) fullSyncEnvironment(ctx context.Context) []string {
	holds := map[string]string{}
	for _, kind := range fullSyncHoldTypes {
		until, err := providerAccessCoolingUntil(ctx, runner.pool, kind, time.Now())
		if err != nil {
			runner.logger.Warn("provider access cooldown check failed", "sync_type", kind, "error", err)
		} else if !until.IsZero() {
			holds[syncProvider(SyncRequest{Type: kind})] = until.UTC().Format(time.RFC3339)
		}
	}
	encoded, err := json.Marshal(holds)
	if err != nil {
		return nil
	}
	return []string{"MATCHFORGE_PROVIDER_HOLDS=" + string(encoded)}
}
