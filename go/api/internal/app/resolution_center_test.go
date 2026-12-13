package app

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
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

type resolutionStub struct {
	syncRunnerStub
	calls  int
	input  resolutionRequest
	result *resolutionResult
}

func (runner *resolutionStub) Resolution(_ context.Context, input resolutionRequest) (resolutionResult, error) {
	runner.calls++
	runner.input = input
	if runner.result != nil {
		return *runner.result, nil
	}
	return resolutionResult{StatusCode: 200, Data: json.RawMessage(`{"items":[]}`)}, nil
}
func TestResolutionReadProtectionAndStrictInputs(t *testing.T) {
	runner := &resolutionStub{}
	application := newAdminTestApp(runner)
	request := httptest.NewRequest("GET", "/v1/admin/resolution/identity", nil)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusForbidden || runner.calls != 0 {
		t.Fatal("unprotected read")
	}
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, localAdminTestRequest("GET", "/v1/admin/resolution/identity?q=Brentford", nil))
	if response.Code != http.StatusOK || runner.calls != 1 || runner.input.Query["q"] != "Brentford" {
		t.Fatalf("read failed %d", response.Code)
	}
	if response.Header().Get("Cache-Control") != "no-store" {
		t.Fatal("private response is cacheable")
	}
}
func TestResolutionStrictReadInputs(t *testing.T) {
	runner := &resolutionStub{}
	application := newAdminTestApp(runner)
	var response *httptest.ResponseRecorder
	for _, path := range []string{"/v1/admin/resolution/not-supported", "/v1/admin/resolution/identity?page_size=101", "/v1/admin/resolution/identity?q=" + strings.Repeat("a", 257)} {
		response = httptest.NewRecorder()
		application.Handler().ServeHTTP(response, localAdminTestRequest("GET", path, nil))
		if response.Code != http.StatusBadRequest || runner.calls != 0 {
			t.Fatalf("input accepted %s", path)
		}
	}
}

func TestResolutionOutputIsBounded(t *testing.T) {
	reader := bufio.NewReaderSize(strings.NewReader(strings.Repeat("x", resolutionResponseLimit+1)+"\n"), 64*1024)
	if _, err := readBoundedLine(reader, resolutionResponseLimit); !errors.Is(err, errResolutionResponseTooLarge) {
		t.Fatal("response cap bypassed")
	}
	line, err := readBoundedLine(bufio.NewReader(strings.NewReader("{}\nnext")), resolutionResponseLimit)
	if err != nil || string(line) != "{}\n" {
		t.Fatalf("line framing broken: %q %v", line, err)
	}
}
func TestResolutionDatabaseBridge(t *testing.T) {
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
	runner := NewCommandSyncRunner(ctx, pool, root, slog.New(slog.NewTextHandler(io.Discard, nil)))
	result, err := runner.Resolution(ctx, resolutionRequest{Operation: "read", View: "identity", Query: map[string]any{"page": 1, "page_size": 20}})
	if err != nil || result.StatusCode != 200 || !json.Valid(result.Data) {
		t.Fatalf("real bridge: %v status=%d", err, result.StatusCode)
	}
}

func TestResolutionWritesRequireOwnerCredentialBeyondOrigin(t *testing.T) {
	runner := &resolutionStub{}
	application := newAdminTestApp(runner)
	body := `{"case_key":"team:00000000-0000-4000-8000-000000000001","action":"REJECT","reason":"reviewed","approved":true,"request_id":"00000000-0000-4000-8000-000000000002","evidence_version":"` + strings.Repeat("a", 64) + `"}`
	request := localAdminTestRequest("POST", "/v1/admin/resolution/apply", strings.NewReader(body))
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusForbidden || runner.calls != 0 {
		t.Fatalf("origin authorized sensitive write: %d", response.Code)
	}
	application.config.AdminCLIToken = "owner-secret"
	request = localAdminTestRequest("POST", "/v1/admin/resolution/apply", strings.NewReader(body))
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("Authorization", "Bearer owner-secret")
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != 200 || runner.calls != 1 || !strings.HasPrefix(runner.input.Actor, "owner:") {
		t.Fatalf("owner request: %d %s", response.Code, response.Body)
	}
	if strings.Contains(runner.input.Actor, "secret") {
		t.Fatal("credential exposed")
	}
}

func TestResolutionBatchRequiresOwnerAndBoundedRequests(t *testing.T) {
	runner := &resolutionStub{}
	application := newAdminTestApp(runner)
	decision := `{"case_key":"team:00000000-0000-4000-8000-000000000001","action":"BLOCK","reason":"review","approved":true,"request_id":"00000000-0000-4000-8000-000000000002","evidence_version":"` + strings.Repeat("a", 64) + `"}`
	request := localAdminTestRequest("POST", "/v1/admin/resolution/batch-apply", strings.NewReader(`{"requests":[`+decision+`]}`))
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusForbidden || runner.calls != 0 {
		t.Fatal("Origin authorized a batch")
	}
	application.config.AdminCLIToken = "owner-secret"
	request = localAdminTestRequest("POST", "/v1/admin/resolution/batch-apply", strings.NewReader(`{"requests":[`+decision+`]}`))
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("Authorization", "Bearer owner-secret")
	response = httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusOK || runner.input.Operation != "batch_apply" || len(runner.input.Requests) != 1 {
		t.Fatal("owner batch failed")
	}
}
func TestResolutionBatchRejectsOverflow(t *testing.T) {
	runner := &resolutionStub{}
	application := newAdminTestApp(runner)
	request := localAdminTestRequest("POST", "/v1/admin/resolution/batch-preview", strings.NewReader(`{"requests":[`+strings.Repeat(`{},`, 100)+`{}]}`))
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusBadRequest || runner.calls != 0 {
		t.Fatal("unbounded batch accepted")
	}
}

