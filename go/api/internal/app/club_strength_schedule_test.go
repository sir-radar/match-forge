package app

import (
	"context"
	"log/slog"
	"slices"
	"testing"
	"time"
)

type stubClubStrengthSyncRunner struct {
	scheduleRunner
	runs   map[string]SyncRun
	starts []SyncRequest
}

func (s *stubClubStrengthSyncRunner) Start(_ context.Context, request SyncRequest) (SyncRun, error) {
	s.starts = append(s.starts, request)
	run := SyncRun{ID: storageScheduleID(request.Type, request.Date), Type: request.Type, Status: string(SyncRunSucceeded)}
	s.runs[run.ID] = run
	return run, nil
}

func (s *stubClubStrengthSyncRunner) Get(_ context.Context, id string) (SyncRun, error) {
	if run, ok := s.runs[id]; ok {
		return run, nil
	}
	return SyncRun{}, errSyncRunNotFound
}

func TestNextClubStrengthSyncIsTwoThirtyInLagosWhateverTheHostZone(t *testing.T) {
	tests := []struct {
		name string
		now  time.Time
		want time.Time
	}{
		{
			name: "before 02:30 Lagos",
			now:  time.Date(2026, 12, 17, 1, 29, 0, 0, time.UTC), // 02:29 Lagos
			want: time.Date(2026, 12, 17, 1, 30, 0, 0, time.UTC), // 02:30 Lagos
		},
		{
			name: "at 02:30 Lagos rolls to next day",
			now:  time.Date(2026, 12, 17, 1, 30, 0, 0, time.UTC), // 02:30 Lagos
			want: time.Date(2026, 12, 18, 1, 30, 0, 0, time.UTC), // next 02:30 Lagos
		},
		{
			name: "host zone offset ignored",
			now:  time.Date(2026, 12, 17, 20, 0, 0, 0, time.FixedZone("EST", -5*3600)), // 02:00+1d Lagos
			want: time.Date(2026, 12, 18, 1, 30, 0, 0, time.UTC),
		},
	}
	for _, tc := range tests {
		got := nextClubStrengthSync(tc.now)
		if !got.Equal(tc.want) || got.In(fullSyncScheduleLocation).Format("15:04") != "02:30" {
			t.Fatalf("%s: got %v (%s), want %v", tc.name, got, got.In(fullSyncScheduleLocation).Format("15:04"), tc.want)
		}
	}
}

func TestDailyClubStrengthSyncStartsOncePerLagosDay(t *testing.T) {
	runner := &stubClubStrengthSyncRunner{runs: map[string]SyncRun{}}
	app := NewWithSyncRunner(
		Config{ClubStrengthScheduleEnabled: true},
		slog.New(slog.DiscardHandler),
		readinessStub{},
		unavailableProductStore{},
		runner,
	)

	// 02:29 Lagos: too early
	app.startDailyClubStrengthSync(t.Context(), time.Date(2026, 12, 17, 1, 29, 0, 0, time.UTC))
	if len(runner.starts) != 0 {
		t.Fatalf("started before 02:30 Lagos: %+v", runner.starts)
	}

	// 02:30 Lagos: starts once
	app.startDailyClubStrengthSync(t.Context(), time.Date(2026, 12, 17, 1, 30, 0, 0, time.UTC))
	if len(runner.starts) != 1 || runner.starts[0].Type != SyncClubStrength {
		t.Fatalf("expected 1 SyncClubStrength start, got %+v", runner.starts)
	}

	// 03:00 Lagos same day: already recorded, does not duplicate
	app.startDailyClubStrengthSync(t.Context(), time.Date(2026, 12, 17, 2, 0, 0, 0, time.UTC))
	if len(runner.starts) != 1 {
		t.Fatalf("expected no duplicate start, got %+v", runner.starts)
	}

	// 08:00 Lagos next day (5h30m late > 5h catchup): skipped
	app.startDailyClubStrengthSync(t.Context(), time.Date(2026, 12, 18, 7, 0, 0, 0, time.UTC))
	if len(runner.starts) != 1 {
		t.Fatalf("expected missed catchup window to skip, got %+v", runner.starts)
	}
}

