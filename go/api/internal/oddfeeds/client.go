package oddfeeds

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

const (
	DefaultBaseURL         = "https://oddfeeds.com/api/v1/feeds"
	DefaultMaxRequestUnits = 20
	DefaultRateLimitPerMin = 8
	MaxMatchIDsPerOdds     = 25
	MaxIDsPerDiscovery     = 100
	DefaultOddsSeenSample  = 50
	maxResponseBytes       = 32 << 20
)

// Tournament represents an OddFeeds country or International tournament group.
type Tournament struct {
	ID                 int    `json:"id"`
	Name               string `json:"name"`
	PrematchLeaguesCnt int    `json:"prematch_leagues_cnt"`
	InplayLeaguesCnt   int    `json:"inplay_leagues_cnt"`
}

// League represents an OddFeeds competition inside a tournament.
type League struct {
	ID                 int    `json:"id"`
	TournamentID       int    `json:"tournament_id"`
	Name               string `json:"name"`
	PrematchMatchesCnt int    `json:"prematch_matches_cnt"`
	InplayMatchesCnt   int    `json:"inplay_matches_cnt"`
}

// Match represents an OddFeeds fixture inside a league.
type Match struct {
	ID       int64  `json:"id"`
	LeagueID int    `json:"league_id"`
	Start    string `json:"start"`
	Teams    struct {
		Home string `json:"home"`
		Away string `json:"away"`
	} `json:"teams"`
	Active struct {
		Prematch int `json:"prematch"`
		Inplay   int `json:"inplay"`
	} `json:"active"`
}

// OddsSeenRecord records lifecycle timestamps for a specific OddFeeds odd ID.
type OddsSeenRecord struct {
	ID     int64  `json:"id"`
	Open   string `json:"open"`
	Seen   string `json:"seen"`
	Closed string `json:"closed"`
}

// CollectionOptions configures a pre-match OddFeeds discovery + odds collection run.
type CollectionOptions struct {
	TargetCountries     []string
	TargetLeagueNames   []string
	MaxMatches          int
	MatchFilter         func(Match) bool
	IncludeOddsSeen     bool
	MaxOddsSeenSample   int
	OddTypeIDs          []int
	BookmakerIDs        []int
}

// DayCollection holds the full OddFeeds collection output for comparison and serving.
type DayCollection struct {
	Snapshot       oddsrelay.DayOddsSnapshot `json:"snapshot"`
	Tournaments    []Tournament              `json:"tournaments"`
	Leagues        []League                  `json:"leagues"`
	Matches        []Match                   `json:"matches"`
	Quotes         []NormalizedQuote         `json:"quotes"`
	OddsSeen       map[int64]OddsSeenRecord  `json:"odds_seen,omitempty"`
	UnknownTypeIDs map[int]int               `json:"unknown_type_ids,omitempty"`
	UnitsUsed      int                       `json:"units_used"`
	RequestsSent   int                       `json:"requests_sent"`
	Errors         []string                  `json:"errors,omitempty"`
}

// Client calls the OddFeeds POST /api/v1/feeds API with strict budget and rate limits.
type Client struct {
	Enabled         bool
	APIKey          string
	BaseURL         string
	HTTPClient      *http.Client
	MaxRequestUnits int
	RateLimitPerMin int
	BookmakerIDs    []int
	Now             func() time.Time
	Sleep           func(context.Context, time.Duration) error

	mu            sync.Mutex
	unitsUsed     int
	requestsSent  int
	recentReqUnix []time.Time
}

// NewClient constructs an OddFeeds client with conservative Free-plan defaults.
func NewClient(enabled bool, apiKey, baseURL string, maxUnits, rateLimitPerMin int, bookmakerIDs []int) *Client {
	trimmedBase := strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if trimmedBase == "" {
		trimmedBase = DefaultBaseURL
	}
	if maxUnits <= 0 {
		maxUnits = DefaultMaxRequestUnits
	}
	if rateLimitPerMin <= 0 {
		rateLimitPerMin = DefaultRateLimitPerMin
	}
	return &Client{
		Enabled:         enabled,
		APIKey:          strings.TrimSpace(apiKey),
		BaseURL:         trimmedBase,
		HTTPClient:      &http.Client{Timeout: 20 * time.Second},
		MaxRequestUnits: maxUnits,
		RateLimitPerMin: rateLimitPerMin,
		BookmakerIDs:    append([]int(nil), bookmakerIDs...),
		Now:             func() time.Time { return time.Now().UTC() },
		Sleep:           sleepWithContext,
	}
}

