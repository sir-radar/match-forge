package app

import (
	"cmp"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"time"
)

const releaseRequestsPath = ".local/release-agent/requests"

var (
	releaseRetryToken = regexp.MustCompile("^[0-9a-f]{32}$")
	releaseRetrySHA   = regexp.MustCompile("^[0-9a-f]{40}$")
)

type releaseRetryRequest struct {
	ReleaseID   string `json:"release_id"`
	SHA         string `json:"sha"`
	RequestID   string `json:"request_id"`
	RequestedAt string `json:"requested_at,omitempty"`
}

func releaseRetryTarget(root string, form releaseRetryRequest) (bool, string) {
	const changed = "Retry eligibility changed. Refresh the release and try again."
	body, _, _ := readReleaseState(root)
	var state releaseState
	if json.Unmarshal(body, &state) != nil || state.Running == nil {
		return false, "The release agent has not published retry eligibility."
	}
	for _, record := range state.Releases {
		if record.SHA != form.SHA || record.ReleaseID != form.ReleaseID {
			continue
		}
		if record.Retry != nil && record.Retry.RequestID == form.RequestID {
			return true, ""
		}
		if action := record.RetryAction; action != nil {
			if action.Token == form.RequestID {
				return false, ""
			}
			return false, cmp.Or(action.Reason, changed)
		}
		return false, changed
	}
	return false, "The requested release is no longer in the release history."
}

// retryRelease queues an agent-issued retry token. The API grants no deploy
// permission. The agent revalidates the token and release under its cycle lock.
func (application *App) retryRelease(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	var form releaseRetryRequest
	if !decodeStorage(response, request, &form) || !releaseRetryToken.MatchString(form.RequestID) ||
		!releaseRetrySHA.MatchString(form.SHA) || form.ReleaseID == "" || form.RequestedAt != "" {
		application.publicError(response, http.StatusBadRequest, "Invalid release retry request.")
		return
	}
	root := application.config.RepoRoot
	accepted, reason := releaseRetryTarget(root, form)
	if reason != "" {
		application.publicError(response, http.StatusConflict, reason)
		return
	}
	if !accepted {
		form.RequestedAt = time.Now().UTC().Format(time.RFC3339)
		path := filepath.Join(root, releaseRequestsPath, "release-retry-"+form.RequestID+".json")
		if err := writeReleaseRequest(path, form); err != nil && !errors.Is(err, os.ErrExist) {
			application.publicError(response, http.StatusInternalServerError, "Could not queue the release retry.")
			return
		}
	}
	response.WriteHeader(http.StatusAccepted)
}
