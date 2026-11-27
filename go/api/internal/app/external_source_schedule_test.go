package app

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
)

func TestExternalSourceRecoveryDatabase(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	tx, err := pool.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = tx.Rollback(ctx) }()
	now := time.Date(2026, time.November, 28, 10, 0, 0, 0, time.UTC)
	if _, err = tx.Exec(ctx, `
		UPDATE football.external_source_settings SET schedule_hour=NULL,
		    lifecycle=CASE WHEN source_code IN ('r2bet','tips1960','slybet','matchoutlook')
				THEN lifecycle ELSE 'PAUSED' END
		WHERE lifecycle='ACTIVE' AND engine IN ('CUSTOM','DECLARATIVE');
		INSERT INTO football.external_prediction_collection_attempts
			(source_code,prediction_date,source_page,status,attempted,parsed,collected_at)
		VALUES
			('r2bet','2026-11-27','','TRANSPORT_FAILED',true,0,'2026-11-27 18:00Z'),
			('r2bet','2026-11-27','','ENABLED',true,3,'2026-11-27 18:30Z'),
			('matchoutlook','2026-11-27','','TRANSPORT_FAILED',true,0,'2026-11-28 08:30Z'),
			('matchoutlook','2026-11-27','','TRANSPORT_FAILED',true,0,'2026-11-28 09:10Z'),
			('tips1960','2026-11-28','','NOT_YET_PUBLISHED',false,0,'2026-11-28 09:20Z'),
			('slybet','2026-11-27','','TRANSPORT_FAILED',true,0,'2026-11-27 11:00Z'),
			('slybet','2026-11-28','','ROBOTS_DENIED',true,0,'2026-11-28 08:00Z');
	`); err != nil {
		t.Fatal(err)
	}
	checkExternalRecoverySelection(t, tx, now, "", "tips1960", "2026-11-28")
	checkExternalRecoverySelection(t, tx, now, "2026-11-27", "", "")
	checkExternalRecoverySelection(t, tx, now.Add(15*time.Minute), "2026-11-27", "matchoutlook", "2026-11-27")
	items, err := readExternalCollectionRecovery(ctx, tx, "matchoutlook", now)
	if err != nil || len(items) != 1 || !validExternalRetry(items[0], now) {
		t.Fatalf("recovery state: %+v, %v", items, err)
	}
}

func checkExternalRecoverySelection(t *testing.T, tx pgx.Tx, at time.Time, retryDay, wantSource, wantDay string) {
	t.Helper()
	var source, day string
	err := tx.QueryRow(context.Background(), externalCollectionSchedule, at, retryDay).Scan(&source, &day)
	if wantSource == "" && errors.Is(err, pgx.ErrNoRows) {
		return
	}
	if err != nil || source != wantSource || day != wantDay {
		t.Fatalf("schedule at %s for %q returned %q %q, %v", at, retryDay, source, day, err)
	}
}

func validExternalRetry(item ExternalCollectionRecovery, now time.Time) bool {
	return item.RetryCount == 1 && !item.RetryAt.Before(now.Add(10*time.Minute)) &&
		item.RetryAt.Before(now.Add(15*time.Minute))
}