func sleepWithContext(ctx context.Context, d time.Duration) error {
	if d <= 0 {
		return nil
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

// UnitsUsed returns the cumulative estimated request units consumed by this client.
func (c *Client) UnitsUsed() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.unitsUsed
}

// RequestsSent returns the total HTTP requests attempted by this client.
func (c *Client) RequestsSent() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.requestsSent
}

// ResetBudget resets the client's per-run unit counter.
func (c *Client) ResetBudget() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.unitsUsed = 0
	c.requestsSent = 0
}

// EstimateUnits computes the documented OddFeeds request-unit cost for a request.
func EstimateUnits(scope string, idCount int, bookmakerCount int) int {
	if scope == "" || scope == "tournaments" {
		return 1
	}
	perBatch := MaxIDsPerDiscovery
	if scope == "odds" {
		perBatch = MaxMatchIDsPerOdds
	}
	primary := 1
	if idCount > 0 {
		primary = (idCount + perBatch - 1) / perBatch
	}
	bkMult := 1
	if bookmakerCount > 0 {
		bkMult = (bookmakerCount + MaxIDsPerDiscovery - 1) / MaxIDsPerDiscovery
	}
	return primary * bkMult
}

// FetchSoccerDayOdds implements oddsrelay.Provider for pre-match soccer odds.
func (c *Client) FetchSoccerDayOdds(ctx context.Context, startUTC, endUTC time.Time, _ bool) (oddsrelay.DayOddsSnapshot, error) {
	col, err := c.FetchDayCollection(ctx, startUTC, endUTC, CollectionOptions{
		OddTypeIDs:   SupportedOddTypeIDs(),
		BookmakerIDs: c.BookmakerIDs,
	})
	if err != nil {
		return oddsrelay.DayOddsSnapshot{}, err
	}
	return col.Snapshot, nil
}

// FetchTournaments retrieves pre-match tournaments (countries + International).
func (c *Client) FetchTournaments(ctx context.Context) ([]Tournament, error) {
	reqBody := map[string]any{
		"prematch": true,
		"inplay":   false,
	}
	var resp struct {
		Status string       `json:"status"`
		Error  string       `json:"error"`
		Time   string       `json:"time"`
		Data   []Tournament `json:"data"`
	}
	if err := c.doFeedRequest(ctx, "tournaments", 1, reqBody, &resp); err != nil {
		return nil, err
	}
	return resp.Data, nil
}

// FetchLeagues retrieves pre-match leagues for the given tournament IDs (batched by 100).
func (c *Client) FetchLeagues(ctx context.Context, tournamentIDs []int) ([]League, error) {
	if len(tournamentIDs) == 0 {
		return nil, nil
	}
	var out []League
	for i := 0; i < len(tournamentIDs); i += MaxIDsPerDiscovery {
		end := i + MaxIDsPerDiscovery
		if end > len(tournamentIDs) {
			end = len(tournamentIDs)
		}
		batch := tournamentIDs[i:end]
		reqBody := map[string]any{
			"scope":          "leagues",
			"tournament_ids": batch,
			"prematch":       true,
			"inplay":         false,
		}
		var resp struct {
			Status string   `json:"status"`
			Error  string   `json:"error"`
			Time   string   `json:"time"`
			Data   []League `json:"data"`
		}
		units := EstimateUnits("leagues", len(batch), 0)
		if err := c.doFeedRequest(ctx, "leagues", units, reqBody, &resp); err != nil {
			return out, err
		}
		out = append(out, resp.Data...)
	}
	return out, nil
}

// FetchMatches retrieves pre-match fixtures for the given league IDs (batched by 100).
func (c *Client) FetchMatches(ctx context.Context, leagueIDs []int) ([]Match, error) {
	if len(leagueIDs) == 0 {
		return nil, nil
	}
	var out []Match
	for i := 0; i < len(leagueIDs); i += MaxIDsPerDiscovery {
		end := i + MaxIDsPerDiscovery
		if end > len(leagueIDs) {
			end = len(leagueIDs)
		}
		batch := leagueIDs[i:end]
		reqBody := map[string]any{
			"scope":      "matches",
			"league_ids": batch,
			"prematch":   true,
			"inplay":     false,
		}
		var resp struct {
			Status string  `json:"status"`
			Error  string  `json:"error"`
			Time   string  `json:"time"`
			Data   []Match `json:"data"`
		}
		units := EstimateUnits("matches", len(batch), 0)
		if err := c.doFeedRequest(ctx, "matches", units, reqBody, &resp); err != nil {
			return out, err
		}
		out = append(out, resp.Data...)
	}
	return out, nil
}

