package app

import (
	"context"
	"football-forecasting/go/api/internal/testdb"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestAccessDeniedBackoffGrowsAndCaps(t *testing.T) {
	for streak, want := range map[int]time.Duration{
		0: 0, 2: 0, 3: 15 * time.Minute, 4: 30 * time.Minute, 7: 4 * time.Hour,
		8: 6 * time.Hour, 500: 6 * time.Hour,
	} {
		if got := accessDeniedBackoff(streak); got != want {
			t.Fatalf("accessDeniedBackoff(%d) = %s, want %s", streak, got, want)
		}
	}
}

func TestCoolingUntilFollowsTheNewestRefusalStreak(t *testing.T) {
	now := time.Date(2026, 12, 5, 12, 0, 0, 0, time.UTC)
	at := func(ago time.Duration, denied bool) finishedRun { return finishedRun{now.Add(-ago), denied} }
	broken := []finishedRun{at(time.Minute, true), at(2*time.Minute, false), at(3*time.Minute, true)}
	if until := coolingUntil(broken, now); !until.IsZero() {
		t.Fatalf("a non-refusal breaks the streak: %s", until)
	}
	streak := []finishedRun{at(40*time.Second, true), at(50*time.Second, true), at(time.Minute, true), at(time.Hour, false)}
	if until, want := coolingUntil(streak, now), now.Add(-40*time.Second+accessDeniedBaseBackoff); !until.Equal(want) {
		t.Fatalf("three refusals wait the base backoff: %s, want %s", until, want)
	}
	if until := coolingUntil(streak, now.Add(time.Hour)); !until.IsZero() {
		t.Fatalf("an elapsed cooldown allows a retry: %s", until)
	}
	if until := coolingUntil(append([]finishedRun{at(time.Second, false)}, streak...), now); !until.IsZero() {
		t.Fatalf("a success resets the cooldown: %s", until)
	}
}

func TestDatabaseProviderAccessCooldownReadsSyncRuns(t *testing.T) {
	url := testdb.URL(t)
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	pool, err := pgxpool.New(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	defer pool.Close()
	until, err := providerAccessCoolingUntil(ctx, pool, SyncPitchAPI, time.Now())
	if err != nil || !until.IsZero() {
		t.Fatalf("no refusals, no cooldown: %s %v", until, err)
	}
}