type overviewResolutionStub struct {
	syncRunnerStub
	results []resolutionResult
	views   []string
}

func (runner *overviewResolutionStub) Resolution(_ context.Context, request resolutionRequest) (resolutionResult, error) {
	result := runner.results[len(runner.views)]
	runner.views = append(runner.views, request.View)
	return result, nil
}

func TestReadCacheRedisResolutionOverviewLeavesCasesFresh(t *testing.T) {
	cache, unique := testRedisCache(t)
	at := time.Now().UTC().Format(time.RFC3339Nano)
	partial := resolutionResult{StatusCode: http.StatusOK, Data: json.RawMessage(
		`{"generated_at":"` + at + `","errors":{"fixtures":{"code":"timeout"}}}`)}
	complete := resolutionResult{StatusCode: http.StatusOK, Data: json.RawMessage(
		`{"generated_at":"` + at + `","errors":{},"categories":[],"sections":{},"priorities":[]}`)}
	detail := resolutionResult{StatusCode: http.StatusNotFound, Code: "case_not_found"}
	runner := &overviewResolutionStub{results: []resolutionResult{partial, complete, detail, detail, partial}}
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000", DatabaseURL: unique.Name},
		quietLogger(), readinessStub{}, unavailableProductStore{}, runner)
	application.cache = cache

	for _, check := range []struct {
		database string
		path     string
		status   int
		field    string
	}{
		{unique.Name, "overview", http.StatusOK, `"timeout"`},
		{unique.Name, "overview?page_size=50", http.StatusOK, `"categories"`},
		{unique.Name, "overview", http.StatusOK, `"categories"`},
		{unique.Name, "detail", http.StatusNotFound, `"case_not_found"`},
		{unique.Name, "detail", http.StatusNotFound, `"case_not_found"`},
		{unique.Name + "-other", "overview", http.StatusOK, `"timeout"`},
	} {
		application.config.DatabaseURL = check.database
		key := resolutionOverviewPolicy.key(application.resolutionOverviewScope()...)
		t.Cleanup(func() { _ = cache.client.Del(context.Background(), key).Err() })
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/resolution/"+check.path, nil))
		if response.Code != check.status || !strings.Contains(response.Body.String(), check.field) {
			t.Fatalf("%s: %d %s", check.path, response.Code, response.Body)
		}
	}
	if got := strings.Join(runner.views, ","); got != "overview,overview,detail,detail,overview" {
		t.Fatalf("bridge calls: %s", got)
	}
}

type countingOverviewStub struct {
	syncRunnerStub
	result resolutionResult
	calls  chan string
}

func (runner *countingOverviewStub) Resolution(_ context.Context, request resolutionRequest) (resolutionResult, error) {
	runner.calls <- request.View
	return runner.result, nil
}

