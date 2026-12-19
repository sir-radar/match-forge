package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"football-forecasting/go/api/internal/odds"
)

// memoryDailySnapshotStore is an in-memory dailyRecommendationSnapshotStore for fast,
// deterministic unit, concurrency, and lifecycle testing.
type memoryDailySnapshotStore struct {
	unavailableProductStore
	mu             sync.Mutex
	dayInputs      map[string]RecommendedDayInput
	dayInputCalls  atomic.Int32
	dayInputErr    error
	opStates       map[string]LiveFixtureOperationalState
	snapshotsByKey map[string]*DailyRecommendationSnapshot
	bundlesByKey   map[string]*DailyRecommendationSnapshotBundle
	seq            int
}

func newMemoryDailySnapshotStore() *memoryDailySnapshotStore {
	return &memoryDailySnapshotStore{
		dayInputs:      make(map[string]RecommendedDayInput),
		opStates:       make(map[string]LiveFixtureOperationalState),
		snapshotsByKey: make(map[string]*DailyRecommendationSnapshot),
		bundlesByKey:   make(map[string]*DailyRecommendationSnapshotBundle),
	}
}

func (m *memoryDailySnapshotStore) RecommendedDayData(_ context.Context, filters FixtureFilters) (RecommendedDayInput, error) {
	m.dayInputCalls.Add(1)
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.dayInputErr != nil {
		return RecommendedDayInput{}, m.dayInputErr
	}
	for _, inp := range m.dayInputs {
		if inp.WindowStartUTC.Equal(filters.Start.UTC()) && inp.WindowEndUTC.Equal(filters.End.UTC()) {
			return inp, nil
		}
	}
	for _, inp := range m.dayInputs {
		return inp, nil
	}
	return RecommendedDayInput{}, nil
}

func (m *memoryDailySnapshotStore) key(date, timezone, scope string) string {
	return date + "|" + timezone + "|" + scope
}

func (m *memoryDailySnapshotStore) LoadPublishedDailyRecommendationSnapshot(_ context.Context, date, timezone, scope string) (*DailyRecommendationSnapshotBundle, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	b, ok := m.bundlesByKey[m.key(date, timezone, scope)]
	if !ok {
		return nil, nil
	}
	return cloneSnapshotBundle(b), nil
}

func (m *memoryDailySnapshotStore) LoadActiveDailyRecommendationSnapshotState(_ context.Context, date, timezone, scope string) (*DailyRecommendationSnapshotBundle, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	k := m.key(date, timezone, scope)
	if b, ok := m.bundlesByKey[k]; ok {
		return cloneSnapshotBundle(b), nil
	}
	snap, ok := m.snapshotsByKey[k]
	if !ok {
		return nil, nil
	}
	snapCopy := *snap
	return &DailyRecommendationSnapshotBundle{
		Snapshot:   snapCopy,
		Items:      []DailyRecommendationItem{},
		OddsByItem: map[string]DailyRecommendationOddsState{},
	}, nil
}

func (m *memoryDailySnapshotStore) ClaimDailyRecommendationGeneration(_ context.Context, date, timezone, scope string, now time.Time, staleTimeout time.Duration) (dailySnapshotClaimResult, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	k := m.key(date, timezone, scope)
	if b, ok := m.bundlesByKey[k]; ok {
		return dailySnapshotClaimResult{
			Outcome:    claimOutcomePublished,
			SnapshotID: b.Snapshot.SnapshotID,
			Attempt:    b.Snapshot.GenerationAttempt,
			Bundle:     cloneSnapshotBundle(b),
		}, nil
	}
	snap, exists := m.snapshotsByKey[k]
	nowUTC := now.UTC()
	if !exists {
		m.seq++
		id := fmt.Sprintf("snap-%d", m.seq)
		snap = &DailyRecommendationSnapshot{
			SnapshotID:          id,
			RecommendationDate:  date,
			Timezone:            timezone,
			Scope:               scope,
			GenerationStatus:    SnapshotStatusGenerating,
			GenerationStartedAt: &nowUTC,
			GenerationAttempt:   1,
		}
		m.snapshotsByKey[k] = snap
		return dailySnapshotClaimResult{Outcome: claimOutcomeClaimed, SnapshotID: id, Attempt: 1}, nil
	}
	if snap.GenerationStatus == SnapshotStatusGenerating && snap.GenerationStartedAt != nil && nowUTC.Sub(*snap.GenerationStartedAt) < staleTimeout {
		return dailySnapshotClaimResult{Outcome: claimOutcomeWait, SnapshotID: snap.SnapshotID, Attempt: snap.GenerationAttempt}, nil
	}
	snap.GenerationStatus = SnapshotStatusGenerating
	snap.GenerationStartedAt = &nowUTC
	snap.GenerationAttempt++
	snap.FailureReason = nil
	return dailySnapshotClaimResult{Outcome: claimOutcomeClaimed, SnapshotID: snap.SnapshotID, Attempt: snap.GenerationAttempt}, nil
}

