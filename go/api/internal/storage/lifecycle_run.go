package storage

import (
	"context"
	"errors"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// lifecycleLockKey serializes cleanup workers across processes on the cluster.
const lifecycleLockKey = 0x6d66_7374_6c63 // "mfstlc"

// LifecycleRun summarizes one five-hour policy check.
type LifecycleRun struct {
	CheckedAt      time.Time `json:"checked_at"`
	Tracked        int       `json:"tracked"`
	Eligible       int       `json:"eligible"`
	Submitted      int       `json:"submitted"`
	Deleted        int       `json:"deleted"`
	Failed         int       `json:"failed"`
	ReclaimedBytes int64     `json:"reclaimed_bytes"`
	DryRun         bool      `json:"dry_run"`
	Pressure       bool      `json:"pressure"`
	Skipped        string    `json:"skipped,omitempty"`
	// Error is why the last check stopped; the next check retries.
	Error string `json:"error,omitempty"`
}

// RunLifecycleCleanup applies the owner-approved five-hour policy once: register
// new candidates, observe every tracked resource, persist decisions with audit
// events, then delete up to MaxPerRun eligible resources through the normal
// preview, protection trigger, revalidation and measurement path. A cluster-wide
// advisory lock keeps concurrent workers from acting at the same time.
func (m *Manager) RunLifecycleCleanup(ctx context.Context) (LifecycleRun, error) {
	run := LifecycleRun{CheckedAt: m.now()}
	if m.Policy == nil || m.Policy.LifecycleCleanup == nil {
		run.Skipped = "lifecycle cleanup is not enabled by the storage policy"
		return run, nil
	}
	var ready bool
	if err := m.Pool.QueryRow(ctx, `SELECT to_regclass('football.storage_lifecycle_resources') IS NOT NULL`).Scan(&ready); err != nil || !ready {
		run.Skipped = "storage lifecycle migration has not been deployed"
		return run, err
	}
	if !m.lifecycleDue(run.CheckedAt) {
		run.Skipped = "not due"
		return run, nil
	}
	conn, err := m.Pool.Acquire(ctx)
	if err != nil {
		return run, err
	}
	var locked bool
	if err = conn.QueryRow(ctx, `SELECT pg_try_advisory_lock($1)`, lifecycleLockKey).Scan(&locked); err != nil || !locked {
		conn.Release()
		run.Skipped = "another cleanup worker holds the lifecycle lock"
		return run, err
	}
	defer func() {
		unlockCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
		defer cancel()
		if _, unlockErr := conn.Exec(unlockCtx, `SELECT pg_advisory_unlock($1)`, lifecycleLockKey); unlockErr != nil {
			_ = conn.Hijack().Close(unlockCtx)
			return
		}
		conn.Release()
	}()
	err = m.lifecycleOnce(ctx, &run)
	m.recordRun(run, err)
	return run, err
}

// recordRun keeps the last completed check for the Storage Management view.
func (m *Manager) recordRun(run LifecycleRun, err error) {
	if err != nil {
		run.Error = err.Error()
	}
	m.run.Lock()
	defer m.run.Unlock()
	m.lastRun = &run
}

// LastLifecycleRun is the last check this process completed, or nil.
func (m *Manager) LastLifecycleRun() *LifecycleRun {
	m.run.Lock()
	defer m.run.Unlock()
	if m.lastRun == nil {
		return nil
	}
	run := *m.lastRun
	return &run
}

func (m *Manager) lifecycleDue(now time.Time) bool {
	m.run.Lock()
	defer m.run.Unlock()
	if !m.lastLifecycle.IsZero() && now.Sub(m.lastLifecycle) < m.Policy.LifecycleCleanup.checkInterval() {
		return false
	}
	m.lastLifecycle = now
	return true
}

// lifecycleView is one consistent observation of everything the check needs.
type lifecycleView struct {
	inv      Inventory
	released releasedPulls
	rows     map[string]databaseRow
	byKey    map[string]ManagedResource
	records  map[string]LifecycleRecord
	cwds     []string
	cwdErr   error
	use      ProcessUse
	useErr   error
}

func (m *Manager) lifecycleOnce(ctx context.Context, run *LifecycleRun) error {
	defer touchInventory()
	policy := *m.Policy.LifecycleCleanup
	run.DryRun = policy.DryRun
	view, err := m.lifecycleView(ctx, policy, run.CheckedAt, false)
	if err != nil {
		return err
	}
	evals, err := m.decideAll(ctx, view, policy, run, true)
	if err != nil {
		return err
	}
	plan := buildPlan(evals, m.lifecycleSizes(ctx, view), policy, view.inv.Summary.HostFreeBytes, run.CheckedAt, TriggerScheduled, policy.DryRun)
	run.Eligible, run.Pressure = len(plan.Selected)+len(plan.Deferred), plan.Pressure
	if !plan.DryRun {
		m.executePlan(ctx, &plan, view.records, policy, run)
	}
	// Scheduled checks are recorded when they select work; the tracked
	// resources and their reasons are already in the lifecycle table.
	if len(plan.Selected)+len(plan.Deferred) > 0 {
		plan.Excluded = []LifecyclePlanItem{}
		if _, err = saveLifecyclePlan(ctx, m.Pool, plan); err != nil {
			m.logError("lifecycle run report not recorded", err)
		}
	}
	return nil
}

// executePlan deletes the selected resources in plan order, one at a time,
// each through its normal claim, revalidation and measurement path, and
// records each outcome on the plan.
func (m *Manager) executePlan(ctx context.Context, plan *LifecyclePlan, records map[string]LifecycleRecord, policy LifecyclePolicy, run *LifecycleRun) {
	for i := range plan.Selected {
		item := &plan.Selected[i]
		rec, ok := records[item.IdentityKey]
		if !ok {
			item.Outcome = OutcomeRejected
			continue
		}
		before := *run
		if rec.Class == ClassDisposablePath {
			m.deletePath(ctx, rec, policy, run, run.CheckedAt)
		} else {
			m.deleteEligible(ctx, rec, policy, run, run.CheckedAt)
		}
		switch {
		case run.Deleted > before.Deleted:
			reclaimed := run.ReclaimedBytes - before.ReclaimedBytes
			item.Outcome, item.ReclaimedBytes = OutcomeDeleted, &reclaimed
		case run.Failed > before.Failed:
			item.Outcome = OutcomeFailed
		case run.Submitted > before.Submitted:
			item.Outcome = OutcomePending
		default:
			item.Outcome = OutcomeRejected
		}
	}
	plan.Deleted, plan.Failed, plan.ReclaimedBytes = run.Deleted, run.Failed, run.ReclaimedBytes
}

// lifecycleView reads the inventory, registers new candidates and loads every
// open lifecycle record. A read-only view registers nothing and removes no
// staging directory, so a dry run changes no lifecycle state.
func (m *Manager) lifecycleView(ctx context.Context, policy LifecyclePolicy, now time.Time, readOnly bool) (lifecycleView, error) {
	v := lifecycleView{rows: map[string]databaseRow{}, byKey: map[string]ManagedResource{}}
	var err error
	if v.inv, err = m.Inventory(ctx); err != nil {
		return v, err
	}
	if !v.inv.Authority.Verified {
		return v, errors.New("authoritative database identity is unverified; lifecycle cleanup is disabled")
	}
	databases, err := readDatabases(ctx, m.Pool)
	if err != nil {
		return v, err
	}
	for _, d := range databases {
		v.rows[PostgresIdentityKey(v.inv.Authority.SystemIdentifier, d.oid)] = d
	}
	for _, r := range v.inv.Resources {
		v.byKey[r.IdentityKey] = r
	}
	if policy.ReleasedInactivitySeconds > 0 {
		v.released = loadReleasedPulls(m.Repository)
	}
	if !readOnly {
		if err = m.register(ctx, &v, policy, now); err != nil {
			return v, err
		}
	}
	v.use, v.useErr = m.processScan()(ctx)
	v.cwds, v.cwdErr = processDirectories(ctx)
	v.records, err = lifecycleRecords(ctx, m.Pool, `state NOT IN ('DELETED','ABSENT')`)
	return v, err
}

// register records newly discovered candidates and sweeps this policy's own
// staging directories.
func (m *Manager) register(ctx context.Context, v *lifecycleView, policy LifecyclePolicy, now time.Time) error {
	if err := m.discover(ctx, v.inv, v.rows, policy, now); err != nil {
		return err
	}
	if policy.ReleasedInactivitySeconds > 0 {
		if err := m.discoverReleasedDumps(ctx, v.released, now); err != nil {
			return err
		}
	}
	if err := m.discoverPaths(ctx, policy, now); err != nil {
		return err
	}
	m.removeStaging(ctx, policy)
	return nil
}

// decideAll makes a fresh decision for every record in identity order. When
// persist is set it settles running deletions and stores each changed
// decision; a dry run only reports them.
func (m *Manager) decideAll(ctx context.Context, v lifecycleView, policy LifecyclePolicy, run *LifecycleRun, persist bool) ([]lifecycleEvaluation, error) {
	now := run.CheckedAt
	var evals []lifecycleEvaluation
	for _, rec := range sortedRecords(v.records) {
		run.Tracked++
		if rec.State == LifecycleDeleting {
			if persist {
				m.settle(ctx, rec, run, now)
			}
			evals = append(evals, lifecycleEvaluation{rec: rec, decision: LifecycleDecision{State: LifecycleDeleting}, deleting: true})
			continue
		}
		obs := m.observe(ctx, rec, v, policy)
		d := DecideLifecycle(rec, obs, now, policy.idleFor(rec, obs))
		if persist && (d.Changed(rec) || rec.CheckedAt == nil) {
			if err := saveDecision(ctx, m.Pool, rec, d, now); err != nil {
				return nil, err
			}
		}
		evals = append(evals, lifecycleEvaluation{rec: rec, decision: d})
	}
	return evals, nil
}

func sortedRecords(records map[string]LifecycleRecord) []LifecycleRecord {
	result := make([]LifecycleRecord, 0, len(records))
	for _, r := range records {
		result = append(result, r)
	}
	slices.SortFunc(result, func(a, b LifecycleRecord) int { return strings.Compare(a.IdentityKey, b.IdentityKey) })
	return result
}

func (m *Manager) observe(ctx context.Context, rec LifecycleRecord, v lifecycleView, policy LifecyclePolicy) LifecycleObservation {
	switch {
	case rec.Class == ClassTestDatabase && policy.TestDatabases:
		return m.observeDatabase(ctx, rec, v.byKey, v.rows)
	case rec.Class == ClassDisposablePath && slices.ContainsFunc(policy.Paths, func(d DisposablePath) bool { return d.Path == rec.Location }):
		return m.observePath(rec, v.use, v.useErr, policy)
	case releasedDumpOf(rec, v.released):
		obs := m.observePath(rec, v.use, v.useErr, policy)
		obs.Released = true
		return obs
	case rec.Class == ClassWorktree && policy.Worktrees != nil:
		if v.cwdErr != nil {
			return LifecycleObservation{Present: true, Fingerprint: rec.Fingerprint, InUse: []string{"process working directories unavailable"}}
		}
		return m.observeWorktree(ctx, rec, v.byKey, v.cwds, *policy.Worktrees)
	}
	// A class the policy no longer enables stays tracked but cannot progress.
	return LifecycleObservation{Present: true, Fingerprint: rec.Fingerprint, Blockers: []string{"resource class is not enabled by the storage policy"}}
}

// deleteEligible claims one resource, rebuilds the plan from a fresh inventory,
// submits it with the policy actor and executes it synchronously.
func (m *Manager) deleteEligible(ctx context.Context, rec LifecycleRecord, policy LifecyclePolicy, run *LifecycleRun, now time.Time) {
	token, ok, err := claimLifecycle(ctx, m.Pool, rec.IdentityKey, now, 15*time.Minute)
	if err != nil || !ok {
		return
	}
	id := Identity(rec.Backend, rec.IdentityKey)
	plan, _, err := m.Preview(ctx, ActionDelete, []string{id})
	if err != nil || len(plan.Items) != 1 || len(plan.Blocked) > 0 {
		m.reject(ctx, rec, token, plan, err)
		return
	}
	batch, err := m.submit(ctx, SubmitRequest{Action: ActionDelete, ResourceIDs: []string{id}, PlanSHA256: plan.PlanSHA256,
		Confirmation: plan.TypedConfirmation, Confirmed: true}, policy.actor())
	if err != nil {
		m.reject(ctx, rec, token, plan, err)
		return
	}
	operation, err := batchOperation(ctx, m.Pool, batch.BatchID)
	if err == nil {
		err = markDeleting(ctx, m.Pool, rec.IdentityKey, token, operation)
	}
	if err != nil {
		m.logError("lifecycle deletion not recorded", err)
		return
	}
	run.Submitted++
	m.Execute(ctx, batch.BatchID)
	rec.OperationID, rec.State = &operation, LifecycleDeleting
	m.settle(ctx, rec, run, m.now())
}

func (m *Manager) reject(ctx context.Context, rec LifecycleRecord, token string, plan Plan, err error) {
	detail := map[string]any{"blocked": plan.Blocked}
	if err != nil {
		detail["error"] = err.Error()
	}
	releaseClaim(ctx, m.Pool, rec.IdentityKey, token)
	if e := lifecycleEvent(ctx, m.Pool, rec.IdentityKey, "REJECTED", detail); e != nil {
		m.logError("lifecycle rejection not recorded", e)
	}
}

func (m *Manager) settle(ctx context.Context, rec LifecycleRecord, run *LifecycleRun, now time.Time) {
	state, reclaimed, err := settleDeletion(ctx, m.Pool, rec, now)
	opState := OperationState(state)
	switch {
	case err != nil:
		m.logError("lifecycle deletion outcome not recorded", err)
	case opState == "" || opState.IsOpen():
	case opState == OperationSucceeded:
		run.Deleted++
		run.ReclaimedBytes += valueOr(reclaimed)
	default:
		run.Failed++
	}
}

func batchOperation(ctx context.Context, pool *pgxpool.Pool, batch string) (string, error) {
	var id string
	err := pool.QueryRow(ctx, `SELECT operation_id::text FROM football.storage_operations WHERE batch_id=$1`, batch).Scan(&id)
	return id, err
}

// discover registers worktrees under the policy roots and databases created by a
// registered test run. Nothing is registered by name: worktrees by Git
// directory, child databases by the exact ownership marker of a known run.
func (m *Manager) discover(ctx context.Context, inv Inventory, rows map[string]databaseRow, policy LifecyclePolicy, now time.Time) error {
	if policy.Worktrees != nil {
		for _, r := range inv.Resources {
			if !trackedWorktree(r, policy) {
				continue
			}
			rec := LifecycleRecord{IdentityKey: r.IdentityKey, Class: ClassWorktree, Backend: "git", Location: r.Location,
				OwnerKind: "WORKTREE_DISCOVERY", Identity: map[string]any{"git_dir": r.Identity["git_dir"], "path": r.Location},
				OwnerRef: map[string]any{"branch": r.Details["branch"]}}
			if err := registerLifecycle(ctx, m.Pool, rec, now); err != nil {
				return err
			}
		}
	}
	if !policy.TestDatabases {
		return nil
	}
	return m.discoverChildren(ctx, inv.Authority.SystemIdentifier, rows, now)
}

func (m *Manager) discoverChildren(ctx context.Context, system string, rows map[string]databaseRow, now time.Time) error {
	runs, err := lifecycleRecords(ctx, m.Pool, `owner_kind='INTEGRATION_HARNESS'`)
	if err != nil {
		return err
	}
	owners := map[string]LifecycleRecord{}
	for _, r := range runs {
		if marker, _ := r.OwnerRef["owned_marker"].(string); marker != "" {
			owners[marker] = r
		}
	}
	for key, d := range rows {
		parent, ok := owners[d.comment]
		if !ok || parent.Identity["system_identifier"] != system {
			continue
		}
		rec := LifecycleRecord{IdentityKey: key, Class: ClassTestDatabase, Backend: "postgres", Location: system + "/" + d.name,
			OwnerKind: "HARNESS_CHILD", OwnerRef: parent.OwnerRef,
			Identity: map[string]any{"system_identifier": system, "oid": d.oid, "database": d.name}}
		if err = registerLifecycle(ctx, m.Pool, rec, now); err != nil {
			return err
		}
	}
	return nil
}

// trackedWorktree selects linked, unprotected worktrees under the policy roots.
// With the released window enabled, a deployed pull request's worktree is
// tracked wherever Git placed it.
func trackedWorktree(r ManagedResource, policy LifecyclePolicy) bool {
	_, released := r.Details["released_pull"]
	inScope := underRoot(r.Location, policy.Worktrees.Roots) || released && policy.ReleasedInactivitySeconds > 0
	return r.Backend == "git" && r.Role != "PRIMARY_CHECKOUT" && inScope && (r.Classification != Protected || r.Role == "")
}

func underRoot(path string, roots []string) bool {
	for _, root := range roots {
		if filepath.Dir(path) == root {
			return true
		}
	}
	return false
}
