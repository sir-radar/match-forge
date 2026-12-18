package app

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

type syncRunnerStub struct {
	started  []SyncRequest
	stopped  []string
	retried  []string
	runs     []SyncRun
	startErr error
	getErr   error
}

func (runner *syncRunnerStub) Stop(_ context.Context, id string) (SyncRun, error) {
	runner.stopped = append(runner.stopped, id)
	return SyncRun{ID: id, Type: SyncMVP, Status: "CANCELLED", Parameters: map[string]interface{}{}, Summary: map[string]interface{}{}}, nil
}
func (runner *syncRunnerStub) Retry(_ context.Context, id string) (SyncRun, error) {
	runner.retried = append(runner.retried, id)
	return SyncRun{ID: "10000000-0000-4000-8000-000000000002", Type: SyncMVP, Status: "QUEUED", Parameters: map[string]interface{}{}, Summary: map[string]interface{}{}}, nil
}

func (runner *syncRunnerStub) Start(_ context.Context, request SyncRequest) (SyncRun, error) {
	runner.started = append(runner.started, request)
	if runner.startErr != nil {
		return SyncRun{}, runner.startErr
	}
	return SyncRun{
		ID: "10000000-0000-4000-8000-000000000001", Type: request.Type,
		Status: "QUEUED", RequestedAt: time.Date(2026, 9, 30, 10, 0, 0, 0, time.UTC),
		Parameters: map[string]interface{}{}, Summary: map[string]interface{}{},
	}, nil
}
func (runner *syncRunnerStub) List(context.Context) ([]SyncRun, error) { return runner.runs, nil }
func (runner *syncRunnerStub) Get(_ context.Context, id string) (SyncRun, error) {
	if runner.getErr != nil {
		return SyncRun{}, runner.getErr
	}
	return SyncRun{ID: id, Type: SyncOpenFootball, Status: "RUNNING", Parameters: map[string]interface{}{}, Summary: map[string]interface{}{}}, nil
}
func (runner *syncRunnerStub) Coverage(context.Context) (Coverage, error) {
	return Coverage{HistoricalMatches: 123}, nil
}

func newAdminTestApp(runner SyncRunner) *App {
	return NewWithSyncRunner(
		Config{AllowedOrigin: "http://127.0.0.1:3000"},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
		readinessStub{},
		unavailableProductStore{},
		runner,
	)
}

func TestCommandSyncRunnerShutdownCancelsAndWaitsForWorkers(t *testing.T) {
	workerContext, cancelWorker := context.WithCancelCause(context.Background())
	control := &syncRunControl{cancel: cancelWorker, done: make(chan struct{})}
	runner := &CommandSyncRunner{active: map[string]*syncRunControl{"run-1": control}}
	go func() {
		<-workerContext.Done()
		close(control.done)
	}()

	shutdownContext, cancelShutdown := context.WithTimeout(context.Background(), time.Second)
	defer cancelShutdown()
	runner.Shutdown(shutdownContext)

	if workerContext.Err() != context.Canceled {
		t.Fatalf("worker context error = %v, want canceled", workerContext.Err())
	}
	if cause := syncRunInterruption(workerContext); cause != errRunInterruptedBySystem {
		t.Fatalf("shutdown recorded as %v", cause)
	}
}

// A restart, lost lease or deadline is not an operator stop. Before P03 every
// interruption was recorded as "stopped by operator".
func TestSyncRunInterruptionNamesTheCause(t *testing.T) {
	parent, stopProcess := context.WithCancel(context.Background())
	tests := []struct {
		name   string
		cancel func(context.CancelCauseFunc)
		want   error
		status string
	}{
		{"operator", func(cancel context.CancelCauseFunc) { cancel(errRunStoppedByOperator) }, errRunStoppedByOperator, "CANCELLED"},
		{"lease", func(cancel context.CancelCauseFunc) { cancel(errRunLeaseLost) }, errRunLeaseLost, "FAILED"},
		{"deadline", func(cancel context.CancelCauseFunc) { cancel(errRunLiveDeadlineExceeded) }, errRunLiveDeadlineExceeded, "FAILED"},
		{"shutdown", func(cancel context.CancelCauseFunc) { cancel(errRunInterruptedBySystem) }, errRunInterruptedBySystem, "CANCELLED"},
		{"process signal", func(context.CancelCauseFunc) { stopProcess() }, errRunInterruptedBySystem, "CANCELLED"},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			run, cancel := context.WithCancelCause(parent)
			defer cancel(nil)
			test.cancel(cancel)
			// A later cause never replaces the first one.
			cancel(errRunLeaseLost)
			cause := syncRunInterruption(run)
			if cause != test.want || syncRunInterruptionStatus(cause) != test.status {
				t.Fatalf("cause = %v status = %s", cause, syncRunInterruptionStatus(cause))
			}
		})
	}
}

func TestLiveRunDeadlineAppliesOnlyToLiveLanes(t *testing.T) {
	for _, syncType := range []SyncType{SyncFotMob, SyncPitchAPI} {
		if !liveSyncLane(syncType) {
			t.Fatalf("%s must be a live lane", syncType)
		}
	}
	for _, syncType := range []SyncType{SyncHistoryBackfill, SyncResultRecovery, SyncPublicReports, SyncForecastRefresh, SyncExternalSettlement, SyncManualBackup} {
		if liveSyncLane(syncType) {
			t.Fatalf("%s must not get the live deadline", syncType)
		}
	}
}

