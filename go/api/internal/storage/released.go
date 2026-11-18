package storage

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// releasedPullsPath is written by the release agent (scripts/release_agent.py)
// once the merge of each listed pull request runs in a verified release.
const releasedPullsPath = ".local/release-agent/released-pulls.json"

// releasedPullsLimit bounds the file the API reads.
const releasedPullsLimit = 4 << 20

// releasedDumpRoot holds a task's temporary dumps in the primary checkout. A
// directory there named pr-<number> or pr-<number>-<purpose>, or exactly the
// task branch with "/" replaced by "-", belongs to that pull request.
const releasedDumpRoot = ".local/tmp"

var releasedDumpName = regexp.MustCompile(`^pr-([0-9]+)(-.+)?$`)

// ReleasedPull is one pull request whose merge runs in a verified release.
type ReleasedPull struct {
	Number    int    `json:"number"`
	URL       string `json:"url"`
	HeadRef   string `json:"head_ref"`
	HeadSHA   string `json:"head_sha"`
	MergeSHA  string `json:"merge_sha"`
	ReleaseID string `json:"release_id"`
}

// releasedPulls maps a branch and its exact final commit to the deployed pull
// request. A missing or unreadable file yields none, so nothing is released.
type releasedPulls map[string]ReleasedPull

func releasedKey(branch, head string) string { return branch + "@" + head }

func loadReleasedPulls(repository string) releasedPulls {
	result := releasedPulls{}
	if repository == "" {
		return result
	}
	file, err := os.Open(filepath.Join(repository, releasedPullsPath))
	if err != nil {
		return result
	}
	defer file.Close()
	var pulls []ReleasedPull
	if json.NewDecoder(io.LimitReader(file, releasedPullsLimit)).Decode(&pulls) != nil {
		return result
	}
	for _, p := range pulls {
		if p.Number > 0 && p.HeadRef != "" && len(p.HeadSHA) == 40 {
			result[releasedKey(p.HeadRef, p.HeadSHA)] = p
		}
	}
	return result
}

// lookup returns the deployed pull request for a worktree's branch at HEAD.
func (r releasedPulls) lookup(branch, head string) (ReleasedPull, bool) {
	if branch == "" || head == "" {
		return ReleasedPull{}, false
	}
	p, ok := r[releasedKey(branch, head)]
	return p, ok
}

// dumpOwner returns the deployed pull request a dump directory name belongs to.
func (r releasedPulls) dumpOwner(name string) (ReleasedPull, bool) {
	match := releasedDumpName.FindStringSubmatch(name)
	for _, p := range r {
		if match != nil && strconv.Itoa(p.Number) == match[1] || name == strings.ReplaceAll(p.HeadRef, "/", "-") {
			return p, true
		}
	}
	return ReleasedPull{}, false
}

func (r releasedPulls) number(n int) bool {
	for _, p := range r {
		if p.Number == n {
			return true
		}
	}
	return false
}

// discoverReleasedDumps registers each directory in the primary checkout's
// .local/tmp that belongs to a deployed pull request, as a temporary path.
func (m *Manager) discoverReleasedDumps(ctx context.Context, released releasedPulls, now time.Time) error {
	root := filepath.Join(m.Repository, releasedDumpRoot)
	entries, err := os.ReadDir(root)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	for _, entry := range entries {
		pull, ok := released.dumpOwner(entry.Name())
		if !ok || !entry.IsDir() || strings.Contains(entry.Name(), stagingMarker) {
			continue
		}
		path := filepath.Join(root, entry.Name())
		ref := map[string]any{"kind": "TEMPORARY", "consumers": []string{}, "pull_request": pull.Number}
		if err = m.registerPath(ctx, path, ref, now); err != nil {
			return err
		}
	}
	return nil
}

// releasedDumpOf reports whether a tracked temporary path was registered for a
// pull request that is still listed as deployed.
func releasedDumpOf(rec LifecycleRecord, released releasedPulls) bool {
	n, ok := rec.OwnerRef["pull_request"].(float64)
	return ok && rec.Class == ClassDisposablePath && released.number(int(n))
}

// composeLabel is the label Docker Compose sets to the directory a project was
// started from; it links containers to the worktree that created them.
const composeLabel = "com.docker.compose.project.working_dir"

// removeReleasedContainers removes a deployed pull request's Compose containers
// before its worktree and records what went in the measurement method.
func removeReleasedContainers(ctx context.Context, r ManagedResource, m *Measurement) error {
	if _, ok := r.Details["released_pull"]; !ok {
		return nil
	}
	removed, err := removeWorktreeContainers(ctx, r.Location)
	if removed != "" {
		m.Method += "; " + removed
	}
	return err
}

