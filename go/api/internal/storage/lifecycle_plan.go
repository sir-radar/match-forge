package storage

import (
	"cmp"
	"context"
	"errors"
	"slices"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// LifecyclePressure prioritizes cleanup when free space on the repository's
// disk falls below FreeBytesBelow: eligible resources are deleted largest first
// and up to MaxPerRun of them per check. Pressure never makes a resource
// eligible, never shortens an inactivity window and never touches a protected,
// active or unverified resource; it only reorders and widens the same work.
type LifecyclePressure struct {
	FreeBytesBelow int64 `json:"free_bytes_below"`
	MaxPerRun      int   `json:"max_per_run"`
}

func (p LifecyclePressure) validate(normal int) error {
	if p.FreeBytesBelow <= 0 {
		return errors.New("the pressure threshold needs a positive free-space limit")
	}
	if p.MaxPerRun < normal || p.MaxPerRun > 20 {
		return errors.New("under pressure lifecycle cleanup deletes between max_per_run and 20 resources per run")
	}
	return nil
}

// Plan triggers and item outcomes.
const (
	TriggerScheduled    = "SCHEDULED"
	TriggerManualDryRun = "MANUAL_DRY_RUN"

	OutcomeWouldDelete = "WOULD_DELETE"
	OutcomeDeleted     = "DELETED"
	OutcomeFailed      = "FAILED"
	OutcomeRejected    = "REJECTED"
	OutcomePending     = "PENDING"
)

// LifecyclePlan is what one check decided: the eligible resources it selects in
// priority order, eligible resources the per-run limit defers to a later
// check, and every other tracked resource with the reasons it is excluded.
// Executed checks add each outcome and the bytes verified as reclaimed; dry
// runs only estimate.
type LifecyclePlan struct {
	RunID          int64               `json:"run_id,omitempty"`
	Trigger        string              `json:"trigger"`
	DryRun         bool                `json:"dry_run"`
	PlannedAt      time.Time           `json:"planned_at"`
	FinishedAt     *time.Time          `json:"finished_at,omitempty"`
	HostFreeBytes  *int64              `json:"host_free_bytes"`
	Pressure       bool                `json:"pressure"`
	PressureBelow  *int64              `json:"pressure_free_bytes_below"`
	Order          string              `json:"order"`
	Limit          int                 `json:"limit"`
	Tracked        int                 `json:"tracked"`
	Selected       []LifecyclePlanItem `json:"selected"`
	Deferred       []LifecyclePlanItem `json:"deferred"`
	Excluded       []LifecyclePlanItem `json:"excluded"`
	ExcludedCount  int                 `json:"excluded_count"`
	EstimatedBytes int64               `json:"estimated_bytes"`
	// UnestimatedCount counts selected resources whose size is not measured
	// yet; their bytes are measured at deletion.
	UnestimatedCount int    `json:"unestimated_count"`
	Deleted          int    `json:"deleted"`
	Failed           int    `json:"failed"`
	ReclaimedBytes   int64  `json:"reclaimed_bytes"`
	RecordedBy       string `json:"recorded_by"`
}

// LifecyclePlanItem is one tracked resource in a plan.
type LifecyclePlanItem struct {
	IdentityKey    string     `json:"identity_key"`
	Class          string     `json:"resource_class"`
	Location       string     `json:"location"`
	State          string     `json:"state"`
	EstimatedBytes *int64     `json:"estimated_bytes"`
	EligibleAt     *time.Time `json:"eligible_at"`
	Reasons        []string   `json:"reasons"`
	Outcome        string     `json:"outcome,omitempty"`
	ReclaimedBytes *int64     `json:"reclaimed_bytes,omitempty"`
}

// Plan orders.
const (
	OrderIdentity     = "IDENTITY"
	OrderLargestFirst = "LARGEST_FIRST"
)

// lifecycleEvaluation is one record with the decision the current check made.
type lifecycleEvaluation struct {
	rec      LifecycleRecord
	decision LifecycleDecision
	deleting bool
}

// buildPlan turns the check's decisions into a plan. Only resources the check
// decided ELIGIBLE can be selected; under pressure the largest go first and the
// pressure limit applies, otherwise the stable identity order and max_per_run.
func buildPlan(evals []lifecycleEvaluation, sizes map[string]*int64, policy LifecyclePolicy, free *int64, now time.Time, trigger string, dryRun bool) LifecyclePlan {
	plan := LifecyclePlan{Trigger: trigger, DryRun: dryRun, PlannedAt: now, HostFreeBytes: free, Order: OrderIdentity,
		Limit: policy.MaxPerRun, Tracked: len(evals), Deferred: []LifecyclePlanItem{}, Excluded: []LifecyclePlanItem{},
		RecordedBy: policy.actor()}
	plan.applyPressure(policy.Pressure)
	var eligible []LifecyclePlanItem
	for _, e := range evals {
		item := LifecyclePlanItem{IdentityKey: e.rec.IdentityKey, Class: e.rec.Class, Location: e.rec.Location, State: e.decision.State,
			EstimatedBytes: sizes[e.rec.IdentityKey], EligibleAt: e.decision.EligibleAt, Reasons: excludedReasons(e)}
		if e.decision.State == LifecycleEligible && !e.deleting {
			item.Reasons = []string{}
			eligible = append(eligible, item)
			continue
		}
		plan.Excluded = append(plan.Excluded, item)
	}
	plan.selectEligible(eligible)
	plan.ExcludedCount = len(plan.Excluded)
	return plan
}

// applyPressure switches to largest-first and the pressure limit when free
// space is known and below the threshold.
func (plan *LifecyclePlan) applyPressure(p *LifecyclePressure) {
	if p == nil {
		return
	}
	below := p.FreeBytesBelow
	plan.PressureBelow = &below
	if plan.HostFreeBytes != nil && *plan.HostFreeBytes < below {
		plan.Pressure, plan.Order, plan.Limit = true, OrderLargestFirst, p.MaxPerRun
	}
}

// selectEligible orders the eligible resources, takes up to the limit and
// totals the estimate of what is selected.
func (plan *LifecyclePlan) selectEligible(eligible []LifecyclePlanItem) {
	if plan.Pressure {
		slices.SortStableFunc(eligible, func(a, b LifecyclePlanItem) int {
			return cmp.Compare(bytesOr(b.EstimatedBytes, -1), bytesOr(a.EstimatedBytes, -1))
		})
	}
	cut := min(len(eligible), plan.Limit)
	plan.Selected = append([]LifecyclePlanItem{}, eligible[:cut]...)
	for _, item := range eligible[cut:] {
		item.Reasons = []string{"eligible; deferred by the per-run limit to a later check"}
		plan.Deferred = append(plan.Deferred, item)
	}
	for i := range plan.Selected {
		if plan.DryRun {
			plan.Selected[i].Outcome = OutcomeWouldDelete
		}
		if b := plan.Selected[i].EstimatedBytes; b != nil {
			plan.EstimatedBytes += *b
		} else {
			plan.UnestimatedCount++
		}
	}
}

func excludedReasons(e lifecycleEvaluation) []string {
	switch {
	case e.deleting:
		return []string{"a deletion is already running for this resource"}
	case len(e.decision.Blockers) > 0:
		return slices.Clone(e.decision.Blockers)
	case e.decision.State == LifecycleWaiting && e.decision.EligibleAt != nil:
		return []string{"inside the inactivity window until " + e.decision.EligibleAt.UTC().Format(time.RFC3339)}
	case e.decision.State == LifecycleActive:
		return []string{"lifecycle is not complete"}
	case e.decision.State == LifecycleAbsent:
		return []string{"no longer present"}
	}
	return []string{"not eligible: " + e.decision.State}
}

func bytesOr(b *int64, fallback int64) int64 {
	if b == nil {
		return fallback
	}
	return *b
}

// lifecycleSizes estimates each tracked resource's size: databases and
// worktrees from the inventory, declared paths from a recent measurement. An
// unmeasured path is queued for the background worker and stays unknown here;
// the deletion measures it for real.
func (m *Manager) lifecycleSizes(ctx context.Context, v lifecycleView) map[string]*int64 {
	_, maxEntries := m.limits()
	sizes := map[string]*int64{}
	for key, rec := range v.records {
		if r, ok := v.byKey[key]; ok && r.AllocatedBytes != nil && r.Complete {
			b := *r.AllocatedBytes
			sizes[key] = &b
			continue
		}
		if rec.Class == ClassDisposablePath {
			if t := measureTree(DeferMeasurements(ctx), rec.Location, maxEntries, worktreeMeasureBudget); t.complete {
				b := t.allocated
				sizes[key] = &b
			}
		}
	}
	return sizes
}

// ErrDryRunRunning reports that a manual dry run is already in progress.
var ErrDryRunRunning = errors.New("a lifecycle dry run is already running")

// ErrLifecycleDisabled reports that the storage policy has no lifecycle_cleanup block.
var ErrLifecycleDisabled = errors.New("lifecycle cleanup is not enabled by the storage policy")

// DryRunLifecycle evaluates the five-hour policy exactly as the next check
// would, without registering, deciding, claiming or deleting anything, and
// records the plan as an audit report. Sizes that are not measured yet are
// queued and reported as unknown. One dry run runs at a time.
func (m *Manager) DryRunLifecycle(ctx context.Context) (LifecyclePlan, error) {
	if m.Policy == nil || m.Policy.LifecycleCleanup == nil {
		return LifecyclePlan{}, ErrLifecycleDisabled
	}
	if !m.dryRun.TryLock() {
		return LifecyclePlan{}, ErrDryRunRunning
	}
	defer m.dryRun.Unlock()
	policy := *m.Policy.LifecycleCleanup
	now := m.now()
	view, err := m.lifecycleView(DeferMeasurements(ctx), policy, now, true)
	if err != nil {
		return LifecyclePlan{}, err
	}
	run := LifecycleRun{CheckedAt: now}
	evals, err := m.decideAll(ctx, view, policy, &run, false)
	if err != nil {
		return LifecyclePlan{}, err
	}
	plan := buildPlan(evals, m.lifecycleSizes(ctx, view), policy, view.inv.Summary.HostFreeBytes, now, TriggerManualDryRun, true)
	plan.RunID, err = saveLifecyclePlan(ctx, m.Pool, plan)
	return plan, err
}

// saveLifecyclePlan appends one immutable run report. Before the migration is
// deployed nothing is recorded.
func saveLifecyclePlan(ctx context.Context, pool *pgxpool.Pool, plan LifecyclePlan) (int64, error) {
	if ready, err := lifecycleRunsReady(ctx, pool); err != nil || !ready {
		return 0, err
	}
	var id int64
	err := pool.QueryRow(ctx, `INSERT INTO football.storage_lifecycle_runs(run_trigger,dry_run,planned_at,pressure,host_free_bytes,
 selected_count,deferred_count,excluded_count,estimated_bytes,deleted_count,failed_count,reclaimed_bytes,recorded_by,plan)
 VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14) RETURNING run_id`,
		plan.Trigger, plan.DryRun, plan.PlannedAt, plan.Pressure, plan.HostFreeBytes, len(plan.Selected), len(plan.Deferred),
		plan.ExcludedCount, plan.EstimatedBytes, plan.Deleted, plan.Failed, plan.ReclaimedBytes, plan.RecordedBy, plan).Scan(&id)
	return id, err
}

func lifecycleRunsReady(ctx context.Context, pool *pgxpool.Pool) (bool, error) {
	var ready bool
	err := pool.QueryRow(ctx, `SELECT to_regclass('football.storage_lifecycle_runs') IS NOT NULL`).Scan(&ready)
	return ready, err
}

// lifecycleRuns returns the latest run reports in the order they were recorded,
// newest first.
func lifecycleRuns(ctx context.Context, pool *pgxpool.Pool, limit int) ([]LifecyclePlan, error) {
	result := []LifecyclePlan{}
	if ready, err := lifecycleRunsReady(ctx, pool); err != nil || !ready {
		return result, err
	}
	rows, err := pool.Query(ctx, `SELECT run_id,finished_at,plan FROM football.storage_lifecycle_runs
 ORDER BY run_id DESC LIMIT $1`, limit)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (LifecyclePlan, error) {
		var p LifecyclePlan
		var id int64
		var finished time.Time
		err := row.Scan(&id, &finished, &p)
		p.RunID, p.FinishedAt = id, &finished
		return p, err
	})
}