func TestAdminSyncStartRoutesUseFixedTypes(t *testing.T) {
	tests := []struct {
		path string
		want SyncType
	}{
		{path: "/v1/admin/sync/mvp", want: SyncMVP},
		{path: "/v1/admin/sync/openfootball", want: SyncOpenFootball},
		{path: "/v1/admin/sync/football-data-uk", want: SyncFootballDataUK},
		{path: "/v1/admin/sync/history", want: SyncHistoryBackfill},
		{path: "/v1/admin/sync/result-recovery", want: SyncResultRecovery},
		{path: "/v1/admin/sync/forecast-refresh", want: SyncForecastRefresh},
		{path: "/v1/admin/sync/external-predictions", want: SyncExternalPredictions},
		{path: "/v1/admin/sync/fotmob", want: SyncFotMob},
		{path: "/v1/admin/sync/pitchapi", want: SyncPitchAPI},
		{path: "/v1/admin/sync/all", want: SyncAllData},
	}
	for _, test := range tests {
		t.Run(string(test.want), func(t *testing.T) {
			runner := &syncRunnerStub{}
			request := localAdminTestRequest(http.MethodPost, test.path, strings.NewReader(`{"date":"2026-09-30"}`))
			request.Header.Set("Content-Type", "application/json")
			response := httptest.NewRecorder()
			newAdminTestApp(runner).Handler().ServeHTTP(response, request)
			if response.Code != http.StatusAccepted {
				t.Fatalf("response = %d %s", response.Code, response.Body.String())
			}
			if len(runner.started) != 1 || runner.started[0].Type != test.want {
				t.Fatalf("started = %+v", runner.started)
			}
		})
	}
}

func TestAdminSyncStartExplainsPendingMigration(t *testing.T) {
	for _, test := range []struct {
		err  error
		want string
	}{
		{err: errSyncSchemaPending, want: "run make migrate"},
		{err: errProductUnavailable, want: "data synchronization is unavailable"},
	} {
		runner := &syncRunnerStub{startErr: test.err}
		request := localAdminTestRequest(http.MethodPost, "/v1/admin/sync/settle-external-predictions", strings.NewReader(`{}`))
		request.Header.Set("Content-Type", "application/json")
		response := httptest.NewRecorder()
		newAdminTestApp(runner).Handler().ServeHTTP(response, request)
		if response.Code != http.StatusServiceUnavailable || !strings.Contains(response.Body.String(), test.want) {
			t.Fatalf("response = %d %s", response.Code, response.Body.String())
		}
	}
}

func TestAdminSyncPassesFixtureBackfillStartDate(t *testing.T) {
	runner := &syncRunnerStub{}
	request := localAdminTestRequest(
		http.MethodPost,
		"/v1/admin/sync/mvp",
		strings.NewReader(`{"date":"2026-10-03","from_date":"2026-09-29"}`),
	)
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	newAdminTestApp(runner).Handler().ServeHTTP(response, request)
	if response.Code != http.StatusAccepted {
		t.Fatalf("response = %d %s", response.Code, response.Body.String())
	}
	if len(runner.started) != 1 || runner.started[0].FromDate != "2026-09-29" {
		t.Fatalf("started = %+v", runner.started)
	}
}

func TestAdminHistoryProviderSelection(t *testing.T) {
	tests := []struct {
		action, provider string
		want             int
	}{
		{"history", "fotmob", http.StatusAccepted},
		{"history", "pitchapi", http.StatusAccepted},
		{"history", "openfootball", http.StatusBadRequest},
		{"fotmob", "fotmob", http.StatusBadRequest},
	}
	for _, test := range tests {
		t.Run(test.action+"/"+test.provider, func(t *testing.T) {
			runner := &syncRunnerStub{}
			body := strings.NewReader(`{"provider":"` + test.provider + `","competition":"47","season":"2025/2026"}`)
			request := localAdminTestRequest(http.MethodPost, "/v1/admin/sync/"+test.action, body)
			response := httptest.NewRecorder()
			newAdminTestApp(runner).Handler().ServeHTTP(response, request)
			if response.Code != test.want {
				t.Fatalf("response = %d %s", response.Code, response.Body.String())
			}
			if test.want == http.StatusBadRequest {
				if len(runner.started) != 0 {
					t.Fatalf("unexpected job = %+v", runner.started)
				}
				return
			}
			started := runner.started[0]
			run := SyncRun{Type: started.Type, Parameters: syncParameters(started)}
			retry := syncRequestFromRun(run)
			args, err := syncCommandArgs(retry)
			if err != nil {
				t.Fatal(err)
			}
			if retry.Type != SyncHistoryBackfill {
				t.Fatalf("retry = %+v", retry)
			}
			for _, want := range []string{"backfill-history", "--provider-only " + test.provider, "--competition 47", "--season 2025/2026"} {
				if !strings.Contains(strings.Join(args, " "), want) {
					t.Fatalf("args = %q, missing %q", args, want)
				}
			}
		})
	}
}

func TestValidateSyncDateRangeRejectsReversedRange(t *testing.T) {
	_, err := validateSyncDateRange("2026-10-03", "2026-10-04")
	if err == nil || err.Error() != "from_date must not be after date" {
		t.Fatalf("error = %v", err)
	}
}

func TestOperationalCommandArgsIncludeRangeAndProviderCompetition(t *testing.T) {
	args, err := syncCommandArgs(SyncRequest{
		Type: SyncPitchAPI, Date: "2026-10-09", FromDate: "2026-10-01",
		Competition: "l_0bfbkO",
	})
	if err != nil {
		t.Fatal(err)
	}
	joined := strings.Join(args, " ")
	for _, expected := range []string{
		"pitchapi-sync", "--date 2026-10-09", "--from-date 2026-10-01",
		"--competition l_0bfbkO",
	} {
		if !strings.Contains(joined, expected) {
			t.Fatalf("args = %q; missing %q", joined, expected)
		}
	}
}

func TestContextReportCommandUsesDedicatedCLI(t *testing.T) {
	args, err := syncCommandArgs(SyncRequest{Type: SyncContextReports})
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(args, " "); !strings.Contains(got, "refresh-context-reports") {
		t.Fatalf("context report command = %q", got)
	}
}

func TestCommandFailureIncludesLastLogLine(t *testing.T) {
	logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
	if err != nil {
		t.Fatal(err)
	}
	defer logFile.Close()
	if _, err = logFile.WriteString("progress\nerror: OpenFootball fetch failed\n"); err != nil {
		t.Fatal(err)
	}

	failure := commandFailure(errors.New("exit status 1"), logFile)
	if failure.Error() != "exit status 1: error: OpenFootball fetch failed" {
		t.Fatalf("failure = %q", failure)
	}
}

