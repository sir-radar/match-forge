package sportybetdirect

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"time"

	"football-forecasting/go/api/internal/odds"
)

// AdaptivePollConfig governs polling intervals based on live status, kickoff proximity,
// and recent odds movement without overloading SportyBet endpoints.
type AdaptivePollConfig struct {
	PreMatchFarInterval  time.Duration `json:"pre_match_far_interval"`
	PreMatchNearInterval time.Duration `json:"pre_match_near_interval"`
	LiveInterval         time.Duration `json:"live_interval"`
	LiveActiveInterval   time.Duration `json:"live_active_interval"`
	NearKickoffThreshold time.Duration `json:"near_kickoff_threshold"`
}

// DefaultAdaptivePollConfig returns conservative production-safe adaptive intervals.
func DefaultAdaptivePollConfig() AdaptivePollConfig {
	return AdaptivePollConfig{
		PreMatchFarInterval:  15 * time.Minute,
		PreMatchNearInterval: 2 * time.Minute,
		LiveInterval:         30 * time.Second,
		LiveActiveInterval:   15 * time.Second,
		NearKickoffThreshold: 2 * time.Hour,
	}
}

// NextInterval selects the appropriate poll delay for one fixture.
func (cfg AdaptivePollConfig) NextInterval(kickoffUTC, nowUTC time.Time, isLive, recentChange bool) time.Duration {
	if isLive {
		if recentChange && cfg.LiveActiveInterval > 0 {
			return cfg.LiveActiveInterval
		}
		if cfg.LiveInterval > 0 {
			return cfg.LiveInterval
		}
		return 30 * time.Second
	}
	if !kickoffUTC.IsZero() && kickoffUTC.Sub(nowUTC) <= cfg.NearKickoffThreshold {
		if cfg.PreMatchNearInterval > 0 {
			return cfg.PreMatchNearInterval
		}
		return 2 * time.Minute
	}
	if cfg.PreMatchFarInterval > 0 {
		return cfg.PreMatchFarInterval
	}
	return 15 * time.Minute
}

// PriceChange records a detected decimal odds movement between consecutive polls.
type PriceChange struct {
	EventID      string    `json:"event_id"`
	MarketID     string    `json:"market_id"`
	SelectionKey string    `json:"selection_key"`
	OldOdds      float64   `json:"old_odds"`
	NewOdds      float64   `json:"new_odds"`
	Delta        float64   `json:"delta"`
	ObservedAt   time.Time `json:"observed_at_utc"`
	PrevSeenAt   time.Time `json:"prev_seen_at_utc"`
}

// AvailabilityChange records a selection/market appearing, disappearing, or status change.
type AvailabilityChange struct {
	EventID      string    `json:"event_id"`
	ChangeType   string    `json:"change_type"` // SELECTION_ADDED, SELECTION_REMOVED, STATUS_CHANGED, EVENT_MISSING, EVENT_ID_CHANGED
	MarketID     string    `json:"market_id,omitempty"`
	SelectionKey string    `json:"selection_key,omitempty"`
	Detail       string    `json:"detail"`
	ObservedAt   time.Time `json:"observed_at_utc"`
}

// SelectionSnapshot holds the last observed decimal price for a canonical selection.
type SelectionSnapshot struct {
	DecimalOdds  float64   `json:"decimal_odds"`
	LastSeenUTC  time.Time `json:"last_seen_utc"`
	LastChanged  time.Time `json:"last_changed_utc"`
	Stale        bool      `json:"stale"`
}

// EventPollState tracks the latest state for one polled SportyBet fixture.
type EventPollState struct {
	EventID         string                       `json:"event_id"`
	HomeTeam        string                       `json:"home_team"`
	AwayTeam        string                       `json:"away_team"`
	MatchStatus     string                       `json:"match_status"`
	Status          int                          `json:"status"`
	SetScore        string                       `json:"set_score,omitempty"`
	PlayedSeconds   string                       `json:"played_seconds,omitempty"`
	LastRetrievedAt time.Time                    `json:"last_retrieved_at_utc"`
	Selections      map[string]SelectionSnapshot `json:"selections"` // key: marketID|selectionKey
}

// PollReport is the output of a polling run (and can be persisted for restart recovery).
type PollReport struct {
	StartedAtUTC        time.Time                  `json:"started_at_utc"`
	FinishedAtUTC       time.Time                  `json:"finished_at_utc"`
	IntervalSeconds     float64                    `json:"interval_seconds"`
	IterationsCompleted int                        `json:"iterations_completed"`
	TotalRequests       int                        `json:"total_requests"`
	TotalErrors         int                        `json:"total_errors"`
	RequestMetrics      []RequestMetrics           `json:"request_metrics,omitempty"`
	PriceChanges        []PriceChange              `json:"price_changes"`
	AvailabilityChanges []AvailabilityChange       `json:"availability_changes"`
	States              map[string]*EventPollState `json:"states"`
	Errors              []string                   `json:"errors,omitempty"`
	Interrupted         bool                       `json:"interrupted"`
}

