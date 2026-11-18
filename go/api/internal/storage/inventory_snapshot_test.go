package storage

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// fakeObserver counts observations and can hold them until released.
type fakeObserver struct {
	calls   atomic.Int32
	release chan struct{}
}

func (f *fakeObserver) observe(ctx context.Context) (Inventory, error) {
	n := f.calls.Add(1)
	if !measurementsDeferred(ctx) {
		return Inventory{}, errors.New("display observations must defer tree measurements")
	}
	if f.release != nil {
		<-f.release
	}
	return Inventory{Warnings: []string{string(rune('0' + n))}}, nil
}

func snapshotManager(f *fakeObserver) *Manager {
	m := &Manager{}
	m.display.observe = f.observe
	return m
}

func TestDisplayInventorySharesConcurrentObservations(t *testing.T) {
	f := &fakeObserver{release: make(chan struct{})}
	m := snapshotManager(f)
	var wg sync.WaitGroup
	results := make([]Inventory, 8)
	for i := range results {
		wg.Add(1)
		go func() {
			defer wg.Done()
			var err error
			results[i], err = m.DisplayInventory(context.Background())
			must(t, err)
		}()
	}
	for m.display.pendingRun() == nil {
		time.Sleep(time.Millisecond)
	}
	close(f.release)
	wg.Wait()
	expect(t, f.calls.Load() == 1, "concurrent loads observed %d times", f.calls.Load())
	for _, r := range results {
		expect(t, r.Warnings[0] == "1", "every caller gets the shared observation")
	}
	again, err := m.DisplayInventory(context.Background())
	must(t, err)
	expect(t, f.calls.Load() == 1 && again.Warnings[0] == "1", "a recent snapshot is reused")
}

func TestDisplayInventoryChangeForcesNewObservation(t *testing.T) {
	f := &fakeObserver{}
	m := snapshotManager(f)
	_, err := m.DisplayInventory(context.Background())
	must(t, err)
	// Any action, measurement or decision advances the epoch.
	invalidateMeasurementsAt("/nowhere/" + testID())
	inv, err := m.DisplayInventory(context.Background())
	must(t, err)
	expect(t, f.calls.Load() == 2 && inv.Warnings[0] == "2", "a change must not show the earlier snapshot")
}

func TestDisplayInventoryExpires(t *testing.T) {
	f := &fakeObserver{}
	m := snapshotManager(f)
	_, err := m.DisplayInventory(context.Background())
	must(t, err)
	m.display.mu.Lock()
	m.display.current.started = time.Now().Add(-displayInventoryTTL - time.Second)
	m.display.mu.Unlock()
	_, err = m.DisplayInventory(context.Background())
	must(t, err)
	expect(t, f.calls.Load() == 2, "an expired snapshot was reused")
}

func TestDisplayInventoryOutlivesTheRequestDeadline(t *testing.T) {
	f := &fakeObserver{release: make(chan struct{})}
	m := snapshotManager(f)
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	_, err := m.DisplayInventory(ctx)
	expect(t, errors.Is(err, ErrInventoryPending), "a slow observation must answer pending, got %v", err)
	close(f.release)
	inv, err := m.DisplayInventory(context.Background())
	must(t, err)
	expect(t, f.calls.Load() == 1 && inv.Warnings[0] == "1", "the detached observation was not reused: %d", f.calls.Load())
}

func (d *displayInventory) pendingRun() *inventoryRun {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.pending
}