// FetchOdds retrieves pre-match odds for the given match IDs (batched by 25 to stay
// within Free-plan 1 unit per 25 matches).
func (c *Client) FetchOdds(ctx context.Context, matchIDs []int64, oddTypeIDs, oddPeriodIDs, bookmakerIDs []int) ([]RawOdd, time.Time, error) {
	if len(matchIDs) == 0 {
		return nil, time.Time{}, nil
	}
	var out []RawOdd
	var serverTime time.Time
	for i := 0; i < len(matchIDs); i += MaxMatchIDsPerOdds {
		end := i + MaxMatchIDsPerOdds
		if end > len(matchIDs) {
			end = len(matchIDs)
		}
		batch := matchIDs[i:end]
		reqBody := map[string]any{
			"scope":     "odds",
			"match_ids": batch,
			"prematch":  true,
			"inplay":    false,
		}
		if len(oddTypeIDs) > 0 {
			reqBody["odd_type_ids"] = oddTypeIDs
		}
		if len(oddPeriodIDs) > 0 {
			reqBody["odd_period_ids"] = oddPeriodIDs
		}
		if len(bookmakerIDs) > 0 {
			reqBody["bookmaker_ids"] = bookmakerIDs
		}
		var resp struct {
			Status string `json:"status"`
			Error  string `json:"error"`
			Time   string `json:"time"`
			Data   struct {
				Prematch []RawOdd `json:"prematch"`
			} `json:"data"`
		}
		units := EstimateUnits("odds", len(batch), len(bookmakerIDs))
		if err := c.doFeedRequest(ctx, "odds", units, reqBody, &resp); err != nil {
			return out, serverTime, err
		}
		if serverTime.IsZero() && resp.Time != "" {
			if parsed, perr := ParseOddFeedsTimestamp(resp.Time); perr == nil {
				serverTime = parsed
			}
		}
		out = append(out, resp.Data.Prematch...)
	}
	return out, serverTime, nil
}

// FetchOddsSeen retrieves lifecycle timestamps (open, seen, closed) for odd IDs.
func (c *Client) FetchOddsSeen(ctx context.Context, oddIDs []int64, bookmakerIDs []int) ([]OddsSeenRecord, error) {
	if len(oddIDs) == 0 {
		return nil, nil
	}
	var out []OddsSeenRecord
	for i := 0; i < len(oddIDs); i += MaxIDsPerDiscovery {
		end := i + MaxIDsPerDiscovery
		if end > len(oddIDs) {
			end = len(oddIDs)
		}
		batch := oddIDs[i:end]
		reqBody := map[string]any{
			"scope":   "odds_seen",
			"odd_ids": batch,
		}
		if len(bookmakerIDs) > 0 {
			reqBody["bookmaker_ids"] = bookmakerIDs
		}
		var resp struct {
			Status string           `json:"status"`
			Error  string           `json:"error"`
			Data   []OddsSeenRecord `json:"data"`
		}
		units := EstimateUnits("odds_seen", len(batch), len(bookmakerIDs))
		if err := c.doFeedRequest(ctx, "odds_seen", units, reqBody, &resp); err != nil {
			return out, err
		}
		out = append(out, resp.Data...)
	}
	return out, nil
}

