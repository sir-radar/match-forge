package app

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestExternalSourceOwnerApprovalRequired(t *testing.T) {
	app := newAdminTestApp(&syncRunnerStub{})
	request := localAdminTestRequest(http.MethodPost, "/v1/admin/external-sources/r2bet/actions",
		strings.NewReader(`{"action":"activate","confirmed":true,"reason":"reviewed"}`))
	response := httptest.NewRecorder()
	app.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusForbidden {
		t.Fatalf("unapproved action returned %d", response.Code)
	}
}

func TestExternalSourceApprovalDatabase(t *testing.T) {
	store := NewPostgresProductStore(servingDatabasePool(t))
	ctx := context.Background()
	code := "example_test"
	create := externalSourceInput{Action: "create", URL: "https://example-test.com"}
	manage := func(input externalSourceInput) error { return store.changeExternalSource(ctx, code, input) }
	if err := manage(create); err != nil {
		t.Fatal(err)
	}
	config := externalSourceInput{Action: "configure", Configuration: json.RawMessage(`{"engine":"html"}`)}
	if err := manage(config); err != nil {
		t.Fatal(err)
	}
	verifyExternalManagementReady(t, store, code, false)
	verifyExternalApprovalEvidence(t, store, code, manage)
	verifyExternalManagementReady(t, store, code, true)
	verifyExternalRetirement(t, store, code, manage)
}

func verifyExternalApprovalEvidence(t *testing.T, store *PostgresProductStore, code string, manage func(externalSourceInput) error) {
	t.Helper()
	version := 1
	approve := externalSourceInput{Action: "activate", Version: &version, Reason: "approved evidence"}
	if err := manage(approve); !errors.Is(err, errSourceTransition) {
		t.Fatalf("untested source activation returned %v", err)
	}
	if err := manage(externalSourceInput{Action: "review_access", Reason: "reviewed terms"}); err != nil {
		t.Fatal(err)
	}
	_, err := store.pool.Exec(context.Background(), `INSERT INTO football.external_source_reviews
		(source_code,configuration_version,operation,prediction_date,status,evidence)
		SELECT $1,1,'TEST',day,'PASSED',jsonb_build_object('accepted',1,'access_reviewed_at',reviewed_at)
		FROM (VALUES (DATE '2026-11-14'), (DATE '2026-11-15')) AS dates(day)
		CROSS JOIN football.external_source_settings WHERE source_code=$1`, code)
	if err != nil {
		t.Fatal(err)
	}
	if err := manage(approve); err != nil {
		t.Fatal(err)
	}
	stale := 2
	approve.Version = &stale
	if err := manage(approve); !errors.Is(err, errSourceTransition) {
		t.Fatalf("wrong revision activation returned %v", err)
	}
}

func verifyExternalRetirement(t *testing.T, store *PostgresProductStore, code string, manage func(externalSourceInput) error) {
	t.Helper()
	for _, action := range []string{"pause", "resume", "retire"} {
		if err := manage(externalSourceInput{Action: action, Reason: "lifecycle test"}); err != nil {
			t.Fatalf("%s: %v", action, err)
		}
	}
	if err := manage(externalSourceInput{Action: "resume"}); !errors.Is(err, errSourceTransition) {
		t.Fatalf("retired source resumed: %v", err)
	}
	var reviews, versions int
	err := store.pool.QueryRow(context.Background(), `SELECT
		(SELECT count(*) FROM football.external_source_reviews WHERE source_code=$1),
		(SELECT count(*) FROM football.external_source_versions WHERE source_code=$1)`, code).Scan(&reviews, &versions)
	if err != nil || reviews != 2 || versions != 1 {
		t.Fatalf("retirement affected retained evidence: reviews=%d versions=%d error=%v", reviews, versions, err)
	}
}

func verifyExternalManagementReady(t *testing.T, store *PostgresProductStore, code string, ready bool) {
	t.Helper()
	details, err := store.externalSourceDetails(context.Background(), code)
	if err != nil {
		t.Fatal(err)
	}
	var state struct {
		Ready        bool              `json:"activation_ready"`
		Versions     []json.RawMessage `json:"versions"`
		VersionCount int               `json:"version_count"`
		Events       []json.RawMessage `json:"events"`
		EventCount   int               `json:"event_count"`
	}
	if err := json.Unmarshal(details, &state); err != nil || state.Ready != ready {
		t.Fatalf("activation eligibility: got %v want %v (parse error %v)", state.Ready, ready, err)
	}
	// Totals let the page say how much history the recent windows leave out.
	if state.VersionCount < len(state.Versions) || state.EventCount < len(state.Events) || state.VersionCount == 0 {
		t.Fatalf("history totals %d/%d versions, %d/%d events", len(state.Versions), state.VersionCount, len(state.Events), state.EventCount)
	}
}

