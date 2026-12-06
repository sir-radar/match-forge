package app

import (
	"context"
	"fmt"
	"testing"
	"time"
)

// A copy hidden by a governed duplicate decision keeps its provider events; the served
// fixture shows them, unless an exact mapping routes that native to another fixture.
func TestServingDatabaseLiveFixtureReadsHiddenCopyResources(t *testing.T) {
	pool := servingDatabasePool(t)
	ctx := context.Background()
	competition, home, away, season := seedServingFixtureIdentities(t, pool, "Hidden copy resources")
	kickoff := time.Date(2032, 2, 7, 15, 0, 0, 0, time.UTC)
	survivor := seedFixtureForSeason(t, pool, competition, home, away, season, kickoff)
	copyFixture := seedFixtureForSeason(t, pool, competition, home, away, season, kickoff.Add(24*time.Hour))
	other := seedFixtureForSeason(t, pool, competition, home, away, season, kickoff.Add(-90*24*time.Hour))
	providerID, snapshot := seedFixtureRepairSource(t, pool)
	mustExec(t, pool, `INSERT INTO football.fixture_identity_resolutions(
		canonical_real_fixture_id,member_fixture_id,representative_fixture_id,resolution_status,
		resolution_reason,evidence_json,evidence_sha256,resolution_version,created_at)
		VALUES($1,$2,$1,'DUPLICATE_RESOLVED','Owner reported the same real match','{}',
		       repeat('b',64),'OwnerFixtureDuplicateV1:test',now())`, survivor, copyFixture)
	var routed string
	if err := pool.QueryRow(ctx, `SELECT successor_fixture_id::text FROM football.product_fixture_successors
		WHERE member_fixture_id=$1`, copyFixture).Scan(&routed); err != nil || routed != survivor {
		t.Fatalf("copy not routed to survivor: %q %v", routed, err)
	}
	native := fmt.Sprintf("hidden-%d", time.Now().UnixNano())
	mustExec(t, pool, `INSERT INTO football.product_provider_resource_observations(
		semantic_sha256,provider_code,provider_match_id,canonical_fixture_id,resource_type,
		availability_status,source_snapshot_id,source_checksum,observed_at,
		point_in_time_eligibility,payload,last_fetched_at)
		VALUES(encode(sha256(convert_to($1,'UTF8')),'hex'),'fixture_repair_test',$1,$2,
		       'NORMALIZED_EVENTS','AVAILABLE',$3,repeat('c',64),now(),'ELIGIBLE',
		       '{"events":[{"id":"goal-1","type":"GOAL","minute":12}]}',now())`,
		native, copyFixture, snapshot)
	store := NewPostgresProductStore(pool)
	live, err := store.LiveFixture(ctx, survivor)
	if err != nil {
		t.Fatal(err)
	}
	if len(live.Events) != 1 || live.Events[0].ID != "goal-1" {
		t.Fatalf("hidden copy events not served: %+v", live.Events)
	}
	// Mapped exactly to another served fixture, the native is no longer this match's.
	seedFixtureRepairMapping(t, pool, providerID, snapshot, native, other)
	live, err = store.LiveFixture(ctx, survivor)
	if err != nil {
		t.Fatal(err)
	}
	if len(live.Events) != 0 {
		t.Fatalf("contested hidden copy events served: %+v", live.Events)
	}
}
