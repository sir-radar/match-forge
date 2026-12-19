package app

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
)

type repairStarterStub struct {
	started []SyncRequest
	results map[SyncType]struct {
		run SyncRun
		err error
	}
}

func (s *repairStarterStub) Start(_ context.Context, req SyncRequest) (SyncRun, error) {
	s.started = append(s.started, req)
	if res, ok := s.results[req.Type]; ok {
		return res.run, res.err
	}
	return SyncRun{ID: "run-" + string(req.Type)}, nil
}

func TestDispatchScoreRefreshPlanRoutesAndHandlesConflictsAndFailures(t *testing.T) {
	starter := &repairStarterStub{
		results: map[SyncType]struct {
			run SyncRun
			err error
		}{
			SyncResultRecovery: {
				err: syncConflictError{ActiveRun: SyncRun{ID: "active-dup-1"}},
			},
			SyncCoverageGapRepair: {
				run: SyncRun{ID: "gap-run-1"},
			},
			SyncRetryRecoverableMappings: {
				err: errors.New("queue unavailable"),
			},
		},
	}
	parent := SyncRequest{
		Type:                 SyncResultRecovery,
		ScoreRefreshMatchday: "2026-12-14",
		ScoreRefreshTimezone: "Africa/Lagos",
	}
	summary := map[string]interface{}{
		"repair_plan": map[string]interface{}{
			"actions": []interface{}{
				map[string]interface{}{
					"worker":        "RESOLVE_DUPLICATES",
					"issue_types":   []interface{}{"DUPLICATE_FIXTURE"},
					"fixture_count": float64(2),
					"matchday":      "2026-12-14",
					"timezone":      "Africa/Lagos",
				},
				map[string]interface{}{
					"worker":        "COVERAGE_GAP_REPAIR",
					"issue_types":   []interface{}{"PROVISIONAL_IDENTITY"},
					"fixture_count": float64(1),
					"matchday":      "2026-12-14",
					"timezone":      "Africa/Lagos",
				},
				map[string]interface{}{
					"worker":        "RETRY_RECOVERABLE_MAPPINGS",
					"issue_types":   []interface{}{"MISSING_PROVIDER_MAPPING"},
					"fixture_count": float64(3),
					"affected_fixtures": []interface{}{
						map[string]interface{}{
							"fixture_id":       "f-map-1",
							"fixture_name":     "Celtic vs Hibernian",
							"competition_name": "Premiership",
							"issue_type":       "MISSING_PROVIDER_MAPPING",
							"issue_label":      "Missing provider mapping",
						},
					},
					"matchday": "2026-12-14",
					"timezone": "Africa/Lagos",
				},
				map[string]interface{}{
					"worker":        "VERIFY_RESULT_CONFLICT",
					"fixture_id":    "f-conflict-1",
					"issue_types":   []interface{}{"RESULT_CONFLICT"},
					"fixture_count": float64(1),
				},
			},
			"manual_review": []interface{}{},
		},
	}

	dispatches := dispatchScoreRefreshPlan(context.Background(), starter, nil, parent, summary)
	if len(dispatches) != 4 {
		t.Fatalf("expected 4 dispatch entries, got %d: %v", len(dispatches), dispatches)
	}
	if dispatches[0]["status"] != "ALREADY_ACTIVE" || dispatches[0]["run_id"] != "active-dup-1" {
		t.Fatalf("expected ALREADY_ACTIVE for duplicate worker, got %v", dispatches[0])
	}
	if dispatches[1]["status"] != "DISPATCHED" || dispatches[1]["run_id"] != "gap-run-1" {
		t.Fatalf("expected DISPATCHED for coverage gap worker, got %v", dispatches[1])
	}
	if dispatches[2]["status"] != "DISPATCH_FAILED" {
		t.Fatalf("expected DISPATCH_FAILED on queue error, got %v", dispatches[2])
	}
	if dispatches[3]["status"] != "ALREADY_ACTIVE" || dispatches[3]["worker"] != "VERIFY_RESULT_CONFLICT" {
		t.Fatalf("expected ALREADY_ACTIVE for VERIFY_RESULT_CONFLICT, got %v", dispatches[3])
	}

	// Verify scoreRefreshView exposes safe repairs without internal error details.
	run := refreshRun("SUCCEEDED", "2026-12-14", "Africa/Lagos")
	raw, _ := json.Marshal(dispatches)
	var decoded []interface{}
	_ = json.Unmarshal(raw, &decoded)
	run.Summary["repair_dispatches"] = decoded
	view := scoreRefreshView(run, false)
	if len(view.Repairs) != 4 {
		t.Fatalf("expected 4 repair views, got %d", len(view.Repairs))
	}
	if view.Repairs[2].FailureReason == "" || len(view.Repairs[2].AffectedFixtures) != 1 || view.Repairs[2].AffectedFixtures[0].FixtureName != "Celtic vs Hibernian" {
		t.Fatalf("expected safe failure reason and affected fixtures on view, got %+v", view.Repairs[2])
	}
	encoded, _ := json.Marshal(view)
	if strings.Contains(string(encoded), "queue unavailable") {
		t.Fatalf("internal dispatch error leaked in view: %s", encoded)
	}
}

