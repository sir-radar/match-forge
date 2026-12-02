package app

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

// The API only records a prune request. The release agent clears the caches
// under its lock and only between releases, so a running build never loses one.
const (
	buildCacheRequestPath = ".local/release-agent/requests/build-cache-prune.json"
	buildCacheRequestMax  = 4096
)

// buildCacheNames are the shared release caches under RELEASES_ROOT/.cache.
var buildCacheNames = map[string]bool{"uv": true, "go-build": true, "go-modules": true, "cargo-target": true, "next-build": true}

type BuildCacheEntry struct {
	Name  string `json:"name"`
	Bytes int64  `json:"bytes"`
}

type BuildCacheRequest struct {
	RequestID   string   `json:"request_id"`
	RequestedAt string   `json:"requested_at"`
	Caches      []string `json:"caches"`
	WaitingFor  string   `json:"waiting_for,omitempty"`
}

type BuildCachePrune struct {
	BuildCacheRequest
	Status     string   `json:"status"`
	Detail     string   `json:"detail"`
	Cleared    []string `json:"cleared"`
	FreedBytes int64    `json:"freed_bytes"`
	StartedAt  string   `json:"started_at"`
	FinishedAt string   `json:"finished_at"`
}

// ReleaseBuildCache is the agent's report on the shared release build caches.
type ReleaseBuildCache struct {
	Root       string             `json:"root"`
	ObservedAt string             `json:"observed_at"`
	Entries    []BuildCacheEntry  `json:"entries"`
	Pending    *BuildCacheRequest `json:"pending"`
	LastPrune  *BuildCachePrune   `json:"last_prune,omitempty"`
}

func validBuildCacheSelection(caches []string) bool {
	if len(caches) == 0 || len(caches) > len(buildCacheNames) {
		return false
	}
	seen := map[string]bool{}
	for _, name := range caches {
		if !buildCacheNames[name] || seen[name] {
			return false
		}
		seen[name] = true
	}
	return true
}

func readBuildCacheRequest(root string) *BuildCacheRequest {
	path := filepath.Join(root, buildCacheRequestPath)
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > buildCacheRequestMax {
		return nil
	}
	body, err := os.ReadFile(path)
	var request BuildCacheRequest
	if err != nil || json.Unmarshal(body, &request) != nil || !validBuildCacheSelection(request.Caches) {
		return nil
	}
	return &request
}

// pruneBuildCaches records a request for the release agent to clear caches.
func (application *App) pruneBuildCaches(response http.ResponseWriter, request *http.Request) {
	var body struct {
		Caches []string `json:"caches"`
	}
	if !decodeStorage(response, request, &body) || !validBuildCacheSelection(body.Caches) {
		application.publicError(response, http.StatusBadRequest, "Choose one or more of uv, go-build, go-modules, cargo-target and next-build.")
		return
	}
	root := application.config.RepoRoot
	if state, _, ok := readReleaseState(root); !ok || state == nil {
		application.publicError(response, http.StatusConflict, "The release agent is not installed, so no shared build caches exist.")
		return
	}
	id := make([]byte, 8)
	if _, err := rand.Read(id); err != nil {
		application.publicError(response, http.StatusInternalServerError, "Could not record the request.")
		return
	}
	record := BuildCacheRequest{
		RequestID:   hex.EncodeToString(id),
		RequestedAt: time.Now().UTC().Format(time.RFC3339),
		Caches:      body.Caches,
	}
	if err := writeBuildCacheRequest(root, record); err != nil {
		if errors.Is(err, os.ErrExist) {
			application.publicError(response, http.StatusConflict, "A prune request is already waiting for the release agent.")
			return
		}
		application.publicError(response, http.StatusInternalServerError, "Could not record the request.")
		return
	}
	response.Header().Set("Cache-Control", "no-store")
	application.writeJSON(response, http.StatusAccepted, record)
}

// writeBuildCacheRequest creates the request file exclusively, owner-only.
func writeBuildCacheRequest(root string, record BuildCacheRequest) error {
	return writeReleaseRequest(filepath.Join(root, buildCacheRequestPath), record)
}

func writeReleaseRequest(path string, record any) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	body, err := json.Marshal(record)
	if err != nil {
		return err
	}
	temporary, err := os.CreateTemp(filepath.Dir(path), ".release-request-*")
	if err != nil {
		return err
	}
	defer os.Remove(temporary.Name())
	if _, err := temporary.Write(body); err != nil {
		temporary.Close()
		return err
	}
	if err := temporary.Sync(); err != nil {
		temporary.Close()
		return err
	}
	if err := temporary.Close(); err != nil {
		return err
	}
	// Link fails when a request already exists, so a pending one is never replaced.
	if err := os.Link(temporary.Name(), path); err != nil {
		return err
	}
	return syncReleaseRequestDirectory(path)
}

func syncReleaseRequestDirectory(path string) error {
	directory, err := os.Open(filepath.Dir(path))
	if err != nil {
		return err
	}
	defer directory.Close()
	return directory.Sync()
}
