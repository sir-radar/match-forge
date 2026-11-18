package storage

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"
)

// Regenerable ignored output that a worktree removal may discard. Anything else
// that Git ignores (for example `.local/logs` or other `.local` task evidence)
// needs owner review. The `.local` caches are the ones scripts/toolchain.sh
// points the toolchain at; lock files and content keys rebuild them exactly.
var regenerableIgnored = []string{
	"node_modules/", "web/node_modules/", ".venv/", "target/", ".next/", "web/.next/",
	".pytest_cache/", ".mypy_cache/", ".ruff_cache/", "__pycache__/", ".tools/", ".hypothesis/",
	".local/bin/", ".local/dist/", ".local/go-cache/", ".local/go-mod-cache/", ".local/uv-cache/",
	".local/golangci-lint-cache/", ".local/tool-build-cache/", ".local/tool-mod-cache/", ".local/venv/",
	".fallow/", "web/test-results/", "web/playwright-report/",
	"web/tsconfig.tsbuildinfo", "web/next-env.d.ts", ".coverage",
}

// primaryCopies are ignored files a worktree usually holds as a copy of the
// primary checkout's file. A byte-identical copy is not unique content.
var primaryCopies = []string{".env"}

// goModuleCache is the per-worktree Go module cache. Go makes it read-only, so
// it must be made writable before Git can remove the worktree.
const goModuleCache = ".local/go-mod-cache"

