package app

import (
	"context"
	"errors"
	"fmt"
	"football-forecasting/go/api/internal/testdb"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestSyncProviderNamesOnlySingleProviderTypes(t *testing.T) {
	for request, want := range map[SyncRequest]string{
		{Type: SyncOpenFootball}:                               "openfootball",
		{Type: SyncFootballDataUK}:                             "football_data_uk",
		{Type: SyncFotMob}:                                     "fotmob",
		{Type: SyncPitchAPI}:                                   "pitchapi",
		{Type: SyncSoccerwayLive}:                              "soccerway",
		{Type: SyncSoccerwayBackfill}:                          "soccerway",
		{Type: SyncHistoryBackfill, HistoryProvider: "fotmob"}: "fotmob",
		{Type: SyncHistoryBackfill}:                            "",
		{Type: SyncAllData}:                                    "",
		{Type: SyncMVP}:                                        "api_football",
		{Type: SyncOfficialSources}:                            "",
		{Type: SyncProviderIntegrity, HistoryProvider: "x"}:    "",
	} {
		if got := syncProvider(request); got != want {
			t.Fatalf("syncProvider(%v) = %q, want %q", request.Type, got, want)
		}
	}
}

func TestEligibilityExplainsAProviderThatMayNotFetch(t *testing.T) {
	open := syncOperationEligibility{Lanes: []string{"SOCCERWAY"}, Eligible: true, Queues: true}
	levels := map[string]string{"soccerway": "NONE", "fotmob": "STAGING_ONLY"}
	blocked := withProviderPermission(open, SyncSoccerwayLive, levels)
	if blocked.Eligible || blocked.Queues || !strings.Contains(blocked.Reason, "PROVIDER_NOT_PERMITTED") {
		t.Fatalf("suspended provider: %+v", blocked)
	}
	for _, kind := range []SyncType{SyncFotMob, SyncPitchAPI, SyncAllData} {
		if got := withProviderPermission(open, kind, levels); !got.Eligible || got.Reason != "" {
			t.Fatalf("%s: %+v", kind, got)
		}
	}
}

func TestStartRefusalForAProviderIsAConflict(t *testing.T) {
	refusal := fmt.Errorf("%w: %s", errProviderNotPermitted, providerNotPermittedReason("openfootball", "NONE"))
	if !routineStartRefusal(refusal) || !routineStartRefusal(errSyncAlreadyRunning) || routineStartRefusal(errors.New("x")) {
		t.Fatal("routine refusals")
	}
	runner := &syncRunnerStub{startErr: refusal}
	request := localAdminTestRequest(http.MethodPost, "/v1/admin/sync/openfootball", strings.NewReader(`{}`))
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	newAdminTestApp(runner).Handler().ServeHTTP(response, request)
	if response.Code != http.StatusConflict || !strings.Contains(response.Body.String(), "PROVIDER_NOT_PERMITTED") {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
}

func TestSyncProvidersIncludesAllSingleProviderSyncs(t *testing.T) {
	expected := map[string]bool{}
	for _, provider := range syncTypeProviders {
		expected[provider] = true
	}
	actual := map[string]bool{}
	for _, provider := range syncProviders {
		actual[provider] = true
	}
	for provider := range expected {
		if !actual[provider] {
			t.Fatalf("syncProviders missing %q from syncTypeProviders", provider)
		}
	}
	for _, required := range []string{"statsultra", "opta_power_rankings"} {
		if !actual[required] {
			t.Fatalf("syncProviders missing %q", required)
		}
	}
}

func TestSyncRunInterruptionRecognizesProviderNotPermitted(t *testing.T) {
	ctx, cancel := context.WithCancelCause(context.Background())
	cancel(errProviderNotPermitted)
	if got := syncRunInterruption(ctx); !errors.Is(got, errProviderNotPermitted) {
		t.Fatalf("syncRunInterruption = %v, want errProviderNotPermitted", got)
	}
}

func TestDatabaseProviderPermissionGatesSyncStart(t *testing.T) {
	url := testdb.URL(t)
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	pool, err := pgxpool.New(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	defer pool.Close()
	root, err := filepath.Abs("../../../..")
	if err != nil {
		t.Fatal(err)
	}
	code := fmt.Sprintf("go_permission_%d", time.Now().UnixNano())
	if err = requireProviderFetch(ctx, pool, code); err != nil {
		t.Fatalf("an unregistered provider passes: %v", err)
	}
	registerStrictTestProvider(ctx, t, pool, code)
	if err = requireProviderFetch(ctx, pool, code); err != nil {
		t.Fatalf("a registered (staging only) provider may fetch: %v", err)
	}
	suspendTestProvider(ctx, t, pool, code)
	runner := NewCommandSyncRunner(ctx, pool, root, slog.New(slog.NewTextHandler(io.Discard, nil)))
	_, err = runner.Start(ctx, SyncRequest{Type: SyncHistoryBackfill, HistoryProvider: code})
	if !errors.Is(err, errProviderNotPermitted) || !strings.Contains(err.Error(), code) {
		t.Fatalf("Start of a suspended provider: %v", err)
	}
	assertRefusalLeftNoRun(ctx, t, pool, code)
	if _, err = runner.Eligibility(ctx); err != nil {
		t.Fatalf("eligibility reads provider levels: %v", err)
	}
}

// registerStrictTestProvider registers a provider without the harness's rollout baseline.
func registerStrictTestProvider(ctx context.Context, t *testing.T, pool *pgxpool.Pool, code string) {
	t.Helper()
	// The harness gives new providers the rollout baseline; this test needs a real new provider.
	register, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = register.Rollback(ctx) }()
	if _, err = register.Exec(ctx, `SET LOCAL matchforge.test_provider_onboarding = 'strict'`); err != nil {
		t.Fatal(err)
	}
	if _, err = register.Exec(ctx, `INSERT INTO football.providers (id, code, name, source_type)
		VALUES (gen_random_uuid(), $1, $1, 'manual')`, code); err != nil {
		t.Fatal(err)
	}
	if err = register.Commit(ctx); err != nil {
		t.Fatal(err)
	}
}

func suspendTestProvider(ctx context.Context, t *testing.T, pool *pgxpool.Pool, code string) {
	t.Helper()
	if _, err := pool.Exec(ctx, `SELECT football.record_provider_decision(jsonb_build_object(
		'provider_code', $1::text, 'kind', 'TRUST', 'state', 'SUSPENDED',
		'canonical_level', 'NONE', 'model_input_level', 'NONE', 'cause', 'NEW_PROVIDER',
		'origin', 'OPERATION', 'actor', 'agent:test', 'reason', 'Go dispatch test',
		'evidence', '{"test": true}'::jsonb,
		'expected_control_seq', (SELECT control_seq FROM football.providers WHERE code = $1)))`,
		code); err != nil {
		t.Fatal(err)
	}
}

func assertRefusalLeftNoRun(ctx context.Context, t *testing.T, pool *pgxpool.Pool, code string) {
	t.Helper()
	var runs int
	if err := pool.QueryRow(ctx, `SELECT count(*) FROM football.product_sync_runs
		WHERE parameters->>'provider' = $1`, code).Scan(&runs); err != nil || runs != 0 {
		t.Fatalf("refused start recorded %d runs: %v", runs, err)
	}
	levels, err := readProviderFetchLevels(ctx, pool, []string{code, "go_permission_unregistered"})
	if err != nil || len(levels) != 1 || levels[code] != "NONE" {
		t.Fatalf("levels = %v: %v", levels, err)
	}
}