func TestResolutionOverviewIsWarmBeforeTheFirstViewer(t *testing.T) {
	delay, interval := adminReadWarmDelay, adminReadWarmInterval
	adminReadWarmDelay, adminReadWarmInterval = 0, time.Hour
	t.Cleanup(func() { adminReadWarmDelay, adminReadWarmInterval = delay, interval })
	at := time.Now().UTC().Format(time.RFC3339Nano)
	runner := &countingOverviewStub{calls: make(chan string, 4), result: resolutionResult{StatusCode: http.StatusOK,
		Data: json.RawMessage(`{"generated_at":"` + at + `","errors":{},"categories":[],"sections":{},"priorities":[]}`)}}
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000"},
		quietLogger(), readinessStub{}, unavailableProductStore{}, runner)
	application.cache = newReadCache(Config{}, quietLogger())
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { application.keepAdminReadsWarm(ctx); close(done) }()
	t.Cleanup(func() { cancel(); <-done })

	if view := <-runner.calls; view != "overview" {
		t.Fatalf("warm-up computed %q", view)
	}
	// The computation stores its entry just after the bridge returns.
	deadline := time.Now().Add(5 * time.Second)
	for {
		application.cache.mu.Lock()
		warmed := len(application.cache.local) == 1
		application.cache.mu.Unlock()
		if warmed {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("warm-up did not store the overview")
		}
		time.Sleep(10 * time.Millisecond)
	}
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, localAdminTestRequest(http.MethodGet, "/v1/admin/resolution/overview", nil))
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"categories"`) {
		t.Fatalf("overview: %d %s", response.Code, response.Body)
	}
	select {
	case view := <-runner.calls:
		t.Fatalf("the first viewer waited for a computation (%s)", view)
	default:
	}
}

func TestExternalSourceAggregatesAreComputedOncePerScope(t *testing.T) {
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000"},
		quietLogger(), readinessStub{}, unavailableProductStore{}, unavailableSyncRunner{})
	application.cache = newReadCache(Config{}, quietLogger())
	computed := 0
	compute := func(context.Context) (json.RawMessage, error) {
		computed++
		return json.RawMessage(`{"r2bet":{"tracked":3}}`), nil
	}
	for _, scope := range []string{"a", "a", "b"} {
		value, err := application.externalSourceAggregates(context.Background(), []string{scope}, compute)
		if err != nil || string(value) != `{"r2bet":{"tracked":3}}` {
			t.Fatalf("%s: %s %v", scope, value, err)
		}
	}
	if computed != 2 {
		t.Fatalf("computed %d times, want once per scope", computed)
	}
}

func TestExternalSourceAggregateKeyIgnoresPaging(t *testing.T) {
	var keys []string
	store := &PostgresProductStore{aggregates: func(_ context.Context, key []string,
		_ func(context.Context) (json.RawMessage, error),
	) (json.RawMessage, error) {
		keys = append(keys, strings.Join(key, ","))
		return json.RawMessage(`{}`), nil
	}}
	codes := []string{"r2bet"}
	// The warm-up reads the default page; the registry page asks for page 1 of 100.
	for _, filters := range []ExternalPredictionFilters{{}, {Page: 1, PageSize: 100}} {
		if _, err := store.cachedExternalSourceAggregates(context.Background(), filters, codes); err != nil {
			t.Fatal(err)
		}
	}
	if len(keys) != 2 || keys[0] != keys[1] {
		t.Fatalf("paging changed the aggregate key: %q", keys)
	}
}

type sequenceOverviewStub struct {
	syncRunnerStub
	results chan resolutionResult
	calls   chan struct{}
}

func (runner *sequenceOverviewStub) Resolution(context.Context, resolutionRequest) (resolutionResult, error) {
	runner.calls <- struct{}{}
	return <-runner.results, nil
}

func TestIncompleteWarmOverviewIsRetriedSoon(t *testing.T) {
	delay, interval, retry := adminReadWarmDelay, adminReadWarmInterval, adminReadWarmRetry
	adminReadWarmDelay, adminReadWarmInterval, adminReadWarmRetry = 0, time.Hour, 10*time.Millisecond
	t.Cleanup(func() { adminReadWarmDelay, adminReadWarmInterval, adminReadWarmRetry = delay, interval, retry })
	at := time.Now().UTC().Format(time.RFC3339Nano)
	runner := &sequenceOverviewStub{results: make(chan resolutionResult, 2), calls: make(chan struct{}, 4)}
	runner.results <- resolutionResult{StatusCode: http.StatusOK, Data: json.RawMessage(
		`{"generated_at":"` + at + `","errors":{"missing":{"code":"timeout"}}}`)}
	runner.results <- resolutionResult{StatusCode: http.StatusOK, Data: json.RawMessage(
		`{"generated_at":"` + at + `","errors":{},"stale":{"missing":{}},"categories":[]}`)}
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000"},
		quietLogger(), readinessStub{}, unavailableProductStore{}, runner)
	application.cache = newReadCache(Config{}, quietLogger())
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { application.keepAdminReadsWarm(ctx); close(done) }()
	t.Cleanup(func() { cancel(); <-done })

	for range 2 {
		select {
		case <-runner.calls:
		case <-time.After(5 * time.Second):
			t.Fatal("the incomplete warm-up was not retried")
		}
	}
	select {
	case <-runner.calls:
		t.Fatal("warmed again after a complete overview instead of waiting the interval")
	case <-time.After(100 * time.Millisecond):
	}
}

type deadlineOverviewStub struct {
	syncRunnerStub
	remaining chan time.Duration
}

func (runner *deadlineOverviewStub) Resolution(ctx context.Context, _ resolutionRequest) (resolutionResult, error) {
	deadline, _ := ctx.Deadline()
	runner.remaining <- time.Until(deadline)
	return resolutionResult{StatusCode: http.StatusOK, Data: json.RawMessage(`{}`)}, nil
}

func TestOverviewComputationOutlivesTheViewerDeadline(t *testing.T) {
	runner := &deadlineOverviewStub{remaining: make(chan time.Duration, 1)}
	application := NewWithSyncRunner(Config{AllowedOrigin: "http://127.0.0.1:3000"},
		quietLogger(), readinessStub{}, unavailableProductStore{}, runner)
	application.cache = newReadCache(Config{}, quietLogger())
	ctx, cancel := context.WithTimeout(context.Background(), resolutionDeadline)
	defer cancel()
	_, _ = application.executeResolution(ctx, runner, resolutionRequest{Operation: "read", View: "overview"})
	// A fresh worker's start-up must not be cut off at the viewer's deadline.
	if remaining := <-runner.remaining; remaining <= resolutionDeadline {
		t.Fatalf("overview computation deadline %s is not beyond the viewer's %s", remaining, resolutionDeadline)
	}
}
