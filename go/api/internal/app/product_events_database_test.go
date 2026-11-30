package app

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

type storedEvent struct {
	Offset   int64
	EntityID string
	Version  int64
	Previous *int64
	Changes  []string
	Payload  map[string]any
}

func scopeEvents(t *testing.T, pool *pgxpool.Pool, scope string) []storedEvent {
	t.Helper()
	rows, err := pool.Query(context.Background(), `SELECT stream_offset, entity_id::text, entity_version,
		previous_version, changes, payload FROM football.product_events WHERE scope=$1 ORDER BY stream_offset`, scope)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	events := []storedEvent{}
	for rows.Next() {
		var event storedEvent
		if err := rows.Scan(&event.Offset, &event.EntityID, &event.Version, &event.Previous, &event.Changes, &event.Payload); err != nil {
			t.Fatal(err)
		}
		events = append(events, event)
	}
	return events
}

type sqlStep struct {
	query string
	args  []any
}

// runTx runs steps in one transaction and commits or rolls back.
func runTx(t *testing.T, pool *pgxpool.Pool, commit bool, steps ...sqlStep) {
	t.Helper()
	ctx := context.Background()
	tx, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = tx.Rollback(ctx) }()
	for _, step := range steps {
		if _, err := tx.Exec(ctx, step.query, step.args...); err != nil {
			t.Fatal(err)
		}
	}
	if commit {
		if err := tx.Commit(ctx); err != nil {
			t.Fatal(err)
		}
	}
}

func requireEvent(t *testing.T, event storedEvent, offset, version int64, changes ...string) {
	t.Helper()
	previous := version - 1
	if event.Offset != offset || event.Version != version || !slices.Equal(event.Changes, changes) ||
		(previous == 0) != (event.Previous == nil) || (event.Previous != nil && *event.Previous != previous) {
		t.Fatalf("event %+v, want offset %d version %d changes %v", event, offset, version, changes)
	}
}

func requireCount(t *testing.T, events []storedEvent, count int) {
	t.Helper()
	if len(events) != count {
		t.Fatalf("%d events, want %d: %+v", len(events), count, events)
	}
}

func eventFixture(t *testing.T, pool *pgxpool.Pool, name string, kickoff time.Time) string {
	t.Helper()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, name)
	return seedFixtureForSeason(t, pool, competition, home, away, season, kickoff)
}

func dayScope(kickoff time.Time) string {
	return "fixtures:" + kickoff.In(time.FixedZone("Africa/Lagos", 3600)).Format("2006-01-02")
}

func TestProductEventsDatabaseCommitRollbackAndRepeat(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 3, 4, 15, 0, 0, 0, time.UTC)
	scope := dayScope(kickoff)
	fixture := eventFixture(t, pool, "Event commit", kickoff)
	events := scopeEvents(t, pool, scope)
	requireCount(t, events, 1)
	requireEvent(t, events[0], 1, 1, "created")

	runTx(t, pool, false, sqlStep{`UPDATE football.product_fixtures SET status='LIVE' WHERE fixture_id=$1`, []any{fixture}})
	requireCount(t, scopeEvents(t, pool, scope), 1)

	// Observed zero stays zero; an identical repeat publishes nothing.
	update := `UPDATE football.product_fixtures SET status='LIVE',home_score=0,away_score=0 WHERE fixture_id=$1`
	mustExec(t, pool, update, fixture)
	mustExec(t, pool, update, fixture)
	events = scopeEvents(t, pool, scope)
	requireCount(t, events, 2)
	requireEvent(t, events[1], 2, 2, "score", "status")
	if score, ok := events[1].Payload["home_score"]; !ok || score != float64(0) {
		t.Fatalf("zero score lost: %+v", events[1].Payload)
	}

	// Several writes in one transaction publish one event with merged changes.
	runTx(t, pool, true,
		sqlStep{`UPDATE football.product_fixtures SET home_score=1 WHERE fixture_id=$1`, []any{fixture}},
		sqlStep{`UPDATE football.product_fixtures SET venue='Ground' WHERE fixture_id=$1`, []any{fixture}})
	events = scopeEvents(t, pool, scope)
	requireCount(t, events, 3)
	requireEvent(t, events[2], 3, 3, "details", "score")
}

