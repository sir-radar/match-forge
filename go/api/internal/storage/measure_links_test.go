package storage

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestTreeMeasurementCountsLinksWithoutFollowingThem(t *testing.T) {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	outside, _ := filepath.EvalSymlinks(t.TempDir())
	write(t, filepath.Join(outside, "big.bin"), 1_000_000)
	write(t, filepath.Join(root, "node_modules", "pkg", "index.js"), 100)
	must(t, os.Symlink("pkg", filepath.Join(root, "node_modules", "inside")))
	must(t, os.Symlink(outside, filepath.Join(root, "node_modules", "outside")))
	must(t, os.Symlink("../../escape", filepath.Join(root, "node_modules", "relative-escape")))
	must(t, os.Symlink("missing", filepath.Join(root, "node_modules", "broken")))

	m := walkTreeFS(context.Background(), root, 1000)
	expect(t, m.complete, "links made the measurement incomplete: %+v", m)
	expect(t, m.allocated < 1_000_000 && m.logical < 1_000_000, "a link target was counted: %+v", m)
	expect(t, m.logical >= 100, "tree content missing: %+v", m)
	expect(t, m.links.Total == 4 && m.links.External == 2 && m.links.Broken == 2,
		"links total=%d external=%d broken=%d %v", m.links.Total, m.links.External, m.links.Broken, m.links.Examples)

	r := ManagedResource{Details: map[string]any{}}
	recordMeasure(&r, m)
	links, _ := r.Details["symlinks"].(map[string]any)
	expect(t, r.Complete && links["total"] == 4, "link summary not reported: %+v", r.Details)
}

func TestTreeMeasurementFailsClosedOnUnreadableAndOversizedTrees(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root reads every directory")
	}
	root := t.TempDir()
	write(t, filepath.Join(root, "locked", "secret"), 10)
	must(t, os.Chmod(filepath.Join(root, "locked"), 0))
	t.Cleanup(func() { _ = os.Chmod(filepath.Join(root, "locked"), 0o700) })
	m := walkTreeFS(context.Background(), root, 1000)
	r := ManagedResource{Details: map[string]any{}}
	recordMeasure(&r, m)
	expect(t, !m.complete && r.Classification == ReviewRequired && r.Details["measurement_state"] == "INCOMPLETE",
		"unreadable directory measured as complete: %+v %+v", m, r)

	large := t.TempDir()
	for i := range 50 {
		write(t, filepath.Join(large, "d", string(rune('a'+i%26))+string(rune('a'+i/26))), 1)
	}
	m = walkTreeFS(context.Background(), large, 20)
	expect(t, !m.complete, "entry limit did not mark the measurement incomplete: %+v", m)

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	m = walkTreeFS(ctx, large, 1000)
	expect(t, !m.complete, "cancelled walk reported complete: %+v", m)
}