// Poller repeatedly polls SportyBet event details to observe live odds movements
// and availability transitions without duplicating prior observations on restart.
type Poller struct {
	Client         *Client
	StaleThreshold time.Duration
	States         map[string]*EventPollState
}

// NewPoller constructs a Poller backed by client.
func NewPoller(client *Client) *Poller {
	threshold := DefaultStaleThreshold
	if client != nil && client.StaleThreshold > 0 {
		threshold = client.StaleThreshold
	}
	return &Poller{
		Client:         client,
		StaleThreshold: threshold,
		States:         make(map[string]*EventPollState),
	}
}

// LoadState restores prior event states from disk for restart/recovery testing.
func (p *Poller) LoadState(path string) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var saved PollReport
	if err := json.Unmarshal(data, &saved); err != nil {
		return err
	}
	if saved.States != nil {
		p.States = saved.States
	}
	return nil
}

// SaveState writes the current poll report and states to disk as JSON.
func (p *Poller) SaveState(path string, report PollReport) error {
	data, err := json.MarshalIndent(report, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, data, 0o644)
}

// MarkStale flags selections whose LastSeenUTC exceeds StaleThreshold as of now.
func (p *Poller) MarkStale(now time.Time) int {
	staleCount := 0
	for _, st := range p.States {
		for k, sel := range st.Selections {
			isStale := now.Sub(sel.LastSeenUTC) > p.StaleThreshold
			sel.Stale = isStale
			st.Selections[k] = sel
			if isStale {
				staleCount++
			}
		}
	}
	return staleCount
}

// ApplyObservation compares a newly fetched RawEvent against stored state and emits
// only genuine price movements, availability changes, or status transitions.
func (p *Poller) ApplyObservation(requestedEventID string, rev RawEvent, now time.Time) ([]PriceChange, []AvailabilityChange) {
	now = now.UTC()
	var prices []PriceChange
	var avails []AvailabilityChange

	if rev.EventID == "" {
		avails = append(avails, AvailabilityChange{
			EventID:    requestedEventID,
			ChangeType: "EVENT_MISSING",
			Detail:     "response contained empty eventId",
			ObservedAt: now,
		})
		p.MarkStale(now)
		return prices, avails
	}

	prev, existed := p.States[requestedEventID]
	if requestedEventID != "" && rev.EventID != requestedEventID && (!existed || prev.EventID != rev.EventID) {
		avails = append(avails, AvailabilityChange{
			EventID:    requestedEventID,
			ChangeType: "EVENT_ID_CHANGED",
			Detail:     fmt.Sprintf("requested %s but received %s", requestedEventID, rev.EventID),
			ObservedAt: now,
		})
	}

	evOdds, _ := NormalizeEvent(rev, p.Client.BookmakerKey, p.Client.BookmakerName)
	current := make(map[string]float64)
	for _, m := range evOdds.Markets {
		for _, o := range m.Outcomes {
			cid, selKey, ok := odds.NormalizeMarketSelection(m.Key, o)
			if !ok {
				continue
			}
			current[cid+"|"+selKey] = o.Price
		}
	}

	if !existed {
		selections := make(map[string]SelectionSnapshot, len(current))
		for k, price := range current {
			selections[k] = SelectionSnapshot{
				DecimalOdds: price,
				LastSeenUTC: now,
				LastChanged: now,
				Stale:       false,
			}
		}
		p.States[requestedEventID] = &EventPollState{
			EventID:         rev.EventID,
			HomeTeam:        rev.HomeTeamName,
			AwayTeam:        rev.AwayTeamName,
			MatchStatus:     rev.MatchStatus,
			Status:          rev.Status,
			SetScore:        rev.SetScore,
			PlayedSeconds:   rev.PlayedSeconds,
			LastRetrievedAt: now,
			Selections:      selections,
		}
		return prices, avails
	}

	if prev.MatchStatus != rev.MatchStatus || prev.Status != rev.Status || prev.SetScore != rev.SetScore {
		avails = append(avails, AvailabilityChange{
			EventID:    rev.EventID,
			ChangeType: "STATUS_CHANGED",
			Detail: fmt.Sprintf(
				"status %d->%d matchStatus %q->%q score %q->%q",
				prev.Status, rev.Status, prev.MatchStatus, rev.MatchStatus, prev.SetScore, rev.SetScore,
			),
			ObservedAt: now,
		})
	}

	for k, newPrice := range current {
		mid, sel := splitSelKey(k)
		oldSnap, had := prev.Selections[k]
		if !had {
			avails = append(avails, AvailabilityChange{
				EventID:      rev.EventID,
				ChangeType:   "SELECTION_ADDED",
				MarketID:     mid,
				SelectionKey: sel,
				Detail:       fmt.Sprintf("appeared at %.2f", newPrice),
				ObservedAt:   now,
			})
			prev.Selections[k] = SelectionSnapshot{
				DecimalOdds: newPrice,
				LastSeenUTC: now,
				LastChanged: now,
				Stale:       false,
			}
			continue
		}
		if math.Abs(newPrice-oldSnap.DecimalOdds) >= 1e-6 {
			delta := math.Round((newPrice-oldSnap.DecimalOdds)*1000) / 1000
			prices = append(prices, PriceChange{
				EventID:      rev.EventID,
				MarketID:     mid,
				SelectionKey: sel,
				OldOdds:      oldSnap.DecimalOdds,
				NewOdds:      newPrice,
				Delta:        delta,
				ObservedAt:   now,
				PrevSeenAt:   oldSnap.LastSeenUTC,
			})
			prev.Selections[k] = SelectionSnapshot{
				DecimalOdds: newPrice,
				LastSeenUTC: now,
				LastChanged: now,
				Stale:       false,
			}
		} else {
			oldSnap.LastSeenUTC = now
			oldSnap.Stale = false
			prev.Selections[k] = oldSnap
		}
	}

	for k, oldSnap := range prev.Selections {
		if _, stillHere := current[k]; !stillHere {
			mid, sel := splitSelKey(k)
			avails = append(avails, AvailabilityChange{
				EventID:      rev.EventID,
				ChangeType:   "SELECTION_REMOVED",
				MarketID:     mid,
				SelectionKey: sel,
				Detail:       fmt.Sprintf("last odds %.2f", oldSnap.DecimalOdds),
				ObservedAt:   now,
			})
			delete(prev.Selections, k)
		}
	}

	prev.EventID = rev.EventID
	prev.MatchStatus = rev.MatchStatus
	prev.Status = rev.Status
	prev.SetScore = rev.SetScore
	prev.PlayedSeconds = rev.PlayedSeconds
	prev.LastRetrievedAt = now
	return prices, avails
}

