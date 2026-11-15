package app

import (
	"bufio"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

type fakeEventLog struct {
	mu     sync.Mutex
	events []ProductEvent
	heads  map[string]eventStreamHead
}

func (log *fakeEventLog) Heads(_ context.Context, scopes []string) (map[string]eventStreamHead, error) {
	log.mu.Lock()
	defer log.mu.Unlock()
	heads := map[string]eventStreamHead{}
	for _, scope := range scopes {
		heads[scope] = log.heads[scope]
	}
	return heads, nil
}

func (log *fakeEventLog) After(_ context.Context, cursors map[string]int64, limit int) ([]ProductEvent, error) {
	log.mu.Lock()
	defer log.mu.Unlock()
	events := []ProductEvent{}
	for _, event := range log.events {
		if after, ok := cursors[event.Scope]; ok && event.Offset > after && event.Offset > log.heads[event.Scope].RetainedAfter {
			events = append(events, event)
		}
	}
	slices.SortFunc(events, func(left, right ProductEvent) int {
		return strings.Compare(left.Scope, right.Scope)*1000 + int(left.Offset-right.Offset)
	})
	return events[:min(limit, len(events))], nil
}

func (log *fakeEventLog) publish(scope, entity string) {
	log.mu.Lock()
	defer log.mu.Unlock()
	if log.heads == nil {
		log.heads = map[string]eventStreamHead{}
	}
	head := log.heads[scope]
	head.Head++
	log.heads[scope] = head
	log.events = append(log.events, ProductEvent{
		SchemaVersion: 1, ChangeID: entity + "-" + scope, Scope: scope, Offset: head.Head,
		EntityType: "fixture", EntityID: entity, Version: head.Head, Changes: []string{"score"},
		Invalidates: []string{"fixture"}, Payload: json.RawMessage(`{"home_score":0}`), PublishedAt: time.Now(),
	})
}

type sseFrame struct{ event, id, data string }

type sseReader struct {
	t       *testing.T
	frames  chan sseFrame
	closing func()
}

func openStream(t *testing.T, server *httptest.Server, path string, header http.Header) (*http.Response, *sseReader) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, server.URL+path, nil)
	if err != nil {
		t.Fatal(err)
	}
	for name, values := range header {
		request.Header[name] = values
	}
	response, err := server.Client().Do(request)
	if err != nil {
		t.Fatal(err)
	}
	reader := &sseReader{t: t, frames: make(chan sseFrame, 64), closing: cancel}
	t.Cleanup(func() { cancel(); _ = response.Body.Close() })
	if response.StatusCode == http.StatusOK {
		go reader.read(response.Body)
	}
	return response, reader
}

func (reader *sseReader) read(body io.Reader) {
	defer close(reader.frames)
	scanner := bufio.NewScanner(body)
	frame := sseFrame{}
	for scanner.Scan() {
		line := scanner.Text()
		switch {
		case line == "":
			if frame.event != "" {
				reader.frames <- frame
			}
			frame = sseFrame{}
		case strings.HasPrefix(line, "event: "):
			frame.event = strings.TrimPrefix(line, "event: ")
		case strings.HasPrefix(line, "id: "):
			frame.id = strings.TrimPrefix(line, "id: ")
		case strings.HasPrefix(line, "data: "):
			frame.data = strings.TrimPrefix(line, "data: ")
		}
	}
}

func (reader *sseReader) next(event string) sseFrame {
	reader.t.Helper()
	timeout := time.After(3 * time.Second)
	for {
		select {
		case frame, ok := <-reader.frames:
			if !ok {
				reader.t.Fatalf("stream ended before %s", event)
			}
			if frame.event == event {
				return frame
			}
			if frame.event != "heartbeat" {
				reader.t.Fatalf("got %s %s, want %s", frame.event, frame.data, event)
			}
		case <-timeout:
			reader.t.Fatalf("timed out waiting for %s", event)
		}
	}
}

