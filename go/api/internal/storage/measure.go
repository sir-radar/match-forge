package storage

import (
	"context"
	"io/fs"
	"os"
	"sync"
	"time"
)

// Tree measurements are slow (a worktree with dependencies holds hundreds of
// thousands of entries), so an inventory read for an HTTP request never walks a
// tree itself. It takes a cached measurement or queues the tree for one detached
// background worker and reports the size as pending. A pending measurement is
// incomplete, so the resource classifies as REVIEW_REQUIRED and nothing becomes
// actionable until a later inventory has a complete measurement. Only sizes are
// cached: every eligibility signal (Git status, protections, process directories)
// is still observed per inventory.
//
// Callers that act on resources (revalidation before execution, the executors,
// scheduled jobs) keep the blocking measurement.

type treeMeasure struct {
	logical, allocated int64
	entries            int
	complete           bool
	// pending means no measurement is available yet; one is queued or running.
	pending bool
	errors  []string
	links   linkCount
	at      time.Time
}

const measureTTL = 15 * time.Minute

type measureJob struct {
	path       string
	maxEntries int
	budget     time.Duration
}

// measureCache keeps bounded tree measurements between inventories and runs the
// single background measurement worker. A refresh (InvalidateMeasurements) drops
// every entry; an action drops only the trees it touched
// (invalidateMeasurementsAt). Either discards a measurement of an affected tree
// that started before it.
type measureCache struct {
	mu      sync.Mutex
	entries map[string]treeMeasure
	// epoch counts invalidations; refreshed is the epoch of the last full
	// refresh and touched the epoch at which each path was last invalidated.
	epoch     uint64
	refreshed uint64
	touched   map[string]uint64
	queued    map[string]bool
	queue     []measureJob
	running   bool
	watchers  map[chan struct{}]struct{}
}

var measurements = measureCache{entries: map[string]treeMeasure{}, touched: map[string]uint64{}, queued: map[string]bool{}, watchers: map[chan struct{}]struct{}{}}

// WatchMeasurements wakes the returned channel whenever a queued measurement
// finishes or the cache is refreshed. Read PendingMeasurements after each wake.
func WatchMeasurements() (<-chan struct{}, func()) {
	wake := make(chan struct{}, 1)
	measurements.mu.Lock()
	measurements.watchers[wake] = struct{}{}
	measurements.mu.Unlock()
	return wake, func() {
		measurements.mu.Lock()
		delete(measurements.watchers, wake)
		measurements.mu.Unlock()
	}
}

// notify must be called with mu held. A watcher that has not read yet keeps its
// single pending wake.
func (c *measureCache) notify() {
	for wake := range c.watchers {
		select {
		case wake <- struct{}{}:
		default:
		}
	}
}

// walkTree measures one tree; tests replace it to simulate slow trees.
var walkTree = walkTreeFS

type measureModeKey struct{}

// DeferMeasurements marks work that must answer within a request deadline
// (inventory, preview, submission, comparison start, protections and
// dispositions): tree sizes come from the cache or are reported as pending.
// Execution always measures again, whatever context started it.
func DeferMeasurements(ctx context.Context) context.Context {
	return context.WithValue(ctx, measureModeKey{}, true)
}

// waitForMeasurements restores blocking measurement, for revalidation before an
// action even when the context descends from a request.
func waitForMeasurements(ctx context.Context) context.Context {
	return context.WithValue(ctx, measureModeKey{}, false)
}

func measurementsDeferred(ctx context.Context) bool {
	deferred, _ := ctx.Value(measureModeKey{}).(bool)
	return deferred
}

// InvalidateMeasurements forces the next listing to re-measure every tree.
func InvalidateMeasurements() {
	measurements.mu.Lock()
	measurements.entries = map[string]treeMeasure{}
	measurements.epoch++
	measurements.refreshed = measurements.epoch
	measurements.touched = map[string]uint64{}
	measurements.notify()
	measurements.mu.Unlock()
	touchInventory()
}

// invalidateMeasurementsAt drops the measurements an action on path makes
// stale: the tree itself, trees inside it and trees that contain it. Other
// trees keep their sizes, so a preview right after an action stays usable.
func invalidateMeasurementsAt(path string) {
	measurements.mu.Lock()
	defer measurements.mu.Unlock()
	measurements.epoch++
	measurements.touched[path] = measurements.epoch
	touchInventory()
	for cached := range measurements.entries {
		if overlaps(cached, path) {
			delete(measurements.entries, cached)
		}
	}
	measurements.notify()
}