// removeWorktreeContainers removes the Compose project a linked worktree owns,
// with its volumes. Ownership is positive or nothing is removed: the project
// must carry the name scripts/compose-project.sh derives from this worktree's
// physical path, never the reserved operating name, and every one of its
// containers must have been started from inside the worktree. A project that
// fails any check is kept. It returns what it removed. A host without the
// Docker CLI has no containers; a Docker engine that does not answer is an
// error, so the worktree waits for a later run instead of leaving them behind.
func removeWorktreeContainers(ctx context.Context, worktree string) (string, error) {
	if _, err := exec.LookPath("docker"); err != nil {
		return "", nil
	}
	project, ids, err := worktreeContainers(ctx, worktree)
	if err != nil || project == "" {
		return "", err
	}
	if len(ids) > 0 {
		if out, err := exec.CommandContext(ctx, "docker", append([]string{"rm", "--force", "--volumes"}, ids...)...).CombinedOutput(); err != nil {
			return "", fmt.Errorf("cannot remove Docker containers: %s", strings.TrimSpace(string(out)))
		}
	}
	volumes, err := removeProjectVolumes(ctx, project)
	if err != nil || len(ids)+volumes == 0 {
		return "", err
	}
	return fmt.Sprintf("removed %d Docker container(s) and %d volume(s) of Compose project %s", len(ids), volumes, project), nil
}

// ownedComposeProject is the Compose project the worktree owns and the physical
// path scripts/compose.sh records as its working directory, or "" when the path
// cannot be resolved or would map to the operating project.
func ownedComposeProject(worktree string) (string, string) {
	physical, err := filepath.EvalSymlinks(worktree)
	if err != nil {
		return "", ""
	}
	if project := WorktreeComposeProject(physical); project != OperatingComposeProject {
		return project, physical
	}
	return "", ""
}

// worktreeContainers returns the worktree's own project and its containers, or
// no project (keep everything) when ownership is not proven.
func worktreeContainers(ctx context.Context, worktree string) (string, []string, error) {
	project, physical := ownedComposeProject(worktree)
	if project == "" {
		return "", nil, nil
	}
	output, err := exec.CommandContext(ctx, "docker", "ps", "--all", "--no-trunc",
		"--filter", "label=com.docker.compose.project="+project,
		"--format", `{{.ID}}	{{.Label "com.docker.compose.project"}}	{{.Label "`+composeLabel+`"}}`).Output()
	if err != nil {
		return "", nil, fmt.Errorf("cannot list Docker containers: %v", err)
	}
	project, ids := ownedContainers(string(output), project, physical)
	return project, ids, nil
}

// ownedContainers parses `docker ps` lines (ID, project, working directory). A
// single container of another project or started outside the worktree makes
// the whole project shared, so nothing is returned.
func ownedContainers(output, project, worktree string) (string, []string) {
	var ids []string
	for _, line := range strings.Split(strings.TrimSpace(output), "\n") {
		if line == "" {
			continue
		}
		fields := strings.Split(line, "\t")
		if len(fields) != 3 || fields[1] != project || project == OperatingComposeProject ||
			fields[2] != worktree && !within(worktree, fields[2]) {
			return "", nil
		}
		ids = append(ids, fields[0])
	}
	return project, ids
}

// removeProjectVolumes removes a worktree project's named volumes once none of
// its containers is left. Any other project, the operating one above all, is
// refused outright.
func removeProjectVolumes(ctx context.Context, project string) (int, error) {
	if project == OperatingComposeProject || !strings.HasPrefix(project, "mf-wt-") {
		return 0, fmt.Errorf("refusing to remove volumes of Compose project %s", project)
	}
	label := "label=com.docker.compose.project=" + project
	others, err := exec.CommandContext(ctx, "docker", "ps", "--all", "--quiet", "--filter", label).Output()
	if err != nil {
		return 0, fmt.Errorf("cannot list Docker containers of %s: %v", project, err)
	}
	if strings.TrimSpace(string(others)) != "" {
		return 0, nil
	}
	names, err := exec.CommandContext(ctx, "docker", "volume", "ls", "--quiet", "--filter", label).Output()
	if err != nil {
		return 0, fmt.Errorf("cannot list Docker volumes of %s: %v", project, err)
	}
	var list []string
	for _, name := range strings.Fields(string(names)) {
		if strings.HasPrefix(name, project+"_") {
			list = append(list, name)
		}
	}
	if len(list) == 0 {
		return 0, nil
	}
	if out, err := exec.CommandContext(ctx, "docker", append([]string{"volume", "rm"}, list...)...).CombinedOutput(); err != nil {
		return 0, fmt.Errorf("cannot remove Docker volumes of %s: %s", project, strings.TrimSpace(string(out)))
	}
	return len(list), nil
}
