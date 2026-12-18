package app

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// Server-Sent Events delivery for committed product events. Each stream reads
// the durable log with short queries and never holds a transaction open.
// LISTEN/NOTIFY only wakes streams; a backend catch-up timer covers missed
// notifications and listener reconnects.

const (
	defaultEventStreamLimit   = 64
	defaultEventCatchUp       = 10 * time.Second
	defaultEventHeartbeat     = 20 * time.Second
	defaultEventLifetime      = 30 * time.Minute
	defaultEventWriteDeadline = 10 * time.Second
	eventQueryTimeout         = 5 * time.Second
	eventPruneInterval        = time.Hour
	eventPruneBatch           = 5000
)

const externalSettlementChannel = "matchforge_external_settlement"
const highProbSettlementChannel = "matchforge_high_probability_settlement"

type eventHub struct {
	settlementWake         chan struct{}
	highProbSettlementWake chan struct{}
	// backups wakes the Backup & Recovery streams; nil when nothing serves them.
	backups         *eventHub
	providerControl func()
	log             productEventLog
	limit           int64
	catchUp         time.Duration
	heartbeat       time.Duration
	lifetime        time.Duration
	writeDeadline   time.Duration
	active          atomic.Int64
	mu              sync.Mutex
	waiters         map[chan struct{}]struct{}
	closed          chan struct{}
	closeOnce       sync.Once
	retention       time.Duration
	lastPrune       atomic.Int64
	logger          interface{ Warn(string, ...any) }
}

func newEventHub(log productEventLog) *eventHub {
	return &eventHub{
		settlementWake:         make(chan struct{}, 1),
		highProbSettlementWake: make(chan struct{}, 1),
		log:                    log, limit: defaultEventStreamLimit, catchUp: defaultEventCatchUp,
		heartbeat: defaultEventHeartbeat, lifetime: defaultEventLifetime,
		writeDeadline: defaultEventWriteDeadline,
		waiters:       map[chan struct{}]struct{}{}, closed: make(chan struct{}),
	}
}

func (hub *eventHub) subscribe() (chan struct{}, func()) {
	wake := make(chan struct{}, 1)
	hub.mu.Lock()
	hub.waiters[wake] = struct{}{}
	hub.mu.Unlock()
	return wake, func() {
		hub.mu.Lock()
		delete(hub.waiters, wake)
		hub.mu.Unlock()
	}
}

// wake coalesces: a stream that is already due to read is not queued twice.
func (hub *eventHub) wake() {
	hub.mu.Lock()
	defer hub.mu.Unlock()
	for wake := range hub.waiters {
		select {
		case wake <- struct{}{}:
		default:
		}
	}
}

func (hub *eventHub) close() { hub.closeOnce.Do(func() { close(hub.closed) }) }

// listen holds one dedicated LISTEN connection and reconnects with bounded backoff.
func (hub *eventHub) listen(ctx context.Context, pool *pgxpool.Pool, logger interface {
	Warn(string, ...any)
}) {
	hub.logger = logger
	delay := time.Second
	for ctx.Err() == nil {
		err := hub.listenOnce(ctx, pool)
		if ctx.Err() != nil {
			return
		}
		logger.Warn("product event listener reconnecting", "error", err)
		hub.wake()
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
		delay = min(delay*2, 30*time.Second)
	}
}

func (hub *eventHub) listenOnce(ctx context.Context, pool *pgxpool.Pool) error {
	connection, err := pool.Acquire(ctx)
	if err != nil {
		return err
	}
	// A LISTEN session is never returned to the pool.
	defer func() { _ = connection.Hijack().Close(context.Background()) }()
	if _, err = connection.Exec(ctx, "LISTEN "+productEventsChannel+"; LISTEN "+externalSettlementChannel+"; LISTEN "+highProbSettlementChannel+"; LISTEN "+backupEventsChannel); err != nil {
		return err
	}
	hub.wake()
	signalLiveRecovery(hub.settlementWake)
	signalLiveRecovery(hub.highProbSettlementWake)
	for {
		notification, err := connection.Conn().WaitForNotification(ctx)
		if err != nil {
			return err
		}
		if notification.Channel == externalSettlementChannel {
			signalLiveRecovery(hub.settlementWake)
			continue
		}
		if notification.Channel == highProbSettlementChannel {
			signalLiveRecovery(hub.highProbSettlementWake)
			continue
		}
		if notification.Channel == backupEventsChannel {
			if hub.backups != nil {
				hub.backups.wake()
			}
			continue
		}
		hub.wake()
		if hub.providerControl != nil {
			hub.providerControl()
		}
		hub.maybePrune(ctx, pool)
	}
}

