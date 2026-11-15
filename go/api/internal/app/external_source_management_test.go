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
		Ready bool `json:"activation_ready"`
	}
	if err := json.Unmarshal(details, &state); err != nil || state.Ready != ready {
		t.Fatalf("activation eligibility: got %v want %v (parse error %v)", state.Ready, ready, err)
	}
}