func TestDeletionRemovesLinksNeverTheirTargets(t *testing.T) {
	outside, _ := filepath.EvalSymlinks(t.TempDir())
	write(t, filepath.Join(outside, "keep.txt"), 10)

	// A disposable managed-root child that links outside its root.
	p, root := managedPolicy(t, "disposable")
	write(t, filepath.Join(root, "build", "out.bin"), 100)
	must(t, os.Symlink(outside, filepath.Join(root, "build", "shared")))
	InvalidateMeasurements()
	r := byName(ListFilesystem(context.Background(), p, map[string][]string{}, nil, nil, time.Now()), "build")
	expect(t, r.Classification == Eligible && r.Complete, "disposable child with a link: %+v", r)
	m, err := fileExecutor{policy: p}.Delete(context.Background(), r)
	expect(t, err == nil && m.VerifiedAbsent, "delete: %+v %v", m, err)
	_, err = os.Stat(filepath.Join(outside, "keep.txt"))
	expect(t, err == nil, "file deletion followed a link out of its root: %v", err)

	// A clean worktree whose ignored dependency directory links outside it.
	InvalidateMeasurements()
	repo, worktree := cleanWorktree(t)
	must(t, os.MkdirAll(filepath.Join(worktree, "node_modules"), 0o700))
	must(t, os.Symlink(outside, filepath.Join(worktree, "node_modules", "shared")))
	resources, err := ListWorktrees(context.Background(), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	w := byName(resources, "clean")
	expect(t, w.Classification == Eligible && w.Complete, "worktree with a dependency link: %+v", w)
	_, err = worktreeExecutor{repository: repo}.Delete(context.Background(), w)
	must(t, err)
	_, err = os.Stat(filepath.Join(outside, "keep.txt"))
	expect(t, err == nil, "worktree removal followed a link: %v", err)
}

func TestConcurrentRequestsAndRefreshesKeepOneMeasurementPerTree(t *testing.T) {
	slow := useSlowTrees(t)
	paths := []string{t.TempDir(), t.TempDir(), t.TempDir()}
	var wg sync.WaitGroup
	results := make(chan treeMeasure, 40)
	for i := range 40 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			// Only the test goroutine may fail the test; workers report back.
			results <- measureTree(DeferMeasurements(context.Background()), paths[i%len(paths)], 10, time.Minute)
			if i%10 == 0 {
				InvalidateMeasurements()
			}
		}()
	}
	wg.Wait()
	close(results)
	for m := range results {
		expect(t, m.pending || m.complete, "unexpected measurement: %+v", m)
	}
	// Release the worker: no tree is queued twice, so walks stay within the
	// trees still queued plus the one in flight.
	slow.open()
	waitMeasured(t)
	expect(t, int(slow.walks.Load()) <= len(paths)+1, "%d walks for %d trees", slow.walks.Load(), len(paths))
	for _, path := range paths {
		m := measureTree(DeferMeasurements(context.Background()), path, 10, time.Minute)
		if m.pending {
			waitMeasured(t)
			m = measureTree(DeferMeasurements(context.Background()), path, 10, time.Minute)
		}
		expect(t, m.complete, "tree %s never measured: %+v", path, m)
	}
}

func TestWatchMeasurementsWakesOnProgress(t *testing.T) {
	slow := useSlowTrees(t)
	wake, stop := WatchMeasurements()
	defer stop()
	measureTree(DeferMeasurements(context.Background()), t.TempDir(), 10, time.Minute)
	<-slow.started
	expect(t, PendingMeasurements() == 1, "pending %d", PendingMeasurements())
	slow.open()
	select {
	case <-wake:
	case <-time.After(5 * time.Second):
		t.Fatal("watcher not woken when the measurement finished")
	}
	waitMeasured(t)
}