// FetchDayCollection runs the documented pre-match discovery + odds collection flow
// for fixtures kicking off in [startUTC, endUTC], returning both normalized quotes and
// an oddsrelay.DayOddsSnapshot compatible with MatchForge Recommendations.
func (c *Client) FetchDayCollection(
	ctx context.Context,
	startUTC, endUTC time.Time,
	opts CollectionOptions,
) (DayCollection, error) {
	nowFn := c.Now
	if nowFn == nil {
		nowFn = func() time.Time { return time.Now().UTC() }
	}
	capturedAt := nowFn().UTC()

	col := DayCollection{
		UnknownTypeIDs: make(map[int]int),
		OddsSeen:       make(map[int64]OddsSeenRecord),
	}

	tournaments, err := c.FetchTournaments(ctx)
	if err != nil {
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, err
	}
	col.Tournaments = tournaments

	tournamentIDs := selectTournamentIDs(tournaments, opts.TargetCountries)
	if len(tournamentIDs) == 0 {
		col.Snapshot = emptySnapshot(capturedAt, capturedAt)
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, nil
	}

	leagues, err := c.FetchLeagues(ctx, tournamentIDs)
	if err != nil {
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, err
	}
	col.Leagues = leagues

	leagueByID := make(map[int]League, len(leagues))
	leagueIDs := selectLeagueIDs(leagues, opts.TargetLeagueNames, leagueByID)
	if len(leagueIDs) == 0 {
		col.Snapshot = emptySnapshot(capturedAt, capturedAt)
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, nil
	}

	matches, err := c.FetchMatches(ctx, leagueIDs)
	if err != nil {
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, err
	}

	filteredMatches := filterPrematchWindowMatches(matches, startUTC, endUTC, opts.MaxMatches)
	col.Matches = filteredMatches
	if len(filteredMatches) == 0 {
		col.Snapshot = emptySnapshot(capturedAt, capturedAt)
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, nil
	}

	oddsTargets := filteredMatches
	if opts.MatchFilter != nil {
		oddsTargets = make([]Match, 0, len(filteredMatches))
		for _, m := range filteredMatches {
			if opts.MatchFilter(m) {
				oddsTargets = append(oddsTargets, m)
			}
		}
	}
	if len(oddsTargets) == 0 {
		col.Snapshot = emptySnapshot(capturedAt, capturedAt)
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, nil
	}

	matchByID := make(map[int64]Match, len(oddsTargets))
	matchIDs := make([]int64, 0, len(oddsTargets))
	for _, m := range oddsTargets {
		matchByID[m.ID] = m
		matchIDs = append(matchIDs, m.ID)
	}

	oddTypes := opts.OddTypeIDs
	if len(oddTypes) == 0 {
		oddTypes = SupportedOddTypeIDs()
	}
	bookmakerIDs := opts.BookmakerIDs
	if len(bookmakerIDs) == 0 {
		bookmakerIDs = c.BookmakerIDs
	}

	rawOdds, serverTime, err := c.FetchOdds(ctx, matchIDs, oddTypes, []int{PeriodFullTime}, bookmakerIDs)
	if err != nil {
		col.UnitsUsed = c.UnitsUsed()
		col.RequestsSent = c.RequestsSent()
		return col, err
	}
	if serverTime.IsZero() {
		serverTime = capturedAt
	}

	for _, raw := range rawOdds {
		nq, _, _, ok := NormalizeRawOdd(raw, capturedAt)
		if !ok {
			if raw.Active == 1 && raw.PeriodID == PeriodFullTime && raw.BackLayID == 0 {
				col.UnknownTypeIDs[raw.TypeID]++
			}
			continue
		}
		col.Quotes = append(col.Quotes, nq)
	}

	if opts.IncludeOddsSeen && len(col.Quotes) > 0 {
		sampleIDs := pickOddsSeenSample(col.Quotes, opts.MaxOddsSeenSample)
		if len(sampleIDs) > 0 {
			seenRecords, seenErr := c.FetchOddsSeen(ctx, sampleIDs, bookmakerIDs)
			if seenErr != nil {
				col.Errors = append(col.Errors, "odds_seen: "+seenErr.Error())
			} else {
				for _, rec := range seenRecords {
					col.OddsSeen[rec.ID] = rec
				}
				applyOddsSeen(col.Quotes, col.OddsSeen)
			}
		}
	}

	col.Snapshot = buildDaySnapshot(col.Quotes, matchByID, leagueByID, capturedAt, serverTime)
	col.UnitsUsed = c.UnitsUsed()
	col.RequestsSent = c.RequestsSent()
	return col, nil
}

func emptySnapshot(fetchedAt, processedAt time.Time) oddsrelay.DayOddsSnapshot {
	return oddsrelay.DayOddsSnapshot{
		Provider:    ProviderName,
		Bookmaker:   "multi",
		Region:      "global",
		FetchedAt:   fetchedAt.UTC(),
		ProcessedAt: processedAt.UTC(),
		Events:      []oddsrelay.EventOdds{},
	}
}

