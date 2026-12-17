package app

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type stubExternalDismissalStore struct {
	known   map[string]dismissedExternalPrediction
	actions map[string]map[string]string // prediction_id -> date -> latest action
}

func newStubExternalDismissalStore() *stubExternalDismissalStore {
	return &stubExternalDismissalStore{
		known:   make(map[string]dismissedExternalPrediction),
		actions: make(map[string]map[string]string),
	}
}

func (stub *stubExternalDismissalStore) applyDayAction(
	_ context.Context,
	predictionID string,
	day time.Time,
	action, reason string,
) (externalDismissalResult, error) {
	item, ok := stub.known[predictionID]
	if !ok {
		return externalDismissalResult{}, errExternalPredictionNotFound
	}
	dayText := day.Format("2006-01-02")
	if stub.actions[predictionID] == nil {
		stub.actions[predictionID] = make(map[string]string)
	}
	latest := stub.actions[predictionID][dayText]
	already := (action == "DISMISS" && latest == "DISMISS") || (action == "RESTORE" && latest != "DISMISS")
	if !already {
		stub.actions[predictionID][dayText] = action
		item.DismissedDate = dayText
		item.Reason = reason
		item.DismissedAt = time.Now().UTC().Format(time.RFC3339)
		stub.known[predictionID] = item
	}
	status := "dismissed"
	if action == "RESTORE" {
		status = "restored"
	}
	return externalDismissalResult{
		PredictionID:   predictionID,
		Date:           dayText,
		Status:         status,
		AlreadyApplied: already,
	}, nil
}

func (stub *stubExternalDismissalStore) listDismissed(
	_ context.Context,
	day time.Time,
	source string,
	excludeSources []string,
) ([]dismissedExternalPrediction, error) {
	dayText := day.Format("2006-01-02")
	excluded := make(map[string]struct{}, len(excludeSources))
	for _, code := range excludeSources {
		excluded[code] = struct{}{}
	}
	items := make([]dismissedExternalPrediction, 0)
	for predictionID, byDay := range stub.actions {
		if byDay[dayText] != "DISMISS" {
			continue
		}
		item := stub.known[predictionID]
		if source != "" && item.SourceCode != source {
			continue
		}
		if _, skip := excluded[item.SourceCode]; skip {
			continue
		}
		items = append(items, item)
	}
	return items, nil
}

func TestAdminExternalDismissalLifecycleAndValidation(t *testing.T) {
	predID := "d9729086-b2cd-59fb-86a1-ac263c5e3672"
	otherID := "43eb30b3-063a-5253-a281-52823775a404"
	store := newStubExternalDismissalStore()
	store.known[predID] = dismissedExternalPrediction{
		PredictionID: predID,
		SourceCode:   "statarea",
		SourceName:   "Statarea",
		Competition:  "UEFA Champions League Women",
		HomeTeam:     "Lyon (w)",
		AwayTeam:     "Hacken (w)",
		Market:       "RESULT_1X2",
		Selection:    "HOME_WIN",
	}

	application := newAdminTestApp(&syncRunnerStub{})
	application.externalDismissals = store

	// 1. Invalid UUID / date
	req := localAdminTestRequest(http.MethodPost, "/v1/admin/external-predictions/not-a-uuid/dismiss", strings.NewReader(`{"date":"2026-12-17"}`))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for bad uuid, got %d: %s", rec.Code, rec.Body.String())
	}

	req = localAdminTestRequest(http.MethodPost, "/v1/admin/external-predictions/"+predID+"/dismiss", strings.NewReader(`{"date":"17-12-2026"}`))
	req.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for bad date, got %d: %s", rec.Code, rec.Body.String())
	}

	// 2. Missing prediction_id -> 404
	req = localAdminTestRequest(http.MethodPost, "/v1/admin/external-predictions/"+otherID+"/dismiss", strings.NewReader(`{"date":"2026-12-17"}`))
	req.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusNotFound {
		t.Fatalf("expected 404 for missing prediction, got %d: %s", rec.Code, rec.Body.String())
	}

	// 3. Dismiss once -> already_applied=false; dismiss again -> already_applied=true
	for idx, wantAlready := range []bool{false, true} {
		req = localAdminTestRequest(http.MethodPost, "/v1/admin/external-predictions/"+predID+"/dismiss", strings.NewReader(`{"date":"2026-12-17","reason":"Played yesterday"}`))
		req.Header.Set("Content-Type", "application/json")
		rec = httptest.NewRecorder()
		application.Handler().ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("dismiss #%d failed: %d %s", idx, rec.Code, rec.Body.String())
		}
		var out externalDismissalResult
		if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
			t.Fatalf("decode dismiss result: %v", err)
		}
		if out.Status != "dismissed" || out.AlreadyApplied != wantAlready {
			t.Fatalf("dismiss #%d unexpected result: %+v", idx, out)
		}
	}

	// 4. List dismissed on 2026-12-17 returns the entry; other date returns empty
	req = localAdminTestRequest(http.MethodGet, "/v1/admin/external-predictions/dismissed?date=2026-12-17", nil)
	rec = httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("list dismissed failed: %d %s", rec.Code, rec.Body.String())
	}
	var listed dismissedExternalPredictionsResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &listed); err != nil {
		t.Fatalf("decode listed: %v", err)
	}
	if len(listed.Items) != 1 || listed.Items[0].PredictionID != predID {
		t.Fatalf("unexpected dismissed list: %+v", listed)
	}

	// 4b. exclude_sources filters out matching providers
	req = localAdminTestRequest(http.MethodGet, "/v1/admin/external-predictions/dismissed?date=2026-12-17&exclude_sources=statarea,predictz", nil)
	rec = httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("list dismissed with exclude_sources failed: %d %s", rec.Code, rec.Body.String())
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &listed); err != nil {
		t.Fatalf("decode excluded list: %v", err)
	}
	if len(listed.Items) != 0 {
		t.Fatalf("expected empty list when source excluded, got %+v", listed)
	}

	// 5. Restore -> already_applied=false; restore again -> already_applied=true
	for idx, wantAlready := range []bool{false, true} {
		req = localAdminTestRequest(http.MethodPost, "/v1/admin/external-predictions/"+predID+"/restore", strings.NewReader(`{"date":"2026-12-17"}`))
		req.Header.Set("Content-Type", "application/json")
		rec = httptest.NewRecorder()
		application.Handler().ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("restore #%d failed: %d %s", idx, rec.Code, rec.Body.String())
		}
		var out externalDismissalResult
		if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
			t.Fatalf("decode restore result: %v", err)
		}
		if out.Status != "restored" || out.AlreadyApplied != wantAlready {
			t.Fatalf("restore #%d unexpected result: %+v", idx, out)
		}
	}
}