func TestLinkedDependencyDirectoriesAreRegenerableButRealFilesAreNot(t *testing.T) {
	InvalidateMeasurements()
	shared, _ := filepath.EvalSymlinks(t.TempDir())
	repo, worktree := cleanWorktree(t)
	must(t, os.WriteFile(filepath.Join(repo, ".gitignore"), []byte("node_modules\n.tools\n.local/\n"), 0o600))
	git(t, repo, "commit", "-q", "-am", "ignore tools")
	git(t, repo, "push", "-q", "origin", "main")
	git(t, worktree, "checkout", "-q", "--detach", "origin/main")
	must(t, os.Symlink(shared, filepath.Join(worktree, ".tools")))
	resources, err := ListWorktrees(context.Background(), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	r := byName(resources, "clean")
	expect(t, r.Classification == Eligible, "a linked toolchain directory blocked a clean worktree: %+v", r)

	// The same name as a regular file is not known regenerable output.
	must(t, os.Remove(filepath.Join(worktree, ".tools")))
	must(t, os.WriteFile(filepath.Join(worktree, ".tools"), []byte("notes"), 0o600))
	resources, err = ListWorktrees(context.Background(), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	r = byName(resources, "clean")
	expect(t, r.Classification == ReviewRequired && !r.Allows(ActionDelete), "a regular .tools file was treated as regenerable: %+v", r)

	// A link elsewhere (not a regenerable name) still needs review.
	must(t, os.Remove(filepath.Join(worktree, ".tools")))
	must(t, os.MkdirAll(filepath.Join(worktree, ".local"), 0o700))
	must(t, os.Symlink(shared, filepath.Join(worktree, ".local", "evidence")))
	resources, err = ListWorktrees(context.Background(), repo, map[string][]string{}, nil, 10_000, time.Now())
	must(t, err)
	r = byName(resources, "clean")
	expect(t, r.Classification == ReviewRequired, "an unknown ignored link was treated as regenerable: %+v", r)
}

func TestHeldBackResourceIsNotDescribedAsEligible(t *testing.T) {
	r := ManagedResource{Details: map[string]any{}}
	r.classify(ReviewRequired, "uncommitted or untracked changes")
	r.classify(Eligible, "clean, pushed and holds only regenerable ignored output")
	expect(t, r.Classification == ReviewRequired && len(r.Reasons) == 1, "contradictory reasons: %+v", r)
}

func TestReviewWorktreesShareManagementMeasurements(t *testing.T) {
	InvalidateMeasurements()
	t.Cleanup(InvalidateMeasurements)
	repo, _, paths := worktreeRepository(t)
	outside, _ := filepath.EvalSymlinks(t.TempDir())
	write(t, filepath.Join(outside, "big.bin"), 1_000_000)
	must(t, os.Symlink(outside, filepath.Join(paths["merged"], "shared")))

	reviewed, err := ScanWorktrees(context.Background(), repo, 1000)
	must(t, err)
	managed, err := ListWorktrees(context.Background(), repo, map[string][]string{}, nil, 1000, time.Now())
	must(t, err)
	sizes := map[string]int64{}
	for _, r := range managed {
		if r.AllocatedBytes != nil {
			sizes[r.Location] = *r.AllocatedBytes
		}
	}
	for _, r := range reviewed {
		expect(t, r.Protected && r.AllocatedBytes != nil && r.Complete, "review worktree unmeasured: %+v", r)
		expect(t, *r.AllocatedBytes < 1_000_000, "review followed a link: %+v", r)
		if size, ok := sizes[r.Location]; ok {
			expect(t, size == *r.AllocatedBytes, "review %d bytes, management %d bytes for %s", *r.AllocatedBytes, size, r.Location)
		}
		if r.Location == paths["merged"] {
			expect(t, strings.Contains(string(r.Details), `"symlinks"`), "link not reported: %s", r.Details)
		}
	}
}

func TestLocalToolchainCachesAndPrimaryEnvCopyAreRegenerable(t *testing.T) {
	InvalidateMeasurements()
	t.Cleanup(InvalidateMeasurements)
	repo, worktree := cleanWorktree(t)
	must(t, os.WriteFile(filepath.Join(repo, ".gitignore"), []byte(".local/\n.env\n"), 0o600))
	git(t, repo, "commit", "-q", "-am", "ignore local output")
	git(t, repo, "push", "-q", "origin", "main")
	git(t, worktree, "checkout", "-q", "--detach", "origin/main")
	for _, cache := range []string{"go-cache", "go-mod-cache", "uv-cache", "golangci-lint-cache", "venv", "logs", "tmp"} {
		write(t, filepath.Join(worktree, ".local", cache, "entry"), 64)
	}
	must(t, os.WriteFile(filepath.Join(repo, ".env"), []byte("KEY=value\n"), 0o600))
	must(t, os.WriteFile(filepath.Join(worktree, ".env"), []byte("KEY=value\n"), 0o600))
	assess := func() ManagedResource {
		InvalidateMeasurements()
		resources, err := ListWorktrees(context.Background(), repo, map[string][]string{}, nil, 10_000, time.Now())
		must(t, err)
		return byName(resources, "clean")
	}
	r := assess()
	expect(t, r.Classification == Eligible && r.Allows(ActionDelete), "toolchain caches or a copied .env blocked a clean worktree: %+v", r)

	// A .env that differs from the primary checkout may hold unique settings.
	must(t, os.WriteFile(filepath.Join(worktree, ".env"), []byte("KEY=other\n"), 0o600))
	r = assess()
	expect(t, r.Classification == ReviewRequired && strings.Contains(strings.Join(r.Reasons, " "), ".env"), "a changed .env was treated as a copy: %+v", r)

	// Other .local content, such as sync runs, remains task evidence that needs review.
	must(t, os.WriteFile(filepath.Join(worktree, ".env"), []byte("KEY=value\n"), 0o600))
	write(t, filepath.Join(worktree, ".local", "sync-runs", "run.json"), 64)
	r = assess()
	expect(t, r.Classification == ReviewRequired && strings.Contains(strings.Join(r.Reasons, " "), ".local/sync-runs/"), "sync runs were treated as regenerable: %+v", r)
}