func selectTournamentIDs(tournaments []Tournament, targetCountries []string) []int {
	var targetSet map[string]bool
	if len(targetCountries) > 0 {
		targetSet = make(map[string]bool, len(targetCountries))
		for _, c := range targetCountries {
			norm := strings.ToLower(strings.TrimSpace(c))
			if norm != "" {
				targetSet[norm] = true
			}
		}
	}
	ids := make([]int, 0, len(tournaments))
	for _, t := range tournaments {
		if t.PrematchLeaguesCnt <= 0 {
			continue
		}
		if len(targetSet) > 0 {
			name := strings.ToLower(strings.TrimSpace(t.Name))
			if !targetSet[name] && name != "international" {
				continue
			}
		}
		ids = append(ids, t.ID)
	}
	sort.Ints(ids)
	return ids
}

func selectLeagueIDs(leagues []League, targetLeagueNames []string, byID map[int]League) []int {
	var targetSet map[string]bool
	if len(targetLeagueNames) > 0 {
		targetSet = make(map[string]bool, len(targetLeagueNames))
		for _, l := range targetLeagueNames {
			norm := strings.ToLower(strings.TrimSpace(l))
			if norm != "" {
				targetSet[norm] = true
			}
		}
	}
	ids := make([]int, 0, len(leagues))
	for _, l := range leagues {
		byID[l.ID] = l
		if l.PrematchMatchesCnt <= 0 {
			continue
		}
		if len(targetSet) > 0 && !targetSet[strings.ToLower(strings.TrimSpace(l.Name))] {
			continue
		}
		ids = append(ids, l.ID)
	}
	sort.Ints(ids)
	return ids
}

func filterPrematchWindowMatches(matches []Match, startUTC, endUTC time.Time, maxMatches int) []Match {
	out := make([]Match, 0, len(matches))
	for _, m := range matches {
		if m.Active.Prematch != 1 {
			continue
		}
		kickoff, err := ParseOddFeedsTimestamp(m.Start)
		if err != nil {
			continue
		}
		if !startUTC.IsZero() && kickoff.Before(startUTC.UTC()) {
			continue
		}
		if !endUTC.IsZero() && kickoff.After(endUTC.UTC()) {
			continue
		}
		out = append(out, m)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].Start != out[j].Start {
			return out[i].Start < out[j].Start
		}
		return out[i].ID < out[j].ID
	})
	if maxMatches > 0 && len(out) > maxMatches {
		out = out[:maxMatches]
	}
	return out
}

func pickOddsSeenSample(quotes []NormalizedQuote, limit int) []int64 {
	if limit <= 0 {
		limit = DefaultOddsSeenSample
	}
	seen := make(map[int64]struct{}, limit)
	ids := make([]int64, 0, limit)
	for _, q := range quotes {
		if q.QuoteID <= 0 {
			continue
		}
		if _, dup := seen[q.QuoteID]; dup {
			continue
		}
		seen[q.QuoteID] = struct{}{}
		ids = append(ids, q.QuoteID)
		if len(ids) >= limit {
			break
		}
	}
	return ids
}

func applyOddsSeen(quotes []NormalizedQuote, seen map[int64]OddsSeenRecord) {
	for i := range quotes {
		rec, ok := seen[quotes[i].QuoteID]
		if !ok {
			continue
		}
		if ts, err := ParseOddFeedsTimestamp(rec.Open); err == nil {
			quotes[i].SeenOpenUTC = &ts
		}
		if ts, err := ParseOddFeedsTimestamp(rec.Seen); err == nil {
			quotes[i].SeenLastUTC = &ts
		}
		if strings.TrimSpace(rec.Closed) != "" {
			if ts, err := ParseOddFeedsTimestamp(rec.Closed); err == nil {
				quotes[i].SeenClosedUTC = &ts
			}
		}
	}
}

