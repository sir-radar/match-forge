package app

import (
	"slices"
	"testing"
	"time"
)

func TestSoccerVitalConfigFromEnv(t *testing.T) {
	t.Setenv("DATABASE_URL", "postgres://postgres:postgres@127.0.0.1:5432/matchforge")
	t.Setenv("POSTGRES_ADDR", "127.0.0.1:5432")
	t.Setenv("REDIS_ADDR", "127.0.0.1:6379")

	type settings struct {
		enabled, live bool
		interval      time.Duration
		details       int
	}
	read := func() settings {
		t.Helper()
		config, err := ConfigFromEnv("test")
		if err != nil {
			t.Fatalf("ConfigFromEnv: %v", err)
		}
		return settings{config.SoccerVitalEnabled, config.SoccerVitalLiveEnabled, config.SoccerVitalSyncInterval, config.SoccerVitalDetailsLimit}
	}
	// Live polling and the daily post-match cycle run unless turned off.
	if got := read(); !got.enabled || !got.live || got.interval != 0 {
		t.Fatalf("unexpected defaults %+v", got)
	}
	t.Setenv("MATCHFORGE_SOCCERVITAL_LIVE_ENABLED", "false")
	if got := read(); !got.enabled || got.live {
		t.Fatalf("expected manual-only SoccerVital, got %+v", got)
	}

	t.Setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "true")
	t.Setenv("MATCHFORGE_SOCCERVITAL_LIVE_ENABLED", "true")
	t.Setenv("MATCHFORGE_SOCCERVITAL_SYNC_INTERVAL", "10m")
	t.Setenv("MATCHFORGE_SOCCERVITAL_DETAILS_LIMIT", "25")
	if got, want := read(), (settings{true, true, 10 * time.Minute, 25}); got != want {
		t.Fatalf("settings = %+v, want %+v", got, want)
	}

	t.Setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "false")
	if got := read(); got.enabled || got.live || got.interval != 0 {
		t.Fatalf("expected SoccerVital completely disabled, got %+v", got)
	}
}

func TestSoccerVitalProviderPermission(t *testing.T) {
	for _, kind := range []SyncType{SyncSoccerVital, SyncSoccerVitalLive} {
		if got := syncProvider(SyncRequest{Type: kind}); got != "soccervital" {
			t.Fatalf("expected soccervital, got %q", got)
		}
	}
	if !liveSyncLane(SyncSoccerVitalLive) || liveSyncLane(SyncSoccerVital) {
		t.Fatalf("unexpected liveSyncLane classification")
	}
	if !slices.Contains(operationalProviderTypes(Config{SoccerVitalLiveEnabled: true}), SyncSoccerVitalLive) {
		t.Fatalf("expected SOCCERVITAL_LIVE in operationalProviderTypes")
	}
}

func TestSoccerVitalSyncArgs(t *testing.T) {
	for _, test := range []struct {
		request SyncRequest
		want    []string
	}{
		{
			SyncRequest{Type: SyncSoccerVital, FromDate: "2026-12-10", Date: "2026-12-11", SoccerVitalMode: "events", DetailsLimit: 15},
			[]string{"soccervital-sync", "--date", "2026-12-11", "--from-date", "2026-12-10", "--mode", "events", "--details-limit", "15"},
		},
		{SyncRequest{Type: SyncSoccerVitalLive, DetailsLimit: 5}, []string{"soccervital-live", "--live-details-limit"}},
	} {
		args, err := syncCommandArgs(test.request)
		if err != nil {
			t.Fatalf("syncCommandArgs: %v", err)
		}
		for _, expected := range test.want {
			if !slices.Contains(args, expected) {
				t.Fatalf("expected %q in %v", expected, args)
			}
		}
	}
}

func TestSoccerVitalSyncInputValidation(t *testing.T) {
	badMode := syncInput{Mode: "invalid"}
	if err := badMode.validate(SyncSoccerVital); err == nil {
		t.Fatal("expected invalid mode error")
	}
	badLimit := syncInput{DetailsLimit: 101}
	if err := badLimit.validate(SyncSoccerVital); err == nil {
		t.Fatal("expected invalid details_limit error")
	}
	good := syncInput{Mode: "results", DetailsLimit: 10, FromDate: "2026-12-10", Date: "2026-12-11"}
	if err := good.validate(SyncSoccerVital); err != nil {
		t.Fatalf("unexpected validation error: %v", err)
	}
}
