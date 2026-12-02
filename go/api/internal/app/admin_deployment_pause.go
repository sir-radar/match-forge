package app

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

const deploymentPausePath = ".local/release-agent/deployment-paused.json"

type deploymentPause struct {
	Paused   bool   `json:"paused"`
	PausedAt string `json:"paused_at,omitempty"`
}

// An unexpected file or stat error leaves the control unavailable. The agent
// also refuses to start a cutover when it cannot establish that the hold is absent.
func readDeploymentPause(root string) *deploymentPause {
	info, err := os.Lstat(filepath.Join(root, deploymentPausePath))
	if errors.Is(err, os.ErrNotExist) {
		return &deploymentPause{}
	}
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 {
		return nil
	}
	return &deploymentPause{Paused: true, PausedAt: info.ModTime().UTC().Format(time.RFC3339Nano)}
}

func (application *App) setDeploymentPause(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	var form struct {
		Paused *bool `json:"paused"`
	}
	if !decodeStorage(response, request, &form) || form.Paused == nil {
		application.publicError(response, http.StatusBadRequest, "Supply the desired deployment pause state.")
		return
	}
	root := application.config.RepoRoot
	body, _, _ := readReleaseState(root)
	var state releaseState
	if json.Unmarshal(body, &state) != nil || state.Running == nil || !state.Agent.DeploymentPauseSupported {
		application.publicError(response, http.StatusConflict, "The release agent has not reported support for deployment pauses.")
		return
	}
	if err := writeDeploymentPause(root, *form.Paused); err != nil {
		application.publicError(response, http.StatusInternalServerError, "Could not update the deployment pause.")
		return
	}
	pause := readDeploymentPause(root)
	if pause == nil {
		application.publicError(response, http.StatusInternalServerError, "Could not read the deployment pause.")
		return
	}
	application.writeJSON(response, http.StatusOK, pause)
}

func writeDeploymentPause(root string, paused bool) error {
	path := filepath.Join(root, deploymentPausePath)
	if paused {
		if err := writeReleaseRequest(path, deploymentPause{Paused: true}); !errors.Is(err, os.ErrExist) {
			return err
		}
		return nil
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return syncReleaseRequestDirectory(path)
}

func (view *ReleaseView) overlayDeploymentPause(root string) {
	if view.Installed && view.Agent.DeploymentPauseSupported {
		view.DeploymentPause = readDeploymentPause(root)
	}
}
