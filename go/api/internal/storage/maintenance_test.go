package storage

import (
	"context"
	"football-forecasting/go/api/internal/testdb"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestMaintenanceSlotsAndPolicy(t *testing.T) {
	at := time.Date(2026, 12, 31, 23, 0, 0, 0, time.UTC)
	expect(t, maintenanceSlot(CadenceDaily, at) == "2026-12-31", "daily slot")
	expect(t, maintenanceSlot(CadenceWeekly, at) == "2026-W53", "weekly slot %s", maintenanceSlot(CadenceWeekly, at))
	expect(t, maintenanceSlot(CadenceMonthly, at) == "2026-12", "monthly slot")
	valid := MaintenancePolicy{GrowthWarningBytesPerDay: 1 << 30, MaxNonOperatingDatabases: 5, StaleAfterDays: 30}
	expect(t, valid.validate() == nil, "valid thresholds rejected")
	for _, bad := range []MaintenancePolicy{{GrowthWarningBytesPerDay: 0, StaleAfterDays: 30}, {GrowthWarningBytesPerDay: 1, StaleAfterDays: 6}, {GrowthWarningBytesPerDay: 1, StaleAfterDays: 30, MaxNonOperatingDatabases: -1}} {
		expect(t, bad.validate() != nil, "invalid thresholds accepted: %+v", bad)
	}
}

func TestNonOperatingDatabasesExcludeSystemDatabases(t *testing.T) {
	size := func(v int64) *int64 { return &v }
	resources := []ManagedResource{
		{Backend: "postgres", Name: "football", Role: "AUTHORITATIVE_OPERATING_DATABASE", AllocatedBytes: size(100)},
		{Backend: "postgres", Name: "postgres", Role: "SYSTEM_DATABASE", AllocatedBytes: size(7)},
		{Backend: "postgres", Name: "football_scratch", AllocatedBytes: size(3)},
		{Backend: "postgres", Name: "football_restore_test", AllocatedBytes: size(5)},
		{Backend: "git", Name: "worktree", AllocatedBytes: size(11)},
	}
	databases, bytes := nonOperatingDatabases(resources)
	// The 18 November 2026 report counted the postgres maintenance database as a sixth.
	expect(t, len(databases) == 2 && bytes == 8, "non-operating databases: %d, %d bytes", len(databases), bytes)
}

func TestDailyReportMeasuresRootBudgets(t *testing.T) {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	write(t, filepath.Join(root, "cache", "blob.bin"), 64<<10)
	measure := func(warning, critical int64) Finding {
		policy := &Policy{MaxEntries: 1000, ScanSeconds: 30,
			Roots: []RootPolicy{{Path: root, Subsystem: "local_data", WarningBytes: warning, CriticalBytes: critical}}}
		c := &maintenanceContext{m: &Manager{Policy: policy}, findings: []Finding{}}
		must(t, c.rootBudgets(context.Background()))
		expect(t, len(c.findings) == 1 && c.findings[0].Task == "capacity", "one capacity finding per root: %+v", c.findings)
		return c.findings[0]
	}
	// On 18 November 2026 .local held 152 GB against a 100 GB critical budget, unreported.
	expect(t, measure(1<<40, 1<<41).Severity == SeverityInfo, "a root within budget must not alert")
	expect(t, measure(1<<10, 1<<40).Severity == SeverityWarning, "a root over its warning budget must warn")
	f := measure(1<<10, 1<<11)
	expect(t, f.Severity == SeverityCritical && *f.Bytes >= 64<<10, "a root over its critical budget must be critical: %+v", f)

	partial := rootFinding(Resource{AllocatedBytes: bytesPtr(1), Complete: false}, RootPolicy{Subsystem: "x", WarningBytes: 10, CriticalBytes: 20})
	expect(t, partial.Severity == SeverityWarning && strings.Contains(partial.Message, "lower bound"), "an incomplete scan cannot prove a root is within budget: %+v", partial)
}

func TestBackupFindingSeverity(t *testing.T) {
	now := time.Date(2026, 11, 13, 0, 0, 0, 0, time.UTC)
	ok := func(verifiedAt time.Time) backupRun {
		return backupRun{Status: "SUCCEEDED", Summary: map[string]any{"verified": true, "status": "VERIFIED_GOVERNED_SCOPE", "verified_at": verifiedAt.Format(time.RFC3339Nano)}}
	}
	interval := 30 * 24 * time.Hour
	expect(t, backupFinding(nil, now, interval).Severity == SeverityCritical, "no backup must be critical")
	expect(t, backupFinding([]backupRun{ok(now.Add(-time.Hour))}, now, interval).Severity == SeverityInfo, "fresh backup is healthy")
	expect(t, backupFinding([]backupRun{ok(now.Add(-31 * 24 * time.Hour))}, now, interval).Severity == SeverityWarning, "overdue backup must warn")
	failed := backupRun{Status: "FAILED", Summary: map[string]any{}}
	f := backupFinding([]backupRun{failed, ok(now.Add(-time.Hour))}, now, interval)
	expect(t, f.Severity == SeverityWarning && strings.Contains(f.Message, "1 backup attempt"), "failure after success must warn: %+v", f)
	unverified := backupRun{Status: "SUCCEEDED", Summary: map[string]any{"verified": false}}
	expect(t, backupFinding([]backupRun{unverified}, now, interval).Severity == SeverityCritical, "an unverified capture is not a backup")
}

func maintenanceDatabase(t *testing.T) *pgxpool.Pool {
	t.Helper()
	admin := databasePool(t)
	name, _ := disposableDatabase(t, admin)
	dsn, err := url.Parse(admin.Config().ConnString())
	must(t, err)
	dsn.Path = "/" + name
	must(t, testdb.Verify(t.Context(), dsn.String(), os.Getenv))

	migrations := filepath.Join("..", "..", "..", "..", "infrastructure", "migrations")
	command := exec.CommandContext(t.Context(), "goose", "-dir", migrations, "postgres", dsn.String(), "up")
	if output, err := command.CombinedOutput(); err != nil {
		t.Fatalf("migrating disposable maintenance database: %v\n%s", err, output)
	}
	pool, err := pgxpool.New(t.Context(), dsn.String())
	must(t, err)
	t.Cleanup(pool.Close)
	return pool
}

func TestDatabaseMaintenanceReportsOncePerSlotAndRetriesInterrupted(t *testing.T) {
	// Final maintenance rows cannot be rewritten, and a fixed daily, weekly and
	// monthly slot must be fresh on every invocation (including go test -count).
	pool := maintenanceDatabase(t)
	ctx := context.Background()
	// Advancing one day must leave the ISO week and month unchanged.
	now := time.Date(2400, time.January, 11, 12, 0, 0, 0, time.UTC)
	policy := &Policy{MaxEntries: 100_000, ReserveBytes: 1, WarningFreeBytes: 2, DatabaseWarningBytes: 1 << 50, DatabaseCriticalBytes: 1 << 51,
		BackupIntervalSeconds: 2592000, Maintenance: &MaintenancePolicy{GrowthWarningBytesPerDay: 1 << 40, MaxNonOperatingDatabases: 0, StaleAfterDays: 30}}
	orphan := int64(207_000_000_000)
	volumes := []DockerVolume{{Name: "orphaned-anonymous", Anonymous: true, SizeBytes: &orphan, Containers: []string{}}}
	manager := func() *Manager {
		return &Manager{Pool: pool, Policy: policy, Now: func() time.Time { return now },
			DockerVolumes: func(context.Context) ([]DockerVolume, error) { return volumes, nil }}
	}
	var wg sync.WaitGroup
	counts := make([]int, 3)
	errors := make([]error, len(counts))
	for i := range counts {
		wg.Add(1)
		go func() {
			defer wg.Done()
			reports, err := manager().RunMaintenance(ctx)
			counts[i], errors[i] = len(reports), err
		}()
	}
	wg.Wait()
	for _, err := range errors {
		must(t, err)
	}
	expect(t, counts[0]+counts[1]+counts[2] == 3, "each cadence must report exactly once: %v", counts)
	reports, err := manager().MaintenanceHistory(ctx, 10)
	must(t, err)
	tasks := map[string]Finding{}
	for _, r := range reports {
		expect(t, r.State == "SUCCEEDED", "report %s %s: %v", r.Cadence, r.State, r.Error)
		for _, f := range r.Findings {
			tasks[f.Task] = f
		}
	}
	expectAbandonedVolume(t, reports, "orphaned-anonymous", orphan)
	for _, task := range []string{"capacity", "growth", "backup", "stale_artifacts", "savings", "recovery_integrity", "redundant_databases", "docker_volumes"} {
		_, ok := tasks[task]
		expect(t, ok, "missing %s finding: %v", task, tasks)
	}
	expect(t, tasks["backup"].Severity == SeverityCritical, "a database without verified backups must alert: %+v", tasks["backup"])
	_, err = pool.Exec(ctx, `UPDATE football.storage_maintenance_runs SET alerts=0 WHERE state='SUCCEEDED'`)
	expect(t, err != nil, "a final report was rewritten")

	// An interrupted report is retried after an hour; a second day measures growth
	// and attributes it to its sources.
	now = now.Add(24 * time.Hour)
	grown := orphan + 3_000_000_000
	volumes = []DockerVolume{{Name: "orphaned-anonymous", Anonymous: true, SizeBytes: &grown, Containers: []string{"restarted"}}}
	_, err = pool.Exec(ctx, `INSERT INTO football.storage_maintenance_runs(cadence,slot,policy_sha256,started_at) VALUES('DAILY',$1,$2,$3)`,
		maintenanceSlot(CadenceDaily, now), strings.Repeat("a", 64), now.Add(-2*time.Hour))
	must(t, err)
	reports, err = manager().RunMaintenance(ctx)
	must(t, err)
	expect(t, len(reports) == 1 && reports[0].Cadence == CadenceDaily, "interrupted daily report not retried: %+v", reports)
	expect(t, abandonedVolumes(reports) == nil, "a used volume is not abandoned: %+v", reports[0].Findings)
	expectGrowthSources(t, reports[0], "docker_volumes: +3000000000 bytes/day", "postgres: ", "files: ")
}

func expectAbandonedVolume(t *testing.T, reports []MaintenanceReport, name string, size int64) {
	t.Helper()
	f := abandonedVolumes(reports)
	expect(t, f != nil, "an unused anonymous volume must be reported as abandoned: %+v", reports)
	expect(t, f.Bytes != nil && *f.Bytes == size, "abandoned volume bytes: %+v", f)
	expect(t, len(f.Items) == 1 && strings.HasPrefix(f.Items[0], name+" (anonymous"), "abandoned volume items: %v", f.Items)
}

// expectGrowthSources requires a measured growth finding that names each source.
func expectGrowthSources(t *testing.T, r MaintenanceReport, sources ...string) {
	t.Helper()
	growth := findingOf(r, "growth")
	expect(t, growth != nil && growth.Bytes != nil, "daily report must measure growth: %+v", r.Findings)
	joined := strings.Join(growth.Items, "; ")
	for _, source := range sources {
		expect(t, strings.Contains(joined, source), "growth must be attributed to %q: %v", source, growth.Items)
	}
}

func findingOf(r MaintenanceReport, task string) *Finding {
	for i := range r.Findings {
		if r.Findings[i].Task == task {
			return &r.Findings[i]
		}
	}
	return nil
}

// abandonedVolumes returns the abandoned-volume warning of any report, if one exists.
func abandonedVolumes(reports []MaintenanceReport) *Finding {
	for _, r := range reports {
		for i, f := range r.Findings {
			if f.Task == "abandoned" && f.Severity == SeverityWarning && strings.Contains(f.Message, "Docker volumes") {
				return &r.Findings[i]
			}
		}
	}
	return nil
}