// Run polls the specified eventIDs for `iterations` cycles separated by `interval`.
func (p *Poller) Run(ctx context.Context, eventIDs []string, live bool, interval time.Duration, iterations int) PollReport {
	if iterations <= 0 {
		iterations = 1
	}
	report := PollReport{
		StartedAtUTC:    p.Client.nowUTC(),
		IntervalSeconds: interval.Seconds(),
		PriceChanges:    make([]PriceChange, 0),
		AvailabilityChanges: make([]AvailabilityChange, 0),
		States:          p.States,
	}

	for i := 0; i < iterations; i++ {
		if err := ctx.Err(); err != nil {
			report.Interrupted = true
			report.Errors = append(report.Errors, err.Error())
			break
		}
		for _, eid := range eventIDs {
			if err := ctx.Err(); err != nil {
				report.Interrupted = true
				report.Errors = append(report.Errors, err.Error())
				break
			}
			rev, metrics, err := p.Client.FetchEventDetail(ctx, eid, live)
			report.TotalRequests++
			report.RequestMetrics = append(report.RequestMetrics, metrics)
			now := p.Client.nowUTC()
			if err != nil {
				report.TotalErrors++
				report.Errors = append(report.Errors, fmt.Sprintf("iter=%d event=%s: %v", i+1, eid, err))
				p.MarkStale(now)
				continue
			}
			prices, avails := p.ApplyObservation(eid, rev, now)
			report.PriceChanges = append(report.PriceChanges, prices...)
			report.AvailabilityChanges = append(report.AvailabilityChanges, avails...)
		}
		report.IterationsCompleted = i + 1
		if i < iterations-1 && interval > 0 && !report.Interrupted {
			if err := p.Client.sleepCtx(ctx, interval); err != nil {
				report.Interrupted = true
				report.Errors = append(report.Errors, err.Error())
				break
			}
		}
	}

	report.FinishedAtUTC = p.Client.nowUTC()
	report.States = p.States
	return report
}

func splitSelKey(k string) (string, string) {
	for i := 0; i < len(k); i++ {
		if k[i] == '|' {
			return k[:i], k[i+1:]
		}
	}
	return k, ""
}
