package storage

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// OperatingComposeProject is reserved for the operating stack: the primary
// checkout and the release copies. scripts/compose-project.sh assigns it and
// refuses it to every linked worktree.
const OperatingComposeProject = "football-forecasting"

// WorktreeComposeProject is the Compose project scripts/compose-project.sh gives
// the linked worktree at the physical path dir: mf-wt-<folder>-<12 hex of the
// SHA-256 of the path>. tests/test_compose_isolation.py keeps the two in step.
func WorktreeComposeProject(dir string) string {
	slug := []byte(strings.ToLower(filepath.Base(dir)))
	for i, c := range slug {
		if (c < 'a' || c > 'z') && (c < '0' || c > '9') {
			slug[i] = '-'
		}
	}
	if len(slug) > 24 {
		slug = slug[:24]
	}
	sum := sha256.Sum256([]byte(dir))
	return "mf-wt-" + string(slug) + "-" + hex.EncodeToString(sum[:])[:12]
}

// composeCommand runs Docker Compose for the checkout the process works in,
// through its scripts/compose.sh, so the project name is the one that checkout
// owns. compose.yaml cannot be loaded without it.
func composeCommand(ctx context.Context, args ...string) (*exec.Cmd, error) {
	dir, err := os.Getwd()
	if err != nil {
		return nil, err
	}
	for {
		script := filepath.Join(dir, "scripts", "compose.sh")
		if info, err := os.Stat(script); err == nil && info.Mode().IsRegular() {
			return exec.CommandContext(ctx, script, args...), nil
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return nil, errors.New("scripts/compose.sh not found above the working directory")
		}
		dir = parent
	}
}