func (m *memoryDailySnapshotStore) PublishDailyRecommendationSnapshot(
	_ context.Context,
	snapshotID string,
	attempt int,
	header DailyRecommendationSnapshot,
	items []DailyRecommendationItem,
	oddsStates []DailyRecommendationOddsState,
) (*DailyRecommendationSnapshotBundle, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	k := m.key(header.RecommendationDate, header.Timezone, header.Scope)
	if existing, ok := m.bundlesByKey[k]; ok {
		return cloneSnapshotBundle(existing), nil
	}
	snap := m.snapshotsByKey[k]
	if snap == nil || snap.SnapshotID != snapshotID || snap.GenerationAttempt != attempt {
		return nil, fmt.Errorf("attempt mismatch")
	}
	header.GenerationStatus = SnapshotStatusPublished
	header.GenerationAttempt = attempt
	*snap = header

	copiedItems := make([]DailyRecommendationItem, len(items))
	oddsByItem := make(map[string]DailyRecommendationOddsState, len(items))
	for i := range items {
		m.seq++
		itemID := fmt.Sprintf("item-%d", m.seq)
		copiedItems[i] = items[i]
		copiedItems[i].ItemID = itemID
		st := oddsStates[i]
		st.ItemID = itemID
		oddsByItem[itemID] = st
	}
	bundle := &DailyRecommendationSnapshotBundle{
		Snapshot:   header,
		Items:      copiedItems,
		OddsByItem: oddsByItem,
	}
	m.bundlesByKey[k] = bundle
	return cloneSnapshotBundle(bundle), nil
}

func (m *memoryDailySnapshotStore) MarkDailyRecommendationGenerationFailed(_ context.Context, snapshotID string, attempt int, reason string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, snap := range m.snapshotsByKey {
		if snap.SnapshotID == snapshotID && snap.GenerationStatus == SnapshotStatusGenerating && snap.GenerationAttempt == attempt {
			snap.GenerationStatus = SnapshotStatusFailed
			r := reason
			snap.FailureReason = &r
		}
	}
	return nil
}

func (m *memoryDailySnapshotStore) LoadFixtureOperationalStates(_ context.Context, fixtureIDs []string) (map[string]LiveFixtureOperationalState, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make(map[string]LiveFixtureOperationalState, len(fixtureIDs))
	for _, id := range fixtureIDs {
		if st, ok := m.opStates[id]; ok {
			out[id] = st
		}
	}
	return out, nil
}

func (m *memoryDailySnapshotStore) UpdateDynamicRecommendationOdds(_ context.Context, u OddsUpdateInput) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, b := range m.bundlesByKey {
		st, ok := b.OddsByItem[u.ItemID]
		if !ok {
			continue
		}
		if st.FixtureID != u.FixtureID || st.MarketID != u.MarketID || st.SelectionKey != u.SelectionKey {
			return false, nil
		}
		if st.OddsLifecycleState == OddsStateLocked {
			return false, nil
		}
		if st.CurrentOddsObservedAt != nil && !u.QuoteObservedAt.After(*st.CurrentOddsObservedAt) {
			return false, nil
		}
		odds := u.DecimalOdds
		prov := u.Provider
		bkKey := u.BookmakerKey
		bkName := u.BookmakerName
		obs := u.QuoteObservedAt.UTC()
		upd := u.UpdatedAt.UTC()
		imp := u.CurrentImpliedProbabilityPct
		ev := u.CurrentEstimatedEVPct
		st.OddsLifecycleState = OddsStateDynamic
		st.CurrentOdds = &odds
		st.CurrentOddsProvider = &prov
		st.CurrentBookmakerKey = &bkKey
		st.CurrentBookmakerName = &bkName
		st.CurrentOddsObservedAt = &obs
		st.CurrentOddsUpdatedAt = &upd
		st.CurrentImpliedProbabilityPct = &imp
		st.CurrentEstimatedEVPct = &ev
		st.AvailabilityNote = nil
		st.UpdatedAt = upd
		b.OddsByItem[u.ItemID] = st
		return true, nil
	}
	return false, nil
}

func (m *memoryDailySnapshotStore) MarkRecommendationOddsTemporarilyUnavailable(_ context.Context, itemID, note string, now time.Time) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, b := range m.bundlesByKey {
		st, ok := b.OddsByItem[itemID]
		if !ok || st.OddsLifecycleState == OddsStateLocked {
			return false, nil
		}
		st.OddsLifecycleState = OddsStateTemporarilyUnavailable
		n := note
		st.AvailabilityNote = &n
		st.UpdatedAt = now.UTC()
		b.OddsByItem[itemID] = st
		return true, nil
	}
	return false, nil
}

