package app

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestExemptReleaseRequiresOwnerAndValidBlockedState(t *testing.T) {
	application, root := pauseFixture(t, "BLOCKED")
	application.config.AdminCLIToken = "test-owner-exempt-token"
	releaseSHA := strings.Repeat("b", 40)
	mergeSHA := strings.Repeat("c", 40)
	token := strings.Repeat("d", 32)
	writeState := func(state string, withAction bool) {
		t.Helper()
		record := map[string]any{
			"release_id":    "r2",
			"sha":           releaseSHA,
			"kind":          "MERGE",
			"state":         state,
			"step":          "DEPLOY",
			"attempts":      0,
			"discovered_at": "2026-12-10T10:00:00Z",
			"gates":         map[string]string{"ci": "PASS", "backup": "PASS", "migration": "PASS", "service": "PENDING", "recovery": "PENDING"},
		}
		if withAction {
			record["exemption_action"] = map[string]any{
				"token":        token,
				"code":         "MISSING_OPERATION_DECLARATION",
				"merge_sha":    mergeSHA,
				"pull_request": 1072,
				"detail":       "Each PR must add one uniquely named operation declaration JSON file.",
			}
		}
		payload, err := json.Marshal(map[string]any{
			"updated_at": "2026-12-10T10:00:00Z",
			"running":    map[string]any{"sha": strings.Repeat("a", 40), "release_id": "r1", "verified": true, "migration_version": 1, "deployed_at": "2026-12-10T09:00:00Z"},
			"releases":   []any{record},
		})
		if err != nil {
			t.Fatal(err)
		}
		path := filepath.Join(root, releaseStatePath)
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, payload, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	writeState("BLOCKED", true)

	send := func(auth string, body releaseExemptionRequest, want int) {
		t.Helper()
		raw, err := json.Marshal(body)
		if err != nil {
			t.Fatal(err)
		}
		request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/releases/exemptions", strings.NewReader(string(raw)))
		request.RemoteAddr = "127.0.0.1:12345"
		request.Header.Set("Origin", "http://127.0.0.1:3000")
		request.Header.Set("Content-Type", "application/json")
		if auth != "" {
			request.Header.Set("Authorization", "Bearer "+auth)
		}
		response := httptest.NewRecorder()
		application.Handler().ServeHTTP(response, request)
		if response.Code != want {
			t.Fatalf("exempt release got %d, want %d: %s", response.Code, want, response.Body)
		}
	}

	valid := releaseExemptionRequest{
		ReleaseID:   "r2",
		SHA:         releaseSHA,
		MergeSHA:    mergeSHA,
		PullRequest: 1072,
		Code:        "MISSING_OPERATION_DECLARATION",
		Token:       token,
		Reason:      "Frontend-only cleanup; no operation required.",
	}
	ownerToken := application.config.AdminCLIToken

	send("", valid, http.StatusForbidden)
	badCode := valid
	badCode.Code = "MIGRATION_BLOCKED"
	send(ownerToken, badCode, http.StatusBadRequest)
	wrongToken := valid
	wrongToken.Token = strings.Repeat("e", 32)
	send(ownerToken, wrongToken, http.StatusConflict)

	send(ownerToken, valid, http.StatusAccepted)
	send(ownerToken, valid, http.StatusAccepted)

	savedPath := filepath.Join(root, releaseExemptionDir, mergeSHA+".json")
	info, err := os.Stat(savedPath)
	if err != nil {
		t.Fatalf("expected exemption file: %v", err)
	}
	if info.Mode().Perm() != 0o600 {
		t.Fatalf("expected 0600 permissions, got %o", info.Mode().Perm())
	}

	differentCode := valid
	differentCode.Code = "INVALID_OPERATION_DECLARATION"
	writeState("BLOCKED", false)
	send(ownerToken, differentCode, http.StatusConflict)
}
