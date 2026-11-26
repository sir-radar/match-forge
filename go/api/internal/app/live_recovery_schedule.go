package app

import (
	"context"
	"net"
	"time"
)

// The short probe detects an interruption without changing the steady-state
// polling schedules. PostgreSQL grants and expires the worker leases.
const liveRecoveryProbeInterval = 2 * time.Second

type liveRecoveryWatch struct {
	last      time.Time
	pending   string
	addresses map[string]struct{}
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

// observeAddresses queues recovery when an active interface gains an address.
// It never sends a provider probe or publishes the host's addresses.
func (watch *liveRecoveryWatch) observeAddresses(addresses map[string]struct{}) {
	if watch.addresses != nil && watch.pending == "" {
		for address := range addresses {
			if _, wasActive := watch.addresses[address]; !wasActive {
				watch.pending = "network_reattached"
				break
			}
		}
	}
	watch.addresses = addresses
}

func liveRecoveryAddresses() (map[string]struct{}, error) {
	interfaces, err := net.Interfaces()
	if err != nil {
		return nil, err
	}
	addresses := make(map[string]struct{})
	for _, network := range interfaces {
		const active = net.FlagUp | net.FlagRunning
		if network.Flags&active != active || network.Flags&net.FlagLoopback != 0 {
			continue
		}
		assigned, err := network.Addrs()
		if err != nil {
			return nil, err
		}
		for _, address := range assigned {
			if host, ok := address.(*net.IPNet); ok && host.IP.IsGlobalUnicast() {
				addresses[network.Name+"/"+host.IP.String()] = struct{}{}
			}
		}
	}
	return addresses, nil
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
		if addresses, err := liveRecoveryAddresses(); err == nil {
			watch.observeAddresses(addresses)
		}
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
