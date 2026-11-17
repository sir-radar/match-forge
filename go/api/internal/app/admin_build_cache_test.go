package app

import (
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func buildCacheApp(t *testing.T, installed bool) (*App, string) {
	t.Helper()
	root := t.TempDir()
	if installed {
		writeReleaseState(t, root, strings.Repeat("a", 40), time.Now().UTC().Format(time.RFC3339))
	}
	application := NewWithSyncRunner(
		Config{AllowedOrigin: "http://127.0.0.1:3000", RepoRoot: root},
		slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{}, unavailableProductStore{}, &storageStub{},
	)
	return application, root
}

func postPrune(application *App, origin, body string) *httptest.ResponseRecorder {
	request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/releases/build-cache/prune", strings.NewReader(body))
	request.RemoteAddr = "127.0.0.1:12345"
	request.Header.Set("Origin", origin)
	request.Header.Set("Content-Type", "application/json")
	recorder := httptest.NewRecorder()
	application.Handler().ServeHTTP(recorder, request)
	return recorder
}

func TestBuildCachePruneRecordsOneOwnerOnlyRequest(t *testing.T) {
	application, root := buildCacheApp(t, true)
	recorder := postPrune(application, "http://127.0.0.1:3000", `{"caches":["go-modules","uv"]}`)
	var record BuildCacheRequest
	if recorder.Code != http.StatusAccepted || json.Unmarshal(recorder.Body.Bytes(), &record) != nil || len(record.RequestID) != 16 {
		t.Fatalf("prune: %d %s", recorder.Code, recorder.Body.String())
	}
	info, err := os.Stat(filepath.Join(root, buildCacheRequestPath))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("request file: %v %v", info, err)
	}
	if again := postPrune(application, "http://127.0.0.1:3000", `{"caches":["uv"]}`); again.Code != http.StatusConflict {
		t.Fatalf("second request: %d", again.Code)
	}
	view := application.releaseView(0)
	if view.BuildCache == nil || view.BuildCache.Pending == nil || view.BuildCache.Pending.RequestID != record.RequestID {
		t.Fatalf("pending not projected: %+v", view.BuildCache)
	}
}

func TestBuildCachePruneRejectsUnsafeRequests(t *testing.T) {
	application, _ := buildCacheApp(t, true)
	for _, body := range []string{`{"caches":[]}`, `{"caches":["../workspace"]}`, `{"caches":["uv","uv"]}`, `{"caches":["uv"],"all":true}`} {
		if recorder := postPrune(application, "http://127.0.0.1:3000", body); recorder.Code != http.StatusBadRequest {
			t.Fatalf("%s: %d", body, recorder.Code)
		}
	}
	if recorder := postPrune(application, "http://evil.invalid", `{"caches":["uv"]}`); recorder.Code != http.StatusForbidden {
		t.Fatalf("foreign origin: %d", recorder.Code)
	}
	uninstalled, _ := buildCacheApp(t, false)
	if recorder := postPrune(uninstalled, "http://127.0.0.1:3000", `{"caches":["uv"]}`); recorder.Code != http.StatusConflict {
		t.Fatalf("not installed: %d", recorder.Code)
	}
}
