package app

import (
	"testing"
	"time"
)

func TestSoccerwaySchedulesDefaultOnAndFollowTheProviderSwitch(t *testing.T) {
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_LIVE_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL", "")
	live, backfill, err := soccerwayScheduleFromEnv()
	if err != nil || !live || backfill != time.Hour {
		t.Fatalf("defaults = %v %v %v, want live and hourly backfill", live, backfill, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_LIVE_ENABLED", "false")
	t.Setenv("MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL", "20m")
	live, backfill, err = soccerwayScheduleFromEnv()
	if err != nil || live || backfill != 20*time.Minute {
		t.Fatalf("live off = %v %v %v", live, backfill, err)
	}
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "false")
	live, backfill, err = soccerwayScheduleFromEnv()
	if err != nil || live || backfill != 0 {
		t.Fatalf("disabled = %v %v %v, want both off", live, backfill, err)
	}
}

func TestSoccerwayLiveRunsOnItsOwnLiveLane(t *testing.T) {
	if !liveSyncLane(SyncSoccerwayLive) || liveSyncLane(SyncSoccerwayBackfill) {
		t.Fatal("SOCCERWAY_LIVE is a live lane; SOCCERWAY_BACKFILL is not")
	}
	args, err := providerSyncCommandArgs(SyncRequest{Type: SyncSoccerwayBackfill})
	if err != nil || args[len(args)-1] != "soccerway-backfill" {
		t.Fatalf("backfill command = %v %v", args, err)
	}
}