func eventTestServer(t *testing.T, log productEventLog) (*App, *httptest.Server) {
	t.Helper()
	application := New(Config{AllowedOrigin: "http://127.0.0.1:3000"}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{})
	application.events = newEventHub(log)
	application.events.catchUp = 50 * time.Millisecond
	server := httptest.NewServer(application.Handler())
	t.Cleanup(server.Close)
	t.Cleanup(application.events.close)
	return application, server
}

func TestEventScopeParsing(t *testing.T) {
	scopes, err := parseEventScopes("reports,fixtures:2026-11-15,reports", false)
	if err != nil || !slices.Equal(scopes, []string{"fixtures:2026-11-15", "reports"}) {
		t.Fatalf("scopes %v %v", scopes, err)
	}
	tooMany := "reports,predictions,fixtures:2026-01-01,fixtures:2026-01-02,fixtures:2026-01-03,fixtures:2026-01-04,fixtures:2026-01-05,fixtures:2026-01-06,fixtures:2026-01-07"
	for _, invalid := range []string{"", "admin:sync", "fixtures:2026-13-40", "fixtures:today", "teams", tooMany} {
		if _, err := parseEventScopes(invalid, false); err == nil {
			t.Fatalf("accepted %q", invalid)
		}
	}
	if _, err := parseEventScopes("admin:sync", true); err != nil {
		t.Fatal(err)
	}
}

func TestEventCheckpointParsing(t *testing.T) {
	offsets, err := parseCheckpoint("v1;admin:sync=9;reports=4", []string{"reports"})
	if err != nil || len(offsets) != 1 || offsets["reports"] != 4 {
		t.Fatalf("checkpoint must ignore scopes outside the subscription: %v %v", offsets, err)
	}
	for _, invalid := range []string{"v2;reports=1", "v1;reports=-1", "v1;reports", "v1;teams=1", "v1;reports=" + strings.Repeat("9", 600)} {
		if _, err := parseCheckpoint(invalid, []string{"reports"}); err == nil {
			t.Fatalf("accepted checkpoint %q", invalid)
		}
	}
	if got := formatCheckpoint([]string{"fixtures:2026-11-15", "reports"}, map[string]int64{"reports": 3}); got != "v1;fixtures:2026-11-15=0;reports=3" {
		t.Fatal(got)
	}
}

func TestEventStreamReplaysFromCheckpointAndResumes(t *testing.T) {
	log := &fakeEventLog{}
	for range 3 {
		log.publish("reports", "a")
	}
	_, server := eventTestServer(t, log)
	_, stream := openStream(t, server, "/v1/events?scopes=reports&checkpoint="+url.QueryEscape("v1;reports=1"), nil)
	ready := stream.next("ready")
	if !strings.Contains(ready.data, `"v1;reports=1"`) {
		t.Fatalf("ready %s", ready.data)
	}
	first := stream.next("change")
	if first.id != "v1;reports=2" || !strings.Contains(first.data, `"offset":2`) || !strings.Contains(first.data, `"home_score":0`) {
		t.Fatalf("replay %+v", first)
	}
	if third := stream.next("change"); third.id != "v1;reports=3" {
		t.Fatalf("replay %+v", third)
	}
	// A newly committed event is delivered without reconnecting.
	log.publish("reports", "b")
	if live := stream.next("change"); live.id != "v1;reports=4" {
		t.Fatalf("live %+v", live)
	}
	// Last-Event-ID takes precedence over the original checkpoint on reconnect.
	_, resumed := openStream(t, server, "/v1/events?scopes=reports&checkpoint="+url.QueryEscape("v1;reports=0"),
		http.Header{"Last-Event-Id": {"v1;reports=3"}})
	resumed.next("ready")
	if frame := resumed.next("change"); frame.id != "v1;reports=4" {
		t.Fatalf("resume %+v", frame)
	}
}

