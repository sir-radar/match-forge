package storage

import (
	"strings"
	"testing"
	"time"
)

func planPolicy() LifecyclePolicy {
	return LifecyclePolicy{InactivitySeconds: 18000, CheckIntervalSeconds: 900, MaxPerRun: 2, TestDatabases: true,
		ApprovedBy: "owner", ApprovalRecord: "record"}
}

func evaluation(key, state string, blockers ...string) lifecycleEvaluation {
	at := time.Date(2026, 11, 18, 12, 0, 0, 0, time.UTC)
	return lifecycleEvaluation{rec: LifecycleRecord{IdentityKey: key, Class: ClassTestDatabase, Location: "loc/" + key},
		decision: LifecycleDecision{State: state, EligibleAt: &at, Blockers: blockers}}
}

func size(b int64) *int64 { return &b }

func keys(items []LifecyclePlanItem) string {
	parts := make([]string, len(items))
	for i, item := range items {
		parts[i] = item.IdentityKey
	}
	return strings.Join(parts, ",")
}

func TestBuildPlanSelectsOnlyEligibleInIdentityOrder(t *testing.T) {
	evals := []lifecycleEvaluation{
		evaluation("a", LifecycleEligible), evaluation("b", LifecycleBlocked, "uncommitted or untracked changes"),
		evaluation("c", LifecycleEligible), evaluation("d", LifecycleWaiting), evaluation("e", LifecycleEligible),
		{rec: LifecycleRecord{IdentityKey: "f"}, decision: LifecycleDecision{State: LifecycleDeleting}, deleting: true},
		evaluation("g", LifecycleActive, "a running process has its working directory in this worktree"),
	}
	sizes := map[string]*int64{"a": size(10), "c": size(500), "e": size(1000)}
	plan := buildPlan(evals, sizes, planPolicy(), size(1<<40), time.Now(), TriggerScheduled, false)
	expect(t, keys(plan.Selected) == "a,c" && keys(plan.Deferred) == "e", "identity order and limit: %s / %s", keys(plan.Selected), keys(plan.Deferred))
	expect(t, plan.Order == OrderIdentity && !plan.Pressure && plan.Limit == 2, "unexpected order %+v", plan)
	expect(t, plan.EstimatedBytes == 510 && plan.UnestimatedCount == 0, "estimate counts only selected: %d", plan.EstimatedBytes)
	expect(t, keys(plan.Excluded) == "b,d,f,g" && plan.ExcludedCount == 4, "excluded %s", keys(plan.Excluded))
	reasons := map[string]string{}
	for _, item := range plan.Excluded {
		reasons[item.IdentityKey] = strings.Join(item.Reasons, "; ")
	}
	expect(t, reasons["b"] == "uncommitted or untracked changes", "blocker reason: %q", reasons["b"])
	expect(t, strings.HasPrefix(reasons["d"], "inside the inactivity window until 2026-11-18T12:00:00Z"), "waiting reason: %q", reasons["d"])
	expect(t, strings.Contains(reasons["f"], "already running"), "deleting reason: %q", reasons["f"])
	expect(t, strings.Contains(reasons["g"], "running process"), "active reason: %q", reasons["g"])
	for _, item := range plan.Selected {
		expect(t, item.Outcome == "", "an executed plan starts without outcomes: %+v", item)
	}
}

func TestBuildPlanDryRunMarksWouldDelete(t *testing.T) {
	plan := buildPlan([]lifecycleEvaluation{evaluation("a", LifecycleEligible), evaluation("b", LifecycleEligible)},
		map[string]*int64{"a": size(7)}, planPolicy(), nil, time.Now(), TriggerManualDryRun, true)
	expect(t, plan.DryRun && plan.Trigger == TriggerManualDryRun, "dry run flags: %+v", plan)
	for _, item := range plan.Selected {
		expect(t, item.Outcome == OutcomeWouldDelete, "dry run outcome: %+v", item)
	}
	expect(t, plan.EstimatedBytes == 7 && plan.UnestimatedCount == 1, "unmeasured sizes are counted apart: %+v", plan)
	expect(t, plan.HostFreeBytes == nil && !plan.Pressure, "unknown free space is never pressure")
}

func TestBuildPlanPressureReordersAndWidensButNeverAddsResources(t *testing.T) {
	policy := planPolicy()
	policy.Pressure = &LifecyclePressure{FreeBytesBelow: 100 << 30, MaxPerRun: 3}
	evals := []lifecycleEvaluation{
		evaluation("a", LifecycleEligible), evaluation("b", LifecycleEligible), evaluation("c", LifecycleEligible),
		evaluation("d", LifecycleEligible), evaluation("p", LifecycleBlocked, "protected"), evaluation("w", LifecycleWaiting),
	}
	sizes := map[string]*int64{"a": size(10), "c": size(900), "d": size(50), "p": size(1 << 40), "w": size(1 << 39)}

	relaxed := buildPlan(evals, sizes, policy, size(200<<30), time.Now(), TriggerScheduled, false)
	expect(t, !relaxed.Pressure && keys(relaxed.Selected) == "a,b" && relaxed.Limit == 2, "above the threshold: %s", keys(relaxed.Selected))

	pressed := buildPlan(evals, sizes, policy, size(10<<30), time.Now(), TriggerScheduled, false)
	expect(t, pressed.Pressure && pressed.Order == OrderLargestFirst && pressed.Limit == 3, "pressure flags: %+v", pressed)
	// Largest first; an unmeasured resource goes last.
	expect(t, keys(pressed.Selected) == "c,d,a" && keys(pressed.Deferred) == "b", "pressure order: %s / %s", keys(pressed.Selected), keys(pressed.Deferred))
	expect(t, keys(pressed.Excluded) == "p,w", "pressure must not select protected or waiting resources: %s", keys(pressed.Excluded))
	expect(t, *pressed.PressureBelow == 100<<30, "threshold reported")
}

func TestLifecyclePressureValidation(t *testing.T) {
	for name, c := range map[string]struct {
		pressure LifecyclePressure
		ok       bool
	}{
		"valid":            {LifecyclePressure{FreeBytesBelow: 1, MaxPerRun: 5}, true},
		"same limit":       {LifecyclePressure{FreeBytesBelow: 1, MaxPerRun: 2}, true},
		"no threshold":     {LifecyclePressure{MaxPerRun: 5}, false},
		"below normal":     {LifecyclePressure{FreeBytesBelow: 1, MaxPerRun: 1}, false},
		"above hard limit": {LifecyclePressure{FreeBytesBelow: 1, MaxPerRun: 21}, false},
	} {
		policy := planPolicy()
		policy.Pressure = &c.pressure
		err := policy.validate(nil)
		expect(t, (err == nil) == c.ok, "%s: %v", name, err)
	}
	policy := planPolicy()
	policy.DryRun = true
	expect(t, policy.validate(nil) == nil, "dry run needs no other setting")
}
