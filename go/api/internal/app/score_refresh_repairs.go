package app

import (
	"context"
	"errors"
	"time"
)

const (
	scoreRefreshRepairInitiator   = "score-refresh-repair"
	scoreRefreshRepairDedupWindow = 10 * time.Minute
	scoreRefreshDispatchTimeout   = 5 * time.Second
)

type scoreRefreshRepairStarter interface {
	Start(ctx context.Context, request SyncRequest) (SyncRun, error)
}

type scoreRefreshAffectedFixture struct {
	FixtureID       string `json:"fixture_id"`
	FixtureName     string `json:"fixture_name"`
	CompetitionName string `json:"competition_name,omitempty"`
	IssueType       string `json:"issue_type"`
	IssueLabel      string `json:"issue_label,omitempty"`
}

type scoreRefreshRepairView struct {
	Worker           string                        `json:"worker"`
	Status           string                        `json:"status"`
	RunID            string                        `json:"run_id,omitempty"`
	IssueTypes       []string                      `json:"issue_types,omitempty"`
	FixtureCount     int                           `json:"fixture_count,omitempty"`
	FailureReason    string                        `json:"failure_reason,omitempty"`
	AffectedFixtures []scoreRefreshAffectedFixture `json:"affected_fixtures,omitempty"`
}

func (runner *CommandSyncRunner) dispatchScoreRefreshRepairs(
	ctx context.Context, request SyncRequest, summary map[string]interface{},
) []map[string]interface{} {
	if runner.pool == nil {
		return nil
	}
	return dispatchScoreRefreshPlan(
		ctx,
		runner,
		func(checkCtx context.Context, req SyncRequest) (string, bool) {
			return runner.recentlyCompletedRepairRun(checkCtx, req)
		},
		request,
		summary,
	)
}

func dispatchScoreRefreshPlan(
	ctx context.Context,
	starter scoreRefreshRepairStarter,
	recentSucceeded func(context.Context, SyncRequest) (string, bool),
	request SyncRequest,
	summary map[string]interface{},
) []map[string]interface{} {
	plan, ok := summary["repair_plan"].(map[string]interface{})
	if !ok {
		return nil
	}
	dispatchCtx, cancel := context.WithTimeout(ctx, scoreRefreshDispatchTimeout)
	defer cancel()

	var dispatches []map[string]interface{}
	seenWorkers := map[string]bool{}
	if actions, ok := plan["actions"].([]interface{}); ok {
		for _, raw := range actions {
			action, ok := raw.(map[string]interface{})
			if !ok {
				continue
			}
			worker, _ := action["worker"].(string)
			fixtureID, _ := action["fixture_id"].(string)
			dedupKey := worker + "|" + fixtureID
			if worker == "" || seenWorkers[dedupKey] {
				continue
			}
			seenWorkers[dedupKey] = true
			entry := dispatchOneRepair(dispatchCtx, starter, recentSucceeded, request, action)
			if fids := stringSlice(action["fixture_ids"]); len(fids) > 0 {
				entry["fixture_ids"] = fids
			}
			dispatches = append(dispatches, entry)
		}
	}
	if manual, ok := plan["manual_review"].([]interface{}); ok {
		for _, raw := range manual {
			item, ok := raw.(map[string]interface{})
			if !ok {
				continue
			}
			issueType, _ := item["issue_type"].(string)
			route, _ := item["route"].(string)
			entry := map[string]interface{}{
				"worker": valueOrDefault(route, "RESOLUTION_CENTER_REVIEW"),
				"status": "NO_AUTOMATED_WORKER",
			}
			if issueType != "" {
				entry["issue_types"] = []string{issueType}
			}
			if fids, ok := item["fixture_ids"].([]interface{}); ok {
				entry["fixture_count"] = len(fids)
			}
			dispatches = append(dispatches, entry)
		}
	}
	return dispatches
}

func dispatchOneRepair(
	ctx context.Context,
	starter scoreRefreshRepairStarter,
	recentSucceeded func(context.Context, SyncRequest) (string, bool),
	parent SyncRequest,
	action map[string]interface{},
) map[string]interface{} {
	worker, _ := action["worker"].(string)
	entry := map[string]interface{}{
		"worker":        worker,
		"issue_types":   stringSlice(action["issue_types"]),
		"fixture_count": intValue(action["fixture_count"]),
	}
	if affected, ok := action["affected_fixtures"].([]interface{}); ok && len(affected) > 0 {
		entry["affected_fixtures"] = affected
	}
	repairReq, ok := buildRepairSyncRequest(parent, action)
	if !ok {
		entry["status"] = "NO_AUTOMATED_WORKER"
		return entry
	}
	if recentSucceeded != nil {
		if runID, found := recentSucceeded(ctx, repairReq); found {
			entry["status"] = "RECENTLY_COMPLETED"
			entry["run_id"] = runID
			return entry
		}
	}
	run, err := starter.Start(ctx, repairReq)
	var conflict syncConflictError
	if errors.As(err, &conflict) {
		entry["status"] = "ALREADY_ACTIVE"
		entry["run_id"] = conflict.ActiveRun.ID
		return entry
	}
	if err != nil {
		entry["status"] = "DISPATCH_FAILED"
		entry["failure_reason"] = "Background repair worker could not be started"
		entry["error"] = err.Error()
		return entry
	}
	entry["status"] = "DISPATCHED"
	entry["run_id"] = run.ID
	return entry
}