func buildDaySnapshot(
	quotes []NormalizedQuote,
	matchByID map[int64]Match,
	leagueByID map[int]League,
	fetchedAt, processedAt time.Time,
) oddsrelay.DayOddsSnapshot {
	type evBookKey struct {
		matchID      int64
		bookmakerKey string
	}
	type evMarkets struct {
		event   oddsrelay.EventOdds
		markets map[string]*oddsrelay.MarketOdds
	}

	grouped := make(map[evBookKey]*evMarkets)
	order := make([]evBookKey, 0)
	for _, q := range quotes {
		if q.SeenClosedUTC != nil {
			// Disappeared/closed quotes must not be presented as live.
			continue
		}
		m, ok := matchByID[q.MatchID]
		if !ok {
			continue
		}
		kickoff, err := ParseOddFeedsTimestamp(m.Start)
		if err != nil {
			continue
		}
		key := evBookKey{matchID: q.MatchID, bookmakerKey: q.BookmakerKey}
		entry, exists := grouped[key]
		if !exists {
			leagueName := ""
			if lg, ok := leagueByID[m.LeagueID]; ok {
				leagueName = lg.Name
			}
			entry = &evMarkets{
				event: oddsrelay.EventOdds{
					EventID:        strconv.FormatInt(m.ID, 10),
					SportKey:       "soccer",
					SportTitle:     leagueName,
					CompetitionKey: strconv.Itoa(m.LeagueID),
					CommenceTime:   kickoff.UTC(),
					HomeTeam:       strings.TrimSpace(m.Teams.Home),
					AwayTeam:       strings.TrimSpace(m.Teams.Away),
					BookmakerKey:   q.BookmakerKey,
					BookmakerName:  q.BookmakerName,
					LastUpdate:     q.PriceChangedAtUTC,
					LastRead:       q.CapturedAtUTC,
				},
				markets: make(map[string]*oddsrelay.MarketOdds),
			}
			grouped[key] = entry
			order = append(order, key)
		}
		if q.PriceChangedAtUTC.After(entry.event.LastUpdate) {
			entry.event.LastUpdate = q.PriceChangedAtUTC
		}

		mk, mkOK := entry.markets[q.MarketKey]
		if !mkOK {
			mk = &oddsrelay.MarketOdds{
				Key:        q.MarketKey,
				LastUpdate: q.PriceChangedAtUTC,
			}
			entry.markets[q.MarketKey] = mk
		}
		if q.PriceChangedAtUTC.After(mk.LastUpdate) {
			mk.LastUpdate = q.PriceChangedAtUTC
		}
		var pt *float64
		if q.Line != nil {
			v := *q.Line
			pt = &v
		}
		outcome := oddsrelay.OutcomeOdds{
			Name:    q.SelectionKey,
			Price:   q.DecimalOdds,
			Side:    q.Side,
			Point:   pt,
			QuoteID: strconv.FormatInt(q.QuoteID, 10),
			Period:  "FULL_TIME",
		}
		switch q.MarketKey {
		case "double_chance":
			switch q.SelectionKey {
			case "HOME_OR_DRAW":
				outcome.Name = "1X"
			case "HOME_OR_AWAY":
				outcome.Name = "12"
			case "AWAY_OR_DRAW":
				outcome.Name = "X2"
			}
		case "btts":
			if q.SelectionKey == "YES" {
				outcome.Name = "Yes"
			} else {
				outcome.Name = "No"
			}
		case "team_total_home":
			outcome.Team = "home"
			outcome.Unit = "goals"
		case "team_total_away":
			outcome.Team = "away"
			outcome.Unit = "goals"
		case "over_under", "handicap":
			outcome.Unit = "goals"
		}
		mk.Outcomes = append(mk.Outcomes, outcome)
	}

	events := make([]oddsrelay.EventOdds, 0, len(order))
	for _, k := range order {
		entry := grouped[k]
		mkKeys := make([]string, 0, len(entry.markets))
		for mkKey := range entry.markets {
			mkKeys = append(mkKeys, mkKey)
		}
		sort.Strings(mkKeys)
		for _, mkKey := range mkKeys {
			entry.event.Markets = append(entry.event.Markets, *entry.markets[mkKey])
		}
		events = append(events, entry.event)
	}

	return oddsrelay.DayOddsSnapshot{
		Provider:    ProviderName,
		Bookmaker:   "multi",
		Region:      "global",
		FetchedAt:   fetchedAt.UTC(),
		ProcessedAt: processedAt.UTC(),
		Cached:      false,
		Events:      events,
	}
}