func TestProductEventsDatabaseOffsetsFollowCommitOrder(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	kickoff := time.Date(2033, 3, 5, 15, 0, 0, 0, time.UTC)
	scope := dayScope(kickoff)
	first := eventFixture(t, pool, "Order first", kickoff)
	second := eventFixture(t, pool, "Order second", kickoff)

	// The transaction that started first commits last and must get the later offset.
	// Fixture updates already serialize on the identity lock, so the early writer
	// publishes a result-recovery outcome for the same day instead.
	early, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = early.Rollback(ctx) }()
	if _, err = early.Exec(ctx, `INSERT INTO football.product_result_recovery_state(
		fixture_id,provider_code,purpose,outcome,first_checked_at,last_checked_at,next_check_at)
		VALUES($1,'fotmob','RECOVERY','NOT_RETURNED',now(),now(),now()+interval '1 hour')`, first); err != nil {
		t.Fatal(err)
	}
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE' WHERE fixture_id=$1`, second)
	if err = early.Commit(ctx); err != nil {
		t.Fatal(err)
	}
	events := scopeEvents(t, pool, scope)
	requireCount(t, events, 4)
	if events[2].EntityID != second || events[3].EntityID != first {
		t.Fatalf("offsets must follow commit order: %+v", events)
	}
	updateConcurrently(t, pool, kickoff, 12, 3)
	requireGaplessScope(t, pool, scope)
}

// updateConcurrently changes several fixtures of one day from parallel writers.
func updateConcurrently(t *testing.T, pool *pgxpool.Pool, kickoff time.Time, fixtures, updates int) {
	t.Helper()
	ids := make([]string, fixtures)
	for index := range ids {
		ids[index] = eventFixture(t, pool, fmt.Sprintf("Concurrent %d", index), kickoff)
	}
	var group sync.WaitGroup
	errs := make(chan error, fixtures*updates)
	for _, fixture := range ids {
		group.Go(func() {
			for score := range updates {
				_, err := pool.Exec(context.Background(), `UPDATE football.product_fixtures SET status='LIVE',home_score=$2,away_score=0 WHERE fixture_id=$1`, fixture, score)
				errs <- err
			}
		})
	}
	group.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
}

func requireGaplessScope(t *testing.T, pool *pgxpool.Pool, scope string) {
	t.Helper()
	events := scopeEvents(t, pool, scope)
	for index, event := range events {
		if event.Offset != int64(index+1) {
			t.Fatalf("gap or duplicate at %d: %+v", index, event)
		}
	}
	if head := queryInt(t, pool, `SELECT head_offset FROM football.product_event_streams WHERE scope=$1`, scope); head != len(events) {
		t.Fatalf("head %d for %d events", head, len(events))
	}
	if backwards := queryInt(t, pool, `SELECT count(*) FROM (SELECT published_at < lag(published_at) OVER (ORDER BY stream_offset) AS backwards
		FROM football.product_events WHERE scope=$1) checked WHERE backwards`, scope); backwards != 0 {
		t.Fatalf("%d offsets published before their predecessor", backwards)
	}
}

func TestProductEventsDatabaseKickoffMovePublishesBothDays(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 3, 6, 15, 0, 0, 0, time.UTC)
	moved := kickoff.Add(48 * time.Hour)
	fixture := eventFixture(t, pool, "Kickoff move", kickoff)
	mustExec(t, pool, `UPDATE football.product_fixtures SET kickoff_at=$2 WHERE fixture_id=$1`, fixture, moved)
	before, after := scopeEvents(t, pool, dayScope(kickoff)), scopeEvents(t, pool, dayScope(moved))
	if len(before) != 2 || len(after) != 1 || before[1].Version != 2 || after[0].Version != 2 ||
		!slices.Contains(after[0].Changes, "kickoff") {
		t.Fatalf("cross-day move: before=%+v after=%+v", before, after)
	}
}