func TestExternalSourceApproveAndActivateDatabase(t *testing.T) {
	store := NewPostgresProductStore(servingDatabasePool(t))
	runner := &CommandSyncRunner{pool: store.pool}
	ctx := context.Background()
	code := "example_onboard"
	manage := func(input externalSourceInput) error { return store.changeExternalSource(ctx, code, input) }
	if err := manage(externalSourceInput{Action: "create", URL: "https://example-onboard.com"}); err != nil {
		t.Fatal(err)
	}
	if err := manage(externalSourceInput{Action: "configure", Configuration: json.RawMessage(`{"engine":"html"}`)}); err != nil {
		t.Fatal(err)
	}
	version, hour := 1, 9
	approval := externalSourceInput{Action: "approve", Version: &version, ScheduleHour: &hour, Confirmed: true, Reason: externalAccessDeclaration}
	if err := store.recordExternalApproval(ctx, code, approval); err != nil {
		t.Fatal(err)
	}
	qualify := SyncRequest{Type: SyncExternalPredictions, ExternalSource: code, ExternalOperation: "qualify", ExternalVersion: "1"}
	if err := runner.activateQualifiedSource(ctx, "00000000-0000-4000-8000-000000000001", qualify); !errors.Is(err, errExternalNotQualified) {
		t.Fatalf("untested source activation returned %v", err)
	}
	seedExternalPassingTests(t, store, code)
	for range 2 { // A retried job finds the revision already active.
		if err := runner.activateQualifiedSource(ctx, "00000000-0000-4000-8000-000000000001", qualify); err != nil {
			t.Fatal(err)
		}
	}
	verifyExternalActivatedOnce(t, store, code)
	verifyExternalSaveKeepsApproved(t, store, code, manage)
}

func verifyExternalSaveKeepsApproved(t *testing.T, store *PostgresProductStore, code string, manage func(externalSourceInput) error) {
	t.Helper()
	version, hour := 1, 11
	save := externalSourceInput{Action: "save", Version: &version, ScheduleHour: &hour, Reason: "Owner saved source settings",
		Configuration: json.RawMessage(`{"engine":"html","rows":"li"}`)}
	if err := manage(save); err != nil {
		t.Fatal(err)
	}
	var lifecycle string
	var candidate, approved, schedule int
	err := store.pool.QueryRow(context.Background(), `SELECT lifecycle,candidate_version,approved_version,schedule_hour
		FROM football.external_source_settings WHERE source_code=$1`, code).Scan(&lifecycle, &candidate, &approved, &schedule)
	if err != nil || lifecycle != "ACTIVE" || candidate != 2 || approved != 1 || schedule != 11 {
		t.Fatalf("save replaced the approved revision: %s candidate=%d approved=%d schedule=%d err=%v", lifecycle, candidate, approved, schedule, err)
	}
	if err := manage(save); !errors.Is(err, errSourceTransition) {
		t.Fatalf("stale save returned %v", err)
	}
}

func seedExternalPassingTests(t *testing.T, store *PostgresProductStore, code string) {
	t.Helper()
	_, err := store.pool.Exec(context.Background(), `INSERT INTO football.external_source_reviews
		(source_code,configuration_version,operation,prediction_date,status,evidence)
		SELECT $1,1,'TEST',day,'PASSED',jsonb_build_object('accepted',1,'access_reviewed_at',reviewed_at)
		FROM (VALUES (DATE '2026-11-14'), (DATE '2026-11-15')) AS dates(day)
		CROSS JOIN football.external_source_settings WHERE source_code=$1`, code)
	if err != nil {
		t.Fatal(err)
	}
}

func verifyExternalActivatedOnce(t *testing.T, store *PostgresProductStore, code string) {
	t.Helper()
	var lifecycle string
	var approved, schedule *int
	var activations int
	err := store.pool.QueryRow(context.Background(), `SELECT lifecycle,approved_version,schedule_hour,
		(SELECT count(*) FROM football.external_source_lifecycle_events WHERE source_code=$1 AND action='activate')
		FROM football.external_source_settings WHERE source_code=$1`, code).Scan(&lifecycle, &approved, &schedule, &activations)
	if err != nil || lifecycle != "ACTIVE" || approved == nil || *approved != 1 || schedule == nil || *schedule != 9 || activations != 1 {
		t.Fatalf("activation state %s approved=%v schedule=%v activations=%d err=%v", lifecycle, approved, schedule, activations, err)
	}
}