func (c *Client) doFeedRequest(ctx context.Context, scope string, estimatedUnits int, payload any, dest any) error {
	if !c.Enabled {
		return &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnconfigured,
			Code:    "oddfeeds_disabled",
			Message: "OddFeeds provider is disabled",
		}
	}
	if strings.TrimSpace(c.APIKey) == "" {
		return &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnconfigured,
			Code:    "missing_api_key",
			Message: "ODD_FEEDS_API_KEY is not configured",
		}
	}

	bodyBytes, err := json.Marshal(payload)
	if err != nil {
		return &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    "invalid_request",
			Message: "failed to encode OddFeeds request",
			Err:     err,
		}
	}

	backoffs := []time.Duration{0, 250 * time.Millisecond, 750 * time.Millisecond}
	var lastErr error
	for attempt, wait := range backoffs {
		if attempt > 0 {
			sleepFn := c.Sleep
			if sleepFn == nil {
				sleepFn = sleepWithContext
			}
			if err := sleepFn(ctx, wait); err != nil {
				return &oddsrelay.ProviderError{
					Status:  oddsrelay.StatusUnavailable,
					Code:    "context_cancelled",
					Message: "OddFeeds request cancelled",
					Err:     err,
				}
			}
		}

		if err := c.reserveBudgetAndRate(ctx, scope, estimatedUnits); err != nil {
			return err
		}

		retryable, retryAfter, reqErr := c.sendOnce(ctx, bodyBytes, dest)
		if reqErr == nil {
			return nil
		}
		lastErr = reqErr
		if !retryable {
			return reqErr
		}
		if retryAfter > 0 && attempt == 0 {
			sleepFn := c.Sleep
			if sleepFn == nil {
				sleepFn = sleepWithContext
			}
			if err := sleepFn(ctx, retryAfter); err != nil {
				return &oddsrelay.ProviderError{
					Status:  oddsrelay.StatusUnavailable,
					Code:    "context_cancelled",
					Message: "OddFeeds request cancelled",
					Err:     err,
				}
			}
		}
	}
	return lastErr
}

func (c *Client) reserveBudgetAndRate(ctx context.Context, scope string, units int) error {
	if units <= 0 {
		units = 1
	}
	nowFn := c.Now
	if nowFn == nil {
		nowFn = func() time.Time { return time.Now().UTC() }
	}
	sleepFn := c.Sleep
	if sleepFn == nil {
		sleepFn = sleepWithContext
	}

	for {
		c.mu.Lock()
		maxUnits := c.MaxRequestUnits
		if maxUnits <= 0 {
			maxUnits = DefaultMaxRequestUnits
		}
		if c.unitsUsed+units > maxUnits {
			used := c.unitsUsed
			c.mu.Unlock()
			return &oddsrelay.ProviderError{
				Status:  oddsrelay.StatusRateLimited,
				Code:    "budget_exceeded",
				Message: fmt.Sprintf("OddFeeds request budget exceeded (%d + %d > %d units for scope=%s)", used, units, maxUnits, scope),
			}
		}

		now := nowFn().UTC()
		cutoff := now.Add(-60 * time.Second)
		kept := c.recentReqUnix[:0]
		for _, ts := range c.recentReqUnix {
			if ts.After(cutoff) {
				kept = append(kept, ts)
			}
		}
		c.recentReqUnix = kept

		rateLimit := c.RateLimitPerMin
		if rateLimit <= 0 {
			rateLimit = DefaultRateLimitPerMin
		}
		if len(c.recentReqUnix)+units <= rateLimit || len(c.recentReqUnix) == 0 {
			c.unitsUsed += units
			c.requestsSent++
			for i := 0; i < units; i++ {
				c.recentReqUnix = append(c.recentReqUnix, now)
			}
			c.mu.Unlock()
			return nil
		}
		waitDur := c.recentReqUnix[0].Add(60 * time.Second).Sub(now)
		c.mu.Unlock()

		if waitDur < 50*time.Millisecond {
			waitDur = 50 * time.Millisecond
		}
		if err := sleepFn(ctx, waitDur); err != nil {
			return &oddsrelay.ProviderError{
				Status:  oddsrelay.StatusUnavailable,
				Code:    "context_cancelled",
				Message: "OddFeeds rate-limit wait cancelled",
				Err:     err,
			}
		}
	}
}

