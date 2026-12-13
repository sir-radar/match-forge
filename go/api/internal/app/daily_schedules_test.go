package app

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"
)

// utcSlot is the latest daily opening of hour:minute UTC, as the schedules compute it.
func utcSlot(now time.Time, offset time.Duration) time.Time {
	return now.UTC().Add(-offset).Truncate(24 * time.Hour).Add(offset)
}

func TestSyncLaneClaimsDatabaseSoccerVitalPostMatchRunsOncePerDay(t *testing.T) {
	fixture := newLaneClaimsFixture(t)
	pool, ctx := fixture.runner.pool, context.Background()
	due := func(want bool, state string) {
		t.Helper()
		got, err := soccerVitalPostMatchIsDue(ctx, pool)
		if err != nil || got != want {
			t.Fatalf("%s: due = %v (%v), want %v", state, got, err, want)
		}
	}
	mustExec(t, pool, `DELETE FROM football.product_sync_runs WHERE sync_type='SOCCERVITAL_SYNC'`)
	slot := utcSlot(time.Now(), 150*time.Minute)
	finish := func(status string, requested time.Time) {
		t.Helper()
		run, err := fixture.enqueueRequest(SyncRequest{Type: SyncSoccerVital, SoccerVitalMode: soccerVitalPostMatchMode})
		if err != nil {
			t.Fatal(err)
		}
		mustExec(t, pool, `UPDATE football.product_sync_runs SET status=$2, requested_at=$3,
			started_at=$3, finished_at=$3, error_message=CASE WHEN $2='FAILED' THEN 'test' END WHERE run_id=$1`,
			run, status, requested)
		mustExec(t, pool, `DELETE FROM football.product_sync_run_lane_claims WHERE run_id=$1`, run)
	}
	due(true, "no run yet")
	finish("SUCCEEDED", slot.Add(-time.Hour))
	due(true, "yesterday's run")
	if time.Since(slot) < 40*time.Minute {
		t.Skip("today's slot has only just opened")
	}
	finish("FAILED", slot.Add(time.Minute))
	due(true, "a failed run is retried")
	finish("FAILED", time.Now())
	due(false, "a run that just failed waits")
	mustExec(t, pool, `UPDATE football.product_sync_runs SET requested_at=$1, started_at=$1, finished_at=$1
		WHERE sync_type='SOCCERVITAL_SYNC' AND status='FAILED'`, slot.Add(2*time.Minute))
	finish("SUCCEEDED", slot.Add(3*time.Minute))
	due(false, "today's cycle is complete")
}

func TestSyncLaneClaimsDatabaseOfficialScopesShareOneDailySlot(t *testing.T) {
	fixture := newLaneClaimsFixture(t)
	pool, ctx := fixture.runner.pool, context.Background()
	var slot time.Time
	if err := pool.QueryRow(ctx, "SELECT "+officialDailySlot("statement_timestamp()")).Scan(&slot); err != nil {
		t.Fatal(err)
	}
	if want := utcSlot(time.Now(), 6*time.Hour); !slot.Equal(want) {
		t.Fatalf("slot = %s, want 07:00 Africa/Lagos at %s", slot, want)
	}
	next := func(runs string) time.Time {
		t.Helper()
		var due time.Time
		// The schedule's own expression over a scope and a run history held in CTEs.
		err := pool.QueryRow(ctx, `WITH s AS (SELECT 'daily_fa'::text AS publisher_code, 'league'::text AS scope_code,
				'ENABLED'::text AS status, 24 AS schedule_interval_hours, $1::timestamptz AS updated_at)
			SELECT due.next_due_at FROM s `+strings.ReplaceAll(officialScopeRuns, "football.product_sync_runs r", "("+runs+") r"), slot.Add(-72*time.Hour)).Scan(&due)
		if err != nil {
			t.Fatal(err)
		}
		return due
	}
	run := func(status string, at time.Time) string {
		return `SELECT gen_random_uuid() AS run_id, 'OFFICIAL_SOURCES'::text AS sync_type, '` + status + `'::text AS status,
			'{"source_operation":"sync","source":"daily_fa","official_scope":"league"}'::jsonb AS parameters,
			'` + at.Format(time.RFC3339Nano) + `'::timestamptz AS requested_at, NULL::timestamptz AS finished_at,
			NULL::text AS error_message`
	}
	yesterday, today := run("SUCCEEDED", slot.Add(-5*time.Hour)), slot.Add(time.Minute)
	for _, test := range []struct {
		name, runs string
		want       time.Time
	}{
		{"succeeded yesterday", yesterday, slot},
		{"succeeded today", yesterday + " UNION ALL " + run("SUCCEEDED", today), slot.Add(24 * time.Hour)},
		{"failed once today", yesterday + " UNION ALL " + run("FAILED", today), today.Add(30 * time.Minute)},
		{"failed twice today", yesterday + " UNION ALL " + run("FAILED", today) + " UNION ALL " + run("FAILED", today), today.Add(2 * time.Hour)},
		{"failed three times today", yesterday + " UNION ALL " + run("FAILED", today) + " UNION ALL " + run("FAILED", today) +
			" UNION ALL " + run("FAILED", today), slot.Add(24 * time.Hour)},
		{"failed yesterday", run("SUCCEEDED", slot.Add(-40*time.Hour)) + " UNION ALL " + run("FAILED", slot.Add(-9*time.Hour)), slot},
	} {
		if got := next(test.runs); !got.Equal(test.want) {
			t.Errorf("%s: next due %s, want %s", test.name, got, test.want)
		}
	}
}

func TestSyncLaneClaimsDatabaseReportsDailyCycles(t *testing.T) {
	fixture := newLaneClaimsFixture(t)
	pool, ctx := fixture.runner.pool, context.Background()
	mustExec(t, pool, `INSERT INTO football.product_sync_runs (run_id, sync_type, status, parameters, summary, log_path,
			requested_at, started_at, finished_at)
		VALUES (gen_random_uuid(), 'SOCCERVITAL_SYNC', 'SUCCEEDED', '{"mode":"post_match"}',
			'{"matchday":"2026-12-12","matches_processed":471,"backlog":3}', 'cycle.log',
			clock_timestamp(), clock_timestamp(), clock_timestamp())`)
	snapshot, err := fixture.runner.LiveSyncProviders(ctx, time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	var providers []struct {
		Provider  string
		PostMatch *struct {
			LastMatchday string                                  `json:"last_matchday"`
			LastRun      struct{ Backlog, MatchesProcessed int } `json:"last_run"`
		} `json:"post_match"`
	}
	if err = json.Unmarshal(snapshot.providers, &providers); err != nil {
		t.Fatal(err)
	}
	for _, provider := range providers {
		if (provider.Provider == "soccervital") != (provider.PostMatch != nil) {
			t.Fatalf("post-match cycle on %s: %+v", provider.Provider, provider.PostMatch)
		}
		if provider.PostMatch != nil && (provider.PostMatch.LastMatchday != "2026-12-12" || provider.PostMatch.LastRun.Backlog != 3) {
			t.Fatalf("post-match cycle = %+v", provider.PostMatch)
		}
	}
	// No enabled scope: the cycle is reported empty, never complete.
	var cycle struct {
		Scopes, Succeeded int
		CompletedAt       *time.Time `json:"completed_at"`
	}
	var payload []byte
	if err = pool.QueryRow(ctx, officialDailyCycle()).Scan(&payload); err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(payload, &cycle); err != nil || cycle.Succeeded != 0 || cycle.CompletedAt != nil {
		t.Fatalf("official daily cycle = %s (%v)", payload, err)
	}
}
