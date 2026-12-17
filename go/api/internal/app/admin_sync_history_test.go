package app

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestSyncRunHistoryRejectsInvalidFilters(t *testing.T) {
	handler := newAdminTestApp(&syncRunnerStub{}).Handler()
	for _, query := range []string{"page_size=20", "status=DONE", "window=2d", "type=MANUAL_BACKUP", "provider=sportmonks", "cursor=not-a-cursor"} {
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs/history?"+query, nil))
		if response.Code != http.StatusBadRequest {
			t.Fatalf("%s returned %d: %s", query, response.Code, response.Body)
		}
	}
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/live-sync/providers?window=2d", nil))
	if response.Code != http.StatusBadRequest {
		t.Fatalf("live sync window returned %d", response.Code)
	}
}

func TestSyncRunCursorRoundTrips(t *testing.T) {
	at := time.Date(2026, 11, 16, 7, 1, 2, 123456000, time.UTC)
	cursor := syncRunCursor{RequestedAt: at, RunID: "019a8a6e-0000-7000-8000-000000000001"}
	decoded, err := decodeSyncRunCursor(encodeSyncRunCursor(cursor))
	if err != nil || !decoded.RequestedAt.Equal(at) || decoded.RunID != cursor.RunID {
		t.Fatalf("cursor round trip = %+v, %v", decoded, err)
	}
}