func (m *memoryDailySnapshotStore) LockRecommendationOdds(_ context.Context, lock OddsLockInput) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, b := range m.bundlesByKey {
		st, ok := b.OddsByItem[lock.ItemID]
		if !ok || st.FixtureID != lock.FixtureID || st.OddsLifecycleState == OddsStateLocked {
			return false, nil
		}
		st.OddsLifecycleState = OddsStateLocked
		if lock.LockedOdds != nil {
			v := *lock.LockedOdds
			st.LockedOdds = &v
		} else if st.CurrentOdds != nil {
			v := *st.CurrentOdds
			st.LockedOdds = &v
		} else if st.OriginalRecommendedOdds != nil {
			v := *st.OriginalRecommendedOdds
			st.LockedOdds = &v
		}
		st.LockedOddsProvider = lock.Provider
		st.LockedBookmakerKey = lock.BookmakerKey
		st.LockedBookmakerName = lock.BookmakerName
		st.LockedOddsObservedAt = lock.QuoteObservedAt
		lockedAt := lock.LockedAt.UTC()
		st.OddsLockedAt = &lockedAt
		reason := lock.LockReason
		st.LockReason = &reason
		if lock.AvailabilityNote != nil {
			n := *lock.AvailabilityNote
			st.AvailabilityNote = &n
		}
		st.UpdatedAt = lockedAt
		b.OddsByItem[lock.ItemID] = st
		return true, nil
	}
	return false, nil
}

func (m *memoryDailySnapshotStore) ListActiveDynamicRecommendationItems(_ context.Context, limit int) ([]ActiveDynamicRecommendationItem, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make([]ActiveDynamicRecommendationItem, 0)
	for _, b := range m.bundlesByKey {
		for _, item := range b.Items {
			st := b.OddsByItem[item.ItemID]
			if st.OddsLifecycleState != OddsStateLocked {
				out = append(out, ActiveDynamicRecommendationItem{
					Item:              item,
					OddsState:         st,
					EffectiveProvider: b.Snapshot.OddsProvider,
				})
				if limit > 0 && len(out) >= limit {
					return out, nil
				}
			}
		}
	}
	return out, nil
}

func cloneSnapshotBundle(b *DailyRecommendationSnapshotBundle) *DailyRecommendationSnapshotBundle {
	if b == nil {
		return nil
	}
	cp := &DailyRecommendationSnapshotBundle{
		Snapshot:   b.Snapshot,
		Items:      append([]DailyRecommendationItem(nil), b.Items...),
		OddsByItem: make(map[string]DailyRecommendationOddsState, len(b.OddsByItem)),
	}
	for k, v := range b.OddsByItem {
		cp.OddsByItem[k] = v
	}
	return cp
}

type mutableOddsProvider struct {
	mu    sync.Mutex
	calls atomic.Int32
	snap  odds.DayOddsSnapshot
	err   error
}

func (p *mutableOddsProvider) FetchSoccerDayOdds(_ context.Context, _, _ time.Time, _ bool) (odds.DayOddsSnapshot, error) {
	p.calls.Add(1)
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.snap, p.err
}

func (p *mutableOddsProvider) setSnapshot(snap odds.DayOddsSnapshot, err error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.snap = snap
	p.err = err
}

func makeSnapshotLifecycleTestFixture(now time.Time) (RecommendedDayInput, odds.DayOddsSnapshot) {
	kickoff := now.Add(3 * time.Hour)
	input := RecommendedDayInput{
		Date:                      "2026-12-17",
		Timezone:                  "Africa/Lagos",
		GlobalDefaultThresholdPct: 80,
		PolicyVersion:             5,
		TotalFixtures:             1,
		Fixtures: []RecommendedFixtureInput{
			{
				Competition: Competition{ID: "comp-epl", Name: "Premier League", Country: "England", Continent: "Europe", Season: "2026/27", Sources: map[string][]string{}},
				Fixture: Fixture{
					ID:        "11111111-1111-4111-8111-111111111111",
					KickoffAt: kickoff,
					Status:    "SCHEDULED",
					Home:      Team{ID: "home-ars", Name: "Arsenal"},
					Away:      Team{ID: "away-che", Name: "Chelsea"},
				},
				HomeAliases:     []string{"Arsenal"},
				AwayAliases:     []string{"Chelsea"},
				QualifyingCount: 2,
				PolicyVersion:   5,
				Markets: []QualifyingMarketEntry{
					{
						MarketID: "BTTS", MarketName: "Both Teams to Score", Category: "GOALS",
						SelectionKey: "YES", SelectionLabel: "Yes",
						Probability: 0.86, ProbabilityPct: 86, ThresholdPct: 80, ThresholdSource: "GLOBAL_DEFAULT",
						ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "22222222-2222-4222-8222-222222222222",
					},
					{
						MarketID: "RESULT_1X2", MarketName: "Match Result (1X2)", Category: "MATCH_RESULT",
						SelectionKey: "HOME", SelectionLabel: "Home win",
						Probability: 0.83, ProbabilityPct: 83, ThresholdPct: 80, ThresholdSource: "GLOBAL_DEFAULT",
						ModelID: "MVP_FORECAST", ModelVersion: "poisson-v2", ForecastID: "22222222-2222-4222-8222-222222222222",
					},
				},
			},
		},
	}
	snap := odds.DayOddsSnapshot{
		Provider:  "sportybet_direct",
		Bookmaker: "sportybet_ng",
		FetchedAt: now,
		Events: []odds.EventOdds{
			{
				EventID:       "ev-1",
				CommenceTime:  kickoff,
				HomeTeam:      "Arsenal",
				AwayTeam:      "Chelsea",
				BookmakerKey:  "sportybet_ng",
				BookmakerName: "SportyBet NG",
				LastUpdate:    now,
				Markets: []odds.MarketOdds{
					{
						Key:        "btts",
						LastUpdate: now,
						Outcomes:   []odds.OutcomeOdds{{Name: "Yes", Price: 1.85}},
					},
					{
						Key:        "h2h",
						LastUpdate: now,
						Outcomes:   []odds.OutcomeOdds{{Side: "home", Price: 1.92}},
					},
				},
			},
		},
	}
	return input, snap
}

