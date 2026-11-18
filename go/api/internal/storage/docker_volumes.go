package storage

import (
	"bufio"
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"time"
)

// anonymousVolumeLabel is the label Docker sets on volumes created without a name.
const anonymousVolumeLabel = "com.docker.volume.anonymous"

// DockerVolume is one local Docker volume as the engine reports it. Size is the
// engine's rounded figure (three to four significant digits) or nil when the
// engine did not measure it.
type DockerVolume struct {
	Name       string   `json:"name"`
	Anonymous  bool     `json:"anonymous"`
	SizeBytes  *int64   `json:"size_bytes"`
	Containers []string `json:"containers"`
}

// DockerVolumeScan lists the Docker volumes of the current Docker context. It
// only reads; no volume is ever removed by Storage Management.
type DockerVolumeScan func(ctx context.Context) ([]DockerVolume, error)

// LocalDockerVolumes reads volume sizes from `docker system df -v` and the
// containers (running or stopped) that mount each volume from `docker ps -a`.
func LocalDockerVolumes(ctx context.Context) ([]DockerVolume, error) {
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	df, err := exec.CommandContext(ctx, "docker", "system", "df", "-v", "--format", "{{json .Volumes}}").Output()
	if err != nil {
		return nil, fmt.Errorf("docker system df: %w", err)
	}
	ps, err := exec.CommandContext(ctx, "docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}").Output()
	if err != nil {
		return nil, fmt.Errorf("docker ps: %w", err)
	}
	return parseDockerVolumes(df, ps)
}

func (m *Manager) dockerVolumes() DockerVolumeScan {
	if m.DockerVolumes != nil {
		return m.DockerVolumes
	}
	return LocalDockerVolumes
}

// parseDockerVolumes joins the volume listing with the containers' mounts and
// orders volumes by size, largest first.
func parseDockerVolumes(df, ps []byte) ([]DockerVolume, error) {
	var listed []struct{ Name, Labels, Size string }
	if err := json.Unmarshal(bytes.TrimSpace(df), &listed); err != nil {
		return nil, fmt.Errorf("docker volume listing: %w", err)
	}
	users := map[string][]string{}
	lines := bufio.NewScanner(bytes.NewReader(ps))
	lines.Buffer(make([]byte, 0, 64*1024), 4<<20)
	for lines.Scan() {
		if len(bytes.TrimSpace(lines.Bytes())) == 0 {
			continue
		}
		var c struct{ Names, Mounts string }
		if err := json.Unmarshal(lines.Bytes(), &c); err != nil {
			return nil, fmt.Errorf("docker container listing: %w", err)
		}
		for _, mount := range strings.Split(c.Mounts, ",") {
			if mount != "" {
				users[mount] = append(users[mount], c.Names)
			}
		}
	}
	if err := lines.Err(); err != nil {
		return nil, err
	}
	volumes := make([]DockerVolume, 0, len(listed))
	for _, v := range listed {
		containers := users[v.Name]
		slices.Sort(containers)
		volumes = append(volumes, DockerVolume{Name: v.Name, Anonymous: hasLabel(v.Labels, anonymousVolumeLabel),
			SizeBytes: parseDockerSize(v.Size), Containers: nonNil(containers)})
	}
	slices.SortStableFunc(volumes, func(a, b DockerVolume) int { return cmp.Compare(valueOr(b.SizeBytes), valueOr(a.SizeBytes)) })
	return volumes, nil
}

// hasLabel reports whether the CLI's comma-separated key=value list has key.
func hasLabel(labels, key string) bool {
	for _, label := range strings.Split(labels, ",") {
		if name, _, _ := strings.Cut(label, "="); name == key {
			return true
		}
	}
	return false
}

// parseDockerSize reads the CLI's decimal sizes ("191B", "82.46MB", "13.18GB").
func parseDockerSize(value string) *int64 {
	units := []struct {
		suffix string
		factor float64
	}{{"PB", 1e15}, {"TB", 1e12}, {"GB", 1e9}, {"MB", 1e6}, {"kB", 1e3}, {"KB", 1e3}, {"B", 1}}
	for _, u := range units {
		number, ok := strings.CutSuffix(value, u.suffix)
		if !ok {
			continue
		}
		parsed, err := strconv.ParseFloat(number, 64)
		if err != nil || parsed < 0 {
			return nil
		}
		size := int64(parsed * u.factor)
		return &size
	}
	return nil
}

// unusedAnonymous returns the anonymous volumes no container mounts.
func unusedAnonymous(volumes []DockerVolume) []DockerVolume {
	var unused []DockerVolume
	for _, v := range volumes {
		if v.Anonymous && len(v.Containers) == 0 {
			unused = append(unused, v)
		}
	}
	return unused
}

func dockerVolumeBytes(volumes []DockerVolume) int64 {
	var total int64
	for _, v := range volumes {
		total += valueOr(v.SizeBytes)
	}
	return total
}

func describeVolume(v DockerVolume) string {
	kind, use := "named", "unused"
	if v.Anonymous {
		kind = "anonymous"
	}
	if len(v.Containers) > 0 {
		use = "used by " + strings.Join(v.Containers, ", ")
	}
	size := "size unknown"
	if v.SizeBytes != nil {
		size = fmt.Sprintf("%d bytes", *v.SizeBytes)
	}
	return fmt.Sprintf("%s (%s, %s, %s)", v.Name, kind, size, use)
}
