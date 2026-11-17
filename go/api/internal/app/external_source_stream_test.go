package app

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestExternalSourceScopedActivityDatabase(t *testing.T) {
	fixture := newLaneClaimsFixture(t)
	app := ownerTestApp()
	app.syncRunner = fixture.runner
	store := NewPostgresProductStore(fixture.runner.pool)
	bulk := fixture.mustEnqueue(SyncExternalPredictions)
	source, err := fixture.enqueueRequest(SyncRequest{Type: SyncExternalPredictions, ExternalSource: "scoped_activity"})
	if err != nil {
		t.Fatal(err)
	}
	assertSourceActivity(t, store, "", source, "")
	assertSourceActivity(t, store, "missing_source", "", "")
	assertSourceActivity(t, store, "scoped_activity", source, "QUEUED")
	for _, path := range []string{bulk + "/events", bulk + "/stop"} {
		method := http.MethodGet
		if strings.HasSuffix(path, "/stop") {
			method = http.MethodPost
		}
		response := callSourceRun(t, app, method, path)
		if response.Code != http.StatusNotFound {
			t.Fatalf("bulk job exposed at %s: %d %s", path, response.Code, response.Body)
		}
	}
	if response := callSourceRun(t, app, http.MethodPost, source+"/stop"); response.Code != http.StatusAccepted {
		t.Fatalf("stop source job: %d %s", response.Code, response.Body)
	}
	assertSourceActivity(t, store, "scoped_activity", "", "CANCELLED")
	if response := callSourceRun(t, app, http.MethodGet, source+"/events"); response.Code != http.StatusOK ||
		!strings.Contains(response.Body.String(), `"status":"CANCELLED"`) {
		t.Fatalf("source terminal event: %d %s", response.Code, response.Body)
	}
}

func assertSourceActivity(t *testing.T, store *PostgresProductStore, source, activeID, latestStatus string) {
	t.Helper()
	activity, err := store.ExternalCollectionActivity(context.Background(), source, 1, 20, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if activeID == "" {
		if len(activity.ActiveRuns) != 0 {
			t.Fatalf("%s active jobs = %v", source, activity.ActiveRuns)
		}
	} else if len(activity.ActiveRuns) != 1 || activity.ActiveRuns[0].ID != activeID {
		t.Fatalf("%s active jobs = %v, want %s", source, activity.ActiveRuns, activeID)
	}
	var status string
	if activity.LatestRun != nil {
		status = activity.LatestRun.Status
	}
	if status != latestStatus {
		t.Fatalf("%s latest status = %s, want %s", source, status, latestStatus)
	}
}

func callSourceRun(t *testing.T, app *App, method, suffix string) *httptest.ResponseRecorder {
	t.Helper()
	request := localAdminTestRequest(method, "/v1/admin/external-sources/runs/"+suffix, nil)
	request.Header.Set("Authorization", "Bearer owner-secret")
	response := httptest.NewRecorder()
	app.Handler().ServeHTTP(response, request)
	return response
}
