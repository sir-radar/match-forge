package app

import (
	"context"
	"encoding/json"
	"strings"
	"time"
)

type backlogRemediationHealth struct {
	LastRunAt           string `json:"last_run_at,omitempty"`
	LastSuccessAt       string `json:"last_success_at,omitempty"`
	LastStatus          string `json:"last_status"`
	LastDurationMs      int64  `json:"last_duration_ms"`
	RunsTotal           int64  `json:"runs_total"`
	FailuresTotal       int64  `json:"failures_total"`
	RemediatedTotal     int64  `json:"remediated_total"`
	RemainingUnresolved int64  `json:"remaining_unresolved"`
	LastError           string `json:"last_error,omitempty"`
	Running             bool   `json:"running"`
}

const backlogRemediationInterval = 30 * time.Minute
const backlogRemediationTimeout = 135 * time.Second

func (application *App) backlogHealthSnapshot() backlogRemediationHealth {
	application.backlogMu.Lock()
	defer application.backlogMu.Unlock()
	snapshot := application.backlogHealth
	if snapshot.LastStatus == "" {
		snapshot.LastStatus = "IDLE"
	}
	snapshot.Running = application.backlogRunning.Load()
	return snapshot
}

func (application *App) RunBacklogRemediationOnce(ctx context.Context) bool {
	runner, ok := application.syncRunner.(resolutionRunner)
	if !ok {
		return false
	}
	if !application.backlogRunning.CompareAndSwap(false, true) {
		return false
	}
	defer application.backlogRunning.Store(false)

	started := time.Now().UTC()
	stepCtx, cancel := context.WithTimeout(ctx, backlogRemediationTimeout)
	defer cancel()
	result, err := runner.Resolution(stepCtx, resolutionRequest{Operation: "run_backlog_remediation"})
	durationMs := time.Since(started).Milliseconds()

	application.backlogMu.Lock()
	defer application.backlogMu.Unlock()
	application.backlogHealth.LastRunAt = started.Format(time.RFC3339)
	application.backlogHealth.LastDurationMs = durationMs
	application.backlogHealth.RunsTotal++
	if err != nil || result.StatusCode != 200 {
		application.backlogHealth.FailuresTotal++
		application.backlogHealth.LastStatus = "FAILED"
		if err != nil {
			application.backlogHealth.LastError = err.Error()
		} else if result.Error != "" {
			application.backlogHealth.LastError = result.Error
		} else {
			application.backlogHealth.LastError = "backlog remediation failed"
		}
		return false
	}
	var payload struct {
		Status              string `json:"status"`
		Remediated          int64  `json:"remediated"`
		RemainingUnresolved int64  `json:"remaining_unresolved"`
	}
	if json.Unmarshal(result.Data, &payload) != nil || payload.Status == "" {
		application.backlogHealth.FailuresTotal++
		application.backlogHealth.LastStatus = "FAILED"
		application.backlogHealth.LastError = "invalid backlog remediation response"
		return false
	}
	application.backlogHealth.LastStatus = payload.Status
	application.backlogHealth.LastError = ""
	application.backlogHealth.RemediatedTotal += payload.Remediated
	application.backlogHealth.RemainingUnresolved = payload.RemainingUnresolved
	if payload.Status == "COMPLETED" || payload.Status == "INTERRUPTED" || payload.Status == "SKIPPED_LOCKED" {
		application.backlogHealth.LastSuccessAt = time.Now().UTC().Format(time.RFC3339)
	}
	return true
}

func (application *App) startBacklogRemediation(ctx context.Context) func() {
	if _, ok := application.syncRunner.(resolutionRunner); !ok {
		return func() {}
	}
	owned, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() {
		defer close(done)
		ticker := time.NewTicker(backlogRemediationInterval)
		defer ticker.Stop()
		for {
			select {
			case <-owned.Done():
				return
			case <-ticker.C:
				application.RunBacklogRemediationOnce(owned)
			}
		}
	}()
	return func() {
		cancel()
		select {
		case <-done:
		case <-time.After(application.config.ShutdownTimeout):
			application.logger.Warn("backlog remediation shutdown timed out")
		}
	}
}

