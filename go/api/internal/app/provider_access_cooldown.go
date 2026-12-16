package app

import (
	"context"
	"time"

	"github.com/jackc/pgx/v5"
)

// A provider that answers 401 or 403 has withdrawn access; retrying every
// scheduler tick only repeats the refusal. After accessDeniedThreshold
// consecutive refusals, scheduled starts wait an exponentially growing
// cooldown (capped). Manual starts are unaffected, and one success resets it.
// Access is never bypassed: the source stays stopped until it answers again.
const (
	accessDeniedThreshold   = 3
	accessDeniedBaseBackoff = 15 * time.Minute
	accessDeniedMaxBackoff  = 6 * time.Hour
)

// recentFinishedRuns lists the newest finished runs of a sync type.
const recentFinishedRuns = `
SELECT finished_at, status = 'FAILED' AND coalesce(error_message, '') ~ '(http_status=|PitchAPI HTTP )(401|403)|SoccerVital refused|BTFScores refused'
FROM football.product_sync_runs
WHERE sync_type = $1 AND finished_at IS NOT NULL AND status IN ('SUCCEEDED', 'FAILED')
ORDER BY finished_at DESC
LIMIT 64`

type finishedRun struct {
	finishedAt time.Time
	denied     bool
}

// accessDeniedStreak counts the newest consecutive refusals and when the newest finished.
func accessDeniedStreak(runs []finishedRun) (int, time.Time) {
	streak := 0
	for streak < len(runs) && runs[streak].denied {
		streak++
	}
	if streak == 0 {
		return 0, time.Time{}
	}
	return streak, runs[0].finishedAt
}

// accessDeniedBackoff is the wait after streak consecutive refusals.
func accessDeniedBackoff(streak int) time.Duration {
	if streak < accessDeniedThreshold {
		return 0
	}
	backoff := accessDeniedBaseBackoff
	for i := accessDeniedThreshold; i < streak && backoff < accessDeniedMaxBackoff; i++ {
		backoff *= 2
	}
	return min(backoff, accessDeniedMaxBackoff)
}

// providerAccessCoolingUntil reports when a scheduled start of syncType may run
// again; the zero time means now.
func providerAccessCoolingUntil(
	ctx context.Context, db rowsQuerier, syncType SyncType, now time.Time,
) (time.Time, error) {
	rows, err := db.Query(ctx, recentFinishedRuns, string(syncType))
	if err != nil {
		return time.Time{}, err
	}
	runs, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (finishedRun, error) {
		var run finishedRun
		return run, row.Scan(&run.finishedAt, &run.denied)
	})
	if err != nil {
		return time.Time{}, err
	}
	return coolingUntil(runs, now), nil
}

func coolingUntil(runs []finishedRun, now time.Time) time.Time {
	streak, last := accessDeniedStreak(runs)
	until := last.Add(accessDeniedBackoff(streak))
	if streak == 0 || !until.After(now) {
		return time.Time{}
	}
	return until
}

type rowsQuerier interface {
	Query(context.Context, string, ...any) (pgx.Rows, error)
}
