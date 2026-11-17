package storage

import (
	"context"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

// slowTrees replaces the tree walk with one that blocks until released (or its
// context ends) and counts the walks.
type slowTrees struct {
	release chan struct{}
	started chan string
	walks   atomic.Int32
}

func useSlowTrees(t *testing.T) *slowTrees {
	t.Helper()
	waitMeasured(t)
	InvalidateMeasurements()
	s := &slowTrees{release: make(chan struct{}), started: make(chan string, 64)}
	previous := walkTree
	walkTree = func(ctx context.Context, path string, _ int) treeMeasure {
		s.walks.Add(1)
		s.started <- path
		select {
		case <-s.release:
			return treeMeasure{logical: 10, allocated: 4096, entries: 1, complete: true, errors: []string{}, at: time.Now()}
		case <-ctx.Done():
			return treeMeasure{errors: []string{ctx.Err().Error()}, at: time.Now()}
		}
	}
	t.Cleanup(func() {
		s.open()
		waitMeasured(t)
		walkTree = previous
		InvalidateMeasurements()
	})
	return s
}

func (s *slowTrees) open() {
	select {
	case <-s.release:
	default:
		close(s.release)
	}
}

func waitMeasured(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for PendingMeasurements() > 0 {
		if time.Now().After(deadline) {
			t.Fatal("background measurements did not finish")
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// cleanWorktree returns a repository with one clean, pushed worktree.
func cleanWorktree(t *testing.T) (repo, worktree string) {
	t.Helper()
	base, _ := filepath.EvalSymlinks(t.TempDir())
	remote, repo := filepath.Join(base, "remote.git"), filepath.Join(base, "repo")
	git(t, base, "init", "-q", "--bare", remote)
	git(t, base, "init", "-q", "-b", "main", repo)
	git(t, repo, "config", "user.email", "test@example.invalid")
	git(t, repo, "config", "user.name", "test")
	must(t, os.WriteFile(filepath.Join(repo, ".gitignore"), []byte("node_modules/\n"), 0o600))
	git(t, repo, "add", ".")
	git(t, repo, "commit", "-q", "-m", "init")
	git(t, repo, "remote", "add", "origin", remote)
	git(t, repo, "push", "-q", "origin", "main")
	git(t, repo, "fetch", "-q", "origin")
	worktree = filepath.Join(base, "clean")
	git(t, repo, "worktree", "add", "-q", "--detach", worktree, "main")
	return repo, worktree
}

func TestRequestInventoryDoesNotWaitForSlowTree(t *testing.T) {
	slow := useSlowTrees(t)
	repo, worktree := cleanWorktree(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	start := time.Now()
	resources, err := ListWorktrees(DeferMeasurements(ctx), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	expect(t, time.Since(start) < 4*time.Second, "request inventory waited for the tree walk: %v", time.Since(start))
	r := byName(resources, "clean")
	expect(t, r.Classification == ReviewRequired && !r.Allows(ActionDelete) && !r.Complete && r.AllocatedBytes == nil,
		"pending worktree must stay under review without a size: %+v", r)
	expect(t, r.Details["measurement_state"] == "PENDING", "pending state not reported: %+v", r.Details)
	expect(t, byName(resources, "repo").Classification == Protected, "primary checkout not protected")

	// The measurement runs in the background, once, and a later request uses it.
	<-slow.started
	_, err = ListWorktrees(DeferMeasurements(ctx), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	slow.open()
	waitMeasured(t)
	expect(t, slow.walks.Load() == 1, "tree measured %d times; want one background walk", slow.walks.Load())
	resources, err = ListWorktrees(DeferMeasurements(ctx), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	r = byName(resources, "clean")
	expect(t, r.Classification == Eligible && r.Complete && r.AllocatedBytes != nil && *r.AllocatedBytes == 4096,
		"measured clean worktree: %+v", r)

	// Only the size is cached: eligibility is observed again on every inventory.
	must(t, os.WriteFile(filepath.Join(worktree, "new.txt"), []byte("x"), 0o600))
	resources, err = ListWorktrees(DeferMeasurements(ctx), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	r = byName(resources, "clean")
	expect(t, r.Classification == ReviewRequired && !r.Allows(ActionDelete) && r.Complete,
		"cached size hid a new untracked file: %+v", r)
}

func TestCancelledRequestDoesNotStopOrPoisonMeasurement(t *testing.T) {
	slow := useSlowTrees(t)
	path := t.TempDir()

	// A request that gives up still leaves its measurement running, detached.
	ctx, cancel := context.WithCancel(context.Background())
	m := measureTree(DeferMeasurements(ctx), path, 10, time.Minute)
	expect(t, m.pending && !m.complete, "deferred measurement: %+v", m)
	<-slow.started
	cancel()
	slow.open()
	waitMeasured(t)
	cached, _, ok := measurements.cached(path)
	expect(t, ok && cached.complete, "measurement stopped with its request: %+v %v", cached, ok)

	// A blocking measurement cut short by its caller is not cached as incomplete.
	InvalidateMeasurements()
	blocked := useSlowTrees(t)
	ctx, cancel = context.WithCancel(context.Background())
	done := make(chan treeMeasure)
	go func() { done <- measureTree(ctx, path, 10, time.Minute) }()
	<-blocked.started
	cancel()
	m = <-done
	expect(t, !m.complete, "cancelled walk reported complete")
	_, _, ok = measurements.cached(path)
	expect(t, !ok, "cancelled walk was cached and would hide the tree for the cache lifetime")
}

func TestRefreshDiscardsMeasurementStartedBeforeIt(t *testing.T) {
	slow := useSlowTrees(t)
	path := t.TempDir()
	m := measureTree(DeferMeasurements(context.Background()), path, 10, time.Minute)
	expect(t, m.pending, "expected a pending measurement")
	<-slow.started
	InvalidateMeasurements()
	slow.open()
	waitMeasured(t)
	_, _, ok := measurements.cached(path)
	expect(t, !ok, "a measurement older than the refresh was kept")
	m = measureTree(DeferMeasurements(context.Background()), path, 10, time.Minute)
	expect(t, m.pending, "refresh did not queue a new measurement")
	waitMeasured(t)
	cached, _, ok := measurements.cached(path)
	expect(t, ok && cached.complete, "new measurement after refresh: %+v %v", cached, ok)
}

func TestRequestInventoryKeepsUnmeasuredFilesUnderReview(t *testing.T) {
	useSlowTrees(t)
	root, _ := filepath.EvalSymlinks(t.TempDir())
	must(t, os.MkdirAll(filepath.Join(root, "cache", "x"), 0o700))
	p := Policy{MaxEntries: 1000, ScanSeconds: 5, ManagedRoots: []ManagedRoot{{Path: root, Class: "disposable"}}}
	r := byName(ListFilesystem(DeferMeasurements(context.Background()), p, map[string][]string{}, nil, nil, time.Now()), "cache")
	expect(t, r.Classification == ReviewRequired && !r.Allows(ActionDelete) && !r.Allows(ActionQuarantine) && r.AllocatedBytes == nil,
		"unmeasured disposable directory became actionable: %+v", r)
}

func TestActionInvalidatesOnlyTheTreesItTouched(t *testing.T) {
	slow := useSlowTrees(t)
	slow.open()
	base := t.TempDir()
	removed, nested, other := filepath.Join(base, "removed"), filepath.Join(base, "removed", "inner"), filepath.Join(base, "other")
	for _, path := range []string{removed, nested, other, base} {
		measureTree(DeferMeasurements(context.Background()), path, 10, time.Minute)
	}
	waitMeasured(t)
	invalidateMeasurementsAt(removed)
	for path, want := range map[string]bool{removed: false, nested: false, base: false, other: true} {
		_, _, ok := measurements.cached(path)
		expect(t, ok == want, "%s cached=%v after an action on %s", path, ok, removed)
	}
}

func TestActionDiscardsAnInFlightMeasurementOfItsTree(t *testing.T) {
	slow := useSlowTrees(t)
	base := t.TempDir()
	target, other := filepath.Join(base, "target"), filepath.Join(base, "other")
	measureTree(DeferMeasurements(context.Background()), target, 10, time.Minute)
	<-slow.started
	invalidateMeasurementsAt(target)
	measureTree(DeferMeasurements(context.Background()), other, 10, time.Minute)
	slow.open()
	waitMeasured(t)
	_, _, ok := measurements.cached(target)
	expect(t, !ok, "a measurement started before the action was kept")
	_, _, ok = measurements.cached(other)
	expect(t, ok, "an unrelated measurement was discarded")
}
