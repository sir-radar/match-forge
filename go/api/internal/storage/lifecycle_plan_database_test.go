package storage

import (
	"context"
	"errors"
	"slices"
	"sync"
	"testing"
	"time"
)

// eligibleTestDatabase registers a test database, lets its owner exit and
// advances past the inactivity window, so the next check finds it ELIGIBLE.
// rows > 0 makes it larger than an empty database.
func (h *lifecycleHarness) eligibleTestDatabases(rows ...int) ([]int64, []string) {
	h.t.Helper()
	var oids []int64
	var keys []string
	for _, n := range rows {
		name, oid, key := h.registeredTestDatabase()
		if n > 0 {
			conn := connectTo(h.t, h.pool, name)
			// Autovacuum would later vacuum or analyze the new table on its own
			// schedule, writing catalog rows: real activity that restarts the
			// window. The test table opts out so the clock is deterministic.
			_, err := conn.Exec(context.Background(), `CREATE TABLE filler (g integer, pad text) WITH (autovacuum_enabled = false)`)
			must(h.t, err)
			_, err = conn.Exec(context.Background(), `INSERT INTO filler SELECT g, repeat('x', 200) FROM generate_series(1,$1) g`, n)
			must(h.t, err)
			// The insert also leaves the catalogs over autovacuum's thresholds,
			// and autovacuum updating pg_class there moves tup_updated a few
			// seconds later. Vacuuming everything now leaves it nothing to do.
			_, err = conn.Exec(context.Background(), `VACUUM (ANALYZE)`)
			must(h.t, err)
			must(h.t, conn.Close(context.Background()))
		}
		h.awaitStatistics(oid, n)
		oids, keys = append(oids, oid), append(keys, key)
	}
	h.running.Store(false)
	h.advance(time.Minute)
	h.now = h.now.Add(6 * time.Hour)
	return oids, keys
}

// awaitStatistics waits until PostgreSQL publishes the rows a closed session
// wrote and every counter the activity fingerprint reads (readDatabases) holds
// still. Backends flush statistics asynchronously, session counts and session
// time included; a late flush is real activity and would rightly restart the
// inactivity window mid-test.
func (h *lifecycleHarness) awaitStatistics(oid int64, rows int) {
	h.t.Helper()
	deadline := time.Now().Add(30 * time.Second)
	previous, stable := "", 0
	for stable < 3 {
		var inserted int64
		var counters string
		must(h.t, h.pool.QueryRow(context.Background(), `SELECT coalesce(tup_inserted,0),
 concat_ws('|',sessions,session_time,tup_inserted,tup_updated,tup_deleted,temp_files,stats_reset)
 FROM pg_stat_database WHERE datid=$1::oid`, oid).Scan(&inserted, &counters))
		if inserted >= int64(rows) && counters == previous {
			stable++
		} else {
			stable = 0
		}
		previous = counters
		expect(h.t, time.Now().Before(deadline), "statistics for %d never settled at %d rows", oid, rows)
		time.Sleep(500 * time.Millisecond)
	}
}

func (h *lifecycleHarness) withPolicy(change func(*LifecyclePolicy)) {
	policy := *h.m.Policy.LifecycleCleanup
	change(&policy)
	must(h.t, policy.validate(nil))
	h.m.Policy.LifecycleCleanup = &policy
}

func planKeys(items []LifecyclePlanItem, only []string) []string {
	var result []string
	for _, item := range items {
		if slices.Contains(only, item.IdentityKey) {
			result = append(result, item.IdentityKey)
		}
	}
	return result
}

func (h *lifecycleHarness) runReports(trigger string) []LifecyclePlan {
	h.t.Helper()
	runs, err := lifecycleRuns(context.Background(), h.pool, 100)
	must(h.t, err)
	var result []LifecyclePlan
	for _, r := range runs {
		if r.Trigger == trigger {
			result = append(result, r)
		}
	}
	return result
}