// maybePrune bounds the log from publishing activity: after a notification it
// prunes at most once per eventPruneInterval. With nothing published the log
// does not grow, so no timer is needed.
func (hub *eventHub) maybePrune(ctx context.Context, pool *pgxpool.Pool) {
	now := time.Now().UnixNano()
	last := hub.lastPrune.Load()
	if hub.retention <= 0 || now-last < int64(eventPruneInterval) || !hub.lastPrune.CompareAndSwap(last, now) {
		return
	}
	go func() {
		queryCtx, cancel := context.WithTimeout(ctx, time.Minute)
		defer cancel()
		if _, err := pruneProductEvents(queryCtx, pool, hub.retention, eventPruneBatch); err != nil && ctx.Err() == nil {
			hub.logger.Warn("prune product events", "error", err)
		}
	}()
}

func (application *App) productEvents(admin bool) http.HandlerFunc {
	return func(response http.ResponseWriter, request *http.Request) {
		response.Header().Set("Cache-Control", "private, no-store")
		hub := application.events
		if hub == nil {
			application.publicError(response, http.StatusServiceUnavailable, "live updates are unavailable")
			return
		}
		// Public streams accept only the configured browser origin when an Origin is sent.
		if origin := request.Header.Get("Origin"); !admin && origin != "" && origin != application.config.AllowedOrigin {
			application.publicError(response, http.StatusForbidden, "origin not allowed")
			return
		}
		scopes, err := parseEventScopes(request.URL.Query().Get("scopes"), admin)
		if err != nil {
			status := http.StatusBadRequest
			if !admin && strings.Contains(request.URL.Query().Get("scopes"), adminSyncScope) {
				status = http.StatusForbidden
			}
			application.publicError(response, status, "invalid or unauthorized event scopes")
			return
		}
		if hub.active.Add(1) > hub.limit {
			hub.active.Add(-1)
			response.Header().Set("Retry-After", "5")
			application.publicError(response, http.StatusServiceUnavailable, "too many live update connections")
			return
		}
		defer hub.active.Add(-1)
		token := request.Header.Get("Last-Event-ID")
		if token == "" {
			token = request.URL.Query().Get("checkpoint")
		}
		stream := &eventStream{app: application, hub: hub, response: response, controller: http.NewResponseController(response), scopes: scopes}
		stream.run(request.Context(), token)
	}
}

type eventStream struct {
	app        *App
	hub        *eventHub
	response   http.ResponseWriter
	controller *http.ResponseController
	scopes     []string
	cursors    map[string]int64
	lastWrite  time.Time
}

func (stream *eventStream) run(ctx context.Context, token string) {
	resets, err := stream.start(ctx, token)
	if err != nil {
		stream.response.Header().Set("Retry-After", "5")
		stream.app.writeJSON(stream.response, http.StatusServiceUnavailable, map[string]string{"error": "live updates are unavailable"})
		return
	}
	header := stream.response.Header()
	header.Set("Content-Type", "text/event-stream")
	header.Set("X-Accel-Buffering", "no")
	stream.response.WriteHeader(http.StatusOK)
	wake, unsubscribe := stream.hub.subscribe()
	defer unsubscribe()
	if !stream.write("retry: 3000\n\n") || !stream.send("ready", "", map[string]any{"checkpoint": stream.checkpoint(), "scopes": stream.scopes}) {
		return
	}
	for _, reset := range resets {
		if !stream.send("reset", stream.checkpoint(), map[string]any{"scope": reset[0], "reason": reset[1], "checkpoint": stream.checkpoint()}) {
			return
		}
	}
	stream.loop(ctx, wake)
}

// start positions each cursor. A checkpoint ahead of the log, behind retention
// or unreadable resets that scope to its head; the client reloads one snapshot.
func (stream *eventStream) start(ctx context.Context, token string) ([][2]string, error) {
	queryCtx, cancel := context.WithTimeout(ctx, eventQueryTimeout)
	defer cancel()
	heads, err := stream.hub.log.Heads(queryCtx, stream.scopes)
	if err != nil {
		return nil, err
	}
	offsets, parseErr := parseCheckpoint(token, stream.scopes)
	stream.cursors = make(map[string]int64, len(stream.scopes))
	resets := [][2]string{}
	for _, scope := range stream.scopes {
		head := heads[scope]
		offset, known := offsets[scope]
		stream.cursors[scope] = head.Head
		switch {
		case parseErr != nil:
			resets = append(resets, [2]string{scope, "invalid_checkpoint"})
		case !known:
		case offset > head.Head:
			resets = append(resets, [2]string{scope, "checkpoint_ahead"})
		case offset < head.RetainedAfter:
			resets = append(resets, [2]string{scope, "retention_gap"})
		default:
			stream.cursors[scope] = offset
		}
	}
	return resets, nil
}

