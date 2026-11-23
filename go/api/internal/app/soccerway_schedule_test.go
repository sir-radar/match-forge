package app

import (
	"log/slog"
	"testing"
	"time"
)

func TestSoccerwaySchedulesDefaultOnAndFollowTheProviderSwitch(t *testing.T) {
	t.Setenv("MATCHFORGE_SOCCERWAY_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_LIVE_ENABLED", "")
	t.Setenv("MATCHFORGE_SOCCERWAY_BACKFILL_INTERVAL", "")
	live, backfill, err := soccerwayScheduleFromEnv()
	if err != nil || !live || backfill != 10*time.Minute {
		t.Fatalf("defaults = %v %v %v, want live and a ten-minute backfill schedule", live, backfill, err)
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

func TestSoccerwayLiveSessionsAreNotStoppedByTheFotMobDeadline(t *testing.T) {
	stopped := make(chan SyncType, 2)
	runner := &CommandSyncRunner{LiveRunDeadline: time.Millisecond, logger: slog.New(slog.DiscardHandler)}
	for _, syncType := range []SyncType{SyncSoccerwayLive, SyncFotMob} {
		control := &syncRunControl{cancel: func(error) { stopped <- syncType }}
		defer runner.startLiveDeadline("run", syncType, control)()
	}
	if got := <-stopped; got != SyncFotMob {
		t.Fatalf("deadline stopped %s, want only FotMob", got)
	}
	select {
	case got := <-stopped:
		t.Fatalf("a Soccerway live session bounds itself; the deadline stopped %s", got)
	case <-time.After(20 * time.Millisecond):
	}
}
