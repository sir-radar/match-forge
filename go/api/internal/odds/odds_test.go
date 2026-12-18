package odds

import (
	"context"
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
}

func (f *fakeProvider) FetchSoccerDayOdds(_ context.Context, _, _ time.Time, _ bool) (DayOddsSnapshot, error) {
	f.calls.Add(1)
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
	cp := NewCachedProvider(up, nil, "", 5*time.Minute, nil)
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
