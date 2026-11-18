package storage

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"time"
)

// Storage Management shows one shared observation instead of observing every
// database, worktree and process again for each page load. Each observation runs
// dozens of Git commands, an lsof scan and a PostgreSQL size query; under load it
// took longer than the request deadline, so the page failed with 504 while the
// next load started all of it again.
//
// The snapshot is for display only. Previews, submissions, execution and the
// lifecycle policy never use it: they observe again and revalidate every
// resource, so a stale display can never authorize an action.
const (
	displayInventoryTTL    = 15 * time.Second
	displayInventoryBudget = 3 * time.Minute
)

// ErrInventoryPending reports that the shared observation is still running after
// the caller's deadline; a later request returns its result.
var ErrInventoryPending = errors.New("the storage inventory is still being observed; reload shortly")

// inventoryEpoch advances whenever something an inventory reports may have
// changed: an action, a measurement, a comparison, a disposition or a
// lifecycle decision. A snapshot from an earlier epoch is never shown.
var inventoryEpoch atomic.Uint64

func touchInventory() { inventoryEpoch.Add(1) }

type inventoryRun struct {
	done    chan struct{}
	epoch   uint64
	started time.Time
	inv     Inventory
	err     error
}

type displayInventory struct {
	mu      sync.Mutex
	current *inventoryRun
	pending *inventoryRun
	// observe replaces the inventory in tests.
	observe func(context.Context) (Inventory, error)
}

// DisplayInventory returns the shared Storage Management observation: the last
// one if it is recent and nothing changed since it started, otherwise the result
// of one detached observation that concurrent callers share. Trees that were not
// measured yet are reported as pending, exactly as InventoryForRequest does.
func (m *Manager) DisplayInventory(ctx context.Context) (Inventory, error) {
	d := &m.display
	d.mu.Lock()
	epoch := inventoryEpoch.Load()
	if c := d.current; c != nil && c.epoch == epoch && time.Since(c.started) < displayInventoryTTL {
		d.mu.Unlock()
		return c.inv, nil
	}
	run := d.pending
	if run == nil || run.epoch != epoch {
		run = &inventoryRun{done: make(chan struct{}), epoch: epoch, started: time.Now()}
		d.pending = run
		go m.observeDisplay(run)
	}
	d.mu.Unlock()
	select {
	case <-run.done:
		return run.inv, run.err
	case <-ctx.Done():
		return Inventory{}, ErrInventoryPending
	}
}

func (m *Manager) observeDisplay(run *inventoryRun) {
	ctx, cancel := context.WithTimeout(DeferMeasurements(context.Background()), displayInventoryBudget)
	defer cancel()
	observe := m.display.observe
	if observe == nil {
		observe = m.Inventory
	}
	run.inv, run.err = observe(ctx)
	d := &m.display
	d.mu.Lock()
	if d.pending == run {
		d.pending = nil
	}
	if run.err == nil && (d.current == nil || d.current.started.Before(run.started)) {
		d.current = run
	}
	d.mu.Unlock()
	close(run.done)
}