func TestCommandFailureRecordsCauseNotPostgresContext(t *testing.T) {
	tests := []struct {
		name string
		log  string
		want string
	}{
		{
			name: "fenced publication",
			log: "progress\nerror: sync worker ownership lost\n" +
				"CONTEXT:  PL/pgSQL function authorize_worker_publication() line 16 at RAISE\n" +
				"SQL statement \"SELECT football.authorize_worker_publication()\"\n" +
				"PL/pgSQL function check_worker_publication() line 3 at PERFORM\n",
			want: "exit status 1: error: sync worker ownership lost",
		},
		{
			name: "schema ahead of code",
			log: "error: relation \"football.external_prediction_context_current\" does not exist\n" +
				"LINE 58:         LEFT JOIN football.external_prediction_context_curre...\n" +
				"                           ^\n",
			want: "exit status 1: error: relation \"football.external_prediction_context_current\" does not exist",
		},
		{
			name: "python traceback",
			log: "Traceback (most recent call last):\n  File \"storage.py\", line 202, in _call\n" +
				"    raise WorkLeaseLost(\"work lease ownership lost\") from error\n" +
				"football.work.storage.WorkLeaseLost: work lease ownership lost\n",
			want: "exit status 1: football.work.storage.WorkLeaseLost: work lease ownership lost",
		},
		{
			name: "no stated cause keeps last line",
			log:  "progress\nlast message\n   ^\n",
			want: "exit status 1: last message",
		},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
			if err != nil {
				t.Fatal(err)
			}
			defer logFile.Close()
			if _, err = logFile.WriteString(test.log); err != nil {
				t.Fatal(err)
			}
			if failure := commandFailure(errors.New("exit status 1"), logFile); failure.Error() != test.want {
				t.Fatalf("failure = %q, want %q", failure, test.want)
			}
		})
	}
}

func TestExternalCollectionRangeReachesWorker(t *testing.T) {
	args, err := providerSyncCommandArgs(SyncRequest{
		Type: SyncExternalPredictions, Date: "2026-11-20", FromDate: "2026-11-19", ExternalSource: "freesoccertips_eu",
	})
	want := []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli", "external-predictions",
		"--date", "2026-11-20", "--from-date", "2026-11-19", "--source", "freesoccertips_eu"}
	if err != nil || strings.Join(args, " ") != strings.Join(want, " ") {
		t.Fatalf("command = %v, error = %v, want %v", args, err, want)
	}
}

func TestExternalCollectionPinsDefaultEndDateInLagos(t *testing.T) {
	now := time.Date(2026, time.November, 19, 23, 30, 0, 0, time.UTC)
	request := SyncRequest{Type: SyncExternalPredictions, FromDate: "2026-11-19"}.withExternalCollectionEndDate(now)
	if request.Date != "2026-11-20" || externalCollectionTimeout(request) != 6*time.Minute {
		t.Fatalf("range = %s through %s, budget = %s", request.FromDate, request.Date, externalCollectionTimeout(request))
	}
}

func TestExternalCollectionKeepsStructuredOutcome(t *testing.T) {
	request := SyncRequest{Type: SyncExternalPredictions}
	for _, tc := range []struct {
		payload    string
		wantStatus string
		wantIssue  string
	}{
		{`{"status":"COMPLETED_WITH_ERRORS","failed_sources":0,"sources":[{"attempted":true,"error":"Unsupported selection (1)"}]}`,
			"SUCCEEDED", ""},
		{`{"status":"COMPLETED_WITH_ERRORS","failed_sources":1,"issue":"r2bet on 2026-11-20: Source publication failed"}`,
			"FAILED", "r2bet on 2026-11-20: Source publication failed"},
		{`{"status":"FAILED","sources":[{"attempted":true,"error":"The date could not be verified"}]}`,
			"FAILED", "The date could not be verified"},
	} {
		summary, err := syncCommandSummary(tc.payload, errors.New("exit status 1"), nil)
		if err != nil || summary["errors"] != nil {
			t.Fatalf("summary = %v, err = %v", summary, err)
		}
		status, message := syncCompletion(summary, request)
		if status != tc.wantStatus || (message == nil) != (tc.wantIssue == "") ||
			(message != nil && *message != tc.wantIssue) {
			t.Fatalf("completion = %v, %v for %s", status, message, tc.payload)
		}
	}
}

func TestSyncCompletionMarksPartialWorkflowFailed(t *testing.T) {
	status, message := syncCompletion(map[string]interface{}{
		"status":          "COMPLETED_WITH_ERRORS",
		"failure_reasons": map[string]interface{}{"mvp": "API-Football request limit reached"},
	}, SyncRequest{Type: SyncMVP})
	if status != "FAILED" {
		t.Fatalf("status = %q", status)
	}
	if message == nil || *message != "one or more data synchronization operations failed; see the run summary for details" {
		t.Fatalf("message = %v", message)
	}

	status, message = syncCompletion(map[string]interface{}{"status": "COMPLETED"}, SyncRequest{Type: SyncMVP})
	if status != "SUCCEEDED" || message != nil {
		t.Fatalf("completion = %q %v", status, message)
	}
}

func TestSyncCompletionDoesNotReportUnrecoveredRequestAsSuccess(t *testing.T) {
	status, message := syncCompletion(map[string]interface{}{
		"status": "COMPLETED_UNRESOLVED", "request_outcome": "NOT_RETURNED", "successful_requests": 1,
	}, SyncRequest{Type: SyncResultRecovery, FixtureID: "10000000-0000-4000-8000-000000000001"})
	if status != "FAILED" || message == nil || *message != "requested result was not recovered: NOT_RETURNED" {
		t.Fatalf("completion = %q %v", status, message)
	}
	status, message = syncCompletion(map[string]interface{}{
		"status": "COMPLETED", "request_outcome": "RECOVERED",
	}, SyncRequest{Type: SyncResultRecovery})
	if status != "SUCCEEDED" || message != nil {
		t.Fatalf("completion = %q %v", status, message)
	}
}

