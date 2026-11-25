package app

import (
	"context"
	"time"
)

// The short probe detects an interruption without changing the steady-state
// polling schedules. PostgreSQL grants and expires the worker leases.
const liveRecoveryProbeInterval = 2 * time.Second

type liveRecoveryWatch struct {
	last    time.Time
	pending string
}

func (watch *liveRecoveryWatch) observe(now time.Time, databaseReady bool) string {
	// UTC strips the monotonic reading. On hosts where monotonic time stops
	// during suspend, the wall interval still includes the time spent asleep.
	if !watch.last.IsZero() && now.UTC().Sub(watch.last.UTC()) >= 2*liveRecoveryProbeInterval {
		watch.pending = "host_gap"
	}
	watch.last = now
	if !databaseReady {
		if watch.pending == "" {
			watch.pending = "database_restored"
		}
		return ""
	}
	reason := watch.pending
	watch.pending = ""
	return reason
}

func (application *App) startLiveRecoveryWatch(ctx context.Context) (<-chan struct{}, <-chan struct{}) {
	runner, durable := application.syncRunner.(*CommandSyncRunner)
	liveEnabled := application.config.OperationalSyncInterval > 0 && len(operationalProviderTypes(application.config)) > 0
	if !durable || (!liveEnabled && application.config.ResultRecoveryInterval <= 0) {
		return nil, nil
	}
	liveWake, resultWake := make(chan struct{}, 1), make(chan struct{}, 1)
	go application.runLiveRecoveryWatch(ctx, runner.pool.Ping, liveWake, resultWake)
	return liveWake, resultWake
}

func (application *App) runLiveRecoveryWatch(
	ctx context.Context, databasePing func(context.Context) error, liveWake, resultWake chan<- struct{},
) {
	watch := liveRecoveryWatch{}
	ticker := time.NewTicker(liveRecoveryProbeInterval)
	defer ticker.Stop()
	for ctx.Err() == nil {
		now := time.Now()
		probe, cancel := context.WithTimeout(ctx, defaultDependencyWait)
		err := databasePing(probe)
		cancel()
		if reason := watch.observe(now, err == nil); reason != "" && ctx.Err() == nil {
			application.logger.Info("live synchronization catch-up requested", "reason", reason)
			signalLiveRecovery(liveWake)
			signalLiveRecovery(resultWake)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func signalLiveRecovery(wake chan<- struct{}) {
	select {
	case wake <- struct{}{}:
	default:
	}
}