func TestEventStreamResetsUnusableCheckpoints(t *testing.T) {
	log := &fakeEventLog{}
	for range 5 {
		log.publish("reports", "a")
	}
	log.heads["reports"] = eventStreamHead{Head: 5, RetainedAfter: 3}
	_, server := eventTestServer(t, log)
	for checkpoint, reason := range map[string]string{
		"v1;reports=9": "checkpoint_ahead", "v1;reports=1": "retention_gap", "garbage": "invalid_checkpoint",
	} {
		_, stream := openStream(t, server, "/v1/events?scopes=reports&checkpoint="+url.QueryEscape(checkpoint), nil)
		stream.next("ready")
		reset := stream.next("reset")
		if !strings.Contains(reset.data, reason) || reset.id != "v1;reports=5" {
			t.Fatalf("%s: %+v", checkpoint, reset)
		}
	}
}

func TestEventStreamAuthorizationAndLimits(t *testing.T) {
	application, server := eventTestServer(t, &fakeEventLog{})
	for _, scenario := range []struct {
		path, origin string
		status       int
	}{
		{"/v1/events?scopes=admin:sync", "", http.StatusForbidden},
		{"/v1/events?scopes=reports,admin:sync", "", http.StatusForbidden},
		{"/v1/events?scopes=reports", "http://evil.example", http.StatusForbidden},
		{"/v1/events?scopes=teams", "", http.StatusBadRequest},
		// The test server is not the configured local Admin address.
		{"/v1/admin/events?scopes=admin:sync", "http://127.0.0.1:3000", http.StatusForbidden},
	} {
		response, _ := openStream(t, server, scenario.path, http.Header{"Origin": {scenario.origin}})
		if response.StatusCode != scenario.status {
			t.Fatalf("%s from %q: %d", scenario.path, scenario.origin, response.StatusCode)
		}
		if !strings.HasPrefix(scenario.path, "/v1/admin/") && response.Header.Get("Cache-Control") != "private, no-store" {
			t.Fatalf("cache header %q", response.Header.Get("Cache-Control"))
		}
	}
	application.events.limit = 1
	_, first := openStream(t, server, "/v1/events?scopes=reports", nil)
	first.next("ready")
	limited, _ := openStream(t, server, "/v1/events?scopes=reports", nil)
	if limited.StatusCode != http.StatusServiceUnavailable || limited.Header.Get("Retry-After") != "5" {
		t.Fatalf("connection limit: %d %q", limited.StatusCode, limited.Header.Get("Retry-After"))
	}
	first.closing()
	// The slot is released after disconnect.
	deadline := time.Now().Add(2 * time.Second)
	for application.events.active.Load() != 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if application.events.active.Load() != 0 {
		t.Fatal("disconnected stream kept its slot")
	}
}

func TestEventStreamHeartbeatAndShutdown(t *testing.T) {
	application, server := eventTestServer(t, &fakeEventLog{})
	application.events.heartbeat = 20 * time.Millisecond
	_, stream := openStream(t, server, "/v1/events?scopes=fixtures:2026-11-15", nil)
	stream.next("ready")
	beat := stream.next("heartbeat")
	if beat.id != "v1;fixtures:2026-11-15=0" || !strings.Contains(beat.data, `"at"`) {
		t.Fatalf("heartbeat %+v", beat)
	}
	application.events.close()
	timeout := time.After(2 * time.Second)
	for {
		select {
		case _, open := <-stream.frames:
			if !open {
				return
			}
		case <-timeout:
			t.Fatal("shutdown did not end the stream")
		}
	}
}

func TestEventStreamUnavailableWithoutHub(t *testing.T) {
	application := New(Config{}, slog.New(slog.NewTextHandler(io.Discard, nil)), readinessStub{})
	response := httptest.NewRecorder()
	application.Handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/v1/events?scopes=reports", nil))
	if response.Code != http.StatusServiceUnavailable {
		t.Fatalf("status %d", response.Code)
	}
}