func TestRunCommandAcceptsStructuredPartialFailure(t *testing.T) {
	logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
	if err != nil {
		t.Fatal(err)
	}
	defer logFile.Close()
	runner := &CommandSyncRunner{ctx: context.Background(), repoRoot: t.TempDir()}

	summary, err := runner.runCommand(
		context.Background(),
		"run-id",
		[]string{"/bin/sh", "-c", `echo '{"status":"COMPLETED_WITH_ERRORS","errors":{"mvp":"quota"}}'; exit 1`},
		logFile, false,
	)
	if err != nil {
		t.Fatal(err)
	}
	if summary["status"] != "COMPLETED_WITH_ERRORS" {
		t.Fatalf("summary = %+v", summary)
	}
}

func TestRunCommandPreservesOriginalCauseBeforeGenericSummary(t *testing.T) {
	logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
	if err != nil {
		t.Fatal(err)
	}
	defer logFile.Close()
	runner := &CommandSyncRunner{repoRoot: t.TempDir()}
	summary, err := runner.runCommand(context.Background(), "run-id", []string{"/bin/sh", "-c",
		`echo 'NameError: retained fixture_id is missing' >&2; echo '{"status":"FAILED","errors":{}}'; exit 1`}, logFile, false)
	if err != nil {
		t.Fatal(err)
	}
	errors := summary["errors"].(map[string]interface{})
	if !strings.Contains(errors["process"].(string), "NameError: retained fixture_id is missing") {
		t.Fatalf("original cause lost: %+v", summary)
	}
}

func TestRunCommandRedactsBothStreamsAcrossWrites(t *testing.T) {
	logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
	if err != nil {
		t.Fatal(err)
	}
	defer logFile.Close()
	runner := &CommandSyncRunner{repoRoot: t.TempDir()}
	summary, err := runner.runCommand(context.Background(), "run-id", []string{"/bin/sh", "-c",
		`printf 'API_'; printf 'KEY=stdout-private\n'; printf 'password="two words"\nAuthorization: Bearer stderr-private\n' >&2; echo '{"status":"FAILED","errors":{"source":"token=summary-private"}}'; exit 1`}, logFile, false)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = logFile.Seek(0, io.SeekStart); err != nil {
		t.Fatal(err)
	}
	logBytes, err := io.ReadAll(logFile)
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(summary)
	if err != nil {
		t.Fatal(err)
	}
	for _, secret := range []string{"stdout-private", "two words", "stderr-private", "summary-private"} {
		if strings.Contains(string(logBytes), secret) || strings.Contains(string(encoded), secret) {
			t.Fatalf("credential retained in log or summary: %q", secret)
		}
	}
}

func TestSyncErrorsRedactNestedCredentials(t *testing.T) {
	t.Setenv("PITCHAPI_API_KEY", "exact-private-value")
	summary := map[string]interface{}{"errors": map[string]interface{}{
		"source": "HTTP failure https://user:password@example.invalid?token=urlsecret API_KEY=secret exact-private-value",
	}, "failures": []interface{}{map[string]interface{}{"error": "token=othersecret"}}}
	sanitizeSyncSummary(summary)
	encoded, err := json.Marshal(summary)
	if err != nil {
		t.Fatal(err)
	}
	for _, secret := range []string{"password", "urlsecret", "=secret", "exact-private-value", "othersecret"} {
		if strings.Contains(string(encoded), secret) {
			t.Fatalf("secret %q exposed in %s", secret, encoded)
		}
	}
}

func TestRunCommandCancellationStopsProcessGroup(t *testing.T) {
	logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
	if err != nil {
		t.Fatal(err)
	}
	defer logFile.Close()
	ctx, cancel := context.WithCancel(context.Background())
	runner := &CommandSyncRunner{repoRoot: t.TempDir()}
	done := make(chan error, 1)
	go func() {
		_, runErr := runner.runCommand(
			ctx, "run-id", []string{"/bin/sh", "-c", "sleep 30"}, logFile, false,
		)
		done <- runErr
	}()
	time.Sleep(50 * time.Millisecond)
	cancel()
	select {
	case runErr := <-done:
		if runErr == nil {
			t.Fatal("expected cancelled command error")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("cancelled command did not stop")
	}
}

func TestAdminSyncStopAndRetryRoutes(t *testing.T) {
	runner := &syncRunnerStub{}
	application := newAdminTestApp(runner)
	for _, test := range []struct {
		path   string
		status int
	}{
		{path: "/v1/admin/sync-runs/run-one/stop", status: http.StatusOK},
		{path: "/v1/admin/sync-runs/run-one/retry", status: http.StatusAccepted},
	} {
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, localAdminTestRequest(http.MethodPost, test.path, nil))
		if response.Code != test.status {
			t.Fatalf("%s response = %d %s", test.path, response.Code, response.Body.String())
		}
	}
	if len(runner.stopped) != 1 || runner.stopped[0] != "run-one" {
		t.Fatalf("stopped = %v", runner.stopped)
	}
	if len(runner.retried) != 1 || runner.retried[0] != "run-one" {
		t.Fatalf("retried = %v", runner.retried)
	}
}

func TestRetryReconstructsRequestAndRecordsLineage(t *testing.T) {
	requestedDate := "2026-10-11"
	run := SyncRun{
		ID: "10000000-0000-4000-8000-000000000001", Type: SyncPitchAPI,
		Status: "FAILED", RequestedDate: &requestedDate,
		Parameters: map[string]interface{}{"from_date": "2026-10-09", "competition": "l_0bfbkO"},
	}
	request := syncRequestFromRun(run)
	parameters := syncParameters(request)
	if parameters["retry_of_run_id"] != run.ID || request.FromDate != "2026-10-09" || request.Competition != "l_0bfbkO" {
		t.Fatalf("request = %+v parameters = %+v", request, parameters)
	}
}