// PendingMeasurements reports how many trees wait for a background measurement.
func PendingMeasurements() int {
	measurements.mu.Lock()
	defer measurements.mu.Unlock()
	return len(measurements.queued)
}

func (c *measureCache) cached(path string) (treeMeasure, uint64, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	m, ok := c.entries[path]
	return m, c.epoch, ok && time.Since(m.at) < measureTTL
}

// store keeps a measurement only if nothing invalidated its tree after it started.
func (c *measureCache) store(path string, started uint64, m treeMeasure) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.refreshed > started {
		return
	}
	for touched, epoch := range c.touched {
		if epoch > started && overlaps(touched, path) {
			return
		}
	}
	c.entries[path] = m
	touchInventory()
}

func measureTree(ctx context.Context, path string, maxEntries int, budget time.Duration) treeMeasure {
	cached, started, ok := measurements.cached(path)
	if ok {
		return cached
	}
	if measurementsDeferred(ctx) {
		measurements.enqueue(measureJob{path: path, maxEntries: maxEntries, budget: budget})
		return treeMeasure{pending: true, errors: []string{"measurement pending"}, at: time.Now()}
	}
	limited, cancel := context.WithTimeout(ctx, budget)
	defer cancel()
	m := walkTree(limited, path, maxEntries)
	// A measurement cut short by the caller, not by its own budget, says nothing
	// about the tree and must not hide it for the cache lifetime.
	if ctx.Err() == nil {
		measurements.store(path, started, m)
	}
	return m
}

func (c *measureCache) enqueue(job measureJob) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.queued[job.path] {
		return
	}
	c.queued[job.path] = true
	c.queue = append(c.queue, job)
	if !c.running {
		c.running = true
		go c.drain()
	}
}

// drain measures queued trees one at a time, detached from any request, so a
// cancelled or timed-out request neither stops nor duplicates the work.
func (c *measureCache) drain() {
	for {
		c.mu.Lock()
		if len(c.queue) == 0 {
			c.running = false
			c.mu.Unlock()
			return
		}
		job := c.queue[0]
		c.queue = c.queue[1:]
		started := c.epoch
		c.mu.Unlock()
		ctx, cancel := context.WithTimeout(context.Background(), job.budget)
		m := walkTree(ctx, job.path, job.maxEntries)
		cancel()
		c.store(job.path, started, m)
		c.mu.Lock()
		delete(c.queued, job.path)
		c.notify()
		c.mu.Unlock()
	}
}

func walkTreeFS(ctx context.Context, path string, maxEntries int) treeMeasure {
	p := Policy{MaxEntries: maxEntries}
	s := scanCount{Errors: []string{}, seen: map[[2]uint64]bool{}}
	m := treeMeasure{at: time.Now()}
	handle, err := os.OpenRoot(path)
	if err != nil {
		m.errors = []string{err.Error()}
		return m
	}
	defer handle.Close()
	s.links = &linkCount{root: handle, Examples: []string{}}
	err = fs.WalkDir(handle.FS(), ".", func(name string, entry fs.DirEntry, err error) error {
		return s.visit(ctx, p, entry, name, err)
	})
	if err != nil {
		s.recordError(err.Error())
	}
	m.logical, m.allocated, m.entries = s.Logical, s.Allocated, s.Entries
	m.complete = s.ErrorCount == 0
	m.errors = s.Errors
	m.links = *s.links
	m.links.root = nil
	return m
}

// linkSummary is the one description of counted links that every storage view shows.
func linkSummary(l linkCount) map[string]any {
	return map[string]any{"total": l.Total, "outside_tree": l.External, "broken": l.Broken, "examples": l.Examples}
}

// recordMeasure attaches a measurement to a resource. A pending or incomplete
// measurement always holds the resource at REVIEW_REQUIRED.
func recordMeasure(r *ManagedResource, m treeMeasure) {
	r.Complete = m.complete
	switch {
	case m.pending:
		r.Details["measurement_state"] = "PENDING"
		r.classify(ReviewRequired, "size measurement in progress; reload the inventory shortly")
		return
	case !m.complete:
		r.Details["measurement_state"] = "INCOMPLETE"
		r.classify(ReviewRequired, "measurement incomplete; size is a lower bound")
	default:
		r.Details["measurement_state"] = "COMPLETE"
	}
	if m.links.Total > 0 {
		// Links are counted as entries; their targets are neither measured nor removed.
		r.Details["symlinks"] = linkSummary(m.links)
	}
	logical, allocated := m.logical, m.allocated
	r.LogicalBytes, r.AllocatedBytes = &logical, &allocated
}