type resolutionRecoveryRunner interface {
	RecoverResolution(context.Context) (bool, error)
}

func (application *App) runResolutionRecoverySchedule(ctx context.Context) {
	var wake <-chan struct{}
	if runner, ok := application.syncRunner.(interface{ ResolutionRecoveryWake() <-chan struct{} }); ok {
		wake = runner.ResolutionRecoveryWake()
	}
	ticker := time.NewTicker(time.Minute)
	defer ticker.Stop()
	for {
		more, err := application.syncRunner.(resolutionRecoveryRunner).RecoverResolution(ctx)
		if err != nil && ctx.Err() == nil {
			application.logger.Warn("resolution recovery step unavailable", "error", err)
		}
		if more && ctx.Err() == nil {
			continue
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		case <-wake:
		}
	}
}

var resolutionRecoveryDeadline = resolutionDeadline

func (runner *CommandSyncRunner) RecoverResolution(ctx context.Context) (bool, error) {
	stepCtx, cancel := context.WithTimeout(ctx, resolutionRecoveryDeadline)
	defer cancel()
	owned, err := runner.resolutionOwnedWork(stepCtx)
	if err != nil {
		return false, err
	}
	if owned == "" {
		return false, nil
	}
	var pending bool
	if err := runner.pool.QueryRow(stepCtx, `SELECT EXISTS (
  SELECT 1 FROM (`+owned+`) b
  JOIN football.work_items w USING(work_id)
  WHERE w.state IN ('PENDING','RETRY_WAIT') AND w.available_at<=clock_timestamp()
     OR w.state='RUNNING' AND w.lease_until<=clock_timestamp()
 )`).Scan(&pending); err != nil {
		return false, err
	}
	if !pending {
		return false, nil
	}
	result, err := runner.Resolution(stepCtx, resolutionRequest{Operation: "recover_work"})
	if err != nil {
		return false, err
	}
	if result.StatusCode != 200 {
		return false, errProductUnavailable
	}
	return resolutionRecoveryContinues(result.Data)
}

func (runner *CommandSyncRunner) resolutionOwnedWork(ctx context.Context) (string, error) {
	clauses := []string{}
	for _, table := range []string{"football.resolution_recovery_work", "football.resolution_file_recovery_work", "football.resolution_parity_work", "football.resolution_stage_work"} {
		var ready bool
		if err := runner.pool.QueryRow(ctx, `SELECT to_regclass($1) IS NOT NULL`, table).Scan(&ready); err != nil {
			return "", err
		}
		if ready {
			clauses = append(clauses, "SELECT work_id FROM "+table)
		}
	}
	return strings.Join(clauses, " UNION ALL "), nil
}

func (runner *CommandSyncRunner) ResolutionRecoveryWake() <-chan struct{} {
	return runner.resolutionWake
}

func (runner *CommandSyncRunner) WakeResolutionRecovery() {
	select {
	case runner.resolutionWake <- struct{}{}:
	default:
	}
}

func resolutionRecoveryContinues(data json.RawMessage) (bool, error) {
	var outcome struct {
		Status string `json:"status"`
	}
	if json.Unmarshal(data, &outcome) != nil {
		return false, errProductUnavailable
	}
	switch outcome.Status {
	case "PROCESSED", "PROCESSED_WITH_BLOCKERS":
		return true, nil
	case "IDLE", "BUSY", "RETRY_WAIT", "BLOCKED", "LEASE_LOST":
		return false, nil
	default:
		return false, errProductUnavailable
	}
}

func (application *App) startResolutionRecovery(ctx context.Context) func() {
	if _, ok := application.syncRunner.(resolutionRecoveryRunner); !ok {
		return func() {}
	}
	owned, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() { defer close(done); application.runResolutionRecoverySchedule(owned) }()
	return func() {
		cancel()
		select {
		case <-done:
		case <-time.After(application.config.ShutdownTimeout):
			application.logger.Warn("resolution recovery shutdown timed out")
		}
	}
}