func TestAdminSyncListGetAndErrors(t *testing.T) {
	runner := &syncRunnerStub{runs: []SyncRun{{ID: "one", Type: SyncMVP, Status: "SUCCEEDED"}}}
	application := newAdminTestApp(runner)
	list := httptest.NewRecorder()
	application.Handler().ServeHTTP(list, localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs", nil))
	if list.Code != http.StatusOK || !strings.Contains(list.Body.String(), `"historical_matches":123`) {
		t.Fatalf("list = %d %s", list.Code, list.Body.String())
	}
	if !strings.Contains(list.Body.String(), `"provider_configuration"`) {
		t.Fatalf("list omits provider configuration: %s", list.Body.String())
	}
	get := httptest.NewRecorder()
	application.Handler().ServeHTTP(get, localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs/one", nil))
	if get.Code != http.StatusOK || !strings.Contains(get.Body.String(), `"status":"RUNNING"`) {
		t.Fatalf("get = %d %s", get.Code, get.Body.String())
	}

	runner.getErr = errSyncRunNotFound
	missing := httptest.NewRecorder()
	application.Handler().ServeHTTP(missing, localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs/missing", nil))
	if missing.Code != http.StatusNotFound {
		t.Fatalf("missing = %d %s", missing.Code, missing.Body.String())
	}
}

func TestAdminSyncConflictFailureAndCORSPreflight(t *testing.T) {
	runner := &syncRunnerStub{startErr: syncConflictError{ActiveRun: SyncRun{
		ID: "10000000-0000-4000-8000-000000000001", Type: SyncHistoryBackfill,
		Status: "RUNNING", Parameters: map[string]interface{}{}, Summary: map[string]interface{}{},
	}}}
	application := newAdminTestApp(runner)
	conflict := httptest.NewRecorder()
	application.Handler().ServeHTTP(conflict, localAdminTestRequest(http.MethodPost, "/v1/admin/sync/history", nil))
	if conflict.Code != http.StatusConflict || !strings.Contains(conflict.Body.String(), `"active_run"`) {
		t.Fatalf("conflict = %d %s", conflict.Code, conflict.Body.String())
	}

	runner.startErr = errors.New("database unavailable")
	failure := httptest.NewRecorder()
	application.Handler().ServeHTTP(failure, localAdminTestRequest(http.MethodPost, "/v1/admin/sync/history", nil))
	if failure.Code != http.StatusInternalServerError {
		t.Fatalf("failure = %d %s", failure.Code, failure.Body.String())
	}

	preflightRequest := localAdminTestRequest(http.MethodOptions, "/v1/admin/sync/all", nil)
	preflightRequest.Header.Set("Origin", "http://127.0.0.1:3000")
	preflightRequest.Header.Set("Access-Control-Request-Method", http.MethodPost)
	preflight := httptest.NewRecorder()
	application.Handler().ServeHTTP(preflight, preflightRequest)
	if preflight.Code != http.StatusNoContent || preflight.Header().Get("Access-Control-Allow-Methods") != "GET, POST, OPTIONS" {
		t.Fatalf("preflight = %d headers=%v", preflight.Code, preflight.Header())
	}
}

func localAdminTestRequest(method, path string, body io.Reader) *http.Request {
	request := httptest.NewRequest(method, path, body)
	request.Host = "127.0.0.1:8080"
	request.RemoteAddr = "127.0.0.1:50000"
	request.Header.Set("Origin", "http://127.0.0.1:3000")
	request.Header.Set("Content-Type", "application/json")
	return request
}

func TestAdminAccessRejectsUnauthorizedMutations(t *testing.T) {
	for _, path := range []string{"/v1/admin/sync/mvp", "/v1/admin/sync/settle-external-predictions", "/v1/admin/sync-runs/run-one/stop", "/v1/admin/sync-runs/run-one/retry"} {
		for _, invalid := range []string{"origin", "host", "peer", "content-type", "origin-less"} {
			t.Run(path+"/"+invalid, func(t *testing.T) {
				runner := &syncRunnerStub{}
				request := localAdminTestRequest(http.MethodPost, path, strings.NewReader(`{}`))
				expected := http.StatusForbidden
				switch invalid {
				case "origin":
					request.Header.Set("Origin", "https://untrusted.example")
				case "host":
					request.Host = "untrusted.example:8080"
				case "peer":
					request.RemoteAddr = "192.0.2.1:50000"
				case "origin-less":
					request.Header.Del("Origin")
				case "content-type":
					request.Header.Set("Content-Type", "text/plain")
					expected = http.StatusUnsupportedMediaType
				}
				response := httptest.NewRecorder()
				newAdminTestApp(runner).Handler().ServeHTTP(response, request)
				if response.Code != expected {
					t.Fatalf("status = %d, want %d", response.Code, expected)
				}
				if len(runner.started)+len(runner.stopped)+len(runner.retried) != 0 {
					t.Fatal("unauthorized mutation invoked runner")
				}
			})
		}
	}
}

func TestOriginlessAdminRequiresConstantTimeValidatedCredential(t *testing.T) {
	for _, authorization := range []string{"", "Bearer wrong", "Basic approved-secret", "Bearer approved-secret"} {
		t.Run(authorization, func(t *testing.T) {
			runner := &syncRunnerStub{}
			application := newAdminTestApp(runner)
			application.config.AdminCLIToken = "approved-secret"
			request := localAdminTestRequest(http.MethodPost, "/v1/admin/sync/mvp", strings.NewReader(`{}`))
			request.Header.Del("Origin")
			request.Header.Set("Authorization", authorization)
			response := httptest.NewRecorder()
			application.Handler().ServeHTTP(response, request)
			if authorization == "Bearer approved-secret" {
				if response.Code != http.StatusAccepted || len(runner.started) != 1 {
					t.Fatalf("authorized response: %d", response.Code)
				}
			} else if response.Code != http.StatusForbidden || len(runner.started) != 0 {
				t.Fatal("invalid credential accepted")
			}
		})
	}
}

func TestNonLoopbackAdminExposureIsAlwaysDenied(t *testing.T) {
	runner := &syncRunnerStub{}
	application := newAdminTestApp(runner)
	application.config.Address = "0.0.0.0:8080"
	request := localAdminTestRequest(http.MethodPost, "/v1/admin/sync/mvp", strings.NewReader(`{}`))
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusForbidden || len(runner.started) != 0 {
		t.Fatal("non-loopback admin exposed")
	}
}

func TestAdministrativeReadsRequireApprovedLocalAccess(t *testing.T) {
	for _, origin := range []string{"", "https://untrusted.example", "http://127.0.0.1:3000"} {
		request := localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs", nil)
		request.Header.Del("Content-Type")
		request.Header.Set("Origin", origin)
		response := httptest.NewRecorder()
		newAdminTestApp(&syncRunnerStub{}).Handler().ServeHTTP(response, request)
		want := http.StatusForbidden
		if origin == "http://127.0.0.1:3000" {
			want = http.StatusOK
		}
		if response.Code != want {
			t.Fatalf("origin %q: status %d, want %d", origin, response.Code, want)
		}
	}
	application := newAdminTestApp(&syncRunnerStub{})
	application.config.AdminCLIToken = "approved-secret"
	request := localAdminTestRequest(http.MethodGet, "/v1/admin/sync-runs", nil)
	request.Header.Del("Origin")
	request.Header.Del("Content-Type")
	request.Header.Set("Authorization", "Bearer approved-secret")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	if response.Code != http.StatusOK {
		t.Fatalf("authorized origin-less read: status %d", response.Code)
	}
}

func TestExternalSourceAuditRequiresLocalAdminAccess(t *testing.T) {
	application := newAdminTestApp(&syncRunnerStub{})
	path := "/v1/admin/external-sources?date=invalid"
	for origin, want := range map[string]int{
		"https://untrusted.example": http.StatusForbidden,
		"http://127.0.0.1:3000":     http.StatusBadRequest,
	} {
		request := localAdminTestRequest(http.MethodGet, path, nil)
		request.Header.Set("Origin", origin)
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("origin %q: status %d, want %d", origin, response.Code, want)
		}
	}
}

func TestExternalSettlementAcceptsAnOptionalDateAndSourceScope(t *testing.T) {
	runner := &syncRunnerStub{}
	handler := newAdminTestApp(runner).Handler()
	path := "/v1/admin/sync/settle-external-predictions"
	for _, input := range []struct {
		body   string
		status int
	}{
		{`{"fixture_id":"x"}`, http.StatusBadRequest},
		{`{"from_date":"2026-10-02","date":"2026-10-01"}`, http.StatusBadRequest},
		{`{"date":"30/09/2026"}`, http.StatusBadRequest},
		{`{"source":"Bad Source"}`, http.StatusBadRequest},
		{`{}`, http.StatusAccepted},
		{`{"from_date":"2026-09-28","date":"2026-09-30","source":"manual_import"}`, http.StatusAccepted},
	} {
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, localAdminTestRequest(http.MethodPost, path, strings.NewReader(input.body)))
		if response.Code != input.status {
			t.Fatalf("%s returned %d: %s", input.body, response.Code, response.Body)
		}
	}
	verifySettlementJobs(t, runner.started)
}

func verifySettlementJobs(t *testing.T, started []SyncRequest) {
	t.Helper()
	if len(started) != 2 || started[0].Type != SyncExternalSettlement || started[0].Initiator != "LOCAL_ADMIN_BROWSER" {
		t.Fatalf("unexpected settlement jobs: %+v", started)
	}
	base := ".tools/bin/uv run python -m football.product.cli settle-external-predictions"
	for index, want := range []string{base, base + " --date 2026-09-30 --from-date 2026-09-28 --source manual_import"} {
		args, err := syncCommandArgs(started[index])
		if err != nil || strings.Join(args, " ") != want {
			t.Fatalf("settlement args = %v, %v; want %s", args, err, want)
		}
	}
	retried := syncRequestFromRun(SyncRun{Type: SyncExternalSettlement, RequestedDate: &started[1].Date,
		Parameters: syncParameters(started[1])})
	if retried.FromDate != "2026-09-28" || retried.Date != "2026-09-30" || retried.ExternalSource != "manual_import" {
		t.Fatalf("retry lost the settlement scope: %+v", retried)
	}
}

type noCoverageRunner struct{ syncRunnerStub }

func (noCoverageRunner) Coverage(context.Context) (Coverage, error) {
	panic("Live Sync must not run the history coverage query")
}

func TestLiveSyncReadsRunsWithoutHistoricalCoverage(t *testing.T) {
	runner := &noCoverageRunner{syncRunnerStub{runs: []SyncRun{{ID: "live"}}}}
	response := httptest.NewRecorder()
	newAdminTestApp(runner).Handler().ServeHTTP(response, localAdminTestRequest(
		http.MethodGet, "/v1/admin/sync-runs?include_coverage=false", nil))
	var body struct {
		Runs           []SyncRun       `json:"runs"`
		Coverage       json.RawMessage `json:"coverage"`
		CoverageStatus string          `json:"coverage_status"`
	}
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &body) != nil ||
		len(body.Runs) != 1 || body.Runs[0].ID != "live" ||
		string(body.Coverage) != "null" || body.CoverageStatus != "" {
		t.Fatalf("Live Sync status: %d %s", response.Code, response.Body.String())
	}
}

