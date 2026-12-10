package app

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const releaseExemptionDir = ".local/release-agent/undeclared-exemptions"

type releaseExemptionRequest struct {
	ReleaseID   string `json:"release_id"`
	SHA         string `json:"sha"`
	MergeSHA    string `json:"merge_sha"`
	PullRequest int    `json:"pull_request"`
	Code        string `json:"code"`
	Token       string `json:"token"`
	Reason      string `json:"reason"`
	ExemptedBy  string `json:"exempted_by,omitempty"`
	ExemptedAt  string `json:"exempted_at,omitempty"`
}

type releaseExemptionRecord struct {
	SHA         string `json:"sha"`
	PullRequest int    `json:"pull_request"`
	Code        string `json:"code"`
	Reason      string `json:"reason"`
	ReleaseID   string `json:"release_id"`
	Token       string `json:"token"`
	ExemptedBy  string `json:"exempted_by"`
	ExemptedAt  string `json:"exempted_at"`
}

func validExemptionCode(code string) bool {
	return code == "MISSING_OPERATION_DECLARATION" || code == "INVALID_OPERATION_DECLARATION"
}

func validReleaseExemptionRequest(form releaseExemptionRequest) bool {
	reason := strings.TrimSpace(form.Reason)
	return form.ReleaseID != "" &&
		releaseRetrySHA.MatchString(form.SHA) &&
		releaseRetrySHA.MatchString(form.MergeSHA) &&
		form.PullRequest > 0 &&
		validExemptionCode(form.Code) &&
		releaseRetryToken.MatchString(form.Token) &&
		reason != "" && len(reason) <= 1000 &&
		form.ExemptedBy == "" && form.ExemptedAt == ""
}

func releaseExemptionMatches(action *ReleaseExemptionAction, form releaseExemptionRequest) bool {
	return action != nil &&
		action.Token == form.Token &&
		action.Code == form.Code &&
		action.MergeSHA == form.MergeSHA &&
		action.PullRequest == form.PullRequest
}

func releaseExemptionEligible(root string, form releaseExemptionRequest) (bool, string) {
	const changed = "Exemption eligibility changed. Refresh Releases and try again."
	body, _, _ := readReleaseState(root)
	var state releaseState
	if json.Unmarshal(body, &state) != nil || state.Running == nil {
		return false, "The release agent has not published exemption eligibility."
	}
	for _, record := range state.Releases {
		if record.SHA != form.SHA || record.ReleaseID != form.ReleaseID {
			continue
		}
		if record.State == "BLOCKED" && releaseExemptionMatches(record.ExemptionAction, form) {
			return true, ""
		}
		return false, changed
	}
	return false, "The requested release is no longer in the release history."
}

func saveReleaseExemption(root string, record releaseExemptionRecord) error {
	path := filepath.Join(root, releaseExemptionDir, record.SHA+".json")
	err := writeReleaseRequest(path, record)
	if errors.Is(err, os.ErrExist) {
		var existing releaseExemptionRecord
		if readOperationFile(path, &existing) &&
			existing.SHA == record.SHA &&
			existing.PullRequest == record.PullRequest &&
			existing.Code == record.Code {
			return nil
		}
	}
	return err
}

// exemptRelease records an owner-approved exemption for an operation-declaration block.
func (application *App) exemptRelease(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	if !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_locked", "Unlock owner actions to continue.", false, "")
		return
	}
	var form releaseExemptionRequest
	if !decodeStorage(response, request, &form) || !validReleaseExemptionRequest(form) {
		application.publicError(response, http.StatusBadRequest, "Supply a valid release exemption request and reason.")
		return
	}
	root := application.config.RepoRoot
	if ok, reason := releaseExemptionEligible(root, form); !ok {
		application.publicError(response, http.StatusConflict, reason)
		return
	}
	entry := releaseExemptionRecord{
		SHA:         form.MergeSHA,
		PullRequest: form.PullRequest,
		Code:        form.Code,
		Reason:      strings.TrimSpace(form.Reason),
		ReleaseID:   form.ReleaseID,
		Token:       form.Token,
		ExemptedBy:  "admin-owner",
		ExemptedAt:  time.Now().UTC().Format(time.RFC3339),
	}
	if err := saveReleaseExemption(root, entry); errors.Is(err, os.ErrExist) {
		application.publicError(response, http.StatusConflict, "This merge already has a different exemption.")
	} else if err != nil {
		application.publicError(response, http.StatusInternalServerError, "Could not save the release exemption.")
	} else {
		application.writeJSON(response, http.StatusAccepted, map[string]any{
			"sha":          entry.SHA,
			"pull_request": entry.PullRequest,
			"code":         entry.Code,
		})
	}
}
