package app

import (
	"context"
	"errors"
	"log/slog"
	"testing"
	"testing/synctest"
	"time"
)

func TestSyncRunHeartbeatRecoversBeforeLeaseExpires(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		attempts := 0
		err := superviseSyncRunLease(t.Context(), time.Now(), func(ctx context.Context) (bool, error) {
			attempts++
			switch attempts {
			case 1:
				<-ctx.Done()
				return false, ctx.Err()
			case 2:
				return true, nil
			default:
				// The row no longer belongs to this run. Stop immediately.
				return false, nil
			}
		}, slog.New(slog.DiscardHandler))
		if !errors.Is(err, errRunLeaseLost) || attempts != 3 {
			t.Fatalf("attempts = %d, error = %v", attempts, err)
		}
	})
}

func TestSyncRunHeartbeatStopsAfterUnconfirmedLeaseExpires(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		started := time.Now()
		err := superviseSyncRunLease(t.Context(), started, func(ctx context.Context) (bool, error) {
			<-ctx.Done()
			return false, ctx.Err()
		}, slog.New(slog.DiscardHandler))
		if elapsed := time.Since(started); !errors.Is(err, errRunLeaseLost) || elapsed != syncRunLease {
			t.Fatalf("elapsed = %s, error = %v", elapsed, err)
		}
	})
}

func TestSyncRunHeartbeatStopsOnShutdownDuringRetry(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		ctx, stop := context.WithCancel(t.Context())
		defer stop()
		attempts := 0
		go func() {
			time.Sleep(3 * syncRunHeartbeatInterval / 2)
			stop()
		}()
		err := superviseSyncRunLease(ctx, time.Now(), func(ctx context.Context) (bool, error) {
			attempts++
			<-ctx.Done()
			return false, ctx.Err()
		}, slog.New(slog.DiscardHandler))
		if err != nil || attempts != 1 {
			t.Fatalf("attempts = %d, error = %v", attempts, err)
		}
	})
}