func ptrFloat(v float64) *float64 { return &v }

func callRecommendedEndpoint(t *testing.T, application *App, path string) RecommendedDayResponse {
	t.Helper()
	req := httptest.NewRequest(http.MethodGet, path, nil)
	rec := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("GET %s returned %d: %s", path, rec.Code, rec.Body.String())
	}
	var payload RecommendedDayResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("unmarshal response: %v", err)
	}
	return payload
}

func TestDailyRecommendationSnapshotImmutabilityAndDynamicOddsLifecycle(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	clock := now
	input, snap := makeSnapshotLifecycleTestFixture(now)
	fixID := input.Fixtures[0].Fixture.ID

	store := newMemoryDailySnapshotStore()
	loc, _ := time.LoadLocation("Africa/Lagos")
	var filters FixtureFilters
	filters.setMatchday(time.Date(2026, 12, 17, 0, 0, 0, 0, loc), loc)
	input.WindowStartUTC = filters.Start.UTC()
	input.WindowEndUTC = filters.End.UTC()
	store.dayInputs["2026-12-17"] = input
	store.opStates[fixID] = LiveFixtureOperationalState{
		FixtureID:   fixID,
		Status:      "SCHEDULED",
		KickoffAt:   input.Fixtures[0].Fixture.KickoffAt,
		HomeAliases: []string{"Arsenal"},
		AwayAliases: []string{"Chelsea"},
	}

	provider := &mutableOddsProvider{snap: snap}
	application := New(Config{SportyBetDirectRegion: "sportybet_direct"}, nil, nil, store)
	application.oddsProvider = provider
	application.now = func() time.Time { return clock }

	// 0. GET /v1/recommended before evaluation must be strictly read-only.
	preEval1 := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	preEval2 := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos&refresh=true")
	if preEval1.SnapshotStatus != SnapshotStatusNotEvaluated || preEval2.SnapshotStatus != SnapshotStatusNotEvaluated {
		t.Fatalf("expected NOT_EVALUATED before explicit evaluate, got %q / %q", preEval1.SnapshotStatus, preEval2.SnapshotStatus)
	}
	if store.dayInputCalls.Load() != 0 || provider.calls.Load() != 0 {
		t.Fatalf("GET must not evaluate or call odds provider, got dayInputCalls=%d providerCalls=%d", store.dayInputCalls.Load(), provider.calls.Load())
	}

	// 1. Explicit POST /v1/recommended/evaluate publishes snapshot.
	resp1 := callEvaluateEndpoint(t, application, "2026-12-17", "Africa/Lagos")
	if resp1.SnapshotStatus != SnapshotStatusPublished || resp1.SnapshotID == "" {
		t.Fatalf("expected published snapshot, got status=%q id=%q", resp1.SnapshotStatus, resp1.SnapshotID)
	}
	if len(resp1.Fixtures) != 1 || len(resp1.Fixtures[0].Selections) != 2 {
		t.Fatalf("expected 1 fixture with 2 selections, got %+v", resp1.Fixtures)
	}
	if store.dayInputCalls.Load() != 1 {
		t.Fatalf("expected 1 model evaluation call, got %d", store.dayInputCalls.Load())
	}
	origSel := resp1.Fixtures[0].Selections[0]
	if origSel.DecimalOdds != 1.85 || origSel.OriginalRecommendedOdds == nil || *origSel.OriginalRecommendedOdds != 1.85 {
		t.Fatalf("expected original_recommended_odds 1.85, got %+v", origSel)
	}

	// 2. Simulate model upgrade + threshold change + provider sync; second request must NOT re-evaluate model.
	store.mu.Lock()
	upgraded := store.dayInputs["2026-12-17"]
	upgraded.PolicyVersion = 99
	upgraded.GlobalDefaultThresholdPct = 95
	upgraded.Fixtures[0].Markets[0].ModelVersion = "poisson-v99"
	upgraded.Fixtures[0].Markets[0].Probability = 0.50
	store.dayInputs["2026-12-17"] = upgraded
	store.mu.Unlock()

	// Dynamic pre-kickoff odds update: 1.85 -> 1.74
	clock = now.Add(30 * time.Minute)
	snap2 := snap
	snap2.FetchedAt = clock
	snap2.Events = append([]odds.EventOdds(nil), snap.Events...)
	snap2.Events[0].Markets = []odds.MarketOdds{
		{Key: "btts", LastUpdate: clock, Outcomes: []odds.OutcomeOdds{{Name: "Yes", Price: 1.74}}},
		{Key: "h2h", LastUpdate: clock, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 2.05}}},
	}
	provider.setSnapshot(snap2, nil)

	resp2 := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if store.dayInputCalls.Load() != 1 {
		t.Fatalf("second request must NOT invoke model evaluation, got %d calls", store.dayInputCalls.Load())
	}
	if resp2.PolicyVersion != 5 || resp2.Fixtures[0].Selections[0].ModelVersion != "poisson-v2" {
		t.Fatalf("published snapshot mutated after model/policy upgrade: %+v", resp2.Fixtures[0].Selections[0])
	}
	sel2 := resp2.Fixtures[0].Selections[0]
	if sel2.DecimalOdds != 1.74 || *sel2.OriginalRecommendedOdds != 1.85 || sel2.OddsLifecycleState != OddsStateDynamic {
		t.Fatalf("expected dynamic 1.74 with orig 1.85, got %+v", sel2)
	}

	// 3. Out-of-order (older) quote must be rejected.
	olderTime := now.Add(10 * time.Minute)
	snapOld := snap2
	snapOld.Events[0].Markets = []odds.MarketOdds{
		{Key: "btts", LastUpdate: olderTime, Outcomes: []odds.OutcomeOdds{{Name: "Yes", Price: 2.50}}},
	}
	provider.setSnapshot(snapOld, nil)
	clock = now.Add(35 * time.Minute)
	respOld := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if respOld.Fixtures[0].Selections[0].DecimalOdds != 1.74 {
		t.Fatalf("older quote should be rejected, got %.2f", respOld.Fixtures[0].Selections[0].DecimalOdds)
	}

	// 4. A provider outage does not withdraw a price confirmed minutes ago (1.74).
	provider.setSnapshot(odds.DayOddsSnapshot{}, &odds.ProviderError{Status: odds.StatusUnavailable, Code: "outage", Message: "temp outage"})
	clock = now.Add(40 * time.Minute)
	respSusp := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if len(respSusp.Fixtures) != 1 || respSusp.Fixtures[0].Selections[0].OddsLifecycleState != OddsStateDynamic {
		t.Fatalf("expected the pick to stay DYNAMIC through an outage, got %+v", respSusp.Fixtures)
	}
	if respSusp.OddsProvider.Status != odds.StatusOK || respSusp.OddsProvider.Code != "outage" {
		t.Fatalf("expected a covered outage to stay visible, got %+v", respSusp.OddsProvider)
	}
	if respSusp.Fixtures[0].Selections[0].DecimalOdds != 1.74 {
		t.Fatalf("expected retained last valid odds 1.74 during outage, got %.2f", respSusp.Fixtures[0].Selections[0].DecimalOdds)
	}

	// The bookmaker answers but suspends the BTTS market: that pick leaves the page, the other stays.
	suspended := snap
	suspended.Events = append([]odds.EventOdds(nil), snap.Events...)
	suspended.Events[0].Markets = []odds.MarketOdds{
		{Key: "h2h", LastUpdate: clock, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 2.05}}},
	}
	provider.setSnapshot(suspended, nil)
	respOff := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if respOff.Summary.TotalRecommendations != 1 || respOff.Fixtures[0].Selections[0].MarketID == "BTTS" {
		t.Fatalf("expected only the still-priced pick, got %+v", respOff.Fixtures)
	}

	// With no answer until every price is too old, nothing qualifies and the outage is reported.
	provider.setSnapshot(odds.DayOddsSnapshot{}, &odds.ProviderError{Status: odds.StatusUnavailable, Code: "outage", Message: "temp outage"})
	application.config.SportyBetDirectMaxStaleness = time.Hour
	clock = now.Add(2 * time.Hour)
	respExpired := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if len(respExpired.Fixtures) != 0 || respExpired.OddsProvider.Status != odds.StatusUnavailable {
		t.Fatalf("expected no picks and UNAVAILABLE, got %+v %+v", respExpired.Fixtures, respExpired.OddsProvider)
	}

	application.config.SportyBetDirectMaxStaleness = 6 * time.Hour

	// 5. Market reopens before kickoff -> resumes DYNAMIC updates (1.91).
	clock = now.Add(45 * time.Minute)
	snap3 := snap
	snap3.FetchedAt = clock
	snap3.Events[0].Markets = []odds.MarketOdds{
		{Key: "btts", LastUpdate: clock, Outcomes: []odds.OutcomeOdds{{Name: "Yes", Price: 1.91}}},
		{Key: "h2h", LastUpdate: clock, Outcomes: []odds.OutcomeOdds{{Side: "home", Price: 2.10}}},
	}
	provider.setSnapshot(snap3, nil)
	respReopen := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if respReopen.Fixtures[0].Selections[0].OddsLifecycleState != OddsStateDynamic || respReopen.Fixtures[0].Selections[0].DecimalOdds != 1.91 {
		t.Fatalf("expected resumed DYNAMIC 1.91, got %+v", respReopen.Fixtures[0].Selections[0])
	}

	// 6. Match starts (LIVE) -> permanent lock at 1.91; subsequent in-play odds (3.50) and restarts cannot change it.
	store.mu.Lock()
	op := store.opStates[fixID]
	op.Status = "LIVE"
	store.opStates[fixID] = op
	store.mu.Unlock()
	clock = input.Fixtures[0].Fixture.KickoffAt.Add(5 * time.Minute)
	callsBeforeLock := provider.calls.Load()
	snapInPlay := snap3
	snapInPlay.Events[0].Markets = []odds.MarketOdds{
		{Key: "btts", LastUpdate: clock, Outcomes: []odds.OutcomeOdds{{Name: "Yes", Price: 3.50}}},
	}
	provider.setSnapshot(snapInPlay, nil)

	respLocked := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if provider.calls.Load() != callsBeforeLock {
		t.Fatalf("locked snapshot must not call odds provider, calls %d -> %d", callsBeforeLock, provider.calls.Load())
	}
	lockedSel := respLocked.Fixtures[0].Selections[0]
	if lockedSel.OddsLifecycleState != OddsStateLocked || lockedSel.LockedOdds == nil || *lockedSel.LockedOdds != 1.91 {
		t.Fatalf("expected LOCKED at 1.91, got %+v", lockedSel)
	}
	if *lockedSel.OriginalRecommendedOdds != 1.85 {
		t.Fatalf("expected original_recommended_odds 1.85 preserved, got %v", *lockedSel.OriginalRecommendedOdds)
	}
	if lockedSel.OddsLockReason == nil || *lockedSel.OddsLockReason != LockReasonFixtureStarted {
		t.Fatalf("expected lock reason FIXTURE_STARTED, got %v", lockedSel.OddsLockReason)
	}
}

