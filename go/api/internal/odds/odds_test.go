package odds

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func floatPtr(v float64) *float64 { return &v }

func TestNormalizeMarketSelectionCanonicalAndExcluded(t *testing.T) {
	cases := []struct {
		name      string
		marketKey string
		outcome   OutcomeOdds
		wantOK    bool
		wantMID   string
		wantSel   string
	}{
		{"1x2 home", "h2h", OutcomeOdds{Name: "Home", Side: "home", Price: 1.85}, true, "RESULT_1X2", "HOME"},
		{"1x2 draw", "h2h", OutcomeOdds{Name: "Draw", Side: "draw", Price: 3.40}, true, "RESULT_1X2", "DRAW"},
		{"1x2 away", "h2h", OutcomeOdds{Name: "Away", Side: "away", Price: 4.10}, true, "RESULT_1X2", "AWAY"},
		{"dc 1x", "double_chance", OutcomeOdds{Name: "1X", Price: 1.25}, true, "DOUBLE_CHANCE", "HOME_OR_DRAW"},
		{"dnb home", "draw_no_bet", OutcomeOdds{Name: "Home", Side: "home", Price: 1.40}, true, "DRAW_NO_BET", "HOME"},
		{"btts yes", "btts", OutcomeOdds{Name: "Yes", Price: 1.75}, true, "BTTS", "YES"},
		{"ou 2.5 over", "over_under", OutcomeOdds{Name: "Over 2.5", Side: "over", Point: floatPtr(2.5), Unit: "goals", Price: 1.80}, true, "TOTAL_GOALS_2_5", "OVER"},
		{"ou non-goal rejected", "over_under", OutcomeOdds{Name: "Over 9.5", Side: "over", Point: floatPtr(9.5), Unit: "corners", Price: 1.90}, false, "", ""},
		{"ah home -1.5", "handicap", OutcomeOdds{Side: "home", Point: floatPtr(-1.5), Unit: "goals", Price: 2.00}, true, "ASIAN_GOAL_HANDICAP", "HOME_-1.5"},
		{"ah away +1.5 maps to -1.5", "handicap", OutcomeOdds{Side: "away", Point: floatPtr(1.5), Unit: "goals", Price: 1.80}, true, "ASIAN_GOAL_HANDICAP", "AWAY_-1.5"},
		{"team goals home u3.5", "team_total_home", OutcomeOdds{Side: "under", Point: floatPtr(3.5), Unit: "goals", Price: 1.18}, true, "TEAM_GOALS", "HOME_UNDER_3_5"},
		{"team goals away o1.5", "team_total_away", OutcomeOdds{Side: "over", Point: floatPtr(1.5), Unit: "goals", Price: 2.40}, true, "TEAM_GOALS", "AWAY_OVER_1_5"},
		{"excl total 0", "excluded_total_goals", OutcomeOdds{Name: "0", Price: 1.09, Period: "ft"}, true, "EXCLUDED_TOTAL_GOALS", "NOT_0"},
		{"excl total 5+", "excluded_total_goals", OutcomeOdds{Name: "5+", Price: 1.23, Period: "ft"}, true, "EXCLUDED_TOTAL_GOALS", "NOT_5_PLUS"},
		{"excl total 1h rejected", "excluded_total_goals", OutcomeOdds{Name: "0", Price: 1.24, Period: "1h"}, false, "", ""},
		{"excl home 2", "excluded_home_goals", OutcomeOdds{Name: "2", Price: 1.29, Period: "ft"}, true, "EXCLUDED_HOME_GOALS", "NOT_2"},
		{"excl home 3+", "excluded_home_goals", OutcomeOdds{Name: "3+", Price: 1.60, Period: "ft"}, true, "EXCLUDED_HOME_GOALS", "NOT_3_PLUS"},
		{"excl away 0", "excluded_away_goals", OutcomeOdds{Name: "0", Price: 1.61, Period: "ft"}, true, "EXCLUDED_AWAY_GOALS", "NOT_0"},
		{"excl away 3+", "excluded_away_goals", OutcomeOdds{Name: "3+", Price: 1.03, Period: "ft"}, true, "EXCLUDED_AWAY_GOALS", "NOT_3_PLUS"},
		{"invalid odds rejected", "h2h", OutcomeOdds{Side: "home", Price: 1.00}, false, "", ""},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			mid, sel, ok := NormalizeMarketSelection(tc.marketKey, tc.outcome)
			if ok != tc.wantOK || mid != tc.wantMID || sel != tc.wantSel {
				t.Fatalf("got (%q, %q, %v), want (%q, %q, %v)", mid, sel, ok, tc.wantMID, tc.wantSel, tc.wantOK)
			}
		})
	}
}

type fakeProvider struct {
	calls  atomic.Int32
	health ProviderHealth
	fetch  func(context.Context) (DayOddsSnapshot, error)
}

func (f *fakeProvider) FetchSoccerDayOdds(ctx context.Context, _, _ time.Time, _ bool) (DayOddsSnapshot, error) {
	f.calls.Add(1)
	if f.fetch != nil {
		return f.fetch(ctx)
	}
	return DayOddsSnapshot{
		Provider:  "fake",
		Bookmaker: BookmakerSportyBetNG,
		Region:    DefaultRegion,
		FetchedAt: time.Now().UTC(),
	}, nil
}

