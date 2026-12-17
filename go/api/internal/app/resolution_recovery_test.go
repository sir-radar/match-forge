package app

import (
	"context"
	"encoding/json"
	"testing"
	"time"
)

type recoveryScheduleStub struct {
	syncRunnerStub
	started chan struct{}
	stopped chan struct{}
}

func (runner recoveryScheduleStub) RecoverResolution(ctx context.Context) (bool, error) {
	close(runner.started)
	<-ctx.Done()
	close(runner.stopped)
	return false, ctx.Err()
}
func TestResolutionRecoveryShutdownCancelsAndWaits(t *testing.T) {
	runner := &recoveryScheduleStub{started: make(chan struct{}), stopped: make(chan struct{})}
	application := newAdminTestApp(runner)
	application.config.ShutdownTimeout = time.Second
	stop := application.startResolutionRecovery(context.Background())
	select {
	case <-runner.started:
	case <-time.After(time.Second):
		t.Fatal("scheduler did not start")
	}
	stop()
	select {
	case <-runner.stopped:
	default:
		t.Fatal("worker not stopped before shutdown returned")
	}
}

func TestResolutionRecoveryRejectsUnknownOutcomes(t *testing.T) {
	for _, payload := range []string{`{}`, `{"status":"SUCCESS"}`, `[]`} {
		if _, err := resolutionRecoveryContinues(json.RawMessage(payload)); err == nil {
			t.Fatal("unknown outcome accepted")
		}
	}
	more, err := resolutionRecoveryContinues(json.RawMessage(`{"status":"PROCESSED_WITH_BLOCKERS"}`))
	if err != nil || !more {
		t.Fatal("processed page did not allow fair continuation")
	}
	more, err = resolutionRecoveryContinues(json.RawMessage(`{"status":"RETRY_WAIT"}`))
	if err != nil || more {
		t.Fatal("failed step would spin")
	}
}

type wakingRecoveryStub struct {
	syncRunnerStub
	wake  chan struct{}
	calls chan struct{}
}

func (runner *wakingRecoveryStub) RecoverResolution(context.Context) (bool, error) {
	runner.calls <- struct{}{}
	return false, nil
}
func (runner *wakingRecoveryStub) ResolutionRecoveryWake() <-chan struct{} { return runner.wake }
func TestResolutionRecoveryWakesWithoutWaitingForPoll(t *testing.T) {
	runner := &wakingRecoveryStub{wake: make(chan struct{}, 1), calls: make(chan struct{}, 2)}
	application := newAdminTestApp(runner)
	application.config.ShutdownTimeout = time.Second
	stop := application.startResolutionRecovery(context.Background())
	defer stop()
	select {
	case <-runner.calls:
	case <-time.After(time.Second):
		t.Fatal("initial recovery missing")
	}
	runner.wake <- struct{}{}
	select {
	case <-runner.calls:
	case <-time.After(time.Second):
		t.Fatal("approved recovery waited for poll")
	}
}
func TestResolutionRecoveryWakeCoalesces(t *testing.T) {
	runner := &CommandSyncRunner{resolutionWake: make(chan struct{}, 1)}
	runner.WakeResolutionRecovery()
	runner.WakeResolutionRecovery()
	if len(runner.resolutionWake) != 1 {
		t.Fatal("wake was lost or duplicated")
	}
}

type backlogStubRunner struct {
	unavailableSyncRunner
	calls int
	fn    func(context.Context, resolutionRequest) (resolutionResult, error)
}

func (runner *backlogStubRunner) Resolution(ctx context.Context, input resolutionRequest) (resolutionResult, error) {
	runner.calls++
	if runner.fn != nil {
		return runner.fn(ctx, input)
	}
	if input.Operation == "run_backlog_remediation" {
		return resolutionResult{
			StatusCode: 200,
			Data:       json.RawMessage(`{"status":"COMPLETED","remediated":3,"remaining_unresolved":1}`),
		}, nil
	}
	return resolutionResult{StatusCode: 200, Data: json.RawMessage(`{}`)}, nil
}

func TestBacklogRemediationSingleFlightAndHealth(t *testing.T) {
	runner := &backlogStubRunner{}
	application := newAdminTestApp(runner)
	if !application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected backlog remediation to run")
	}
	health := application.backlogHealthSnapshot()
	if health.LastStatus != "COMPLETED" || health.RemediatedTotal != 3 || health.RemainingUnresolved != 1 || health.RunsTotal != 1 {
		t.Fatalf("unexpected health snapshot: %+v", health)
	}
	application.backlogRunning.Store(true)
	if application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected concurrent backlog remediation to be skipped")
	}
	application.backlogRunning.Store(false)
	attached := application.attachWorkerHealth(json.RawMessage(`{"scope":"all"}`))
	var parsed map[string]any
	if err := json.Unmarshal(attached, &parsed); err != nil {
		t.Fatalf("failed to parse attached overview: %v", err)
	}
	if _, ok := parsed["worker_health"]; !ok {
		t.Fatal("expected worker_health in overview payload")
	}
}

