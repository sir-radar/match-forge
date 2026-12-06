package app

import (
	"context"
	"github.com/jackc/pgx/v5/pgxpool"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"
)

// V3 R06: NOTIFY is only a hint. A change committed while the listener is down
// is still delivered, by the catch-up reread of the committed log.
func TestProductEventStreamDatabaseCatchUpDeliversChangesMissedByNotify(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 5, 7, 15, 0, 0, 0, time.UTC)
	scope := dayScope(kickoff)
	fixture := eventFixture(t, pool, "Lost wakeup", kickoff)
	application, server, _ := databaseEventServer(t, pool)
	application.events.catchUp = 300 * time.Millisecond
	_, stream := openStream(t, server, "/v1/events?scopes="+scope, nil)
	stream.next("ready")

	mustExec(t, pool, `SELECT pg_terminate_backend(pid) FROM pg_stat_activity
		WHERE datname=current_database() AND query LIKE 'LISTEN %'`)
	// Commit inside the reconnect window: no listener receives this NOTIFY.
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE',home_score=0,away_score=0 WHERE fixture_id=$1`, fixture)
	missed := stream.next("change")
	if !strings.Contains(missed.data, `"entity_id":"`+fixture+`"`) {
		t.Fatalf("change missed by NOTIFY was not caught up: %+v", missed)
	}
}

// publishAndPruneConcurrently commits score changes on every fixture while
// retention repeatedly ages and prunes the scope's events.
func publishAndPruneConcurrently(t *testing.T, pool *pgxpool.Pool, scope string, fixtures []string) {
	t.Helper()
	var wg sync.WaitGroup
	for _, fixture := range fixtures {
		wg.Add(1)
		go func(fixture string) {
			defer wg.Done()
			for score := 1; score <= 15; score++ {
				if _, err := pool.Exec(context.Background(),
					`UPDATE football.product_fixtures SET status='LIVE',home_score=$2,away_score=0 WHERE fixture_id=$1`,
					fixture, score); err != nil {
					t.Error(err)
					return
				}
			}
		}(fixture)
	}
	wg.Add(1)
	go func() {
		defer wg.Done()
		for range 5 {
			if _, err := pool.Exec(context.Background(),
				`UPDATE football.product_events SET published_at=published_at-interval '3 days' WHERE scope=$1`, scope); err != nil {
				t.Error(err)
				return
			}
			if _, err := pruneProductEvents(context.Background(), pool, 48*time.Hour, 1000); err != nil {
				t.Error(err)
				return
			}
			time.Sleep(20 * time.Millisecond)
		}
	}()
	wg.Wait()
}

// V3 R06: retention pruning while publishers commit never skips silently. A
// client behind the retained window gets an explicit reset, then live changes,
// and the retained log stays gapless.
func TestProductEventStreamDatabaseResetUnderConcurrentPublishers(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 5, 8, 15, 0, 0, 0, time.UTC)
	scope := dayScope(kickoff)
	fixtures := []string{
		eventFixture(t, pool, "Reset load A", kickoff),
		eventFixture(t, pool, "Reset load B", kickoff.Add(time.Hour)),
		eventFixture(t, pool, "Reset load C", kickoff.Add(2*time.Hour)),
	}
	_, server, _ := databaseEventServer(t, pool)
	_, first := openStream(t, server, "/v1/events?scopes="+scope, nil)
	first.next("ready")
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE',home_score=0,away_score=0 WHERE fixture_id=$1`, fixtures[0])
	behind := first.next("change")
	first.closing()

	publishAndPruneConcurrently(t, pool, scope, fixtures)

	retainedAfter := queryInt(t, pool, `SELECT retained_after FROM football.product_event_streams WHERE scope=$1`, scope)
	if retainedAfter < 2 {
		t.Fatalf("pruning did not advance the retained window: %d", retainedAfter)
	}
	gaps := queryInt(t, pool, `SELECT count(*) FROM (
		SELECT stream_offset - lag(stream_offset) OVER (ORDER BY stream_offset) AS step
		  FROM football.product_events WHERE scope=$1) s WHERE step <> 1`, scope)
	if gaps != 0 {
		t.Fatalf("retained log has %d offset gaps", gaps)
	}

	_, resumed := openStream(t, server, "/v1/events?scopes="+scope, http.Header{"Last-Event-Id": {behind.id}})
	resumed.next("ready")
	reset := resumed.next("reset")
	if !strings.Contains(reset.data, `"retention_gap"`) {
		t.Fatalf("client behind the window must be reset: %+v", reset)
	}
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='FINISHED',home_score=16,away_score=0 WHERE fixture_id=$1`, fixtures[1])
	after := resumed.next("change")
	if !strings.Contains(after.data, `"entity_id":"`+fixtures[1]+`"`) {
		t.Fatalf("live change after reset: %+v", after)
	}
}