func TestDispatchScoreRefreshPlanSkipsRecentlyCompletedRepair(t *testing.T) {
	starter := &repairStarterStub{}
	parent := SyncRequest{
		Type:                 SyncResultRecovery,
		ScoreRefreshMatchday: "2026-12-14",
		ScoreRefreshTimezone: "UTC",
	}
	summary := map[string]interface{}{
		"repair_plan": map[string]interface{}{
			"actions": []interface{}{
				map[string]interface{}{
					"worker":        "CORRECT_FIXTURE_DATES",
					"issue_types":   []interface{}{"KICKOFF_DRIFT"},
					"fixture_count": float64(1),
				},
			},
		},
	}
	dispatches := dispatchScoreRefreshPlan(
		context.Background(),
		starter,
		func(_ context.Context, _ SyncRequest) (string, bool) { return "recent-run-9", true },
		parent,
		summary,
	)
	if len(starter.started) != 0 {
		t.Fatalf("expected no Start call for recently completed repair, got %d", len(starter.started))
	}
	if dispatches[0]["status"] != "RECENTLY_COMPLETED" || dispatches[0]["run_id"] != "recent-run-9" {
		t.Fatalf("unexpected dispatch %v", dispatches[0])
	}
}

func TestBuildRepairSyncRequestUsesAllProvidersByDefault(t *testing.T) {
	parent := SyncRequest{
		Type:                 SyncResultRecovery,
		ScoreRefreshMatchday: "2026-12-18",
		ScoreRefreshTimezone: "Africa/Lagos",
	}
	for _, worker := range []string{"RETRY_RECOVERABLE_MAPPINGS", "COVERAGE_GAP_REPAIR"} {
		req, ok := buildRepairSyncRequest(parent, map[string]interface{}{"worker": worker})
		if !ok {
			t.Fatalf("expected request for worker %s", worker)
		}
		if req.HistoryProvider != "all" {
			t.Fatalf("worker %s: expected HistoryProvider=all, got %q", worker, req.HistoryProvider)
		}
		args, err := syncCommandArgs(req)
		if err != nil {
			t.Fatalf("worker %s: syncCommandArgs failed: %v", worker, err)
		}
		joined := strings.Join(args, " ")
		if !strings.Contains(joined, "--provider all") {
			t.Fatalf("worker %s: expected --provider all in args %q", worker, joined)
		}
	}

	// Explicit provider on the action is preserved.
	req, ok := buildRepairSyncRequest(parent, map[string]interface{}{
		"worker":   "RETRY_RECOVERABLE_MAPPINGS",
		"provider": "btfscores",
	})
	if !ok || req.HistoryProvider != "btfscores" {
		t.Fatalf("expected explicit provider btfscores preserved, got %+v (ok=%v)", req, ok)
	}
}