func (f *fakeProvider) Health() ProviderHealth { return f.health }

func TestCachedProviderTTLCooldownAndHealth(t *testing.T) {
	up := &fakeProvider{health: ProviderHealth{Provider: "fake", Healthy: true, Status: StatusOK}}
	cp := NewCachedProvider(up, nil, "", 5*time.Minute, time.Hour, nil)
	now := time.Date(2026, 12, 18, 20, 0, 0, 0, time.UTC)
	cp.now = func() time.Time { return now }

	s1, err := cp.FetchSoccerDayOdds(context.Background(), now, now.Add(24*time.Hour), false)
	if err != nil || s1.Cached {
		t.Fatalf("first call should miss cache: err=%v cached=%v", err, s1.Cached)
	}
	s2, err := cp.FetchSoccerDayOdds(context.Background(), now, now.Add(24*time.Hour), false)
	if err != nil || !s2.Cached || up.calls.Load() != 1 {
		t.Fatalf("second call should hit cache: err=%v cached=%v calls=%d", err, s2.Cached, up.calls.Load())
	}
	if !cp.Health().Healthy {
		t.Fatalf("expected Health() passthrough to report healthy")
	}
}

func TestCachedProviderSurvivesOutageAndRecovers(t *testing.T) {
	now := time.Date(2026, 12, 19, 12, 0, 0, 0, time.UTC)
	var outage error
	var events []EventOdds
	partial := false
	up := &fakeProvider{}
	up.fetch = func(context.Context) (DayOddsSnapshot, error) {
		return DayOddsSnapshot{FetchedAt: now, Events: events, Partial: partial}, outage
	}
	cp := NewCachedProvider(up, nil, "", 10*time.Minute, 6*time.Hour, nil)
	cp.now = func() time.Time { return now }
	get := func() (DayOddsSnapshot, error) {
		return cp.FetchSoccerDayOdds(context.Background(), now.Truncate(24*time.Hour), now.Truncate(24*time.Hour).Add(24*time.Hour), true)
	}

	// With nothing cached a timeout is reported as a timeout, and is not retried while cooling down.
	outage = context.DeadlineExceeded
	for range 3 {
		var failure *ProviderError
		if _, err := get(); !errors.As(err, &failure) || failure.Code != CodeTimeout {
			t.Fatalf("expected a timeout error, got %v", err)
		}
	}
	if up.calls.Load() != 1 {
		t.Fatalf("a failing provider must not be retried during the cooldown, got %d calls", up.calls.Load())
	}

	// It recovers by itself once the cooldown ends.
	now, outage = now.Add(time.Minute), nil
	events = []EventOdds{{EventID: "a", LastRead: now}, {EventID: "b", LastRead: now}}
	if snap, err := get(); err != nil || len(snap.Events) != 2 {
		t.Fatalf("expected recovery, got %+v %v", snap, err)
	}

	// A later outage serves the earlier snapshot and says why.
	now, outage = now.Add(20*time.Minute), errors.New("connection refused")
	if snap, err := get(); err != nil || len(snap.Events) != 2 || snap.RefreshError == nil || snap.RefreshError.Code != CodeNetwork {
		t.Fatalf("expected the retained snapshot with the failure, got %+v %v", snap, err)
	}

	// A partial fetch keeps the missing event with its own older read time.
	firstRead := events[1].LastRead
	now, outage, partial = now.Add(time.Minute), nil, true
	events = []EventOdds{{EventID: "a", LastRead: now}}
	if snap, err := get(); err != nil || len(snap.Events) != 2 || !snap.Events[1].LastRead.Equal(firstRead) {
		t.Fatalf("expected the gap to be filled, got %+v %v", snap, err)
	}

	// Nothing older than the staleness limit is ever served.
	now, outage = now.Add(7*time.Hour), errors.New("connection refused")
	if snap, err := get(); err == nil {
		t.Fatalf("expected an error once the snapshot is too old, got %+v", snap)
	}
}

func TestCachedProviderSharesOneFetchAndOutlivesItsCaller(t *testing.T) {
	release := make(chan struct{})
	up := &fakeProvider{}
	up.fetch = func(ctx context.Context) (DayOddsSnapshot, error) {
		select {
		case <-release:
			return DayOddsSnapshot{FetchedAt: time.Now().UTC()}, nil
		case <-ctx.Done():
			return DayOddsSnapshot{}, ctx.Err()
		}
	}
	cp := NewCachedProvider(up, nil, "", time.Minute, time.Hour, nil)
	day := time.Date(2026, 12, 19, 0, 0, 0, 0, time.UTC)

	impatient, cancel := context.WithTimeout(context.Background(), 10*time.Millisecond)
	defer cancel()
	if _, err := cp.FetchSoccerDayOdds(impatient, day, day.Add(24*time.Hour), false); err == nil {
		t.Fatal("expected the impatient caller to give up")
	}
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := cp.FetchSoccerDayOdds(context.Background(), day, day.Add(24*time.Hour), false); err != nil {
				t.Errorf("waiting caller failed: %v", err)
			}
		}()
	}
	close(release)
	wg.Wait()
	if up.calls.Load() != 1 {
		t.Fatalf("expected one upstream fetch, got %d", up.calls.Load())
	}
}