func (c *Client) sendOnce(ctx context.Context, bodyBytes []byte, dest any) (retryable bool, retryAfter time.Duration, err error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.BaseURL, bytes.NewReader(bodyBytes))
	if err != nil {
		return false, 0, &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    "invalid_request",
			Message: "failed to construct OddFeeds request",
			Err:     err,
		}
	}
	req.Header.Set("Authorization", "Bearer "+c.APIKey)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", "MatchForge-Recommended/1.0")

	httpClient := c.HTTPClient
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 20 * time.Second}
	}
	resp, err := httpClient.Do(req)
	if err != nil {
		return true, 0, &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    "network_error",
			Message: "OddFeeds request failed",
			Err:     sanitizeError(err, c.APIKey),
		}
	}
	defer resp.Body.Close()

	rawBody, readErr := io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes))
	if readErr != nil {
		return true, 0, &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    "read_error",
			Message: "failed to read OddFeeds response",
			Err:     readErr,
		}
	}

	if resp.StatusCode != http.StatusOK {
		return classifyHTTPError(resp.StatusCode, resp.Header.Get("Retry-After"), rawBody, c.APIKey)
	}

	// Verify status envelope even on HTTP 200 (OddFeeds sends feed errors as HTTP 200 with status != "ok").
	var envelope struct {
		Status string `json:"status"`
		Error  string `json:"error"`
	}
	if err := json.Unmarshal(rawBody, &envelope); err != nil {
		// OddFeeds closes stream on partial/cut responses leaving incomplete JSON; retryable.
		return true, 0, &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    "incomplete_response",
			Message: "OddFeeds returned incomplete or invalid JSON",
			Err:     err,
		}
	}
	if strings.TrimSpace(envelope.Status) != "ok" {
		msg := sanitizeString(strings.TrimSpace(envelope.Error), c.APIKey)
		if msg == "" {
			msg = fmt.Sprintf("OddFeeds feed status %q", envelope.Status)
		}
		return false, 0, &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    "feed_error",
			Message: msg,
		}
	}

	if err := json.Unmarshal(rawBody, dest); err != nil {
		return true, 0, &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    "malformed_response",
			Message: "OddFeeds payload did not match expected schema",
			Err:     err,
		}
	}
	return false, 0, nil
}

func classifyHTTPError(statusCode int, retryAfterHeader string, body []byte, secret string) (bool, time.Duration, error) {
	var errBody struct {
		Error   string `json:"error"`
		Message string `json:"message"`
	}
	_ = json.Unmarshal(body, &errBody)
	msg := sanitizeString(strings.TrimSpace(errBody.Error), secret)
	if msg == "" {
		msg = sanitizeString(strings.TrimSpace(errBody.Message), secret)
	}
	if msg == "" {
		msg = fmt.Sprintf("OddFeeds HTTP %d", statusCode)
	}

	switch statusCode {
	case http.StatusBadRequest:
		return false, 0, &oddsrelay.ProviderError{Status: oddsrelay.StatusUnavailable, Code: "bad_request", Message: msg}
	case http.StatusUnauthorized, http.StatusForbidden:
		return false, 0, &oddsrelay.ProviderError{Status: oddsrelay.StatusAuthFailed, Code: "auth_failed", Message: msg}
	case http.StatusTooManyRequests:
		retryAfter := parseRetryAfter(retryAfterHeader)
		lower := strings.ToLower(msg)
		if retryAfter > 60*time.Second || strings.Contains(lower, "month") || strings.Contains(lower, "used up") {
			return false, 0, &oddsrelay.ProviderError{Status: oddsrelay.StatusRateLimited, Code: "quota_exhausted", Message: msg}
		}
		return retryAfter > 0, retryAfter, &oddsrelay.ProviderError{Status: oddsrelay.StatusRateLimited, Code: "rate_limited", Message: msg}
	default:
		retryable := statusCode >= 500
		return retryable, parseRetryAfter(retryAfterHeader), &oddsrelay.ProviderError{
			Status:  oddsrelay.StatusUnavailable,
			Code:    fmt.Sprintf("http_%d", statusCode),
			Message: msg,
		}
	}
}

func parseRetryAfter(raw string) time.Duration {
	secs, err := strconv.Atoi(strings.TrimSpace(raw))
	if err != nil || secs <= 0 {
		return 0
	}
	return time.Duration(secs) * time.Second
}

func sanitizeString(input, secret string) string {
	if secret == "" {
		return input
	}
	return strings.ReplaceAll(input, secret, "[REDACTED]")
}

func sanitizeError(err error, secret string) error {
	if err == nil || secret == "" {
		return err
	}
	msg := sanitizeString(err.Error(), secret)
	if msg == err.Error() {
		return err
	}
	return errors.New(msg)
}
