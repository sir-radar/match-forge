package app

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func buildSnapshotTestFixture(now time.Time) (RecommendedDayInput, RecommendedDayResponse) {
	preKickoff := now.Add(2 * time.Hour)
	postKickoff := now.Add(-15 * time.Minute)
	oddsTime := now.Add(-10 * time.Minute)

	input := RecommendedDayInput{
		Date:          "2026-12-17",
		Timezone:      "Africa/Lagos",
		PolicyVersion: 3,
		Fixtures: []RecommendedFixtureInput{
			{
				PolicyVersion: 3,
				Fixture:       Fixture{ID: "fx-pre", KickoffAt: preKickoff},
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "TEAM_GOALS", Category: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5",
						Probability: 0.985, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-1",
					},
					{
						MarketID: "TOTAL_GOALS_4_5", Category: "TOTAL_GOALS", SelectionKey: "UNDER",
						Probability: 0.94, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-1",
					},
				},
			},
			{
				PolicyVersion: 3,
				Fixture:       Fixture{ID: "fx-post", KickoffAt: postKickoff},
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "RESULT_1X2", Category: "MATCH_RESULT", SelectionKey: "HOME",
						Probability: 0.90, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-2",
					},
				},
			},
			{
				PolicyVersion: 3,
				Fixture:       Fixture{ID: "fx-no-odds", KickoffAt: preKickoff},
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "DOUBLE_CHANCE", Category: "MATCH_RESULT", SelectionKey: "HOME_OR_DRAW",
						Probability: 0.88, ThresholdPct: 80, ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-3",
					},
				},
			},
		},
	}

	resp := RecommendedDayResponse{
		Fixtures: []RecommendedFixtureCard{
			{
				Fixture: Fixture{ID: "fx-pre", KickoffAt: preKickoff},
				Selections: []RecommendedSelection{
					{
						MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5",
						RankPosition: 1, DecimalOdds: 1.08, BookmakerKey: "sportybet_ng", OddsUpdatedAt: oddsTime,
					},
				},
			},
		},
		FeaturePicks: []RecommendedFeaturePick{
			{
				FeatureKey: "TEAM_GOALS",
				Fixture:    Fixture{ID: "fx-pre", KickoffAt: preKickoff},
				Selection: RecommendedSelection{
					MarketID: "TEAM_GOALS", SelectionKey: "AWAY_UNDER_4_5",
					Probability: 0.985, ThresholdPct: 80,
					ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "fc-1",
					RankPosition: 1, DecimalOdds: 1.08, BookmakerKey: "sportybet_ng", OddsUpdatedAt: oddsTime,
				},
			},
		},
		ProbabilityOnlyFixtures: []ProbabilityOnlyFixture{
			{Fixture: Fixture{ID: "fx-no-odds", KickoffAt: preKickoff}, ReasonCode: "FIXTURE_NOT_COVERED"},
		},
	}
	return input, resp
}

func TestBuildRecommendedDecisionSnapshotsPreKickoffSelectedAndRejected(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	input, resp := buildSnapshotTestFixture(now)

	snaps := BuildRecommendedDecisionSnapshots(input, resp, now)
	if len(snaps) != 4 {
		t.Fatalf("expected 4 pre-kickoff snapshots, got %d", len(snaps))
	}
	assertSelectedStandardSnapshot(t, snaps[0], 1.08)
	if snaps[1].DecisionStatus != decisionStatusRejected || *snaps[1].RejectionReason != "NOT_SELECTED_IN_TOP_TWO" {
		t.Fatalf("expected second snapshot rejected as NOT_SELECTED_IN_TOP_TWO, got %+v", snaps[1])
	}
	if snaps[2].DecimalOdds != nil || *snaps[2].RejectionReason != "FIXTURE_NOT_COVERED" {
		t.Fatalf("expected third snapshot nil odds and FIXTURE_NOT_COVERED, got %+v", snaps[2])
	}
	if snaps[3].StrategyID != strategyFeaturePickID || snaps[3].DecisionStatus != decisionStatusSelected {
		t.Fatalf("expected fourth snapshot ONE_PICK_PER_FEATURE, got %+v", snaps[3])
	}
}

func assertSelectedStandardSnapshot(t *testing.T, s RecommendationDecisionSnapshot, wantOdds float64) {
	t.Helper()
	if s.StrategyID != strategyStandardID || s.DecisionStatus != decisionStatusSelected {
		t.Fatalf("expected selected STANDARD snapshot, got %+v", s)
	}
	if s.DecimalOdds == nil || *s.DecimalOdds != wantOdds {
		t.Fatalf("expected odds %v, got %+v", wantOdds, s.DecimalOdds)
	}
}

