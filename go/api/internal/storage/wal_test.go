package storage

import (
	"testing"
	"time"
)

func TestWALSeparatesGenerationFromActiveDiskGrowth(t *testing.T) {
	now := time.Date(2026, 11, 17, 0, 0, 0, 0, time.UTC)
	reset := now.Add(-72 * time.Hour)
	before := &WALObservation{ObservedAt: now.Add(-24 * time.Hour), StatsReset: &reset, ActiveBytes: 200, GeneratedBytes: 900}
	after := &WALObservation{ObservedAt: now, StatsReset: &reset, ActiveBytes: 60, GeneratedBytes: 1900}
	after.compare(before)
	if after.GenerationPerDay == nil || *after.GenerationPerDay != 1000 ||
		after.ActiveGrowthPerDay == nil || *after.ActiveGrowthPerDay != -140 {
		t.Fatalf("generation and disk growth were not distinguished: %+v", after)
	}
	freshReset := now.Add(-time.Hour)
	resetSample := &WALObservation{ObservedAt: now, StatsReset: &freshReset, GeneratedBytes: 2000}
	resetSample.compare(before)
	if resetSample.GenerationPerDay != nil {
		t.Fatal("rate was calculated across a statistics reset")
	}
}

func TestWALAlertsAboutFailuresAndSlotsWithoutTreatingSoftLimitAsCap(t *testing.T) {
	failed := time.Date(2026, 11, 17, 0, 0, 0, 0, time.UTC)
	w := WALObservation{ArchiveMode: "on", ArchiveMethod: "COMMAND", LastArchiveFailure: &failed,
		ActiveBytes: 1025, MaxWALBytes: 1024, InactiveRetaining: 1}
	w.ArchiveStatus = w.archiveStatus()
	findings := w.dependencyFindings()
	if w.ArchiveStatus != "FAILING" || len(findings) != 3 ||
		findings[0].Severity != SeverityInfo || findings[1].Severity != SeverityWarning ||
		findings[2].Severity != SeverityCritical {
		t.Fatalf("unexpected archive, slot or checkpoint status: %+v", findings)
	}
	w.ArchiveMode = "off"
	if w.archiveStatus() != "DISABLED" || len(w.dependencyFindings()) != 2 {
		t.Fatal("archive state was implied for a disabled archive")
	}
}
