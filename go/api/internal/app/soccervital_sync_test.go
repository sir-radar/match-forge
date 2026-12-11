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

	// Safe defaults: provider enabled for manual triggers, no unintended background polling.
	defaults, err := ConfigFromEnv("test")
	if err != nil {
		t.Fatalf("ConfigFromEnv defaults: %v", err)
	}
	if !defaults.SoccerVitalEnabled || defaults.SoccerVitalLiveEnabled || defaults.SoccerVitalSyncInterval != 0 {
		t.Fatalf("expected safe manual-only defaults, got %+v", defaults)
	}

	t.Setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "true")
	t.Setenv("MATCHFORGE_SOCCERVITAL_LIVE_ENABLED", "true")
	t.Setenv("MATCHFORGE_SOCCERVITAL_SYNC_INTERVAL", "10m")
	t.Setenv("MATCHFORGE_SOCCERVITAL_DETAILS_LIMIT", "25")

	cfg, err := ConfigFromEnv("test")
	if err != nil {
		t.Fatalf("ConfigFromEnv: %v", err)
	}
	if !cfg.SoccerVitalEnabled || !cfg.SoccerVitalLiveEnabled {
		t.Fatalf("expected SoccerVital enabled and live enabled, got %+v", cfg)
	}
	if cfg.SoccerVitalSyncInterval != 10*time.Minute {
		t.Fatalf("expected 10m sync interval, got %v", cfg.SoccerVitalSyncInterval)
	}
	if cfg.SoccerVitalDetailsLimit != 25 {
		t.Fatalf("expected details limit 25, got %d", cfg.SoccerVitalDetailsLimit)
	}

	t.Setenv("MATCHFORGE_SOCCERVITAL_ENABLED", "false")
	disabled, err := ConfigFromEnv("test")
	if err != nil {
		t.Fatalf("ConfigFromEnv disabled: %v", err)
	}
	if disabled.SoccerVitalEnabled || disabled.SoccerVitalLiveEnabled || disabled.SoccerVitalSyncInterval != 0 {
		t.Fatalf("expected SoccerVital completely disabled, got %+v", disabled)
	}
}

func TestSoccerVitalProviderPermissionAndSyncArgs(t *testing.T) {
	if got := syncProvider(SyncRequest{Type: SyncSoccerVital}); got != "soccervital" {
		t.Fatalf("expected soccervital, got %q", got)
	}
	if got := syncProvider(SyncRequest{Type: SyncSoccerVitalLive}); got != "soccervital" {
		t.Fatalf("expected soccervital, got %q", got)
	}
	if !liveSyncLane(SyncSoccerVitalLive) || liveSyncLane(SyncSoccerVital) {
		t.Fatalf("unexpected liveSyncLane classification")
	}
	if !slices.Contains(operationalProviderTypes(Config{SoccerVitalLiveEnabled: true}), SyncSoccerVitalLive) {
		t.Fatalf("expected SOCCERVITAL_LIVE in operationalProviderTypes")
	}

	args, err := syncCommandArgs(SyncRequest{
		Type:            SyncSoccerVital,
		FromDate:        "2026-12-10",
		Date:            "2026-12-11",
		SoccerVitalMode: "events",
		DetailsLimit:    15,
	})
	if err != nil {
		t.Fatalf("syncCommandArgs: %v", err)
	}
	for _, expected := range []string{"soccervital-sync", "--date", "2026-12-11", "--from-date", "2026-12-10", "--mode", "events", "--details-limit", "15"} {
		if !slices.Contains(args, expected) {
			t.Fatalf("expected %q in %v", expected, args)
		}
	}

	liveArgs, err := syncCommandArgs(SyncRequest{Type: SyncSoccerVitalLive, DetailsLimit: 5})
	if err != nil {
		t.Fatalf("syncCommandArgs live: %v", err)
	}
	if !slices.Contains(liveArgs, "soccervital-live") || !slices.Contains(liveArgs, "--live-details-limit") {
		t.Fatalf("unexpected live args %v", liveArgs)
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