func TestBuildRecommendedDecisionSnapshotsNewForecastDistinctProvenance(t *testing.T) {
	now := time.Date(2026, 12, 17, 12, 0, 0, 0, time.UTC)
	input, resp := buildSnapshotTestFixture(now)
	snaps1 := BuildRecommendedDecisionSnapshots(input, resp, now)
	input.Fixtures[0].Markets[0].ForecastID = "fc-1-updated"
	snaps2 := BuildRecommendedDecisionSnapshots(input, resp, now)
	if snaps2[0].ProvenanceKey == snaps1[0].ProvenanceKey {
		t.Fatalf("expected updated forecast_id to produce distinct provenance key")
	}
}

type fakeSnapshotRecorder struct {
	mu           sync.Mutex
	failAttempts int
	alwaysFail   bool
	calls        int
	recorded     int
	blockCh      chan struct{}
}

func (f *fakeSnapshotRecorder) RecordRecommendationDecisionSnapshots(
	_ context.Context,
	snapshots []RecommendationDecisionSnapshot,
) (int, error) {
	if f.blockCh != nil {
		<-f.blockCh
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	if f.alwaysFail || f.calls <= f.failAttempts {
		return 0, errors.New("db temporarily unavailable")
	}
	f.recorded += len(snapshots)
	return len(snapshots), nil
}

func TestDecisionSnapshotWriterTransientRetryAndFlush(t *testing.T) {
	rec := &fakeSnapshotRecorder{failAttempts: 1}
	w := NewDecisionSnapshotWriter(rec)
	w.retryDelay = 5 * time.Millisecond

	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			w.Enqueue([]RecommendationDecisionSnapshot{{FixtureID: "fx-1"}})
		}()
	}
	wg.Wait()

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := w.Flush(ctx); err != nil {
		t.Fatalf("flush failed: %v", err)
	}
	st := w.Stats()
	if st.Enqueued != 4 || st.Written != 4 || st.Retried < 1 || st.Failed != 0 {
		t.Fatalf("unexpected writer stats: %+v", st)
	}
}

func TestDecisionSnapshotWriterFailureAndQueueDropAccounting(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()

	fw := NewDecisionSnapshotWriter(&fakeSnapshotRecorder{alwaysFail: true})
	fw.retryDelay = 2 * time.Millisecond
	fw.Enqueue([]RecommendationDecisionSnapshot{{FixtureID: "fx-fail"}})
	_ = fw.Flush(ctx)
	if fst := fw.Stats(); fst.Failed != 1 || fst.Written != 0 {
		t.Fatalf("expected failed=1, written=0, got %+v", fst)
	}

	block := make(chan struct{})
	qw := &DecisionSnapshotWriter{
		recorder:   &fakeSnapshotRecorder{blockCh: block},
		queue:      make(chan []RecommendationDecisionSnapshot, 1),
		done:       make(chan struct{}),
		timeout:    time.Second,
		retryDelay: time.Millisecond,
	}
	var started atomic.Bool
	go func() {
		started.Store(true)
		qw.run()
	}()
	for !started.Load() {
		time.Sleep(time.Millisecond)
	}
	qw.Enqueue([]RecommendationDecisionSnapshot{{FixtureID: "a"}})
	qw.Enqueue([]RecommendationDecisionSnapshot{{FixtureID: "b"}})
	dropped := !qw.Enqueue([]RecommendationDecisionSnapshot{{FixtureID: "c"}})
	close(block)
	_ = qw.Flush(ctx)
	if !dropped || qw.Stats().Dropped == 0 {
		t.Fatalf("expected queue-full drop to be accounted, stats=%+v", qw.Stats())
	}
}

func TestSettleDecisionSnapshotOutcome(t *testing.T) {
	h2, a0, h3, a3 := 2, 0, 3, 3
	odds := 1.25
	cases := []struct {
		name      string
		status    string
		basis     string
		h, a      *int
		wantOK    bool
		wantOut   string
		wantRet   float64
		checkRet  bool
	}{
		{"win", "FINISHED", "REGULATION_90", &h2, &a0, true, "FULL_WIN", 0.25, true},
		{"loss", "FINISHED", "REGULATION_90", &h3, &a3, true, "FULL_LOSS", -1.0, true},
		{"postponed_void", "POSTPONED", "UNKNOWN", nil, nil, true, "VOID", 0.0, true},
		{"scheduled_pending", "SCHEDULED", "UNKNOWN", nil, nil, false, "", 0.0, false},
	}
	for _, tc := range cases {
		out, ret, ok := SettleDecisionSnapshotOutcome("TEAM_GOALS", "AWAY_UNDER_2_5", tc.status, tc.basis, tc.h, tc.a, &odds)
		if ok != tc.wantOK || out != tc.wantOut {
			t.Fatalf("%s: got ok=%v out=%s, want ok=%v out=%s", tc.name, ok, out, tc.wantOK, tc.wantOut)
		}
		if tc.checkRet && (ret == nil || *ret != tc.wantRet) {
			t.Fatalf("%s: got ret=%v, want %v", tc.name, ret, tc.wantRet)
		}
	}
}
