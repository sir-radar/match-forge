package app

import (
	"encoding/json"
	"fmt"
	"net/http"
	"time"

	"football-forecasting/go/api/internal/storage"
)

// storageMeasurementStreamPath streams background size-measurement progress so
// Storage Management reloads its inventory once when sizes are ready, instead
// of polling. Progress is in memory only; nothing in it grants an action.
const storageMeasurementStreamPath = "/v1/admin/storage/measurements/events"

var (
	storageMeasurementLifetime  = 10 * time.Minute
	storageMeasurementHeartbeat = 20 * time.Second
	storageMeasurementWrite     = 10 * time.Second
)

func (application *App) storageMeasurementEvents(response http.ResponseWriter, request *http.Request) {
	if !application.requireStorage(response, request) {
		return
	}
	streamStorageMeasurements(response, request)
}

// measurementStream writes Server-Sent Events with a bounded write deadline.
type measurementStream struct {
	response   http.ResponseWriter
	controller *http.ResponseController
}

func (stream measurementStream) write(frame string) bool {
	_ = stream.controller.SetWriteDeadline(time.Now().Add(storageMeasurementWrite))
	if _, err := fmt.Fprint(stream.response, frame); err != nil {
		return false
	}
	return stream.controller.Flush() == nil
}

func (stream measurementStream) send(event string, pending int) bool {
	data, _ := json.Marshal(map[string]int{"pending": pending})
	return stream.write("event: " + event + "\ndata: " + string(data) + "\n\n")
}

func streamStorageMeasurements(response http.ResponseWriter, request *http.Request) {
	header := response.Header()
	header.Set("Content-Type", "text/event-stream")
	header.Set("Cache-Control", "private, no-store")
	header.Set("X-Accel-Buffering", "no")
	response.WriteHeader(http.StatusOK)
	stream := measurementStream{response: response, controller: http.NewResponseController(response)}
	wake, stop := storage.WatchMeasurements()
	defer stop()
	lifetime := time.NewTimer(storageMeasurementLifetime)
	defer lifetime.Stop()
	heartbeat := time.NewTicker(storageMeasurementHeartbeat)
	defer heartbeat.Stop()
	if !stream.write("retry: 5000\n\n") {
		return
	}
	for last := -1; ; {
		pending := storage.PendingMeasurements()
		if pending == 0 {
			// The client closes its EventSource on "complete" and reloads once.
			stream.send("complete", 0)
			return
		}
		if pending != last && !stream.send("progress", pending) {
			return
		}
		last = pending
		if !stream.wait(request, wake, heartbeat.C, lifetime.C) {
			return
		}
	}
}

// wait blocks until progress may have changed; false ends the stream.
func (stream measurementStream) wait(request *http.Request, wake <-chan struct{}, heartbeat <-chan time.Time, lifetime <-chan time.Time) bool {
	select {
	case <-wake:
		return true
	case <-heartbeat:
		return stream.write(": keep-alive\n\n")
	case <-lifetime:
		return false
	case <-request.Context().Done():
		return false
	}
}
