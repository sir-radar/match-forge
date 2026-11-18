package storage

import (
	"context"
	"encoding/json"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

// LifecycleStatus is the Storage Management view of the five-hour policy.
type LifecycleStatus struct {
	ObservedAt   time.Time          `json:"observed_at"`
	Deployed     bool               `json:"deployed"`
	Policy       *LifecyclePolicy   `json:"policy"`
	Resources    []LifecycleRecord  `json:"resources"`
	Events       []LifecycleEvent   `json:"events"`
	Unregistered []UnregisteredTest `json:"unregistered_test_databases"`
	Reclaimed    int64              `json:"reclaimed_bytes"`
	// Runs are the latest check reports and dry runs, newest first.
	Runs          []LifecyclePlan `json:"runs"`
	DryRunRunning bool            `json:"dry_run_running"`
	// LastRun is the last check this API process completed.
	LastRun *LifecycleRun `json:"last_run"`
	// ReleasedPulls counts pull requests the release agent lists as deployed.
	ReleasedPulls int `json:"released_pulls"`
	// Protected lists what cleanup never removes, whatever a policy says.
	Protected []ProtectedResource `json:"protected"`
}

// ProtectedResource is one resource cleanup always keeps, and why.
type ProtectedResource struct {
	Name   string `json:"name"`
	Reason string `json:"reason"`
}

type LifecycleEvent struct {
	IdentityKey string          `json:"identity_key"`
	Event       string          `json:"event"`
	Detail      json.RawMessage `json:"detail"`
	RecordedAt  time.Time       `json:"recorded_at"`
}

// UnregisteredTest is a database carrying a test marker without a creation
// record. It is never deleted automatically; the owner must dispose of it.
type UnregisteredTest struct {
	Name  string `json:"name"`
	OID   int64  `json:"oid"`
	Bytes int64  `json:"bytes"`
}

func (m *Manager) LifecycleStatus(ctx context.Context) (LifecycleStatus, error) {
	s := LifecycleStatus{ObservedAt: m.now(), Resources: []LifecycleRecord{}, Events: []LifecycleEvent{}, Unregistered: []UnregisteredTest{},
		LastRun: m.LastLifecycleRun(), ReleasedPulls: len(loadReleasedPulls(m.Repository)), Protected: m.protectedResources(),
		Runs: []LifecyclePlan{}, DryRunRunning: m.dryRunRunning()}
	if m.Policy != nil {
		s.Policy = m.Policy.LifecycleCleanup
	}
	if err := m.Pool.QueryRow(ctx, `SELECT to_regclass('football.storage_lifecycle_resources') IS NOT NULL`).Scan(&s.Deployed); err != nil || !s.Deployed {
		return s, err
	}
	rows, err := m.Pool.Query(ctx, `SELECT `+lifecycleColumns+` FROM football.storage_lifecycle_resources
 WHERE state NOT IN ('DELETED','ABSENT') OR checked_at>$1 ORDER BY registered_at DESC LIMIT 200`, s.ObservedAt.Add(-14*24*time.Hour))
	if err != nil {
		return s, err
	}
	if s.Resources, err = pgx.CollectRows(rows, scanLifecycle); err != nil {
		return s, err
	}
	rows, err = m.Pool.Query(ctx, `SELECT identity_key,event,detail,recorded_at FROM football.storage_lifecycle_events
 ORDER BY recorded_at DESC, event_id DESC LIMIT 100`)
	if err != nil {
		return s, err
	}
	s.Events, err = pgx.CollectRows(rows, func(row pgx.CollectableRow) (LifecycleEvent, error) {
		var e LifecycleEvent
		return e, row.Scan(&e.IdentityKey, &e.Event, &e.Detail, &e.RecordedAt)
	})
	if err != nil {
		return s, err
	}
	if err = m.Pool.QueryRow(ctx, `SELECT coalesce(sum(reclaimed_bytes),0)::bigint FROM football.storage_lifecycle_resources
 WHERE state='DELETED'`).Scan(&s.Reclaimed); err != nil {
		return s, err
	}
	if err := m.lifecycleHistory(ctx, &s); err != nil {
		return s, err
	}
	registered, err := m.registeredProtections(ctx)
	s.Protected = append(s.Protected, registered...)
	return s, err
}

// lifecycleHistory adds the run reports and the unregistered test databases.
func (m *Manager) lifecycleHistory(ctx context.Context, s *LifecycleStatus) error {
	var err error
	if s.Runs, err = lifecycleRuns(ctx, m.Pool, lifecycleRunHistory); err != nil {
		return err
	}
	s.Unregistered, err = m.unregisteredTests(ctx)
	return err
}

func (m *Manager) dryRunRunning() bool {
	if m.dryRun.TryLock() {
		m.dryRun.Unlock()
		return false
	}
	return true
}

// lifecycleRunHistory is how many run reports Storage Management shows.
const lifecycleRunHistory = 20

// registeredProtections lists the storage_protections registry by identity.
func (m *Manager) registeredProtections(ctx context.Context) ([]ProtectedResource, error) {
	registered, err := Protections(ctx, m.Pool)
	result := make([]ProtectedResource, 0, len(registered))
	for key, reasons := range registered {
		result = append(result, ProtectedResource{Name: key, Reason: strings.Join(reasons, "; ")})
	}
	slices.SortFunc(result, func(a, b ProtectedResource) int { return strings.Compare(a.Name, b.Name) })
	return result, err
}

// protectedResources is what cleanup keeps regardless of the database registry:
// the operating Compose project and the paths the policy reserves.
func (m *Manager) protectedResources() []ProtectedResource {
	result := []ProtectedResource{{Name: "Docker Compose project " + OperatingComposeProject,
		Reason: "operating PostgreSQL, Redis and their volumes; reserved for the operating stack and never removed by cleanup"}}
	var paths []string
	reserved := m.reservedPaths()
	for p := range reserved {
		paths = append(paths, p)
	}
	slices.Sort(paths)
	for _, p := range paths {
		result = append(result, ProtectedResource{Name: p, Reason: reserved[p]})
	}
	return result
}

func (m *Manager) unregisteredTests(ctx context.Context) ([]UnregisteredTest, error) {
	databases, err := readDatabases(ctx, m.Pool)
	if err != nil {
		return nil, err
	}
	tracked, err := lifecycleRecords(ctx, m.Pool, `backend='postgres' AND state NOT IN ('DELETED','ABSENT')`)
	if err != nil {
		return nil, err
	}
	oids := map[int64]bool{}
	for _, r := range tracked {
		if oid, err := identityOID(r.Identity); err == nil {
			oids[oid] = true
		}
	}
	result := []UnregisteredTest{}
	for _, d := range databases {
		marked := strings.HasPrefix(d.comment, disposableMarkerPrefix) || strings.HasPrefix(d.comment, ownedMarkerPrefix)
		if marked && !oids[d.oid] {
			result = append(result, UnregisteredTest{Name: d.name, OID: d.oid, Bytes: d.size})
		}
	}
	return result, nil
}