func TestDailyRecommendationEmptyFailureAndConcurrentGeneration(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)

	t.Run("provider failure does not publish empty snapshot and recovers cleanly", func(t *testing.T) {
		store := newMemoryDailySnapshotStore()
		input, snap := makeSnapshotLifecycleTestFixture(now)
		store.dayInputs["2026-12-17"] = input
		provider := &mutableOddsProvider{err: &odds.ProviderError{Status: odds.StatusUnavailable, Code: "down", Message: "down"}}
		app := New(Config{SportyBetDirectRegion: "sportybet_direct"}, nil, nil, store)
		app.oddsProvider = provider
		app.now = func() time.Time { return now }

		respFail := callEvaluateEndpoint(t, app, "2026-12-17", "Africa/Lagos")
		if respFail.SnapshotStatus != SnapshotStatusFailed {
			t.Fatalf("provider failure must mark FAILED, got %q", respFail.SnapshotStatus)
		}
		getFailed := callRecommendedEndpoint(t, app, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
		if getFailed.SnapshotStatus != SnapshotStatusFailed || getFailed.FailureReason == "" {
			t.Fatalf("expected GET to report FAILED with failure_reason, got %+v", getFailed)
		}

		// Provider recovers -> explicit retry via POST publishes snapshot.
		provider.setSnapshot(snap, nil)
		respOK := callEvaluateEndpoint(t, app, "2026-12-17", "Africa/Lagos")
		if respOK.SnapshotStatus != SnapshotStatusPublished || len(respOK.Fixtures) != 1 {
			t.Fatalf("expected recovery publish with 1 fixture, got %+v", respOK)
		}
	})

	t.Run("successful empty day publishes immutable empty snapshot without re-evaluating", func(t *testing.T) {
		store := newMemoryDailySnapshotStore()
		store.dayInputs["2026-12-17"] = RecommendedDayInput{Date: "2026-12-17", Timezone: "Africa/Lagos", PolicyVersion: 1}
		provider := &mutableOddsProvider{snap: odds.DayOddsSnapshot{Provider: "sportybet_direct", Bookmaker: "sportybet_ng"}}
		app := New(Config{SportyBetDirectRegion: "sportybet_direct"}, nil, nil, store)
		app.oddsProvider = provider
		app.now = func() time.Time { return now }

		r1 := callEvaluateEndpoint(t, app, "2026-12-17", "Africa/Lagos")
		r2 := callRecommendedEndpoint(t, app, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
		if r1.SnapshotStatus != SnapshotStatusPublishedEmpty || r2.SnapshotStatus != SnapshotStatusPublishedEmpty {
			t.Fatalf("expected PUBLISHED_EMPTY, got r1=%q r2=%q", r1.SnapshotStatus, r2.SnapshotStatus)
		}
		if !r1.IsEmptySnapshot || !r2.IsEmptySnapshot {
			t.Fatalf("expected empty published snapshots, got r1=%v r2=%v", r1.IsEmptySnapshot, r2.IsEmptySnapshot)
		}
		if store.dayInputCalls.Load() != 1 {
			t.Fatalf("expected exactly 1 evaluation for empty snapshot, got %d", store.dayInputCalls.Load())
		}
	})

	t.Run("concurrent first-generation requests publish only one snapshot", func(t *testing.T) {
		store := newMemoryDailySnapshotStore()
		input, snap := makeSnapshotLifecycleTestFixture(now)
		store.dayInputs["2026-12-17"] = input
		provider := &mutableOddsProvider{snap: snap}
		app := New(Config{SportyBetDirectRegion: "sportybet_direct"}, nil, nil, store)
		app.oddsProvider = provider
		app.now = func() time.Time { return now }

		const workers = 8
		var wg sync.WaitGroup
		start := make(chan struct{})
		results := make([]RecommendedDayResponse, workers)
		for i := 0; i < workers; i++ {
			wg.Add(1)
			go func(idx int) {
				defer wg.Done()
				<-start
				results[idx] = callEvaluateEndpoint(t, app, "2026-12-17", "Africa/Lagos")
			}(i)
		}
		close(start)
		wg.Wait()

		firstID := results[0].SnapshotID
		if firstID == "" {
			t.Fatal("expected non-empty snapshot_id")
		}
		for i, r := range results {
			if r.SnapshotID != firstID {
				t.Fatalf("worker %d got snapshot_id %q, want %q", i, r.SnapshotID, firstID)
			}
		}
	})
}

func TestDetermineOddsLockReasonEdgeCases(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 15, 0, 0, 0, time.UTC)
	origKickoff := now.Add(-10 * time.Minute)

	if reason, ok := DetermineOddsLockReason(LiveFixtureOperationalState{Status: "POSTPONED", KickoffAt: origKickoff}, origKickoff, nil, now); ok || reason != "" {
		t.Fatalf("POSTPONED fixture must not lock, got %q %v", reason, ok)
	}
	if reason, ok := DetermineOddsLockReason(LiveFixtureOperationalState{Status: "SCHEDULED", KickoffAt: now.Add(2 * time.Hour)}, origKickoff, nil, now); ok {
		t.Fatalf("rescheduled future kickoff must not lock, got %q", reason)
	}
	if reason, ok := DetermineOddsLockReason(LiveFixtureOperationalState{Status: "CANCELLED", KickoffAt: now.Add(time.Hour)}, origKickoff, nil, now); !ok || reason != LockReasonFixtureCancelled {
		t.Fatalf("expected FIXTURE_CANCELLED, got %q %v", reason, ok)
	}
	if reason, ok := DetermineOddsLockReason(LiveFixtureOperationalState{Status: "ABANDONED", KickoffAt: origKickoff}, origKickoff, nil, now); !ok || reason != LockReasonFixtureAbandoned {
		t.Fatalf("expected FIXTURE_ABANDONED, got %q %v", reason, ok)
	}
	closedAt := now.Add(-time.Minute)
	if reason, ok := DetermineOddsLockReason(LiveFixtureOperationalState{Status: "SCHEDULED", KickoffAt: now.Add(time.Hour)}, origKickoff, &closedAt, now); !ok || reason != LockReasonMarketPermanentlyClosed {
		t.Fatalf("expected MARKET_PERMANENTLY_CLOSED, got %q %v", reason, ok)
	}
	min := 12
	if reason, ok := DetermineOddsLockReason(LiveFixtureOperationalState{Status: "SCHEDULED", KickoffAt: origKickoff, MatchMinute: &min}, origKickoff, nil, now); !ok || reason != LockReasonKickoffEvidenceConfirmed {
		t.Fatalf("expected KICKOFF_EVIDENCE_CONFIRMED, got %q %v", reason, ok)
	}
	if reason, ok := DetermineOddsLockReason(LiveFixtureOperationalState{Status: "SCHEDULED", KickoffAt: now.Add(-20 * time.Minute)}, origKickoff, nil, now); !ok || reason != LockReasonKickoffElapsedUnconfirmed {
		t.Fatalf("expected KICKOFF_TIME_ELAPSED_UNCONFIRMED_STATUS, got %q %v", reason, ok)
	}
}