func buildRepairSyncRequest(parent SyncRequest, action map[string]interface{}) (SyncRequest, bool) {
	worker, _ := action["worker"].(string)
	matchday, _ := action["matchday"].(string)
	if matchday == "" {
		matchday = parent.ScoreRefreshMatchday
	}
	tz, _ := action["timezone"].(string)
	if tz == "" {
		tz = valueOrDefault(parent.ScoreRefreshTimezone, "UTC")
	}
	compID, _ := action["competition_id"].(string)
	if compID == "" {
		compID = parent.IntegrityCompetitionID
	}
	switch worker {
	case "RESOLVE_DUPLICATES":
		return SyncRequest{
			Type:                        SyncResultRecovery,
			Initiator:                   scoreRefreshRepairInitiator,
			DuplicateResolutionMatchday: matchday,
			DuplicateResolutionTimezone: tz,
			IntegrityCompetitionID:      compID,
		}, true
	case "CORRECT_FIXTURE_DATES":
		return SyncRequest{
			Type:                   SyncResultRecovery,
			Initiator:              scoreRefreshRepairInitiator,
			DateCorrectionMatchday: matchday,
			DateCorrectionTimezone: tz,
			IntegrityCompetitionID: compID,
		}, true
	case "COVERAGE_GAP_REPAIR":
		return SyncRequest{
			Type:            SyncCoverageGapRepair,
			Initiator:       scoreRefreshRepairInitiator,
			Date:            matchday,
			HistoryProvider: valueOrDefault(stringValue(action["provider"]), "all"),
		}, true
	case "RETRY_RECOVERABLE_MAPPINGS":
		return SyncRequest{
			Type:            SyncRetryRecoverableMappings,
			Initiator:       scoreRefreshRepairInitiator,
			Date:            matchday,
			HistoryProvider: valueOrDefault(stringValue(action["provider"]), "all"),
		}, true
	case "VERIFY_RESULT_CONFLICT":
		fixtureID, _ := action["fixture_id"].(string)
		if fixtureID == "" {
			return SyncRequest{}, false
		}
		return SyncRequest{
			Type:      SyncResultRecovery,
			Initiator: "score-refresh-verification",
			FixtureID: fixtureID,
		}, true
	default:
		return SyncRequest{}, false
	}
}

func (runner *CommandSyncRunner) recentlyCompletedRepairRun(ctx context.Context, req SyncRequest) (string, bool) {
	var runID string
	var err error
	switch {
	case req.Type == SyncResultRecovery && req.DuplicateResolutionMatchday != "":
		err = runner.pool.QueryRow(ctx, `
			SELECT run_id::text FROM football.product_sync_runs
			WHERE sync_type = 'RESULT_RECOVERY' AND status = 'SUCCEEDED'
			  AND parameters->>'duplicate_resolution_matchday' = $1
			  AND parameters->>'duplicate_resolution_timezone' = $2
			  AND COALESCE(parameters->>'competition_id', '') = $3
			  AND finished_at > clock_timestamp() - $4::interval
			ORDER BY finished_at DESC LIMIT 1`,
			req.DuplicateResolutionMatchday, req.DuplicateResolutionTimezone, req.IntegrityCompetitionID,
			scoreRefreshRepairDedupWindow.String(),
		).Scan(&runID)
	case req.Type == SyncResultRecovery && req.DateCorrectionMatchday != "":
		err = runner.pool.QueryRow(ctx, `
			SELECT run_id::text FROM football.product_sync_runs
			WHERE sync_type = 'RESULT_RECOVERY' AND status = 'SUCCEEDED'
			  AND parameters->>'date_correction_matchday' = $1
			  AND parameters->>'date_correction_timezone' = $2
			  AND COALESCE(parameters->>'competition_id', '') = $3
			  AND finished_at > clock_timestamp() - $4::interval
			ORDER BY finished_at DESC LIMIT 1`,
			req.DateCorrectionMatchday, req.DateCorrectionTimezone, req.IntegrityCompetitionID,
			scoreRefreshRepairDedupWindow.String(),
		).Scan(&runID)
	case req.Type == SyncResultRecovery && req.FixtureID != "":
		err = runner.pool.QueryRow(ctx, `
			SELECT run_id::text FROM football.product_sync_runs
			WHERE sync_type = 'RESULT_RECOVERY' AND status = 'SUCCEEDED'
			  AND parameters->>'fixture_id' = $1
			  AND finished_at > clock_timestamp() - $2::interval
			ORDER BY finished_at DESC LIMIT 1`,
			req.FixtureID, scoreRefreshRepairDedupWindow.String(),
		).Scan(&runID)
	case req.Type == SyncCoverageGapRepair || req.Type == SyncRetryRecoverableMappings:
		err = runner.pool.QueryRow(ctx, `
			SELECT run_id::text FROM football.product_sync_runs
			WHERE sync_type = $1 AND status = 'SUCCEEDED'
			  AND COALESCE(parameters->>'date', '') = $2
			  AND finished_at > clock_timestamp() - $3::interval
			ORDER BY finished_at DESC LIMIT 1`,
			string(req.Type), req.Date, scoreRefreshRepairDedupWindow.String(),
		).Scan(&runID)
	default:
		return "", false
	}
	return runID, err == nil && runID != ""
}

func stringSlice(raw interface{}) []string {
	items, ok := raw.([]interface{})
	if !ok {
		return nil
	}
	out := make([]string, 0, len(items))
	for _, item := range items {
		if s, ok := item.(string); ok && s != "" {
			out = append(out, s)
		}
	}
	return out
}

func intValue(raw interface{}) int {
	switch v := raw.(type) {
	case int:
		return v
	case float64:
		if v >= 0 {
			return int(v)
		}
	}
	return 0
}
