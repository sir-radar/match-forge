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

func postDeploymentPause(application *App, origin, body string) *httptest.ResponseRecorder {
	request := httptest.NewRequest(http.MethodPost, "http://127.0.0.1:8080/v1/admin/releases/deployment-pause", strings.NewReader(body))
	request.RemoteAddr = "127.0.0.1:12345"
	request.Header.Set("Origin", origin)
	request.Header.Set("Content-Type", "application/json")
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, request)
	return response
}

func supportedDeploymentPause(t *testing.T, root string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(root, releaseStatePath), []byte(`{
		"running":{"sha":"serving","verified":true},
		"agent":{"deployment_pause_supported":true}
	}`), 0o600); err != nil {
		t.Fatal(err)
	}
}

func expectDeploymentPause(t *testing.T, application *App, form string, paused bool) deploymentPause {
	t.Helper()
	response := postDeploymentPause(application, "http://127.0.0.1:3000", form)
	var actual deploymentPause
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &actual) != nil ||
		actual.Paused != paused || (actual.PausedAt != "") != paused {
		t.Fatalf("deployment pause: %d %s", response.Code, response.Body)
	}
	return actual
}

func TestDeploymentPauseRemainsIdempotent(t *testing.T) {
	application, root := buildCacheApp(t, true)
	supportedDeploymentPause(t, root)
	first := expectDeploymentPause(t, application, `{"paused":true}`, true)
	second := expectDeploymentPause(t, application, `{"paused":true}`, true)
	if first != second {
		t.Fatalf("replayed pause changed its timestamp: %+v vs %+v", first, second)
	}
	info, err := os.Stat(filepath.Join(root, deploymentPausePath))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("hold marker: %v %v", info, err)
	}
	expectDeploymentPause(t, application, `{"paused":false}`, false)
	expectDeploymentPause(t, application, `{"paused":false}`, false)
}

func TestDeploymentPauseUpdatesStream(t *testing.T) {
	application, root := buildCacheApp(t, true)
	supportedDeploymentPause(t, root)
	recorder := httptest.NewRecorder()
	stream := releaseStream{
		measurementStream: measurementStream{response: recorder, controller: http.NewResponseController(recorder)},
		application:       application, size: -1,
	}
	if !stream.tick() || !strings.Contains(recorder.Body.String(), `"deployment_pause":{"paused":false}`) {
		t.Fatalf("missing initial deployment state: %s", recorder.Body)
	}
	expectDeploymentPause(t, application, `{"paused":true}`, true)
	if !stream.tick() || !strings.Contains(recorder.Body.String(), `"deployment_pause":{"paused":true`) {
		t.Fatalf("pause did not reach stream: %s", recorder.Body)
	}
	expectDeploymentPause(t, application, `{"paused":false}`, false)
	if !stream.tick() || strings.Count(recorder.Body.String(), `"deployment_pause":{"paused":false}`) != 2 {
		t.Fatalf("resume did not reach stream: %s", recorder.Body)
	}
}

func TestDeploymentPauseRequiresCompatibleAgentAndLocalAdmin(t *testing.T) {
	application, root := buildCacheApp(t, true)
	const origin = "http://127.0.0.1:3000"
	if response := postDeploymentPause(application, origin, `{"paused":true}`); response.Code != http.StatusConflict {
		t.Fatalf("unsupported agent: %d", response.Code)
	}
	supportedDeploymentPause(t, root)
	if response := postDeploymentPause(application, "http://untrusted.invalid", `{"paused":true}`); response.Code != http.StatusForbidden {
		t.Fatalf("foreign origin: %d", response.Code)
	}
	for _, body := range []string{`{}`, `{"paused":null}`, `{"paused":"true"}`, `{"paused":true,"skip_gates":true}`, `{"paused":true}{}`} {
		if response := postDeploymentPause(application, origin, body); response.Code != http.StatusBadRequest {
			t.Fatalf("%s: %d", body, response.Code)
		}
	}
	if status := application.releaseView(1).DeploymentPause; status == nil || status.Paused {
		t.Fatalf("rejected requests altered the pause: %+v", status)
	}
}
