package app

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const operationResumeRequestDir = ".local/release-agent/operation-resume-requests"

var resumeReviewID = regexp.MustCompile("^[0-9a-f]{64}$")

type releaseOperationResumeReview struct {
	State                string                  `json:"state"`
	ServingSHA           string                  `json:"serving_sha"`
	ReviewID             string                  `json:"review_id,omitempty"`
	Changes              []operationResumeChange `json:"changes"`
	MissingMigrations    []int64                 `json:"missing_migrations"`
	UnexpectedMigrations []int64                 `json:"unexpected_migrations"`
}

type operationResumeChange struct {
	Path   string  `json:"path"`
	Before *string `json:"before"`
	After  *string `json:"after"`
}

type operationResumeApproval struct {
	OperationID string `json:"operation_id"`
	ReviewID    string `json:"review_id"`
	Reason      string `json:"reason"`
	ApprovedBy  string `json:"approved_by,omitempty"`
	ApprovedAt  string `json:"approved_at,omitempty"`
}

func validResumeApproval(form operationResumeApproval) bool {
	return releaseOperationID.MatchString(form.OperationID) && resumeReviewID.MatchString(form.ReviewID) &&
		strings.TrimSpace(form.Reason) != "" && len(form.Reason) <= 1000 &&
		form.ApprovedBy == "" && form.ApprovedAt == ""
}

func (application *App) approveReleaseOperationResume(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_locked", "Unlock owner actions to continue.", false, "")
		return
	}
	var form operationResumeApproval
	if !decodeStorage(response, request, &form) || !validResumeApproval(form) {
		application.publicError(response, http.StatusBadRequest, "Supply the operation, current resume review ID and a review reason.")
		return
	}
	root := application.config.RepoRoot
	body, _, _ := readReleaseState(root)
	var state releaseState
	if json.Unmarshal(body, &state) != nil || !pendingResumeReview(root, &state, form) {
		application.publicError(response, http.StatusConflict, "This review is no longer current. Refresh Releases and inspect the latest findings.")
		return
	}
	form.Reason = strings.TrimSpace(form.Reason)
	form.ApprovedBy = "admin-owner"
	form.ApprovedAt = time.Now().UTC().Format(time.RFC3339)
	if err := saveResumeApproval(root, form); errors.Is(err, os.ErrExist) {
		application.publicError(response, http.StatusConflict, "This review already has a different approval.")
	} else if err != nil {
		application.publicError(response, http.StatusInternalServerError, "Could not save the resume approval.")
	} else {
		application.writeJSON(response, http.StatusAccepted, map[string]string{"review_id": form.ReviewID})
	}
}

func pendingResumeReview(root string, state *releaseState, form operationResumeApproval) bool {
	if state.Running == nil || !state.Running.Verified {
		return false
	}
	if _, known := state.Operations[form.OperationID]; !known {
		return false
	}
	operation := liveOperation(root, state, form.OperationID)
	review := operation.ResumeReview
	return !operation.InvalidCheckpoint && ReleaseOpStatus(operation.Status) == ReleaseOpBlocked && review != nil &&
		review.State == "REVIEW_REQUIRED" && review.ReviewID == form.ReviewID &&
		review.ServingSHA == state.Running.SHA
}

func saveResumeApproval(root string, form operationResumeApproval) error {
	path := filepath.Join(root, operationResumeRequestDir, form.OperationID+"-"+form.ReviewID+".json")
	err := writeReleaseRequest(path, form)
	if errors.Is(err, os.ErrExist) {
		var existing operationResumeApproval
		if readOperationFile(path, &existing) && existing.OperationID == form.OperationID &&
			existing.ReviewID == form.ReviewID && existing.Reason == form.Reason &&
			(existing.ApprovedBy == "admin-owner" || existing.ApprovedBy == "operating-host-owner") {
			return nil
		}
	}
	return err
}