func TestSyncRetryPreservesAssessmentScoreRefreshAndDuplicateResolutionParameters(t *testing.T) {
	cases := []struct {
		name     string
		original SyncRequest
		wantArg  string
	}{
		{
			name:     "provider integrity assessment",
			original: SyncRequest{Type: SyncProviderIntegrity, HistoryProvider: "openfootball", AssessmentKind: "VERIFICATION"},
			wantArg:  "provider-integrity assess --provider openfootball --kind VERIFICATION",
		},
		{
			name: "score refresh matchday",
			original: SyncRequest{
				Type: SyncResultRecovery, ScoreRefreshMatchday: "2026-11-29", ScoreRefreshTimezone: "Africa/Lagos",
			},
			wantArg: "recover-results --matchday 2026-11-29 --timezone Africa/Lagos",
		},
		{
			name: "duplicate resolution with governed deletion",
			original: SyncRequest{
				Type: SyncResultRecovery, DuplicateResolutionMatchday: "2026-11-29",
				DuplicateResolutionTimezone: "UTC", DuplicateResolutionDeletion: true,
			},
			wantArg: "resolve-duplicates --matchday 2026-11-29 --timezone UTC --governed-deletion-minutes",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			raw, err := json.Marshal(syncParameters(tc.original))
			if err != nil {
				t.Fatal(err)
			}
			var decoded map[string]interface{}
			if err := json.Unmarshal(raw, &decoded); err != nil {
				t.Fatal(err)
			}
			retried := syncRequestFromRun(SyncRun{ID: "run-1", Type: tc.original.Type, Parameters: decoded})
			args, err := syncCommandArgs(retried)
			if err != nil || !strings.Contains(strings.Join(args, " "), tc.wantArg) {
				t.Fatalf("retried=%+v args=%v err=%v, want %q", retried, args, err, tc.wantArg)
			}
		})
	}
}

