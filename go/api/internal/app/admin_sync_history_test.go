package app

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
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
	raw, err := runner.LiveSyncProviders(ctx, 24*time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	var providers []map[string]json.RawMessage
	if err = json.Unmarshal(raw, &providers); err != nil || len(providers) != 3 {
		t.Fatalf("providers = %s, %v", raw, err)
	}
	for _, provider := range providers {
		var code string
		_ = json.Unmarshal(provider["provider"], &code)
		if code == "api_football" && (string(provider["observations"]) != "null" || string(provider["associations"]) != "null") {
			t.Fatalf("API-Football records no observations; they must be unknown: %s", raw)
		}
		if _, ok := provider["runs"]; !ok {
			t.Fatalf("provider %s has no run counts", code)
		}
	}
}

func TestDatabaseMarketScopesMatchEveryWord(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	runner := NewCommandSyncRunner(ctx, pool, t.TempDir(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	for _, search := range []string{"", "zz-no-such-competition-p05"} {
		raw, err := runner.MarketScopes(ctx, search)
		if err != nil {
			t.Fatal(err)
		}
		var scopes []struct {
			CompetitionID string            `json:"competition_id"`
			Seasons       []json.RawMessage `json:"seasons"`
		}
		if err = json.Unmarshal(raw, &scopes); err != nil || len(scopes) > 25 {
			t.Fatalf("scopes for %q = %s, %v", search, raw, err)
		}
		if search != "" && len(scopes) != 0 {
			t.Fatalf("unmatched search returned %s", raw)
		}
		for _, scope := range scopes {
			if len(scope.Seasons) == 0 {
				t.Fatalf("a competition without seasons was offered: %s", scope.CompetitionID)
			}
		}
	}
}
