package app

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func databaseEventServer(t *testing.T, pool *pgxpool.Pool) (*App, *httptest.Server, context.CancelFunc) {
	t.Helper()
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	application := New(Config{AllowedOrigin: "http://127.0.0.1:3000", EventStreamsEnabled: true}, logger, readinessStub{}, NewPostgresProductStore(pool))
	// Delivery in this test must come from NOTIFY, not the catch-up timer.
	application.events.catchUp = time.Minute
	ctx, cancel := context.WithCancel(context.Background())
	go application.events.listen(ctx, pool, logger)
	server := httptest.NewServer(application.Handler())
	stop := func() { cancel(); application.events.close(); server.Close() }
	t.Cleanup(stop)
	return application, server, stop
}

func fixtureDayCheckpoint(t *testing.T, server *httptest.Server, day string) string {
	t.Helper()
	response, err := server.Client().Get(server.URL + "/v1/fixtures?timezone=Africa/Lagos&date=" + day)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	var body struct {
		Checkpoint string         `json:"checkpoint"`
		Groups     []FixtureGroup `json:"groups"`
	}
	if err := json.NewDecoder(response.Body).Decode(&body); err != nil || response.StatusCode != http.StatusOK {
		t.Fatalf("fixtures %d %v", response.StatusCode, err)
	}
	if len(body.Groups) != 1 || body.Groups[0].Fixtures[0].Version < 1 {
		t.Fatalf("snapshot %+v", body.Groups)
	}
	return body.Checkpoint
}

func TestProductEventStreamDatabaseDeliversCommittedChanges(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 4, 2, 15, 0, 0, 0, time.UTC)
	day, scope := "2033-04-02", dayScope(kickoff)
	fixture := eventFixture(t, pool, "Stream delivery", kickoff)
	mustExec(t, pool, `UPDATE football.product_competitions SET season_label='2033'
		WHERE competition_id=(SELECT competition_id FROM football.product_fixtures WHERE fixture_id=$1)`, fixture)
	_, server, stop := databaseEventServer(t, pool)

	// Snapshot, then a change commits before the browser subscribes.
	checkpoint := fixtureDayCheckpoint(t, server, day)
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE',home_score=0,away_score=0 WHERE fixture_id=$1`, fixture)
	_, stream := openStream(t, server, "/v1/events?scopes="+scope+"&checkpoint="+url.QueryEscape(checkpoint), nil)
	stream.next("ready")
	missed := stream.next("change")
	if !strings.Contains(missed.data, `"entity_id":"`+fixture+`"`) || !strings.Contains(missed.data, `"home_score":0`) {
		t.Fatalf("change between snapshot and subscribe lost: %+v", missed)
	}
	// A change committed while connected arrives through NOTIFY.
	mustExec(t, pool, `UPDATE football.product_fixtures SET home_score=1 WHERE fixture_id=$1`, fixture)
	live := stream.next("change")

	// The listener's database session dies; delivery continues after reconnect.
	mustExec(t, pool, `SELECT pg_terminate_backend(pid) FROM pg_stat_activity
		WHERE datname=current_database() AND query LIKE 'LISTEN %'`)
	time.Sleep(1500 * time.Millisecond)
	mustExec(t, pool, `UPDATE football.product_fixtures SET home_score=2 WHERE fixture_id=$1`, fixture)
	stream.next("change")

	// An API restart while a change commits: the client resumes from its last id.
	stop()
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='FINISHED',home_score=2,away_score=1 WHERE fixture_id=$1`, fixture)
	_, restarted, _ := databaseEventServer(t, pool)
	_, resumed := openStream(t, restarted, "/v1/events?scopes="+scope, http.Header{"Last-Event-Id": {live.id}})
	resumed.next("ready")
	resumed.next("change")
	final := resumed.next("change")
	if !strings.Contains(final.data, `"FINISHED"`) {
		t.Fatalf("change during restart lost: %+v", final)
	}
}