func TestAdminSyncRejectsInvalidDateRangeWithBadRequestAndCapsExternalTimeout(t *testing.T) {
	for _, body := range []string{`{"date":"not-a-date"}`, `{"from_date":"2026-10-05","date":"2026-10-01"}`} {
		runner := &syncRunnerStub{}
		response := httptest.NewRecorder()
		newAdminTestApp(runner).Handler().ServeHTTP(response, localAdminTestRequest(http.MethodPost, "/v1/admin/sync/mvp", strings.NewReader(body)))
		if response.Code != http.StatusBadRequest || len(runner.started) != 0 {
			t.Fatalf("%s returned %d (started=%d): %s", body, response.Code, len(runner.started), response.Body)
		}
	}
	if _, err := validateSyncDateRange("2026-10-01", "2026-10-05"); !errors.Is(err, errSyncDateRange) {
		t.Fatalf("date range error does not unwrap to errSyncDateRange: %v", err)
	}
	huge := SyncRequest{Type: SyncExternalPredictions, FromDate: "2000-01-01", Date: "2099-12-31"}
	if got := externalCollectionTimeout(huge); got != maxExternalCollectionTimeout {
		t.Fatalf("externalCollectionTimeout(100y) = %s, want %s", got, maxExternalCollectionTimeout)
	}
}

func TestSyncRunStatusHelpers(t *testing.T) {
	cases := []struct {
		status   SyncRunStatus
		active   bool
		terminal bool
		retry    bool
	}{
		{SyncRunQueued, true, false, false},
		{SyncRunRunning, true, false, false},
		{SyncRunSucceeded, false, true, false},
		{SyncRunFailed, false, true, true},
		{SyncRunCancelled, false, true, true},
	}
	for _, tc := range cases {
		if tc.status.IsActive() != tc.active || tc.status.IsTerminal() != tc.terminal || tc.status.CanRetry() != tc.retry {
			t.Fatalf("SyncRunStatus(%q) mismatch: active=%v terminal=%v retry=%v", tc.status, tc.status.IsActive(), tc.status.IsTerminal(), tc.status.CanRetry())
		}
	}
}

func TestProviderMatchdayDerivedComplete(t *testing.T) {
	source10 := 10
	complete := ProviderMatchdayCoverage{SourceCount: &source10, AcquiredCount: 10, MappedCount: 10, MissingCount: 0, CanonicalMissingCount: 2, RequestFailures: 0}
	populateProviderMatchdayDerived(&complete)
	if complete.CoveragePct != 100.0 || complete.AcquisitionPct == nil || *complete.AcquisitionPct != 100.0 || complete.MappingPct == nil || *complete.MappingPct != 100.0 || complete.RecoverableGaps != 2 || complete.EnumerationStatus != "VERIFIED_COMPLETE" || complete.RecoveryProgress != "COMPLETE" {
		t.Fatalf("unexpected complete coverage: %+v", complete)
	}
}

func TestProviderMatchdayDerivedUnknownSource(t *testing.T) {
	unknown := ProviderMatchdayCoverage{AcquiredCount: 10, MappedCount: 10, MissingCount: 0, CanonicalMissingCount: 2, RequestFailures: 0}
	populateProviderMatchdayDerived(&unknown)
	if unknown.AcquisitionPct != nil || unknown.EnumerationStatus != "UNKNOWN_SOURCE_TOTAL" || unknown.RecoveryProgress != "COMPLETE" {
		t.Fatalf("unexpected unknown-source coverage: %+v", unknown)
	}
}

func TestProviderMatchdayDerivedReplay(t *testing.T) {
	source := 12
	replay := ProviderMatchdayCoverage{SourceCount: &source, AcquiredCount: 10, MappedCount: 8, MissingCount: 2, CanonicalMissingCount: 1, RequestFailures: 0}
	populateProviderMatchdayDerived(&replay)
	if replay.CoveragePct != 80.0 || replay.AcquisitionPct == nil || *replay.AcquisitionPct != float64(10)*100.0/12.0 || replay.RecoverableGaps != 3 || replay.EnumerationStatus != "VERIFIED_COMPLETE" || replay.RecoveryProgress != "REPLAY_ELIGIBLE" {
		t.Fatalf("unexpected replay coverage: %+v", replay)
	}
}

func TestProviderMatchdayDerivedIncomplete(t *testing.T) {
	incomplete := ProviderMatchdayCoverage{AcquiredCount: 4, MappedCount: 2, MissingCount: 2, RequestFailures: 1}
	populateProviderMatchdayDerived(&incomplete)
	if incomplete.EnumerationStatus != "INCOMPLETE_SOURCE_ENUMERATION" || incomplete.RecoveryProgress != "RETRY_DUE" {
		t.Fatalf("unexpected incomplete coverage: %+v", incomplete)
	}
}

