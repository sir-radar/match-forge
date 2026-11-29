package app

import (
	"slices"
	"testing"
	"time"
)

func TestStatisticsRecoveryRunsTheBoundedPythonStep(t *testing.T) {
	args, err := providerSyncCommandArgs(SyncRequest{Type: SyncStatisticsRecovery})
	if err != nil {
		t.Fatal(err)
	}
	want := []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli", "recover-statistics"}
	if !slices.Equal(args, want) {
		t.Fatalf("args = %v, want %v", args, want)
	}
	if _, ok := syncSchemaProbes[SyncStatisticsRecovery]; !ok {
		t.Fatal("statistics recovery must wait for its migration")
	}
	if !slices.Contains(historySyncTypes, SyncStatisticsRecovery) {
		t.Fatal("statistics recovery runs must be listed in sync history")
	}
}

func TestStatisticsRecoveryScheduleDefaultsOnAndCanBeTurnedOff(t *testing.T) {
	for _, tc := range []struct {
		value string
		want  time.Duration
	}{{"", 30 * time.Minute}, {"0", 0}, {"2h", 2 * time.Hour}} {
		t.Setenv("MATCHFORGE_STATISTICS_RECOVERY_INTERVAL", tc.value)
		got, err := statisticsRecoveryIntervalFromEnv()
		if err != nil || got != tc.want {
			t.Fatalf("%q: got %v, %v; want %v", tc.value, got, err, tc.want)
		}
	}
	t.Setenv("MATCHFORGE_STATISTICS_RECOVERY_INTERVAL", "soon")
	if _, err := statisticsRecoveryIntervalFromEnv(); err == nil {
		t.Fatal("an invalid interval must be refused")
	}
}
