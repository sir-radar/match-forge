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
// the entries and discards any measurement started before it.
type measureCache struct {
	mu         sync.Mutex
	entries    map[string]treeMeasure
	generation uint64
	queued     map[string]bool
	queue      []measureJob
	running    bool
}

var measurements = measureCache{entries: map[string]treeMeasure{}, queued: map[string]bool{}}

// walkTree measures one tree; tests replace it to simulate slow trees.
var walkTree = walkTreeFS

type measureModeKey struct{}

// withoutWaitingForMeasurements marks an inventory read that must answer within
// a request deadline: tree sizes come from the cache or are reported as pending.
func withoutWaitingForMeasurements(ctx context.Context) context.Context {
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
	measurements.generation++
	measurements.mu.Unlock()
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
	return m, c.generation, ok && time.Since(m.at) < measureTTL
}

// store keeps a measurement only if no refresh happened since it started.
func (c *measureCache) store(path string, generation uint64, m treeMeasure) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.generation == generation {
		c.entries[path] = m
	}
}

func measureTree(ctx context.Context, path string, maxEntries int, budget time.Duration) treeMeasure {
	cached, generation, ok := measurements.cached(path)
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
		measurements.store(path, generation, m)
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
		generation := c.generation
		c.mu.Unlock()
		ctx, cancel := context.WithTimeout(context.Background(), job.budget)
		m := walkTree(ctx, job.path, job.maxEntries)
		cancel()
		c.store(job.path, generation, m)
		c.mu.Lock()
		delete(c.queued, job.path)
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
	err = fs.WalkDir(handle.FS(), ".", func(name string, entry fs.DirEntry, err error) error {
		return s.visit(ctx, p, entry, name, err)
	})
	if err != nil {
		s.recordError(err.Error())
	}
	m.logical, m.allocated, m.entries = s.Logical, s.Allocated, s.Entries
	m.complete = s.ErrorCount == 0
	m.errors = s.Errors
	return m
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
	logical, allocated := m.logical, m.allocated
	r.LogicalBytes, r.AllocatedBytes = &logical, &allocated
}
