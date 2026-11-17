package storage

import (
	"context"
	"encoding/json"
	"math"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// WALObservation records PostgreSQL measurements; archive activity alone never proves PITR.
type WALObservation struct {
	ObservedAt           time.Time  `json:"observed_at"`
	StatsReset           *time.Time `json:"stats_reset"`
	ActiveBytes          int64      `json:"active_bytes"`
	GeneratedBytes       int64      `json:"generated_bytes"`
	GenerationPerDay     *int64     `json:"generated_bytes_per_day,omitempty"`
	ActiveGrowthPerDay   *int64     `json:"active_growth_bytes_per_day,omitempty"`
	MinWALBytes          int64      `json:"min_wal_bytes"`
	MaxWALBytes          int64      `json:"max_wal_bytes_soft_limit"`
	KeepWALBytes         int64      `json:"wal_keep_bytes"`
	MaxSlotKeepBytes     int64      `json:"max_slot_wal_keep_bytes"`
	ArchiveMode          string     `json:"archive_mode"`
	ArchiveMethod        string     `json:"archive_method"`
	ArchiveStatus        string     `json:"archive_status"`
	ArchiveBacklog       int64      `json:"archive_backlog"`
	ArchiveFailures      int64      `json:"archive_failures"`
	LastArchive          *time.Time `json:"last_archive_at"`
	LastArchiveFailure   *time.Time `json:"last_archive_failure_at"`
	Slots                int64      `json:"replication_slots"`
	InactiveRetaining    int64      `json:"inactive_retaining_slots"`
	AtRiskSlots          int64      `json:"at_risk_slots"`
	MaxSlotRetainedBytes int64      `json:"max_slot_retained_bytes"`
}

const observeWAL = `
WITH settings AS (
 SELECT current_setting('archive_mode') AS mode,
 CASE
   WHEN current_setting('archive_library',true) NOT IN ('','(disabled)') THEN 'LIBRARY'
   WHEN current_setting('archive_command',true) NOT IN ('','(disabled)') THEN 'COMMAND'
   ELSE 'NONE' END AS method,
 CASE WHEN pg_is_in_recovery() THEN pg_last_wal_replay_lsn() ELSE pg_current_wal_lsn() END AS lsn
)
SELECT clock_timestamp(), w.stats_reset,
 (SELECT COALESCE(sum(size),0)::bigint FROM pg_ls_waldir() WHERE name ~ '^[0-9A-F]{24}$'),
 w.wal_bytes::bigint, pg_size_bytes(current_setting('min_wal_size')),
 pg_size_bytes(current_setting('max_wal_size')), pg_size_bytes(current_setting('wal_keep_size')),
 pg_size_bytes(current_setting('max_slot_wal_keep_size')), s.mode, s.method,
 CASE WHEN s.mode='off' THEN 0 ELSE (
  SELECT count(*) FROM pg_ls_archive_statusdir() WHERE name LIKE '%.ready'
 ) END,
 a.failed_count, a.last_archived_time, a.last_failed_time,
 r.slots, r.inactive, r.at_risk, r.retained
FROM settings s, pg_stat_wal w, pg_stat_archiver a,
 LATERAL (
  SELECT count(*) AS slots, count(*) FILTER (WHERE NOT active AND restart_lsn IS NOT NULL) AS inactive,
   count(*) FILTER (WHERE wal_status IN ('unreserved','lost')) AS at_risk,
   COALESCE(max(greatest(0,pg_wal_lsn_diff(s.lsn,restart_lsn)))
     FILTER (WHERE restart_lsn IS NOT NULL),0)::bigint AS retained
  FROM pg_replication_slots
 ) r
`

func sampleWAL(ctx context.Context, pool *pgxpool.Pool) (WALObservation, error) {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	var w WALObservation
	err := pool.QueryRow(ctx, observeWAL).Scan(
		&w.ObservedAt, &w.StatsReset, &w.ActiveBytes, &w.GeneratedBytes,
		&w.MinWALBytes, &w.MaxWALBytes, &w.KeepWALBytes, &w.MaxSlotKeepBytes,
		&w.ArchiveMode, &w.ArchiveMethod, &w.ArchiveBacklog, &w.ArchiveFailures,
		&w.LastArchive, &w.LastArchiveFailure, &w.Slots, &w.InactiveRetaining, &w.AtRiskSlots,
		&w.MaxSlotRetainedBytes,
	)
	w.ArchiveStatus = w.archiveStatus()
	return w, err
}

func (w WALObservation) archiveStatus() string {
	switch {
	case w.ArchiveMode == "off":
		return "DISABLED"
	case w.ArchiveMethod == "NONE":
		return "NOT_CONFIGURED"
	case w.LastArchiveFailure != nil && (w.LastArchive == nil || w.LastArchiveFailure.After(*w.LastArchive)):
		return "FAILING"
	case w.ArchiveBacklog > 0:
		return "PENDING"
	case w.LastArchive == nil:
		return "NOT_OBSERVED"
	default:
		return "ARCHIVING_OBSERVED"
	}
}

func (w *WALObservation) compare(previous *WALObservation) {
	if previous == nil || w.StatsReset == nil || previous.StatsReset == nil ||
		!w.StatsReset.Equal(*previous.StatsReset) || w.GeneratedBytes < previous.GeneratedBytes {
		return
	}
	days := w.ObservedAt.Sub(previous.ObservedAt).Hours() / 24
	if days > 0 {
		w.GenerationPerDay = walRate(w.GeneratedBytes-previous.GeneratedBytes, days)
		w.ActiveGrowthPerDay = walRate(w.ActiveBytes-previous.ActiveBytes, days)
	}
}

func walRate(bytes int64, days float64) *int64 {
	rate := float64(bytes) / days
	if rate >= float64(math.MaxInt64) || rate <= float64(math.MinInt64) {
		return nil
	}
	return bytesPtr(int64(rate))
}

func (c *maintenanceContext) sampleWAL(ctx context.Context) error {
	w, err := sampleWAL(ctx, c.m.Pool)
	if err != nil {
		c.add(Finding{Task: "wal", Severity: SeverityWarning, Message: "PostgreSQL WAL could not be measured"})
		return nil // Keep independent storage checks available.
	}
	c.wal = &w
	return nil
}

func (c *maintenanceContext) walFindings() {
	if c.wal == nil {
		return
	}
	w, policy := c.wal, c.m.Policy.Maintenance
	measurements := []struct {
		value     *int64
		threshold int64
		message   string
	}{
		{&w.ActiveBytes, policy.WALActiveWarningBytes, "Active WAL exceeds the approved storage warning"},
		{&w.MaxSlotRetainedBytes, policy.WALSlotWarningBytes, "A replication slot retains excessive WAL"},
		{w.GenerationPerDay, policy.WALGenerationWarningBytesPerDay, "WAL generation exceeds the approved daily warning"},
	}
	for _, measurement := range measurements {
		if measurement.threshold > 0 && measurement.value != nil && *measurement.value > measurement.threshold {
			c.add(Finding{Task: "wal", Severity: SeverityWarning, Bytes: measurement.value, Message: measurement.message})
		}
	}
	for _, finding := range w.dependencyFindings() {
		c.add(finding)
	}
}

func (w WALObservation) dependencyFindings() []Finding {
	var findings []Finding
	if w.ActiveBytes > w.MaxWALBytes {
		findings = append(findings, Finding{Task: "wal", Severity: SeverityInfo, Bytes: &w.ActiveBytes,
			Message: "Active WAL exceeds PostgreSQL max_wal_size, a soft checkpoint target"})
	}
	if w.InactiveRetaining > 0 || w.AtRiskSlots > 0 {
		findings = append(findings, Finding{Task: "wal", Severity: SeverityWarning, Bytes: &w.MaxSlotRetainedBytes,
			Message: "Inactive or at-risk replication slots need operator review; no slots were changed"})
	}
	if w.ArchiveMode != "off" {
		findings = append(findings, w.archiveFinding())
	}
	return findings
}

func (w WALObservation) archiveFinding() Finding {
	message := "Archiving is configured; verify physical backup and WAL continuity before claiming PITR"
	severity := SeverityInfo
	switch w.ArchiveStatus {
	case "NOT_CONFIGURED", "FAILING":
		message = "WAL archive is failing or has no configured destination; archive expiration is unsafe"
		severity = SeverityCritical
	case "PENDING", "NOT_OBSERVED":
		message = "WAL archive progress is unverified; inspect the destination and archive backlog"
		severity = SeverityWarning
	}
	return Finding{Task: "wal_archive", Severity: severity, Message: message}
}

// LatestWAL reads the last stored sample so Admin refreshes do not scan pg_wal.
func LatestWAL(ctx context.Context, pool *pgxpool.Pool) *WALObservation {
	ctx, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	var raw []byte
	err := pool.QueryRow(ctx, `
		SELECT measures->'wal' FROM football.storage_maintenance_runs
		WHERE cadence='DAILY' AND measures ? 'wal' ORDER BY started_at DESC LIMIT 1
	`).Scan(&raw)
	var w WALObservation
	if err != nil || json.Unmarshal(raw, &w) != nil || w.ObservedAt.IsZero() {
		return nil
	}
	return &w
}