// A manual dry run predicts exactly what the next check deletes, and changes
// nothing: no deletion, no decision, no claim and no audit event.
func TestDatabaseLifecycleDryRunPredictsTheNextCheck(t *testing.T) {
	h := newLifecycleHarness(t, databasePool(t))
	oids, keys := h.eligibleTestDatabases(0, 0)
	_, waitingOID, waitingKey := h.registeredTestDatabase()
	snapshot := h.lifecycleSnapshot(append(slices.Clone(keys), waitingKey))

	plan, err := h.m.DryRunLifecycle(context.Background())
	must(t, err)
	expect(t, plan.DryRun && plan.Trigger == TriggerManualDryRun && plan.RunID > 0, "dry run report: %+v", plan)
	expectItems(t, plan.Selected, keys, OutcomeWouldDelete, func(item LifecyclePlanItem) bool { return item.EstimatedBytes != nil && *item.EstimatedBytes > 0 })
	expect(t, len(planKeys(plan.Excluded, []string{waitingKey})) == 1, "a database inside its inactivity window must be excluded")
	expect(t, h.allExist(append(slices.Clone(oids), waitingOID)), "a dry run deleted a database")
	h.expectUnchanged(snapshot)
	reports := h.runReports(TriggerManualDryRun)
	expect(t, len(reports) > 0 && reports[0].RunID == plan.RunID && len(reports[0].Excluded) == plan.ExcludedCount, "dry run report not recorded")
	_, err = h.pool.Exec(context.Background(), `UPDATE football.storage_lifecycle_runs SET estimated_bytes=0 WHERE run_id=$1`, plan.RunID)
	expect(t, err != nil, "a run report was rewritten")

	h.expectCheckDeletes(oids, keys, waitingOID)
}

// expectCheckDeletes runs the next check and verifies it deleted exactly the
// predicted databases, kept the waiting one and reported verified bytes.
func (h *lifecycleHarness) expectCheckDeletes(oids []int64, keys []string, kept int64) {
	t := h.t
	t.Helper()
	run := h.advance(0)
	for i, oid := range oids {
		expect(t, !h.exists(oid) && h.record(keys[i]).State == LifecycleDeleted, "the check did not delete what the dry run predicted: %s", keys[i])
	}
	expect(t, h.exists(kept) && run.Deleted >= len(oids), "check result %+v", run)
	executed := h.runReports(TriggerScheduled)
	expect(t, len(executed) > 0 && !executed[0].DryRun && executed[0].ReclaimedBytes > 0, "the executed check was not reported: %+v", executed)
	expectItems(t, executed[0].Selected, keys, OutcomeDeleted, func(item LifecyclePlanItem) bool { return item.ReclaimedBytes != nil && *item.ReclaimedBytes > 0 })
}

// expectItems checks that every key is in items with the outcome and property.
func expectItems(t *testing.T, items []LifecyclePlanItem, keys []string, outcome string, ok func(LifecyclePlanItem) bool) {
	t.Helper()
	expect(t, len(planKeys(items, keys)) == len(keys), "plan holds %v of %v", planKeys(items, keys), keys)
	for _, item := range items {
		if slices.Contains(keys, item.IdentityKey) {
			expect(t, item.Outcome == outcome && ok(item), "unexpected item %+v", item)
		}
	}
}

type lifecycleSnapshot map[string]struct {
	rec    LifecycleRecord
	events int
}

func (h *lifecycleHarness) lifecycleSnapshot(keys []string) lifecycleSnapshot {
	s := lifecycleSnapshot{}
	for _, key := range keys {
		s[key] = struct {
			rec    LifecycleRecord
			events int
		}{h.record(key), len(h.events(key))}
	}
	return s
}

// expectUnchanged proves a dry run saved no decision and wrote no audit event.
func (h *lifecycleHarness) expectUnchanged(s lifecycleSnapshot) {
	h.t.Helper()
	for key, before := range s {
		after := h.record(key)
		expect(h.t, after.State == before.rec.State && sameTime(after.CheckedAt, before.rec.CheckedAt) && len(h.events(key)) == before.events,
			"a dry run changed lifecycle state of %s: %+v -> %+v", key, before.rec, after)
	}
}

func (h *lifecycleHarness) allExist(oids []int64) bool {
	for _, oid := range oids {
		if !h.exists(oid) {
			return false
		}
	}
	return true
}

// With dry_run in the policy, scheduled checks decide and report but never delete.
func TestDatabaseLifecycleDryRunPolicyNeverDeletes(t *testing.T) {
	h := newLifecycleHarness(t, databasePool(t))
	h.withPolicy(func(p *LifecyclePolicy) { p.DryRun = true })
	oids, keys := h.eligibleTestDatabases(0)
	run := h.advance(0)
	expect(t, run.DryRun && run.Submitted == 0 && run.Deleted == 0 && h.exists(oids[0]), "a dry-run policy deleted: %+v", run)
	expect(t, h.record(keys[0]).State == LifecycleEligible, "the decision is still tracked")
	expect(t, !contains(h.events(keys[0]), "CLAIMED"), "a dry-run policy claimed a resource")
	reports := h.runReports(TriggerScheduled)
	expect(t, len(reports) > 0 && reports[0].DryRun && len(planKeys(reports[0].Selected, keys)) == 1, "scheduled dry run not reported")
	var operations int
	must(t, h.pool.QueryRow(context.Background(), `SELECT count(*) FROM football.storage_operations WHERE identity_key=$1`, keys[0]).Scan(&operations))
	expect(t, operations == 0, "a dry-run policy created a storage operation")

	h.withPolicy(func(p *LifecyclePolicy) { p.DryRun = false })
	h.advance(0)
	expect(t, !h.exists(oids[0]), "turning dry run off must resume deletion")
}