// makeModuleCacheWritable restores owner write permission on the worktree's own
// Go module cache directories. A link in its place is left alone.
func makeModuleCacheWritable(worktree string) error {
	cache := filepath.Join(worktree, goModuleCache)
	if info, err := os.Lstat(cache); err != nil || !info.IsDir() {
		return nil
	}
	return filepath.WalkDir(cache, func(path string, entry fs.DirEntry, err error) error {
		if err != nil || !entry.IsDir() {
			return err
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		return os.Chmod(path, info.Mode().Perm()|0o700)
	})
}

// maxPrimaryCopyBytes bounds the comparison of a primary copy.
const maxPrimaryCopyBytes = 1 << 20

// worktreeMeasureBudget bounds one worktree size measurement. The API runs as a
// background launchd process whose I/O is throttled, so a worktree with a full
// pnpm node_modules (about 90,000 entries) can take well over 30 seconds when
// several trees are measured at once.
const worktreeMeasureBudget = 3 * time.Minute

// containsRegenerable reports whether an ignored directory Git lists as one entry
// (for example `.local/`) holds known regenerable output, so its children must be
// judged one by one instead of the whole directory needing review.
func containsRegenerable(dir string) bool {
	if !strings.HasSuffix(dir, "/") {
		return false
	}
	return slices.ContainsFunc(regenerableIgnored, func(prefix string) bool {
		return prefix != dir && strings.HasPrefix(prefix, dir)
	})
}

// expandIgnored replaces an ignored directory that contains regenerable output
// with its direct children, recursively, without following links.
func expandIgnored(handle *os.Root, entry string) []string {
	if !containsRegenerable(entry) || !filepath.IsLocal(strings.TrimSuffix(entry, "/")) {
		return []string{entry}
	}
	dir, err := handle.Open(strings.TrimSuffix(entry, "/"))
	if err != nil {
		return []string{entry}
	}
	children, err := dir.ReadDir(-1)
	dir.Close()
	if err != nil {
		return []string{entry}
	}
	var result []string
	for _, child := range children {
		name := entry + child.Name()
		if child.IsDir() {
			result = append(result, expandIgnored(handle, name+"/")...)
		} else {
			result = append(result, name)
		}
	}
	return result
}

// copiedFromPrimary reports whether path in the worktree is a regular file with
// exactly the content of the same file in the primary checkout.
func copiedFromPrimary(handle *os.Root, primary, path string) bool {
	if primary == "" || !slices.Contains(primaryCopies, path) {
		return false
	}
	other, err := os.OpenRoot(primary)
	if err != nil {
		return false
	}
	defer other.Close()
	read := func(root *os.Root) ([]byte, bool) {
		info, err := root.Lstat(path)
		if err != nil || !info.Mode().IsRegular() || info.Size() > maxPrimaryCopyBytes {
			return nil, false
		}
		data, err := root.ReadFile(path)
		return data, err == nil
	}
	mine, ok := read(handle)
	theirs, ok2 := read(other)
	return ok && ok2 && bytes.Equal(mine, theirs)
}

func regenerable(path string) bool {
	for _, prefix := range regenerableIgnored {
		if path == prefix || strings.HasPrefix(path, prefix) || strings.Contains(path, "/__pycache__/") || strings.HasSuffix(path, "/__pycache__/") {
			return true
		}
	}
	return false
}

// regenerableLink accepts a symbolic link in place of a regenerable directory
// (for example `.tools` or `web/node_modules` linked to a shared copy). Git lists
// such a link without a trailing slash. Removing the worktree removes the link,
// never its target; a regular file or directory of that name still needs review.
func regenerableLink(worktree, path string) bool {
	if strings.HasSuffix(path, "/") || !filepath.IsLocal(path) || !regenerable(path+"/") {
		return false
	}
	handle, err := os.OpenRoot(worktree)
	if err != nil {
		return false
	}
	defer handle.Close()
	info, err := handle.Lstat(path)
	return err == nil && info.Mode()&os.ModeSymlink != 0
}

type worktreeEntry struct {
	path, head, branch string
	locked, prunable   bool
}

func parseWorktrees(output string) []worktreeEntry {
	var result []worktreeEntry
	var current *worktreeEntry
	for _, field := range strings.Split(output, "\n") {
		switch {
		case strings.HasPrefix(field, "worktree "):
			result = append(result, worktreeEntry{path: strings.TrimPrefix(field, "worktree ")})
			current = &result[len(result)-1]
		case current == nil:
		case strings.HasPrefix(field, "HEAD "):
			current.head = strings.TrimPrefix(field, "HEAD ")
		case strings.HasPrefix(field, "branch "):
			current.branch = strings.TrimPrefix(field, "branch ")
		case strings.HasPrefix(field, "locked"):
			current.locked = true
		case strings.HasPrefix(field, "prunable"):
			current.prunable = true
		}
	}
	return result
}

func listWorktreeEntries(ctx context.Context, repository string) ([]worktreeEntry, string, error) {
	output, err := gitRead(ctx, repository, "worktree", "list", "--porcelain")
	if err != nil {
		return nil, "", err
	}
	common, err := gitRead(ctx, repository, "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil {
		return nil, "", err
	}
	return parseWorktrees(output), strings.TrimSpace(common), nil
}

// AssessWorktree assesses the one worktree at path exactly as ListWorktrees
// would, without running Git checks for every other worktree. ok is false when
// Git no longer lists a worktree there.
func AssessWorktree(ctx context.Context, repository, path string, protections map[string][]string, cwds []string, maxEntries int, now time.Time) (ManagedResource, bool, error) {
	entries, common, err := listWorktreeEntries(ctx, repository)
	if err != nil {
		return ManagedResource{}, false, err
	}
	released := loadReleasedPulls(repository)
	for i, w := range entries {
		if w.path == path {
			r := assessWorktree(ctx, w, i == 0, entries[0].path, common, repository, protections, cwds, maxEntries, now, released)
			r.finish()
			return r, true, nil
		}
	}
	return ManagedResource{}, false, nil
}

// ListWorktrees assesses every Git worktree of the repository.
func ListWorktrees(ctx context.Context, repository string, protections map[string][]string, cwds []string, maxEntries int, now time.Time) ([]ManagedResource, error) {
	entries, common, err := listWorktreeEntries(ctx, repository)
	if err != nil {
		return nil, err
	}
	result := make([]ManagedResource, len(entries))
	released := loadReleasedPulls(repository)
	// Git checks are observed live for every worktree, a few at a time: one by
	// one they take several seconds with dozens of worktrees.
	slots := make(chan struct{}, worktreeChecks)
	var wg sync.WaitGroup
	for i, w := range entries {
		wg.Add(1)
		slots <- struct{}{}
		go func() {
			defer func() { <-slots; wg.Done() }()
			r := assessWorktree(ctx, w, i == 0, entries[0].path, common, repository, protections, cwds, maxEntries, now, released)
			r.finish()
			result[i] = r
		}()
	}
	wg.Wait()
	return result, nil
}

// worktreeChecks bounds concurrent Git processes during one worktree listing.
const worktreeChecks = 8

func assessWorktree(ctx context.Context, w worktreeEntry, primary bool, primaryPath, common, repository string, protections map[string][]string, cwds []string, maxEntries int, now time.Time, released releasedPulls) ManagedResource {
	r := ManagedResource{Backend: "git", Kind: "worktree", Name: filepath.Base(w.path), Location: w.path, ObservedAt: now,
		Purpose: "WORKTREE", Details: map[string]any{"head": w.head, "branch": strings.TrimPrefix(w.branch, "refs/heads/")}}
	gitDir := worktreeGitDir(ctx, w.path, primary, common)
	r.IdentityKey = "git:" + gitDir
	if gitDir == "" {
		r.IdentityKey = "git:unresolved:" + w.path
	}
	r.Identity = map[string]any{"git_dir": gitDir, "path": w.path, "head": w.head}
	if primary {
		r.Role = "PRIMARY_CHECKOUT"
		r.classify(Protected, "primary repository checkout")
		return r
	}
	protectWorktree(&r, w, repository, protections, cwds)
	if w.prunable || gitDir == "" {
		r.classify(ReviewRequired, "worktree directory is missing or unreadable")
		return r
	}
	status := worktreeStatus(ctx, &r)
	unique := worktreeIgnored(ctx, &r, primaryPath)
	m := measureTree(ctx, w.path, maxEntries, worktreeMeasureBudget)
	recordMeasure(&r, m)
	if !m.complete && !m.pending {
		r.Details["measurement_errors"] = m.errors
	}
	r.EvidenceSHA256 = Fingerprint(r.IdentityKey, w.head, status, unique)
	// A deployed pull request's worktree has nothing left to keep: its ignored
	// files (logs, scratch dumps, notes) and Compose containers go with it.
	if pull, ok := released.lookup(strings.TrimPrefix(w.branch, "refs/heads/"), w.head); ok {
		r.Details["released_pull"] = pull.Number
		r.classify(Eligible, fmt.Sprintf("pull request #%d is deployed; its ignored files and Docker containers are removed with it", pull.Number))
		return r
	}
	if len(unique) > 0 {
		r.review("ignored files that may be unique task evidence: "+strings.Join(firstN(unique, 5), ", "),
			"Preserve or archive the ignored files, or record that they are not required.")
		return r
	}
	r.classify(Eligible, "clean, pushed and holds only regenerable ignored output")
	return r
}

func worktreeGitDir(ctx context.Context, path string, primary bool, common string) string {
	if primary {
		return common
	}
	value, err := gitRead(ctx, path, "rev-parse", "--path-format=absolute", "--git-dir")
	if err != nil {
		return ""
	}
	return strings.TrimSpace(value)
}

func protectWorktree(r *ManagedResource, w worktreeEntry, repository string, protections map[string][]string, cwds []string) {
	for _, reason := range protections[r.IdentityKey] {
		r.Role = strings.SplitN(reason, ":", 2)[0]
		r.classify(Protected, reason)
	}
	if w.locked {
		r.classify(Protected, "worktree is locked by its owner")
	}
	if filepath.Clean(w.path) == filepath.Clean(repository) {
		r.classify(Protected, "the API runs from this worktree")
	}
	if inUse(w.path, cwds) {
		r.classify(Protected, "a running process has its working directory in this worktree")
	}
}

// worktreeStatus blocks uncommitted, untracked and unpushed work.
func worktreeStatus(ctx context.Context, r *ManagedResource) string {
	status, err := gitRead(ctx, r.Location, "status", "--porcelain", "--untracked-files=all")
	switch {
	case err != nil:
		r.classify(ReviewRequired, "cannot read worktree status")
	case strings.TrimSpace(status) != "":
		r.classify(ReviewRequired, "uncommitted or untracked changes")
		r.Details["status"] = firstLines(status, 10)
		r.Remediation = append(r.Remediation, "Commit, push or discard the changes in the worktree first.")
	}
	remote, err := gitRead(ctx, r.Location, "branch", "-r", "--contains", "HEAD")
	if err != nil || strings.TrimSpace(remote) == "" {
		r.classify(ReviewRequired, "HEAD is not contained in any remote branch")
		r.Remediation = append(r.Remediation, "Push the branch or merge it before removing the worktree.")
	}
	return status
}

// worktreeIgnored lists ignored entries that are not known regenerable output.
func worktreeIgnored(ctx context.Context, r *ManagedResource, primaryPath string) []string {
	ignored, err := gitRead(ctx, r.Location, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory")
	if err != nil {
		r.classify(ReviewRequired, "cannot list ignored files")
		return nil
	}
	handle, err := os.OpenRoot(r.Location)
	if err != nil {
		r.classify(ReviewRequired, "cannot open the worktree to inspect ignored files")
		return nil
	}
	defer handle.Close()
	var unique []string
	for _, line := range strings.Split(strings.TrimSpace(ignored), "\n") {
		if line == "" {
			continue
		}
		for _, entry := range expandIgnored(handle, line) {
			if !regenerable(entry) && !regenerableLink(r.Location, entry) && !copiedFromPrimary(handle, primaryPath, entry) {
				unique = append(unique, entry)
			}
		}
	}
	r.Details["ignored_unique"] = firstN(unique, 20)
	return unique
}

func firstLines(s string, n int) []string {
	return firstN(strings.Split(strings.TrimSpace(s), "\n"), n)
}

func firstN(values []string, n int) []string {
	if len(values) > n {
		return values[:n]
	}
	if values == nil {
		return []string{}
	}
	return values
}

func (worktreeExecutor) Quarantine(context.Context, ManagedResource, string) (Measurement, string, error) {
	return Measurement{}, "", errors.New("worktrees are removed with Git, not quarantined")
}

func (worktreeExecutor) Restore(context.Context, ManagedResource) (Measurement, error) {
	return Measurement{}, errors.New("worktrees are not quarantined")
}

// worktreeExecutor removes a worktree with Git itself (never --force), keeping
// the branch. Git refuses dirty or untracked worktrees independently.
type worktreeExecutor struct{ repository string }

func (x worktreeExecutor) Delete(ctx context.Context, r ManagedResource) (Measurement, error) {
	m := Measurement{Method: "git worktree remove without --force, then verified absence and host free space"}
	gitDir, _ := r.Identity["git_dir"].(string)
	value, err := gitRead(ctx, r.Location, "rev-parse", "--path-format=absolute", "--git-dir")
	if err != nil || strings.TrimSpace(value) != gitDir || gitDir == "" {
		return m, errors.New("worktree identity changed since approval")
	}
	invalidateMeasurementsAt(r.Location)
	before := measureTree(ctx, r.Location, 50_000_000, 10*time.Minute)
	m.BeforeBytes = before.allocated
	m.HostFreeBefore = freeBytes(filepath.Dir(r.Location))
	if err = removeReleasedContainers(ctx, x.repository, r, &m); err != nil {
		return m, err
	}
	if err = makeModuleCacheWritable(r.Location); err != nil {
		return m, errors.New("cannot make the Go module cache removable: " + err.Error())
	}
	command := exec.CommandContext(ctx, "git", "-C", x.repository, "worktree", "remove", r.Location)
	if output, err := command.CombinedOutput(); err != nil {
		return m, errors.New("git worktree remove refused: " + strings.TrimSpace(string(output)))
	}
	if _, err = os.Lstat(r.Location); !errors.Is(err, fs.ErrNotExist) {
		return m, errors.New("worktree directory still present")
	}
	m.VerifiedAbsent = true
	m.HostFreeAfter = freeBytes(filepath.Dir(r.Location))
	if before.complete {
		m.ReclaimedBytes = &before.allocated
	}
	return m, nil
}
