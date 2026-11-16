package app

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestExternalSettlementPreviewRejectsInvalidScopes(t *testing.T) {
	handler := newAdminTestApp(&syncRunnerStub{}).Handler()
	for _, query := range []string{
		"from_date=2026-10-02&date=2026-10-01",
		"date=01-10-2026",
		"source=Bad%20Source",
	} {
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/external-settlement/preview?"+query, nil))
		if response.Code != http.StatusBadRequest {
			t.Fatalf("%s returned %d: %s", query, response.Code, response.Body)
		}
	}
}

// Seeded by tests/integration/test_external_prediction_recovery.py after a
// scoped settlement of manual_import for 2001-01-01..2001-01-02.
func TestExternalSettlementPreviewDatabase(t *testing.T) {
	store, _ := performanceDatabaseStore(t)
	scoped, err := store.settlementPreview(context.Background(),
		settlementScope{FromDate: "2001-01-01", Date: "2001-01-02", Source: "manual_import"})
	if err != nil {
		t.Fatal(err)
	}
	settled := SettlementPreview{Total: 2, Settled: scoped.Settled, Voided: scoped.Voided, Blocked: map[string]int{}}
	if scoped.Settled+scoped.Voided != 2 || !sameSettlementCounts(scoped, settled) {
		t.Fatalf("scoped preview = %+v", scoped)
	}
	other, err := store.settlementPreview(context.Background(), settlementScope{Source: "tips1960"})
	if err != nil {
		t.Fatal(err)
	}
	unsettled := SettlementPreview{Total: 1, Eligible: 1, Pending: 1, Blocked: map[string]int{"NOT_EVALUATED": 1}}
	if !sameSettlementCounts(other, unsettled) {
		t.Fatalf("unsettled source preview = %+v", other)
	}
}

func sameSettlementCounts(got, want SettlementPreview) bool {
	if got.Total != want.Total || got.Settled != want.Settled || got.Voided != want.Voided ||
		got.Eligible != want.Eligible || got.Pending != want.Pending || len(got.Blocked) != len(want.Blocked) {
		return false
	}
	for blocker, count := range want.Blocked {
		if got.Blocked[blocker] != count {
			return false
		}
	}
	return true
}
