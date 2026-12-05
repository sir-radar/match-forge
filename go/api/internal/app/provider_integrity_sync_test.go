package app

import (
	"slices"
	"testing"
)

func TestProviderIntegrityRunsOneReadOnlyAssessment(t *testing.T) {
	args, err := syncCommandArgs(SyncRequest{Type: SyncProviderIntegrity,
		HistoryProvider: "openfootball", AssessmentKind: "VERIFICATION"})
	if err != nil {
		t.Fatal(err)
	}
	want := []string{".tools/bin/uv", "run", "python", "-m", "football.product.cli",
		"provider-integrity", "assess", "--provider", "openfootball", "--kind", "VERIFICATION",
		"--actor", "sync:provider-integrity"}
	if !slices.Equal(args, want) {
		t.Fatalf("args = %v, want %v", args, want)
	}
	if _, ok := syncSchemaProbes[SyncProviderIntegrity]; !ok {
		t.Fatal("provider integrity runs must wait for their migration")
	}
	if !slices.Contains(historySyncTypes, SyncProviderIntegrity) {
		t.Fatal("provider integrity runs must be listed in sync history")
	}
}

func TestProviderIntegrityRefusesUnknownProvidersAndKinds(t *testing.T) {
	for _, request := range []SyncRequest{
		{Type: SyncProviderIntegrity, HistoryProvider: "fotmob", AssessmentKind: "FULL"},
		{Type: SyncProviderIntegrity, HistoryProvider: "openfootball", AssessmentKind: "TRIAL"},
		{Type: SyncProviderIntegrity, HistoryProvider: "openfootball"},
		{Type: SyncProviderIntegrity, HistoryProvider: "openfootball", AssessmentKind: "FULL; rm"},
	} {
		if args, err := syncCommandArgs(request); err == nil {
			t.Fatalf("%+v accepted as %v", request, args)
		}
	}
}
