package app

import (
	"context"
	"encoding/json"
	"time"
)

// fullSyncReads names the Full Sync step that reads what a fixture schedule reads.
// FotMob and PitchAPI are absent: their schedules carry live scores, so Full Sync
// yields to them instead.
var fullSyncReads = map[SyncType]string{SyncSoccerwayFixtures: "soccerway", SyncSoccerVital: "soccervital"}

// refuseWhileFullSyncReads leaves a fixture sync to the Full Sync already reading the
// same listings; the schedule starts it again on a later tick.
func refuseWhileFullSyncReads(ctx context.Context, db rowQuerier, kind SyncType) error {
	step, reads := fullSyncReads[kind]
	if !reads {
		return nil
	}
	var reading bool
	err := db.QueryRow(ctx, `SELECT EXISTS (
		SELECT 1 FROM football.product_sync_runs
		WHERE sync_type='ALL_DATA' AND status='RUNNING'
		  AND summary @> jsonb_build_object('pipeline',jsonb_build_object('stages',
			jsonb_build_array(jsonb_build_object('steps',
				jsonb_build_array(jsonb_build_object('name',$1::text,'status','RUNNING'))))))
	)`, step).Scan(&reading)
	if err != nil {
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