func TestBacklogRemediationSkippedLockedPreservesSuccessAndUnresolved(t *testing.T) {
	step := 0
	runner := &backlogStubRunner{
		fn: func(_ context.Context, _ resolutionRequest) (resolutionResult, error) {
			step++
			switch step {
			case 1:
				return resolutionResult{
					StatusCode: 200,
					Data:       json.RawMessage(`{"status":"COMPLETED","remediated":4,"remaining_unresolved":12}`),
				}, nil
			case 2:
				return resolutionResult{
					StatusCode: 200,
					Data:       json.RawMessage(`{"status":"SKIPPED_LOCKED","remediated":0,"remaining_unresolved":0}`),
				}, nil
			default:
				return resolutionResult{
					StatusCode: 200,
					Data:       json.RawMessage(`{"status":"INTERRUPTED","remediated":2,"remaining_unresolved":10}`),
				}, nil
			}
		},
	}
	application := newAdminTestApp(runner)
	if !application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected first run to succeed")
	}
	firstSuccess := application.backlogHealthSnapshot().LastSuccessAt
	if firstSuccess == "" {
		t.Fatal("expected LastSuccessAt after COMPLETED")
	}

	if !application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected SKIPPED_LOCKED run to return true")
	}
	afterSkip := application.backlogHealthSnapshot()
	if afterSkip.LastStatus != "SKIPPED_LOCKED" {
		t.Fatalf("expected SKIPPED_LOCKED status, got %s", afterSkip.LastStatus)
	}
	if afterSkip.LastSuccessAt != firstSuccess {
		t.Fatalf("SKIPPED_LOCKED overwrote LastSuccessAt: %q vs %q", afterSkip.LastSuccessAt, firstSuccess)
	}
	if afterSkip.RemainingUnresolved != 12 {
		t.Fatalf("SKIPPED_LOCKED overwrote RemainingUnresolved: got %d", afterSkip.RemainingUnresolved)
	}
	if afterSkip.SkippedLockedTotal != 1 || afterSkip.LastSkippedAt == "" {
		t.Fatalf("expected SkippedLockedTotal=1 and LastSkippedAt set, got %+v", afterSkip)
	}

	if !application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected INTERRUPTED run to return true")
	}
	afterInterrupt := application.backlogHealthSnapshot()
	if afterInterrupt.LastStatus != "INTERRUPTED" || afterInterrupt.LastSuccessAt != firstSuccess || afterInterrupt.RemainingUnresolved != 10 {
		t.Fatalf("unexpected INTERRUPTED health: %+v", afterInterrupt)
	}
}

func TestBacklogRemediationFailureTimeoutAndCancelObservability(t *testing.T) {
	var mode string
	runner := &backlogStubRunner{
		fn: func(_ context.Context, _ resolutionRequest) (resolutionResult, error) {
			switch mode {
			case "timeout":
				return resolutionResult{}, context.DeadlineExceeded
			case "cancel":
				return resolutionResult{}, context.Canceled
			case "unknown":
				return resolutionResult{StatusCode: 200, Data: json.RawMessage(`{"status":"BOGUS"}`)}, nil
			default:
				return resolutionResult{StatusCode: 500, Error: "worker crash"}, nil
			}
		},
	}
	application := newAdminTestApp(runner)

	mode = "error"
	if application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected worker error to return false")
	}
	if h := application.backlogHealthSnapshot(); h.LastStatus != "FAILED" || h.FailuresTotal != 1 {
		t.Fatalf("unexpected error health: %+v", h)
	}

	mode = "timeout"
	if application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected timeout to return false")
	}
	if h := application.backlogHealthSnapshot(); h.LastStatus != "TIMED_OUT" || h.FailuresTotal != 2 {
		t.Fatalf("unexpected timeout health: %+v", h)
	}

	mode = "unknown"
	if application.RunBacklogRemediationOnce(context.Background()) {
		t.Fatal("expected unknown status to return false")
	}
	if h := application.backlogHealthSnapshot(); h.LastStatus != "FAILED" || h.FailuresTotal != 3 {
		t.Fatalf("unexpected unknown status health: %+v", h)
	}

	mode = "cancel"
	canceledCtx, cancel := context.WithCancel(context.Background())
	cancel()
	if application.RunBacklogRemediationOnce(canceledCtx) {
		t.Fatal("expected canceled run to return false")
	}
	if h := application.backlogHealthSnapshot(); h.LastStatus != "CANCELED" || h.FailuresTotal != 3 {
		t.Fatalf("shutdown cancel should not increment FailuresTotal: %+v", h)
	}
}