func (stream *eventStream) loop(ctx context.Context, wake chan struct{}) {
	lifetime := time.NewTimer(stream.hub.lifetime)
	defer lifetime.Stop()
	for {
		more, ok := stream.deliver(ctx)
		if !ok || (!more && !stream.wait(ctx, wake, lifetime)) {
			return
		}
	}
}

// wait returns false when the stream must end. The lifetime bound makes the
// client reconnect, which authorizes it again. A heartbeat is sent only after
// the stream has been silent for the heartbeat interval; the catch-up deadline
// rereads the log in case a notification was missed.
func (stream *eventStream) wait(ctx context.Context, wake chan struct{}, lifetime *time.Timer) bool {
	untilHeartbeat := stream.hub.heartbeat - time.Since(stream.lastWrite)
	deadline := time.NewTimer(max(0, min(stream.hub.catchUp, untilHeartbeat)))
	defer deadline.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-stream.hub.closed:
		return false
	case <-lifetime.C:
		return false
	case <-wake:
		return true
	case <-deadline.C:
		if time.Since(stream.lastWrite) < stream.hub.heartbeat {
			return true
		}
		return stream.send("heartbeat", stream.checkpoint(), map[string]any{"at": time.Now().UTC(), "checkpoint": stream.checkpoint()})
	}
}

// deliver sends one bounded batch and reports whether more are waiting.
func (stream *eventStream) deliver(ctx context.Context) (bool, bool) {
	queryCtx, cancel := context.WithTimeout(ctx, eventQueryTimeout)
	events, err := stream.hub.log.After(queryCtx, stream.cursors, eventBatchLimit)
	cancel()
	if err != nil {
		// A database outage keeps the connection; the next wake retries.
		return false, ctx.Err() == nil
	}
	for _, event := range events {
		if event.Offset != stream.cursors[event.Scope]+1 {
			// Pruned while connected: the client must reload a snapshot.
			stream.cursors[event.Scope] = event.Offset - 1
			if !stream.send("reset", stream.checkpoint(), map[string]any{"scope": event.Scope, "reason": "retention_gap", "checkpoint": stream.checkpoint()}) {
				return false, false
			}
		}
		stream.cursors[event.Scope] = event.Offset
		if !stream.send("change", stream.checkpoint(), event) {
			return false, false
		}
	}
	return len(events) == eventBatchLimit, true
}

func (stream *eventStream) checkpoint() string {
	return formatCheckpoint(stream.scopes, stream.cursors)
}

func (stream *eventStream) send(name, id string, value any) bool {
	data, err := json.Marshal(value)
	if err != nil {
		return false
	}
	frame := "event: " + name + "\n"
	if id != "" {
		frame += "id: " + id + "\n"
	}
	return stream.write(frame + "data: " + string(data) + "\n\n")
}

// write bounds every write; a client that cannot keep up is disconnected and
// resumes from its last checkpoint.
func (stream *eventStream) write(frame string) bool {
	_ = stream.controller.SetWriteDeadline(time.Now().Add(stream.hub.writeDeadline))
	if _, err := fmt.Fprint(stream.response, frame); err != nil {
		return false
	}
	stream.lastWrite = time.Now()
	return stream.controller.Flush() == nil
}

func eventStreamPath(path string) bool {
	return path == "/v1/events" || path == "/v1/admin/events"
}

// eventCheckpoint is read before a list query runs. Every change committed
// after it is replayed; one already in the list is applied again harmlessly.
// It is empty when live updates are off or the log cannot be read.
func (application *App) eventCheckpoint(ctx context.Context, scope string) string {
	if application.events == nil {
		return ""
	}
	checkpoint, err := readEventCheckpoint(ctx, application.eventPool, []string{scope})
	if err != nil {
		application.logger.Warn("read event checkpoint", "scope", scope, "error", err)
		return ""
	}
	return checkpoint
}
