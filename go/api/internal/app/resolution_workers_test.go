package app

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os/exec"
	"strings"
	"syscall"
	"testing"
	"time"
)

func scriptedWorker(t *testing.T, script string) func() (*resolutionWorker, error) {
	t.Helper()
	return func() (*resolutionWorker, error) {
		command := exec.Command("sh", "-c", script)
		command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
		input, err := command.StdinPipe()
		if err != nil {
			return nil, err
		}
		output, err := command.StdoutPipe()
		if err != nil {
			return nil, err
		}
		if err := command.Start(); err != nil {
			return nil, err
		}
		return &resolutionWorker{command: command, input: input, output: bufio.NewReader(output), started: time.Now()}, nil
	}
}

func TestResolutionWorkersReuseOneProcess(t *testing.T) {
	starts := 0
	start := scriptedWorker(t, `while read line; do echo '{"status_code":200,"data":{"ok":true}}'; done`)
	workers := newResolutionWorkers(2, func() (*resolutionWorker, error) { starts++; return start() })
	for range 3 {
		result, err := workers.run(context.Background(), []byte(`{}`))
		if err != nil || result.StatusCode != 200 || string(result.Data) != `{"ok":true}` {
			t.Fatalf("worker answer: %v %+v", err, result)
		}
	}
	if starts != 1 {
		t.Fatalf("sequential requests started %d workers", starts)
	}
}

func TestResolutionWorkersCancelAndReplaceStuckProcess(t *testing.T) {
	starts := 0
	stuck := scriptedWorker(t, `sleep 30`)
	workers := newResolutionWorkers(1, func() (*resolutionWorker, error) { starts++; return stuck() })
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	began := time.Now()
	if _, err := workers.run(ctx, []byte(`{}`)); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("cancelled request: %v", err)
	}
	if time.Since(began) > 5*time.Second {
		t.Fatal("cancellation waited for the stuck worker")
	}
	if len(workers.idle) != 0 || len(workers.slots) != 0 {
		t.Fatal("a cancelled worker was reused or its slot leaked")
	}
}

func TestResolutionWorkersRejectBrokenOutput(t *testing.T) {
	workers := newResolutionWorkers(1, scriptedWorker(t, `read line; echo 'not json'`))
	if _, err := workers.run(context.Background(), []byte(`{}`)); err == nil {
		t.Fatal("invalid worker output accepted")
	}
	if len(workers.idle) != 0 {
		t.Fatal("broken worker returned to the pool")
	}
}

func TestResolutionWorkersExpireIdleCloseAndStopOnce(t *testing.T) {
	starts := 0
	start := scriptedWorker(t, `while read line; do echo '{"status_code":200,"data":{"ok":true}}'; done`)
	workers := newResolutionWorkers(2, func() (*resolutionWorker, error) { starts++; return start() })

	// Seed an expired idle worker; take() must stop it and start a fresh one.
	expired, err := start()
	if err != nil {
		t.Fatal(err)
	}
	expired.started = time.Now().Add(-resolutionWorkerLifetime - time.Minute)
	workers.idle <- expired

	result, err := workers.run(context.Background(), []byte(`{}`))
	if err != nil || result.StatusCode != 200 || starts != 1 {
		t.Fatalf("expired worker not replaced: starts=%d err=%v result=%+v", starts, err, result)
	}
	// Stopping twice must be safe and idempotent.
	expired.stop()
	expired.stop()

	// Shutdown closes idle workers through CommandSyncRunner.Shutdown.
	runner := &CommandSyncRunner{active: map[string]*syncRunControl{}, resolutionWorkers: workers}
	runner.Shutdown(context.Background())
	if len(workers.idle) != 0 {
		t.Fatalf("Shutdown left %d idle resolution workers", len(workers.idle))
	}
}

type classifiedStub struct {
	syncRunnerStub
	result resolutionResult
	err    error
}

func (runner *classifiedStub) Resolution(context.Context, resolutionRequest) (resolutionResult, error) {
	return runner.result, runner.err
}

func TestResolutionErrorsKeepDomainStatusAndCode(t *testing.T) {
	for _, item := range []struct {
		name   string
		result resolutionResult
		err    error
		status int
		code   string
	}{
		{"not found", resolutionResult{StatusCode: 404, Error: "current mapping not found", Code: "case_not_found"}, nil, 404, "case_not_found"},
		{"stale", resolutionResult{StatusCode: 409, Error: "preview again", Code: "stale_decision"}, nil, 409, "stale_decision"},
		{"scope", resolutionResult{StatusCode: 422, Error: "filters", Code: "unsupported_scope"}, nil, 422, "unsupported_scope"},
		{"busy", resolutionResult{StatusCode: 503, Error: "busy", Code: "service_busy", Retryable: true}, nil, 503, "service_busy"},
		{"db timeout", resolutionResult{StatusCode: 504, Error: "slow", Code: "timeout", Retryable: true}, nil, 504, "timeout"},
		{"bug", resolutionResult{StatusCode: 500, Error: "Reference abc.", Code: "server_error", Reference: "abc"}, nil, 500, "server_error"},
		{"unknown status", resolutionResult{StatusCode: 418}, nil, 500, "server_error"},
		{"deadline", resolutionResult{}, context.DeadlineExceeded, 504, "timeout"},
		{"worker crash", resolutionResult{}, errors.New("broken pipe"), 500, "server_error"},
	} {
		assertResolutionFailure(t, item.name, &classifiedStub{result: item.result, err: item.err}, item.status, item.code)
	}
	application := newAdminTestApp(&classifiedStub{})
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, localAdminTestRequest("GET", "/v1/admin/resolution/unknown", nil))
	if response.Code != http.StatusBadRequest || !strings.Contains(response.Body.String(), `"invalid_request"`) {
		t.Fatalf("invalid view: %d %s", response.Code, response.Body)
	}
}

func assertResolutionFailure(t *testing.T, name string, runner *classifiedStub, status int, code string) {
	t.Helper()
	application := newAdminTestApp(runner)
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, localAdminTestRequest("GET", "/v1/admin/resolution/identity", nil))
	var body struct {
		Error     string `json:"error"`
		Code      string `json:"code"`
		Reference string `json:"reference"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &body); err != nil {
		t.Fatalf("%s: body %s", name, response.Body)
	}
	if response.Code != status || body.Code != code || body.Error == "" {
		t.Fatalf("%s: got %d %+v", name, response.Code, body)
	}
	if code == "server_error" && (body.Reference == "" || !strings.Contains(body.Error, body.Reference)) {
		t.Fatalf("%s: server error lacks a reference", name)
	}
	if response.Header().Get("Cache-Control") != "no-store" {
		t.Fatalf("%s: cacheable error", name)
	}
}