// Under disk pressure the largest eligible resource is deleted first; above the
// threshold the stable identity order applies. Pressure never selects a
// protected resource.
func TestDatabaseLifecyclePressureDeletesLargestFirst(t *testing.T) {
	pool := databasePool(t)
	ctx := context.Background()
	h := newLifecycleHarness(t, pool)
	h.withPolicy(func(p *LifecyclePolicy) {
		p.MaxPerRun = 1
		p.Pressure = &LifecyclePressure{FreeBytesBelow: 1 << 62, MaxPerRun: 1} // always under pressure
	})
	oids, keys := h.eligibleTestDatabases(0, 60_000, 0)
	_, protectedOID, protectedKey := h.registeredTestDatabase()
	_, err := pool.Exec(ctx, `INSERT INTO football.storage_protections(backend,identity_key,identity,role,reason,recorded_by)
 VALUES('postgres',$1,$2,'OWNER_PROTECTED','keep','test')`, protectedKey, map[string]any{"system_identifier": h.auth.SystemIdentifier, "oid": protectedOID})
	must(t, err)

	plan, err := h.m.DryRunLifecycle(ctx)
	must(t, err)
	expect(t, plan.Pressure && plan.Order == OrderLargestFirst, "pressure not detected: %+v", plan)
	ours := planKeys(append(slices.Clone(plan.Selected), plan.Deferred...), keys)
	expect(t, len(ours) == 3 && ours[0] == keys[1], "largest must come first: %v (largest %s)", ours, keys[1])
	expect(t, len(planKeys(append(plan.Selected, plan.Deferred...), []string{protectedKey})) == 0, "pressure selected a protected database")

	h.advance(0)
	expect(t, !h.exists(oids[1]) && h.exists(oids[0]) && h.exists(oids[2]), "under pressure the largest must go first")
	h.advance(0)
	h.advance(0)
	expect(t, !h.exists(oids[0]) && !h.exists(oids[2]), "the rest follow in later checks")
	h.now = h.now.Add(24 * time.Hour)
	h.advance(0)
	expect(t, h.exists(protectedOID) && h.record(protectedKey).State == LifecycleBlocked, "pressure deleted a protected database")

	// Above the threshold the identity order applies again.
	h.withPolicy(func(p *LifecyclePolicy) { p.Pressure.FreeBytesBelow = 1 })
	_, keys = h.eligibleTestDatabases(60_000, 0)
	plan, err = h.m.DryRunLifecycle(ctx)
	must(t, err)
	ours = planKeys(append(slices.Clone(plan.Selected), plan.Deferred...), keys)
	sorted := slices.Sorted(slices.Values(keys))
	expect(t, !plan.Pressure && plan.Order == OrderIdentity && slices.Equal(ours, sorted), "relaxed order: %v want %v", ours, sorted)
}

// Concurrent dry runs are admitted one at a time, and a dry run racing a
// scheduled check never claims or deletes.
func TestDatabaseLifecycleDryRunConcurrency(t *testing.T) {
	h := newLifecycleHarness(t, databasePool(t))
	oids, keys := h.eligibleTestDatabases(0)
	var wg sync.WaitGroup
	errs := make([]error, 4)
	for i := range errs {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, errs[i] = h.m.DryRunLifecycle(context.Background())
		}()
	}
	wg.Wait()
	succeeded := 0
	for _, err := range errs {
		switch {
		case err == nil:
			succeeded++
		case !errors.Is(err, ErrDryRunRunning):
			t.Fatalf("unexpected dry-run error: %v", err)
		}
	}
	expect(t, succeeded >= 1 && h.exists(oids[0]), "dry runs: %d succeeded", succeeded)

	wg.Add(2)
	var run LifecycleRun
	go func() { defer wg.Done(); _, _ = h.manager().DryRunLifecycle(context.Background()) }()
	go func() { defer wg.Done(); run, _ = h.m.RunLifecycleCleanup(context.Background()) }()
	wg.Wait()
	expect(t, !h.exists(oids[0]) && run.Deleted >= 1, "the scheduled check must still delete once: %+v", run)
	var operations int
	must(t, h.pool.QueryRow(context.Background(), `SELECT count(*) FROM football.storage_operations WHERE identity_key=$1`, keys[0]).Scan(&operations))
	expect(t, operations == 1, "one deletion operation, got %d", operations)
}