// The audit log pages through the backend: keyset pages are disjoint, newest
// first, and the total counts every filtered run, not just the loaded page.
func TestDatabaseSyncRunHistoryPagesAndFilters(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	runner := NewCommandSyncRunner(ctx, pool, t.TempDir(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	marker := seedHistoryRuns(t, pool)
	first, err := runner.History(ctx, SyncRunHistoryFilters{PageSize: 5, Search: marker, Types: []SyncType{SyncFotMob}})
	if err != nil {
		t.Fatal(err)
	}
	if first.Total != 7 || len(first.Items) != 5 || first.NextCursor == nil {
		t.Fatalf("first page = total %d, %d items, cursor %v", first.Total, len(first.Items), first.NextCursor)
	}
	after, err := decodeSyncRunCursor(*first.NextCursor)
	if err != nil {
		t.Fatal(err)
	}
	second, err := runner.History(ctx, SyncRunHistoryFilters{PageSize: 5, Search: marker, After: &after})
	if err != nil {
		t.Fatal(err)
	}
	verifyHistoryPages(t, first, second)
	failed, err := runner.History(ctx, SyncRunHistoryFilters{PageSize: 10, Search: marker, Status: "FAILED", Since: time.Hour})
	if err != nil || failed.Total != 3 || !failed.Items[0].Retryable {
		t.Fatalf("failed filter = %+v, %v", failed, err)
	}
}

// Data Sync's 24-hour counts cover every run in the window, not a loaded page,
// and leave out manual backups and runs older than the window.
func TestDatabaseRecentOperationsCountTheWholeWindow(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	runner := NewCommandSyncRunner(ctx, pool, t.TempDir(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	before, err := runner.RecentOperations(ctx)
	if err != nil {
		t.Fatal(err)
	}
	seedHistoryRuns(t, pool)
	for _, row := range []struct {
		syncType, status string
		hoursAgo         int
	}{{"MANUAL_BACKUP", "FAILED", 1}, {"FOTMOB_SYNC", "FAILED", 30}, {"FOTMOB_SYNC", "CANCELLED", 2}} {
		mustExec(t, pool, `INSERT INTO football.product_sync_runs
			(sync_type,status,parameters,log_path,requested_at,started_at,finished_at,error_message)
			VALUES ($1,$2,'{}'::jsonb,'x.log',clock_timestamp()-make_interval(hours=>$3),
			        clock_timestamp()-make_interval(hours=>$3),clock_timestamp()-make_interval(hours=>$3),'stopped')`,
			row.syncType, row.status, row.hoursAgo)
	}
	after, err := runner.RecentOperations(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if after.WindowHours != 24 || after.Succeeded-before.Succeeded != 4 || after.Failed-before.Failed != 3 ||
		after.Cancelled-before.Cancelled != 1 || (time.Since(after.Since)-24*time.Hour).Abs() > time.Minute {
		t.Fatalf("counts before %+v after %+v", before, after)
	}
}

func TestSyncRunsListReportsOperationCounts(t *testing.T) {
	runner := &operationCountingRunner{syncRunnerStub: &syncRunnerStub{}}
	response := httptest.NewRecorder()
	newAdminTestApp(runner).Handler().ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs", nil))
	var body struct {
		Operations SyncOperationCounts `json:"operations_24h"`
	}
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &body) != nil || body.Operations.Failed != 28 {
		t.Fatalf("list = %d %s", response.Code, response.Body)
	}
}

type operationCountingRunner struct{ *syncRunnerStub }

func (operationCountingRunner) RecentOperations(context.Context) (SyncOperationCounts, error) {
	return SyncOperationCounts{WindowHours: 24, Succeeded: 1280, Failed: 28, Cancelled: 40}, nil
}

// seedHistoryRuns inserts seven finished FotMob runs, three of them failed, tagged
// with a unique marker so other tests' runs in the shared database are excluded.
func seedHistoryRuns(t *testing.T, pool *pgxpool.Pool) string {
	t.Helper()
	marker, err := newUUID()
	if err != nil {
		t.Fatal(err)
	}
	parameters, _ := json.Marshal(map[string]string{"competition": marker})
	for index := range 7 {
		status, message := "SUCCEEDED", any(nil)
		if index%3 == 0 {
			status, message = "FAILED", "provider fetch failed"
		}
		mustExec(t, pool, `INSERT INTO football.product_sync_runs
			(sync_type,status,parameters,log_path,requested_at,started_at,finished_at,error_message)
			VALUES ('FOTMOB_SYNC',$1,$2::jsonb,'x.log',clock_timestamp()-make_interval(mins=>$3),
			        clock_timestamp()-make_interval(mins=>$3),clock_timestamp()-make_interval(mins=>$3),$4)`,
			status, string(parameters), 10-index, message)
	}
	return marker
}

func verifyHistoryPages(t *testing.T, first, second SyncRunHistory) {
	t.Helper()
	if len(second.Items) != 2 || second.NextCursor != nil {
		t.Fatalf("second page = %d items, cursor %v", len(second.Items), second.NextCursor)
	}
	seen := map[string]bool{}
	previous := time.Now()
	for _, item := range append(first.Items, second.Items...) {
		if seen[item.ID] || item.RequestedAt.After(previous) {
			t.Fatalf("pages overlap or are out of order at %s", item.ID)
		}
		seen[item.ID] = true
		previous = item.RequestedAt
	}
}

func TestDatabaseLiveSyncProvidersReportUnknownAsNull(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	runner := NewCommandSyncRunner(ctx, pool, t.TempDir(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	snapshot, err := runner.LiveSyncProviders(ctx, 24*time.Hour)
	raw := snapshot.providers
	if err != nil {
		t.Fatal(err)
	}
	var providers []map[string]json.RawMessage
	if err = json.Unmarshal(raw, &providers); err != nil {
		t.Fatalf("providers = %s, %v", raw, err)
	}
	codes := []string{}
	for _, provider := range providers {
		var code string
		_ = json.Unmarshal(provider["provider"], &code)
		codes = append(codes, code)
		if string(provider["observations"]) == "null" || string(provider["associations"]) == "null" {
			t.Fatalf("provider %s must report observations and associations: %s", code, raw)
		}
		if _, ok := provider["runs"]; !ok {
			t.Fatalf("provider %s has no run counts", code)
		}
	}
	slices.Sort(codes)
	if want := []string{"api_football", "btfscores", "fotmob", "pitchapi", "soccervital", "soccerway"}; !slices.Equal(codes, want) {
		t.Fatalf("live sync providers = %v, want %v", codes, want)
	}
}

func TestDatabaseLiveSyncDeliveryDistinguishesPublicationAndBacklog(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := t.Context()
	// Read both published and still-staged records in the same transaction.
	// The normal deferred trigger publishes staged records at commit.
	tx, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = tx.Rollback(context.Background()) })
	const scope = "fixtures:9999-12-31"
	_, err = tx.Exec(ctx, `INSERT INTO football.product_events
		(scope, entity_type, entity_id, changes, invalidates, recorded_at, published_at,
		stream_offset, entity_version)
		VALUES ($1,'fixture',gen_random_uuid(),ARRAY['score'],ARRAY['fixture'],
			statement_timestamp()-interval '6 seconds',statement_timestamp()-interval '4 seconds',1,1),
		($1,'fixture',gen_random_uuid(),ARRAY['status'],ARRAY['fixture'],
			statement_timestamp()-interval '24 seconds',NULL,NULL,NULL),
		($1,'fixture',gen_random_uuid(),ARRAY['freshness'],ARRAY['fixture'],
			statement_timestamp()-interval '8 seconds',statement_timestamp(),2,1)`, scope)
	if err != nil {
		t.Fatal(err)
	}
	var providers, raw json.RawMessage
	err = tx.QueryRow(ctx, liveSyncProvidersSQL, time.Minute.Seconds(), liveDeliverySampleLimit).Scan(&providers, &raw)
	if err != nil {
		t.Fatal(err)
	}
	var delivery struct {
		Publications int      `json:"publications"`
		Pending      int      `json:"pending"`
		P95          float64  `json:"p95_seconds"`
		Oldest       *float64 `json:"oldest_pending_seconds"`
	}
	if err := json.Unmarshal(raw, &delivery); err != nil {
		t.Fatal(err)
	}
	if delivery.Publications != 1 || delivery.P95 != 2 || delivery.Pending != 1 ||
		delivery.Oldest == nil || *delivery.Oldest < 24 {
		t.Fatalf("delivery metrics = %s", raw)
	}
}

func TestDatabaseMarketScopesMatchEveryWord(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	runner := NewCommandSyncRunner(ctx, pool, t.TempDir(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	marker, err := newUUID()
	if err != nil {
		t.Fatal(err)
	}
	for index := range marketScopeLimit + 2 {
		seedServingFixtureIdentities(t, pool, fmt.Sprintf("Scope %s %02d", marker, index))
	}
	for _, search := range []string{"", marker, "zz-no-such-competition-p05"} {
		result, err := runner.MarketScopes(ctx, search)
		if err != nil {
			t.Fatal(err)
		}
		shown := verifyMarketScopeRows(t, search, result)
		want := map[string]int{marker: marketScopeLimit + 2, "zz-no-such-competition-p05": 0}
		if expected, seeded := want[search]; seeded && (result.Matched != expected || shown != min(expected, marketScopeLimit)) {
			t.Fatalf("search %q matched %d and showed %d, want %d", search, result.Matched, shown, expected)
		}
	}
}

// verifyMarketScopeRows checks the shown rows and returns how many there are.
func verifyMarketScopeRows(t *testing.T, search string, result MarketScopes) int {
	t.Helper()
	var scopes []struct {
		CompetitionID string            `json:"competition_id"`
		Seasons       []json.RawMessage `json:"seasons"`
	}
	if err := json.Unmarshal(result.Competitions, &scopes); err != nil || len(scopes) > marketScopeLimit {
		t.Fatalf("scopes for %q = %+v, %v", search, result, err)
	}
	if result.HasMore != (result.Matched > len(scopes)) {
		t.Fatalf("has_more disagrees with %d of %d shown for %q", len(scopes), result.Matched, search)
	}
	for _, scope := range scopes {
		if len(scope.Seasons) == 0 {
			t.Fatalf("a competition without seasons was offered: %s", scope.CompetitionID)
		}
	}
	return len(scopes)
}

func TestHistorySyncTypesParity(t *testing.T) {
	allNonBackup := []SyncType{
		SyncMVP, SyncOpenFootball, SyncFootballDataUK, SyncHistoryBackfill, SyncForecastRefresh,
		SyncContextReports, SyncPublicReports, SyncExternalPredictions, SyncExternalSettlement,
		SyncExternalMatchRecovery, SyncHighProbabilitySettlement, SyncFotMob, SyncPitchAPI,
		SyncAllData, SyncStorageLifecycle, SyncResultRecovery, SyncRivalryMaintenance,
		SyncOfficialSources, SyncSoccerwayLive, SyncSoccerwayBackfill, SyncSoccerwayFixtures,
		SyncSoccerwayStandings, SyncStatisticsRecovery, SyncProviderIntegrity,
		SyncProviderCoverageAudit, SyncCoverageGapRepair, SyncRetryRecoverableMappings,
		SyncSoccerVital, SyncSoccerVitalLive, SyncBTFScores, SyncBTFScoresLive,
	}
	for _, kind := range allNonBackup {
		if _, err := historyTypes(string(kind), ""); err != nil {
			t.Fatalf("historyTypes(%q) returned unexpected error: %v", kind, err)
		}
	}
	if _, err := historyTypes(string(SyncManualBackup), ""); err == nil {
		t.Fatal("historyTypes(MANUAL_BACKUP) should be rejected")
	}
}