func TestProductEventsDatabaseStaleWorkerPublishesNothing(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	kickoff := time.Date(2033, 3, 7, 15, 0, 0, 0, time.UTC)
	fixture := eventFixture(t, pool, "Stale worker", kickoff)
	run := "00000000-0000-4000-8000-00000000e001"
	mustExec(t, pool, `INSERT INTO football.product_sync_runs(run_id,sync_type,status,parameters,requested_at,started_at,finished_at,worker_id,heartbeat_at,error_message)
		VALUES($1,'FOTMOB_SYNC','FAILED','{}',now(),now(),now(),'old-worker',now(),'lease lost')`, run)
	tx, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if _, err = tx.Exec(ctx, `SELECT set_config('matchforge.sync_run_id',$1,true), set_config('matchforge.sync_worker_id','old-worker',true)`, run); err != nil {
		t.Fatal(err)
	}
	_, err = tx.Exec(ctx, `UPDATE football.product_fixtures SET status='FINISHED',home_score=2,away_score=1 WHERE fixture_id=$1`, fixture)
	var pgErr *pgconn.PgError
	if !errors.As(err, &pgErr) || pgErr.Code != "55000" {
		t.Fatalf("fenced worker write must fail: %v", err)
	}
	_ = tx.Rollback(ctx)
	if events := scopeEvents(t, pool, dayScope(kickoff)); len(events) != 1 {
		t.Fatalf("fenced worker published: %+v", events)
	}
}

func TestProductEventsDatabaseFreshnessOnlyForServedInPlayObservation(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 3, 8, 15, 0, 0, 0, time.UTC)
	scope := dayScope(kickoff)
	fixture := eventFixture(t, pool, "Freshness", kickoff)
	_, snapshot := seedFixtureRepairSource(t, pool)
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE',home_score=1,away_score=0 WHERE fixture_id=$1`, fixture)
	mustExec(t, pool, `INSERT INTO football.product_provider_fixture_observations(
		semantic_sha256,provider_code,provider_match_id,provider_competition_id,canonical_fixture_id,
		source_snapshot_id,kickoff_at,canonical_status,home_score,away_score,observed_at,last_fetched_at,stale_after)
		VALUES(encode(sha256(convert_to($1::text,'UTF8')),'hex'),'fotmob',$1::text,'league',$1::uuid,$2,$3,'LIVE',1,0,now(),now(),now()+interval '1 minute')`,
		fixture, snapshot, kickoff)
	refresh := `UPDATE football.product_provider_fixture_observations SET last_fetched_at=now(), stale_after=stale_after+interval '30 seconds' WHERE canonical_fixture_id=$1`
	mustExec(t, pool, refresh, fixture)
	events := scopeEvents(t, pool, scope)
	last := events[len(events)-1]
	if !slices.Equal(last.Changes, []string{"freshness"}) || last.Payload["stale_after"] == nil {
		t.Fatalf("freshness event: %+v", events)
	}
	// A fetch that does not extend the deadline is contact, not a change.
	mustExec(t, pool, `UPDATE football.product_provider_fixture_observations SET last_fetched_at=now() WHERE canonical_fixture_id=$1`, fixture)
	// A finished fixture's observation refresh publishes nothing.
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='FINISHED' WHERE fixture_id=$1`, fixture)
	count := len(scopeEvents(t, pool, scope))
	mustExec(t, pool, refresh, fixture)
	if got := len(scopeEvents(t, pool, scope)); got != count {
		t.Fatalf("non-served refresh published: %d -> %d", count, got)
	}
}

func TestProductEventsDatabaseRetentionPrunesOnlyTheLog(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 3, 9, 15, 0, 0, 0, time.UTC)
	scope := dayScope(kickoff)
	fixture := eventFixture(t, pool, "Retention", kickoff)
	for score := range 4 {
		mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE',home_score=$2,away_score=0 WHERE fixture_id=$1`, fixture, score)
	}
	mustExec(t, pool, `UPDATE football.product_events SET published_at=published_at-interval '3 days'
		WHERE scope=$1 AND stream_offset<=3`, scope)
	removed, err := pruneProductEvents(context.Background(), pool, 48*time.Hour, 1000)
	if err != nil || removed < 3 {
		t.Fatalf("prune removed %d: %v", removed, err)
	}
	events := scopeEvents(t, pool, scope)
	if len(events) != 2 || events[0].Offset != 4 {
		t.Fatalf("retained: %+v", events)
	}
	if retained := queryInt(t, pool, `SELECT retained_after FROM football.product_event_streams WHERE scope=$1`, scope); retained != 3 {
		t.Fatalf("retained_after %d", retained)
	}
	if queryInt(t, pool, `SELECT count(*) FROM football.product_fixtures WHERE fixture_id=$1`, fixture) != 1 ||
		queryInt(t, pool, `SELECT version FROM football.product_event_entities WHERE entity_type='fixture' AND entity_id=$1`, fixture) != 5 {
		t.Fatal("pruning must not touch fixtures or entity versions")
	}
}