func TestDailyRolloverAndCrossSurfaceConsistency(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 22, 55, 0, 0, time.UTC) // 23:55 Africa/Lagos on Dec 17
	store := newMemoryDailySnapshotStore()
	loc, _ := time.LoadLocation("Africa/Lagos")

	var f17, f18 FixtureFilters
	f17.setMatchday(time.Date(2026, 12, 17, 0, 0, 0, 0, loc), loc)
	f18.setMatchday(time.Date(2026, 12, 18, 0, 0, 0, 0, loc), loc)

	inp17, snap17 := makeSnapshotLifecycleTestFixture(now)
	inp17.Date = "2026-12-17"
	inp17.WindowStartUTC = f17.Start.UTC()
	inp17.WindowEndUTC = f17.End.UTC()
	store.dayInputs["2026-12-17"] = inp17

	inp18, snap18 := makeSnapshotLifecycleTestFixture(now.Add(24 * time.Hour))
	inp18.Date = "2026-12-18"
	inp18.Fixtures[0].Fixture.ID = "33333333-3333-4333-8333-333333333333"
	inp18.Fixtures[0].Fixture.Home.Name = "Liverpool"
	inp18.Fixtures[0].Fixture.Away.Name = "Everton"
	inp18.Fixtures[0].HomeAliases = []string{"Liverpool"}
	inp18.Fixtures[0].AwayAliases = []string{"Everton"}
	inp18.WindowStartUTC = f18.Start.UTC()
	inp18.WindowEndUTC = f18.End.UTC()
	store.dayInputs["2026-12-18"] = inp18

	snap18.Events[0].HomeTeam = "Liverpool"
	snap18.Events[0].AwayTeam = "Everton"

	provider := &mutableOddsProvider{snap: snap17}
	app := New(Config{SportyBetDirectRegion: "sportybet_direct"}, nil, nil, store)
	app.oddsProvider = provider
	app.now = func() time.Time { return now }

	r17 := callEvaluateEndpoint(t, app, "2026-12-17", "Africa/Lagos")

	provider.setSnapshot(snap18, nil)
	app.now = func() time.Time { return now.Add(10 * time.Minute) } // 00:05 Africa/Lagos on Dec 18
	r18 := callEvaluateEndpoint(t, app, "2026-12-18", "Africa/Lagos")

	if r17.SnapshotID == r18.SnapshotID {
		t.Fatalf("expected distinct snapshot IDs across midnight rollover, got %q", r17.SnapshotID)
	}
	if len(r17.FeaturePicks) == 0 || len(r17.Fixtures) == 0 {
		t.Fatalf("expected both standard fixtures and feature picks in snapshot")
	}
	// Cross-surface consistency: Standard and One Pick per Feature share the exact same snapshot & odds.
	matchedFeature := false
	for _, fp := range r17.FeaturePicks {
		if fp.Fixture.ID == r17.Fixtures[0].Fixture.ID &&
			fp.Selection.MarketID == r17.Fixtures[0].Selections[0].MarketID &&
			fp.Selection.SelectionKey == r17.Fixtures[0].Selections[0].SelectionKey {
			matchedFeature = true
			if fp.Selection.DecimalOdds != r17.Fixtures[0].Selections[0].DecimalOdds {
				t.Fatalf("cross-surface odds mismatch: %v vs %v", fp.Selection.DecimalOdds, r17.Fixtures[0].Selections[0].DecimalOdds)
			}
		}
	}
	if !matchedFeature {
		t.Fatalf("cross-surface mismatch between standard and feature picks")
	}
	_ = errors.New("")
}

