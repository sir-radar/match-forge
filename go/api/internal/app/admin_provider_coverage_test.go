package app

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"
)

type fakeProviderCoverageRunner struct {
	*syncRunnerStub
	response ProviderCoverageResponse
	filter   ProviderCoverageFilter
}

func (f *fakeProviderCoverageRunner) ProviderCoverage(
	_ context.Context, filter ProviderCoverageFilter,
) (ProviderCoverageResponse, error) {
	f.filter = filter
	return f.response, nil
}

func TestProviderCoverageSyncCommandArgs(t *testing.T) {
	auditArgs, err := syncCommandArgs(SyncRequest{
		Type:            SyncProviderCoverageAudit,
		HistoryProvider: "soccerway",
		FromDate:        "2026-12-01",
		Date:            "2026-12-10",
		Country:         "England",
	})
	if err != nil {
		t.Fatalf("audit args failed: %v", err)
	}
	for _, want := range []string{"coverage-audit", "--provider", "soccerway", "--from-date", "2026-12-01", "--date", "2026-12-10", "--country", "England"} {
		if !slices.Contains(auditArgs, want) {
			t.Fatalf("expected %q in %v", want, auditArgs)
		}
	}

	repairArgs, err := syncCommandArgs(SyncRequest{
		Type:            SyncCoverageGapRepair,
		HistoryProvider: "soccerway",
	})
	if err != nil || !slices.Contains(repairArgs, "repair-coverage-gaps") {
		t.Fatalf("unexpected repair args: %v err=%v", repairArgs, err)
	}

	retryArgs, err := syncCommandArgs(SyncRequest{
		Type:            SyncRetryRecoverableMappings,
		HistoryProvider: "fotmob",
	})
	if err != nil || !slices.Contains(retryArgs, "retry-recoverable-mappings") {
		t.Fatalf("unexpected retry args: %v err=%v", retryArgs, err)
	}

}

func TestProviderCoverageSyncProviderPermission(t *testing.T) {
	if got := syncProvider(SyncRequest{Type: SyncProviderCoverageAudit, HistoryProvider: "openfootball"}); got != "openfootball" {
		t.Fatalf("expected openfootball provider, got %q", got)
	}
	if got := syncProvider(SyncRequest{Type: SyncProviderCoverageAudit, HistoryProvider: "all"}); got != "" {
		t.Fatalf("expected empty provider for all, got %q", got)
	}
	if _, ok := syncSchemaProbes[SyncProviderCoverageAudit]; !ok {
		t.Fatal("expected schema probe for SyncProviderCoverageAudit")
	}
}

func TestDatabaseProviderCoverageReadsEverySection(t *testing.T) {
	pool := servingDatabasePool(t)
	runner := NewCommandSyncRunner(t.Context(), pool, t.TempDir(), slog.New(slog.DiscardHandler))
	for _, sort := range []string{"", "matchday_asc", "attempts_desc"} {
		got, err := runner.ProviderCoverage(t.Context(), ProviderCoverageFilter{
			Provider: "all", FromDate: "2026-12-01", ToDate: "2026-12-10", Sort: sort, Page: 1, PageSize: 25,
		})
		if err != nil {
			t.Fatalf("sort %q: %v", sort, err)
		}
		listed, totals := len(got.Providers), got.Overview.AllProviders
		if listed == 0 || len(got.Overview.Providers) != listed || totals.ProvidersCount != listed {
			t.Fatalf("sort %q: %d providers, overview = %+v", sort, listed, got.Overview)
		}
	}
}

func TestGetProviderCoverageEndpoint(t *testing.T) {
	runner := &fakeProviderCoverageRunner{
		syncRunnerStub: &syncRunnerStub{},
	}
	runner.response.Scope = map[string]any{"provider": "soccerway"}
	runner.response.Providers = []ProviderCapabilitySummary{
		{
			Code:                "soccerway",
			Name:                "Soccerway",
			FetchPermission:     "FULL",
			CanonicalPermission: "FULL",
			Permitted:           true,
			Capabilities:        map[string]bool{"coverage_audit": true, "gap_repair": true, "retry_mappings": true},
		},
		{
			Code:                "openfootball",
			Name:                "OpenFootball",
			FetchPermission:     "NONE",
			CanonicalPermission: "NONE",
			Permitted:           false,
			Capabilities:        map[string]bool{"coverage_audit": true, "gap_repair": false, "retry_mappings": false},
		},
	}
	runner.response.Overview.AllProviders = AllProvidersCoverageSummary{
		ReferenceCanonicalCount: 100,
		AnyProviderMappedCount:  90,
		UnmappedCanonicalCount:  10,
		ProvidersCount:          2,
	}

	app := newAdminTestApp(runner)
	rec := httptest.NewRecorder()
	req := localAdminTestRequest(http.MethodGet, "/v1/admin/provider-coverage?provider=soccerway&from_date=2026-12-01&to_date=2026-12-10", nil)
	app.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if runner.filter.Provider != "soccerway" || runner.filter.FromDate != "2026-12-01" || runner.filter.ToDate != "2026-12-10" {
		t.Fatalf("unexpected filter parsed: %+v", runner.filter)
	}
	var decoded ProviderCoverageResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &decoded); err != nil {
		t.Fatalf("decode failed: %v", err)
	}
	if len(decoded.Providers) != 2 || decoded.Overview.AllProviders.ReferenceCanonicalCount != 100 {
		t.Fatalf("unexpected payload: %+v", decoded)
	}
}

func TestProviderMatchdayDerivedRespectsPermissionAndUnknownSource(t *testing.T) {
	item := ProviderMatchdayCoverage{
		Provider:                "openfootball",
		Matchday:                "2026-12-10",
		SourceCount:             nil,
		AcquiredCount:           0,
		MappedCount:             0,
		MissingCount:            2,
		CanonicalMissingCount:   5,
		ReferenceCanonicalCount: 10,
		PermissionLevel:         "NONE",
	}
	populateProviderMatchdayDerived(&item)
	if item.BlockedCount != 7 || item.RecoverableGaps != 0 {
		t.Fatalf("expected blocked=7 recoverable=0, got %+v", item)
	}
	if item.UnknownCount != 1 || item.ReferenceCoveragePct == nil || *item.ReferenceCoveragePct != 50.0 {
		t.Fatalf("expected unknown=1 and 50%% ref coverage, got %+v", item)
	}
}