func TestProductEventsDatabaseSnapshotCheckpointHandshake(t *testing.T) {
	pool := servingDatabasePool(t)
	kickoff := time.Date(2033, 3, 10, 15, 0, 0, 0, time.UTC)
	scope := dayScope(kickoff)
	fixture := eventFixture(t, pool, "Snapshot", kickoff)
	filters := FixtureFilters{Start: kickoff.Add(-time.Hour), End: kickoff.Add(time.Hour)}
	checkpoint := requireSnapshot(t, pool, filters, scope, 1, "SCHEDULED")
	if checkpoint != "v1;"+scope+"=1" {
		t.Fatalf("checkpoint %s", checkpoint)
	}
	// A change committed right after the checkpoint is replayed from it.
	mustExec(t, pool, `UPDATE football.product_fixtures SET status='LIVE' WHERE fixture_id=$1`, fixture)
	offsets, err := parseCheckpoint(checkpoint, []string{scope})
	if err != nil {
		t.Fatal(err)
	}
	replay, err := postgresEventLog{pool: pool}.After(context.Background(), offsets, 10)
	if err != nil || len(replay) != 1 || replay[0].Offset != 2 || replay[0].Version != 2 {
		t.Fatalf("replay after checkpoint: %+v %v", replay, err)
	}
	filters.FixtureIDs = []string{fixture}
	requireSnapshot(t, pool, filters, scope, 2, "LIVE")
}

// requireSnapshot reads one fixture with its checkpoint and checks its version and status.
func requireSnapshot(t *testing.T, pool *pgxpool.Pool, filters FixtureFilters, scope string, version int64, status string) string {
	t.Helper()
	groups, checkpoint, err := NewPostgresProductStore(pool).FixtureSnapshot(context.Background(), filters, []string{scope})
	if err != nil || len(groups) != 1 || len(groups[0].Fixtures) != 1 {
		t.Fatalf("snapshot: %+v %v", groups, err)
	}
	if fixture := groups[0].Fixtures[0]; fixture.Version != version || fixture.Status != status {
		t.Fatalf("snapshot fixture %+v, want version %d status %s", fixture, version, status)
	}
	return checkpoint
}

func TestProductEventsDatabaseLargeTransactionPublishesEveryEvent(t *testing.T) {
	pool := servingDatabasePool(t)
	scope := "fixtures:2033-03-11"
	// 20,000 events in one transaction, staged through the function and
	// inserted directly, must all be published at commit in linear time.
	started := time.Now()
	runTx(t, pool, true,
		sqlStep{`SELECT football.stage_product_events(jsonb_agg(jsonb_build_object('scope',$1::text,
			'entity_type','fixture','entity_id',gen_random_uuid(),'changes',jsonb_build_array('score'))))
			FROM generate_series(1,10000)`, []any{scope}},
		sqlStep{`INSERT INTO football.product_events(scope,entity_type,entity_id,changes,invalidates)
			SELECT $1,'fixture',gen_random_uuid(),ARRAY['score'],'{}' FROM generate_series(1,10000)`, []any{scope}})
	if elapsed := time.Since(started); elapsed > 10*time.Second {
		t.Fatalf("large commit took %s", elapsed)
	}
	if pending := queryInt(t, pool, `SELECT count(*) FROM football.product_events WHERE stream_offset IS NULL`); pending != 0 {
		t.Fatalf("%d events committed without an offset", pending)
	}
	requireGaplessScope(t, pool, scope)
}