func callEvaluateEndpoint(t *testing.T, application *App, date, timezone string) RecommendedDayResponse {
	t.Helper()
	bodyBytes, _ := json.Marshal(map[string]string{"date": date, "timezone": timezone})
	req := httptest.NewRequest(http.MethodPost, "/v1/recommended/evaluate", strings.NewReader(string(bodyBytes)))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	application.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("POST /v1/recommended/evaluate status %d: %s", rec.Code, rec.Body.String())
	}
	var out RecommendedDayResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatalf("decode evaluate response: %v", err)
	}
	return out
}

func TestGetRecommendedIsStrictlyReadOnlyAndHidesMissingOddsState(t *testing.T) {
	t.Parallel()
	now := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	store := newMemoryDailySnapshotStore()
	input, snap := makeSnapshotLifecycleTestFixture(now)
	store.dayInputs["2026-12-17"] = input
	provider := &mutableOddsProvider{snap: snap}
	application := New(Config{SportyBetDirectRegion: "sportybet_direct"}, nil, nil, store)
	application.oddsProvider = provider
	application.now = func() time.Time { return now }

	// 1. Repeated GETs on unevaluated dates never trigger evaluation or odds calls.
	for i := 0; i < 3; i++ {
		r := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
		if r.SnapshotStatus != SnapshotStatusNotEvaluated {
			t.Fatalf("expected NOT_EVALUATED, got %q", r.SnapshotStatus)
		}
	}
	if store.dayInputCalls.Load() != 0 || provider.calls.Load() != 0 {
		t.Fatalf("GET triggered evaluation or provider calls: dayInput=%d provider=%d", store.dayInputCalls.Load(), provider.calls.Load())
	}

	// 2. Explicit evaluation publishes snapshot; then simulate missing odds-state row (OddsStateUnavailable).
	pub := callEvaluateEndpoint(t, application, "2026-12-17", "Africa/Lagos")
	if pub.SnapshotStatus != SnapshotStatusPublished || len(pub.Fixtures) != 1 {
		t.Fatalf("expected published snapshot, got %+v", pub)
	}
	store.mu.Lock()
	b := store.bundlesByKey[store.key("2026-12-17", "Africa/Lagos", dailySnapshotDefaultScope)]
	for itemID := range b.OddsByItem {
		note := "Odds state record unavailable."
		b.OddsByItem[itemID] = DailyRecommendationOddsState{
			ItemID:             itemID,
			OddsLifecycleState: OddsStateUnavailable,
			AvailabilityNote:   &note,
		}
	}
	store.mu.Unlock()

	afterMissingOdds := callRecommendedEndpoint(t, application, "/v1/recommended?date=2026-12-17&timezone=Africa/Lagos")
	if len(afterMissingOdds.Fixtures) != 0 || len(afterMissingOdds.FeaturePicks) != 0 || afterMissingOdds.Summary.TotalRecommendations != 0 {
		t.Fatalf("picks without an odds record must not be shown, got %+v", afterMissingOdds.Fixtures)
	}
}