func TestSoccerwayIntegritySummaryJSON(t *testing.T) {
	cov := Coverage{
		SoccerwayIntegrity: &SoccerwayIntegritySummary{
			ActiveHoldsByReason: map[string]int{"no exact canonical candidate": 12},
			DiscoveryByReason:   map[string]int{"NO_VERIFIED_CANDIDATE": 5},
			LatestTimingSeconds: map[string]float64{"source_fetch": 1.25},
		},
	}
	raw, err := json.Marshal(cov)
	if err != nil {
		t.Fatalf("marshal coverage: %v", err)
	}
	var decoded Coverage
	if err := json.Unmarshal(raw, &decoded); err != nil {
		t.Fatalf("unmarshal coverage: %v", err)
	}
	if decoded.SoccerwayIntegrity == nil || decoded.SoccerwayIntegrity.ActiveHoldsByReason["no exact canonical candidate"] != 12 {
		t.Fatalf("unexpected decoded integrity summary: %+v", decoded.SoccerwayIntegrity)
	}
}

func TestSoccerwayFixturesIncrementalArgs(t *testing.T) {
	hasArg := func(args []string, target string) bool {
		for _, a := range args {
			if a == target {
				return true
			}
		}
		return false
	}
	incArgs, err := syncCommandArgs(SyncRequest{Type: SyncSoccerwayFixtures, Incremental: true})
	if err != nil {
		t.Fatalf("incremental syncCommandArgs: %v", err)
	}
	if !hasArg(incArgs, "--incremental") {
		t.Fatalf("expected --incremental in args, got %v", incArgs)
	}
	scopedArgs, err := syncCommandArgs(SyncRequest{Type: SyncSoccerwayFixtures, Incremental: true, Date: "2026-12-09"})
	if err != nil {
		t.Fatalf("scoped syncCommandArgs: %v", err)
	}
	if hasArg(scopedArgs, "--incremental") {
		t.Fatalf("expected no --incremental when date is set, got %v", scopedArgs)
	}
}

func TestExternalMatchRecoveryEndpointAndArgs(t *testing.T) {
	runner := &syncRunnerStub{}
	handler := newAdminTestApp(runner).Handler()
	path := "/v1/admin/sync/recover-external-fixture-reviews"
	for _, input := range []struct {
		body   string
		status int
	}{
		{`{"from_date":"2026-10-02","date":"2026-10-01"}`, http.StatusBadRequest},
		{`{"source":"Bad Source"}`, http.StatusBadRequest},
		{`{}`, http.StatusAccepted},
		{`{"from_date":"2026-09-28","date":"2026-09-30","source":"predictz"}`, http.StatusAccepted},
	} {
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, localAdminTestRequest(http.MethodPost, path, strings.NewReader(input.body)))
		if response.Code != input.status {
			t.Fatalf("%s returned %d: %s", input.body, response.Code, response.Body)
		}
	}
	if len(runner.started) != 2 || runner.started[0].Type != SyncExternalMatchRecovery {
		t.Fatalf("unexpected recovery jobs: %+v", runner.started)
	}
	base := ".tools/bin/uv run python -m football.product.cli recover-awaiting-fixture-reviews"
	for index, want := range []string{base, base + " --date 2026-09-30 --from-date 2026-09-28 --source predictz"} {
		args, err := syncCommandArgs(runner.started[index])
		if err != nil || strings.Join(args, " ") != want {
			t.Fatalf("recovery args = %v, %v; want %s", args, err, want)
		}
	}
}

func TestRunCommandRejectsMalformedAndMultipleJSON(t *testing.T) {
	runner := &CommandSyncRunner{repoRoot: t.TempDir()}
	for _, tc := range []struct {
		name    string
		script  string
		wantErr string
	}{
		{
			name:    "pretty printed json regression",
			script:  `printf '{\n  "competitions_attempted": 1\n}\n'`,
			wantErr: "invalid character '}' looking for beginning of value",
		},
		{
			name:    "empty stdout",
			script:  `true`,
			wantErr: "sync command did not return structured JSON",
		},
		{
			name:    "partial truncated json",
			script:  `printf '{"competitions_attempted":'`,
			wantErr: "sync command did not return structured JSON",
		},
		{
			name:    "multiple json docs on separate lines",
			script:  `printf '{"a":1}\n{"b":2}\n'`,
			wantErr: "multiple JSON documents",
		},
		{
			name:    "multiple json docs on same line",
			script:  `printf '{"a":1}{"b":2}\n'`,
			wantErr: "sync command did not return structured JSON",
		},
		{
			name:    "non-zero exit without structured json",
			script:  `echo 'error: database unavailable' >&2; exit 1`,
			wantErr: "error: database unavailable",
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
			if err != nil {
				t.Fatal(err)
			}
			defer logFile.Close()
			_, runErr := runner.runCommand(context.Background(), "run-id", []string{"/bin/sh", "-c", tc.script}, logFile, false)
			if runErr == nil || !strings.Contains(runErr.Error(), tc.wantErr) {
				t.Fatalf("runErr = %v, want substring %q", runErr, tc.wantErr)
			}
		})
	}

	logFile, err := os.CreateTemp(t.TempDir(), "sync-run-*.log")
	if err != nil {
		t.Fatal(err)
	}
	defer logFile.Close()
	summary, err := runner.runCommand(
		context.Background(),
		"run-id",
		[]string{"/bin/sh", "-c", `echo 'info: writing stderr log' >&2; echo '{"competitions_attempted":1,"tables_persisted":2}'`},
		logFile,
		false,
	)
	if err != nil {
		t.Fatalf("expected valid single-line json to succeed, got %v", err)
	}
	if summary["tables_persisted"] != float64(2) {
		t.Fatalf("unexpected summary = %+v", summary)
	}
}

func TestSyncFailureMessageIncludesSoccerVitalLive(t *testing.T) {
	status, msg := syncCompletion(map[string]interface{}{
		"status": "FAILED",
		"issue":  "SoccerVital fetch failed for https://www.soccervital.com/livescores/live: HTTP Error 521",
	}, SyncRequest{Type: SyncSoccerVitalLive})
	if status != "FAILED" || msg == nil || !strings.Contains(*msg, "HTTP Error 521") {
		t.Fatalf("status=%q msg=%v", status, msg)
	}
}
