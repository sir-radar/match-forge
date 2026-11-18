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
	ObservedAt    time.Time           `json:"observed_at"`
	Deployed      bool                `json:"deployed"`
	Policy        *LifecyclePolicy    `json:"policy"`
	Resources     []LifecycleRecord   `json:"resources"`
	Events        []LifecycleEvent    `json:"events"`
	Unregistered  []UnregisteredTest  `json:"unregistered_test_databases"`
	Reclaimed     int64               `json:"reclaimed_bytes"`
	ReleasedPulls int                 `json:"released_pulls"`
	Protected     []ProtectedResource `json:"protected"`
	// LastRun is the latest scheduled check completed by this API process.
	LastRun *LifecycleRun `json:"last_run"`
	// Runs are the latest check reports and dry runs, newest first.
	Runs          []LifecyclePlan `json:"runs"`
	DryRunRunning bool            `json:"dry_run_running"`
}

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
		Runs: []LifecyclePlan{}, DryRunRunning: m.dryRunRunning(), LastRun: m.lastLifecycleRun()}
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
	s.ReleasedPulls = len(loadReleasedPulls(m.Repository))
	if s.Protected, err = m.lifecycleProtections(ctx); err != nil {
		return s, err
	}
	return s, m.lifecycleHistory(ctx, &s)
}

func (m *Manager) lifecycleProtections(ctx context.Context) ([]ProtectedResource, error) {
	registered, err := Protections(ctx, m.Pool)
	if err != nil {
		return nil, err
	}
	protected := []ProtectedResource{{Name: "Docker Compose project " + operatingProject(m.Repository),
		Reason: "Operating services and their volumes"}}
	for path, reason := range m.reservedPaths() {
		protected = append(protected, ProtectedResource{Name: path, Reason: reason})
	}
	for key, reasons := range registered {
		protected = append(protected, ProtectedResource{Name: key, Reason: strings.Join(reasons, "; ")})
	}
	slices.SortFunc(protected, func(a, b ProtectedResource) int { return strings.Compare(a.Name, b.Name) })
	return protected, nil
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