func TestClubStrengthCommandArgsAndScheduleSwitch(t *testing.T) {
	args, err := syncCommandArgs(SyncRequest{Type: SyncClubStrength, Date: "2026-12-17"})
	if err != nil {
		t.Fatalf("syncCommandArgs error: %v", err)
	}
	want := []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli", "club-strength-sync", "--provider", "statsultra"}
	if !slices.Equal(args, want) {
		t.Fatalf("args = %v, want %v", args, want)
	}

	t.Setenv("DATABASE_URL", "test-database-url")
	t.Setenv("POSTGRES_ADDR", "127.0.0.1:1")
	t.Setenv("REDIS_ADDR", "127.0.0.1:2")
	t.Setenv("MATCHFORGE_OPERATIONAL_SYNC_INTERVAL", "5m")
	t.Setenv("MATCHFORGE_CLUB_STRENGTH_SCHEDULE", "off")
	cfg, err := ConfigFromEnv("test")
	if err != nil || cfg.ClubStrengthScheduleEnabled {
		t.Fatalf("expected ClubStrengthScheduleEnabled=false when off, got %v (err=%v)", cfg.ClubStrengthScheduleEnabled, err)
	}
}

func TestOptaPowerRankingsDailySchedule(t *testing.T) {
	// 07:29 Africa/Lagos == 06:29 UTC: not due yet; next run is 06:30 UTC (07:30 Lagos).
	before := time.Date(2026, 12, 17, 6, 29, 0, 0, time.UTC)
	slot := optaPowerRankingsSlot(before)
	if !slot.Equal(time.Date(2026, 12, 17, 6, 30, 0, 0, time.UTC)) {
		t.Fatalf("opta slot = %v, want 2026-12-17 06:30 UTC", slot)
	}
	if next := nextOptaPowerRankingsSync(before); !next.Equal(slot) {
		t.Fatalf("nextOptaPowerRankingsSync(before) = %v, want %v", next, slot)
	}

	runner := &stubClubStrengthSyncRunner{
		runs: map[string]SyncRun{},
	}
	app := NewWithSyncRunner(
		Config{
			OptaPowerRankingsScheduleEnabled:  true,
			OptaPowerRankingsScheduleHour:     7,
			OptaPowerRankingsScheduleMinute:   30,
			OptaPowerRankingsScheduleTimezone: "Africa/Lagos",
		},
		slog.New(slog.DiscardHandler),
		readinessStub{},
		unavailableProductStore{},
		runner,
	)

	app.startDailyOptaPowerRankingsSync(t.Context(), before)
	if len(runner.starts) != 0 {
		t.Fatalf("expected no start before 07:30 Lagos, got %+v", runner.starts)
	}

	// 07:35 Africa/Lagos == 06:35 UTC: due within catch-up window.
	due := time.Date(2026, 12, 17, 6, 35, 0, 0, time.UTC)
	app.startDailyOptaPowerRankingsSync(t.Context(), due)
	if len(runner.starts) != 1 || runner.starts[0].Type != SyncOptaPowerRankings {
		t.Fatalf("expected 1 SyncOptaPowerRankings start, got %+v", runner.starts)
	}

	// Second check same day does not duplicate.
	app.startDailyOptaPowerRankingsSync(t.Context(), due.Add(10*time.Minute))
	if len(runner.starts) != 1 {
		t.Fatalf("expected no duplicate Opta start, got %+v", runner.starts)
	}

	args, err := syncCommandArgs(SyncRequest{Type: SyncOptaPowerRankings, Date: "2026-12-17"})
	if err != nil {
		t.Fatalf("syncCommandArgs error: %v", err)
	}
	want := []string{
		".tools/bin/uv", "run", "python", "-m", "football.product.cli",
		"opta-power-rankings-sync", "--scheduled-for", "2026-12-17T06:30:00+00:00",
	}
	if !slices.Equal(args, want) {
		t.Fatalf("args = %v, want %v", args, want)
	}

	t.Setenv("DATABASE_URL", "test-database-url")
	t.Setenv("POSTGRES_ADDR", "127.0.0.1:1")
	t.Setenv("REDIS_ADDR", "127.0.0.1:2")
	t.Setenv("MATCHFORGE_OPERATIONAL_SYNC_INTERVAL", "5m")
	t.Setenv("MATCHFORGE_OPTA_POWER_RANKINGS_SCHEDULE", "off")
	cfg, err := ConfigFromEnv("test")
	if err != nil || cfg.OptaPowerRankingsScheduleEnabled {
		t.Fatalf("expected OptaPowerRankingsScheduleEnabled=false when off, got %v (err=%v)", cfg.OptaPowerRankingsScheduleEnabled, err)
	}
}
