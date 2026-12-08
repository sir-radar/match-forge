package app

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestStorageMeasurementStreamCompletesWhenNothingIsPending(t *testing.T) {
	request := httptest.NewRequest(http.MethodGet, "http://127.0.0.1:8080"+storageMeasurementStreamPath, nil)
	response := httptest.NewRecorder()
	streamStorageMeasurements(response, request)
	body := response.Body.String()
	if response.Header().Get("Content-Type") != "text/event-stream" || !strings.Contains(body, "event: complete\ndata: {\"pending\":0}") {
		t.Fatalf("stream: %q %v", body, response.Header())
	}
}

func TestStorageMeasurementStreamIsAdminOnlyAndNeedsStorage(t *testing.T) {
	app := newAdminTestApp(&storageStub{})
	for origin, expected := range map[string]int{"http://evil.invalid": http.StatusForbidden, "http://127.0.0.1:3000": http.StatusConflict} {
		r := httptest.NewRequest(http.MethodGet, "http://127.0.0.1:8080"+storageMeasurementStreamPath, nil)
		r.RemoteAddr = "127.0.0.1:12345"
		r.Header.Set("Origin", origin)
		w := httptest.NewRecorder()
		app.Handler().ServeHTTP(w, r)
		if w.Code != expected {
			t.Fatalf("%s: %d %s", origin, w.Code, w.Body.String())
		}
	}
}

func TestStorageMeasurementWaitExitsOnShutdown(t *testing.T) {
	shutdown := make(chan struct{})
	close(shutdown)
	stream := measurementStream{response: httptest.NewRecorder()}
	request := httptest.NewRequest(http.MethodGet, storageMeasurementStreamPath, nil)
	if stream.wait(request, make(chan struct{}), make(chan time.Time), shutdown) {
		t.Fatal("wait did not end on shutdown")
	}
}
