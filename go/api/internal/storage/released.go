package storage

import (
	"context"
	"crypto/sha256"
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
func removeReleasedContainers(ctx context.Context, repository string, r ManagedResource, m *Measurement) error {
	if _, ok := r.Details["released_pull"]; !ok {
		return nil
	}
	removed, err := removeWorktreeContainers(ctx, repository, r.Location)
	if removed != "" {
		m.Method += "; " + removed
	}
	return err
}

// removeWorktreeContainers removes only stopped containers and unused volumes
// whose Compose project belongs to this worktree.
func removeWorktreeContainers(ctx context.Context, repository, worktree string) (string, error) {
	if _, err := exec.LookPath("docker"); err != nil {
		return "", nil
	}
	physical, err := filepath.EvalSymlinks(worktree)
	if err != nil {
		return "", fmt.Errorf("cannot resolve worktree for Docker cleanup: %w", err)
	}
	project := WorktreeComposeProject(physical)
	if project == operatingProject(repository) {
		return "", errors.New("refusing cleanup of the operating Compose project")
	}
	ids, owned, err := worktreeContainers(ctx, physical, project)
	if err != nil || !owned {
		return "", err
	}
	if len(ids) > 0 {
		// Docker refuses to remove a running container, including one started
		// after discovery. Never stop a service to make cleanup succeed.
		if out, err := exec.CommandContext(ctx, "docker", append([]string{"rm", "--volumes"}, ids...)...).CombinedOutput(); err != nil {
			return "", fmt.Errorf("cannot remove Docker containers: %s", strings.TrimSpace(string(out)))
		}
	}
	volumes, err := removeProjectVolumes(ctx, project)
	if err != nil || len(ids)+volumes == 0 {
		return "", err
	}
	return fmt.Sprintf("removed %d Docker container(s) and %d volume(s) of Compose project %s", len(ids), volumes, project), nil
}

// WorktreeComposeProject matches the per-worktree name in PR #355's Compose
// wrapper. dir is the physical path so aliases cannot change ownership.
func WorktreeComposeProject(dir string) string {
	slug := []byte(strings.ToLower(filepath.Base(dir)))
	for i, c := range slug {
		if (c < 'a' || c > 'z') && (c < '0' || c > '9') {
			slug[i] = '-'
		}
	}
	sum := sha256.Sum256([]byte(dir))
	return fmt.Sprintf("mf-wt-%s-%x", slug[:min(len(slug), 24)], sum[:6])
}

// operatingProject is the Compose project name of the primary checkout: the
// top-level name in its compose.yaml, or Compose's default, the folder name.
func operatingProject(repository string) string {
	if repository == "" {
		return "football-forecasting"
	}
	data, err := os.ReadFile(filepath.Join(repository, "compose.yaml"))
	if err == nil {
		for _, line := range strings.Split(string(data), "\n") {
			if name, ok := strings.CutPrefix(line, "name:"); ok {
				name = strings.Trim(strings.TrimSpace(name), `"'`)
				if strings.HasPrefix(name, "${") {
					return "football-forecasting"
				}
				return name
			}
		}
	}
	return strings.ToLower(filepath.Base(repository))
}

// worktreeContainers proves the project is exclusive to the worktree and keeps
// the worktree itself when a running Compose service was started from it.
func worktreeContainers(ctx context.Context, worktree, project string) ([]string, bool, error) {
	output, err := exec.CommandContext(ctx, "docker", "ps", "--all", "--no-trunc", "--filter", "label="+composeLabel,
		"--format", `{{.ID}}	{{.Label "com.docker.compose.project"}}	{{.Label "`+composeLabel+`"}}	{{.State}}`).Output()
	if err != nil {
		return nil, false, fmt.Errorf("cannot list Docker containers: %w", err)
	}
	return ownedContainers(string(output), worktree, project)
}

func ownedContainers(output, worktree, project string) (ids []string, owned bool, err error) {
	owned = true
	for line := range strings.SplitSeq(strings.TrimSuffix(output, "\n"), "\n") {
		if line == "" {
			continue
		}
		fields := strings.Split(line, "\t")
		if len(fields) != 4 {
			return nil, false, errors.New("cannot verify Docker Compose container ownership")
		}
		inside := within(worktree, fields[2])
		if inside && fields[3] != "exited" && fields[3] != "created" {
			return nil, false, errors.New("a Docker Compose service started from the worktree is still active")
		}
		if fields[1] == project {
			owned = owned && inside
			ids = append(ids, fields[0])
		}
	}
	return ids, owned, nil
}

// removeProjectVolumes removes unused named volumes with the project's label
// and name prefix once no container of that project is left.
func removeProjectVolumes(ctx context.Context, project string) (int, error) {
	label := "label=com.docker.compose.project=" + project
	others, err := exec.CommandContext(ctx, "docker", "ps", "--all", "--quiet", "--filter", label).Output()
	if err != nil {
		return 0, fmt.Errorf("cannot verify that Compose project %s has no containers: %w", project, err)
	}
	if strings.TrimSpace(string(others)) != "" {
		return 0, nil
	}
	names, err := exec.CommandContext(ctx, "docker", "volume", "ls", "--quiet", "--filter", label).Output()
	if err != nil {
		return 0, fmt.Errorf("cannot list Docker volumes of %s: %w", project, err)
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
