package sportybetdirect

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"math/rand"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"football-forecasting/go/api/internal/odds"
)

const (
	ProviderName         = "sportybet_direct"
	DefaultBaseURL       = "https://www.sportybet.com"
	DefaultRegion        = "ng"
	DefaultBookmakerKey  = "sportybet_ng"
	DefaultBookmakerName = "SportyBet NG"
	DefaultSportID       = "sr:sport:1"
	DefaultMarketIDs     = "1,10,11,16,18,19,20,29,450004,450005,450006"
	BizCodeOK            = 10000

	ProductIDLive     = 1
	ProductIDPreMatch = 3

	DefaultPageSize           = 100
	DefaultMaxPages           = 10
	DefaultMaxRetries         = 3
	DefaultMinRequestInterval = 250 * time.Millisecond
	DefaultRetryBaseDelay     = 600 * time.Millisecond
	DefaultRateLimitBaseDelay = 2 * time.Second
	DefaultRateLimitMaxDelay  = 20 * time.Second
	DefaultStaleThreshold     = 5 * time.Minute
	maxResponseBytes          = 32 << 20
	defaultUserAgent          = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

// RequestMetrics captures timing and diagnostic metadata for one SportyBet API call.
type RequestMetrics struct {
	Endpoint           string    `json:"endpoint"`
	Query              string    `json:"query,omitempty"`
	HTTPStatus         int       `json:"http_status"`
	BizCode            int       `json:"biz_code"`
	Message            string    `json:"message,omitempty"`
	Bytes              int       `json:"bytes"`
	LatencyMS          int64     `json:"latency_ms"`
	Attempts           int       `json:"attempts"`
	RetrievedAtUTC     time.Time `json:"retrieved_at_utc"`
	DuplicateEvents    int       `json:"duplicate_events,omitempty"`
	EventsReturned     int       `json:"events_returned,omitempty"`
	RateLimitTriggered bool      `json:"rate_limit_triggered,omitempty"`
	Error              string    `json:"error,omitempty"`
}

// RawEnvelope is SportyBet's JSON response wrapper. HTTP 200 can still carry
// non-10000 bizCode values (including rate-limit responses).
type RawEnvelope struct {
	BizCode int             `json:"bizCode"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data"`
}

type rawUpcomingData struct {
	TotalNum    int             `json:"totalNum"`
	Tournaments []RawTournament `json:"tournaments"`
}

// RawTournament represents one tournament bucket in pcUpcomingEvents.
type RawTournament struct {
	ID           string     `json:"id"`
	Name         string     `json:"name"`
	CategoryID   string     `json:"categoryId,omitempty"`
	CategoryName string     `json:"categoryName,omitempty"`
	Events       []RawEvent `json:"events"`
}

// RawSportCategory holds nested sport/category/tournament metadata on event payloads.
type RawSportCategory struct {
	ID         string `json:"id"`
	Name       string `json:"name"`
	Tournament struct {
		ID   string `json:"id"`
		Name string `json:"name"`
	} `json:"tournament"`
}

// RawSport holds sport metadata attached to a RawEvent.
type RawSport struct {
	ID       string           `json:"id"`
	Name     string           `json:"name"`
	Category RawSportCategory `json:"category"`
}

// RawEvent represents a SportyBet fixture from pcUpcomingEvents, event, or liveOrPrematchEvents.
type RawEvent struct {
	EventID           string      `json:"eventId"`
	GameID            string      `json:"gameId,omitempty"`
	ProductStatus     string      `json:"productStatus,omitempty"`
	EstimateStartTime int64       `json:"estimateStartTime"`
	Status            int         `json:"status"`
	MatchStatus       string      `json:"matchStatus,omitempty"`
	HomeTeamID        string      `json:"homeTeamId,omitempty"`
	HomeTeamName      string      `json:"homeTeamName"`
	AwayTeamID        string      `json:"awayTeamId,omitempty"`
	AwayTeamName      string      `json:"awayTeamName"`
	TotalMarketSize   int         `json:"totalMarketSize,omitempty"`
	SetScore          string      `json:"setScore,omitempty"`
	PlayedSeconds     string      `json:"playedSeconds,omitempty"`
	Sport             RawSport    `json:"sport"`
	Markets           []RawMarket `json:"markets"`

	// Populated by the client upon retrieval (not part of SportyBet's JSON payload).
	TournamentID   string    `json:"-"`
	TournamentName string    `json:"-"`
	CategoryID     string    `json:"-"`
	CategoryName   string    `json:"-"`
	RetrievedAtUTC time.Time `json:"-"`
}

// RawMarket represents one betting market attached to a RawEvent.
type RawMarket struct {
	ID                 string       `json:"id"`
	Desc               string       `json:"desc"`
	Name               string       `json:"name"`
	Title              string       `json:"title,omitempty"`
	Specifier          string       `json:"specifier,omitempty"`
	Status             int          `json:"status"`
	Group              string       `json:"group,omitempty"`
	Product            int          `json:"product,omitempty"`
	LastOddsChangeTime int64        `json:"lastOddsChangeTime,omitempty"`
	Outcomes           []RawOutcome `json:"outcomes"`
}

// RawOutcome represents one selectable betting outcome and its decimal odds.
type RawOutcome struct {
	ID          string `json:"id"`
	Desc        string `json:"desc"`
	Odds        string `json:"odds"`
	Probability string `json:"probability,omitempty"`
	IsActive    int    `json:"isActive"`
}

// Client is a read-only HTTP client for SportyBet's public factsCenter JSON endpoints.
// It implements odds.Provider and odds.LiveProvider independently with no third-party aggregator token required.
type Client struct {
	BaseURL            string
	Region             string
	BookmakerKey       string
	BookmakerName      string
	MarketIDs          string
	HTTPClient         *http.Client
	MinRequestInterval time.Duration
	MaxRetries         int
	RetryBaseDelay     time.Duration
	RateLimitBaseDelay time.Duration
	RateLimitMaxDelay  time.Duration
	PageSize           int
	MaxPages           int
	StaleThreshold     time.Duration
	Now                func() time.Time
	Sleep              func(context.Context, time.Duration) error

	mu              sync.Mutex
	lastRequestAt   time.Time
	healthMu        sync.RWMutex
	lastSuccessUTC  time.Time
	lastAttemptUTC  time.Time
	lastError       string
	lastLatencyMS   int64
	totalRequests   int64
	successRequests int64
	failedRequests  int64
	rateLimitHits   int64
	upcomingCovered int
	liveCovered     int
	excludedCovered int
	invalidSkipped  int64
	dupesSkipped    int64
	latestSnapshot  *odds.DayOddsSnapshot
	syncMode        odds.SyncLifecycle
	syncStage       string
}

// Health returns an evidence-backed health snapshot. Healthy is only true when
// a recent successful retrieval occurred within StaleThreshold.
func (c *Client) Health() odds.ProviderHealth {
	c.healthMu.RLock()
	defer c.healthMu.RUnlock()

	now := c.nowUTC()
	staleLimit := c.StaleThreshold
	if staleLimit <= 0 {
		staleLimit = DefaultStaleThreshold
	}
	h := odds.ProviderHealth{
		Provider:                ProviderName,
		Status:                  odds.StatusUnconfigured,
		TotalRequests:           c.totalRequests,
		SuccessfulRequests:      c.successRequests,
		FailedRequests:          c.failedRequests,
		RateLimitHits:           c.rateLimitHits,
		LastLatencyMS:           c.lastLatencyMS,
		LastError:               c.lastError,
		UpcomingFixturesCovered: c.upcomingCovered,
		LiveFixturesCovered:     c.liveCovered,
		ExcludedGoalsCovered:    c.excludedCovered,
		InvalidOddsSkipped:      c.invalidSkipped,
		DuplicateEventsSkipped:  c.dupesSkipped,
		SyncMode:                c.syncMode,
		SyncStage:               c.syncStage,
	}
	if h.SyncMode == "" {
		h.SyncMode = odds.SyncLifecycleIdle
	}
	if !c.lastAttemptUTC.IsZero() {
		t := c.lastAttemptUTC
		h.LastAttemptUTC = &t
	}
	if !c.lastSuccessUTC.IsZero() {
		t := c.lastSuccessUTC
		h.LastSuccessUTC = &t
		age := now.Sub(c.lastSuccessUTC).Seconds()
		h.FreshnessAgeSeconds = &age
		if now.Sub(c.lastSuccessUTC) <= staleLimit {
			h.Healthy = true
			h.Status = odds.StatusOK
		} else {
			h.Healthy = false
			h.Status = odds.StatusUnavailable
		}
	} else if c.failedRequests > 0 {
		h.Status = odds.StatusUnavailable
	}
	return h
}

// SetSyncState updates the operational sync lifecycle and stage shown in Health().
func (c *Client) SetSyncState(mode odds.SyncLifecycle, stage string) {
	c.healthMu.Lock()
	defer c.healthMu.Unlock()
	c.syncMode = mode
	c.syncStage = stage
}

// LatestSnapshot returns the most recently fetched pre-match DayOddsSnapshot, if any.
func (c *Client) LatestSnapshot() (odds.DayOddsSnapshot, bool) {
	c.healthMu.RLock()
	defer c.healthMu.RUnlock()
	if c.latestSnapshot == nil {
		return odds.DayOddsSnapshot{}, false
	}
	return *c.latestSnapshot, true
}

func (c *Client) recordRequestOutcome(metrics RequestMetrics, err error) {
	c.healthMu.Lock()
	defer c.healthMu.Unlock()
	c.totalRequests++
	c.lastAttemptUTC = metrics.RetrievedAtUTC
	if c.lastAttemptUTC.IsZero() {
		c.lastAttemptUTC = c.nowUTC()
	}
	c.lastLatencyMS = metrics.LatencyMS
	if metrics.RateLimitTriggered {
		c.rateLimitHits++
	}
	if metrics.DuplicateEvents > 0 {
		c.dupesSkipped += int64(metrics.DuplicateEvents)
	}
	if err != nil {
		c.failedRequests++
		c.lastError = err.Error()
		return
	}
	c.successRequests++
	c.lastSuccessUTC = c.lastAttemptUTC
	c.lastError = ""
}

// NewClient constructs a polite read-only SportyBet Direct client with safe defaults.
func NewClient(baseURL, region string) *Client {
	trimmedBase := strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if trimmedBase == "" {
		trimmedBase = DefaultBaseURL
	}
	trimmedRegion := strings.ToLower(strings.TrimSpace(region))
	if trimmedRegion == "" {
		trimmedRegion = DefaultRegion
	}
	return &Client{
		BaseURL:            trimmedBase,
		Region:             trimmedRegion,
		BookmakerKey:       DefaultBookmakerKey,
		BookmakerName:      DefaultBookmakerName,
		MarketIDs:          DefaultMarketIDs,
		HTTPClient:         &http.Client{Timeout: 15 * time.Second},
		MinRequestInterval: DefaultMinRequestInterval,
		MaxRetries:         DefaultMaxRetries,
		RetryBaseDelay:     DefaultRetryBaseDelay,
		RateLimitBaseDelay: DefaultRateLimitBaseDelay,
		RateLimitMaxDelay:  DefaultRateLimitMaxDelay,
		PageSize:           DefaultPageSize,
		MaxPages:           DefaultMaxPages,
		StaleThreshold:     DefaultStaleThreshold,
		Now:                func() time.Time { return time.Now().UTC() },
		Sleep:              sleepWithContext,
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

func (c *Client) nowUTC() time.Time {
	if c.Now != nil {
		return c.Now().UTC()
	}
	return time.Now().UTC()
}

func (c *Client) sleepCtx(ctx context.Context, d time.Duration) error {
	if c.Sleep != nil {
		return c.Sleep(ctx, d)
	}
	return sleepWithContext(ctx, d)
}

func (c *Client) waitForSlot(ctx context.Context) error {
	interval := c.MinRequestInterval
	if interval <= 0 {
		return nil
	}
	for {
		c.mu.Lock()
		now := c.nowUTC()
		wait := interval - now.Sub(c.lastRequestAt)
		if wait <= 0 {
			c.lastRequestAt = now
			c.mu.Unlock()
			return nil
		}
		c.mu.Unlock()
		if err := c.sleepCtx(ctx, wait); err != nil {
			return err
		}
	}
}

func isRateLimitMessage(msg string) bool {
	lower := strings.ToLower(msg)
	return strings.Contains(lower, "rate limit") || strings.Contains(lower, "too many requests")
}

func isRetryableHTTPStatus(status int) bool {
	return status == http.StatusRequestTimeout || status == http.StatusTooManyRequests || status >= 500
}

func (c *Client) retryDelay(attempt int, rateLimited bool) time.Duration {
	base := c.RetryBaseDelay
	if base <= 0 {
		base = DefaultRetryBaseDelay
	}
	maxD := 10 * time.Second
	if rateLimited {
		base = c.RateLimitBaseDelay
		if base <= 0 {
			base = DefaultRateLimitBaseDelay
		}
		if c.RateLimitMaxDelay > 0 {
			maxD = c.RateLimitMaxDelay
		} else {
			maxD = DefaultRateLimitMaxDelay
		}
	}
	mult := math.Pow(2, float64(attempt))
	d := time.Duration(float64(base) * mult)
	if d > maxD {
		d = maxD
	}
	// Light deterministic-safe jitter [0.9, 1.1]
	jitter := 0.9 + rand.Float64()*0.2
	return time.Duration(float64(d) * jitter)
}

// getEnvelope performs one logical request and records its final outcome, whatever the failure,
// so Health() never misses transport errors, timeouts or HTTP failures.
func (c *Client) getEnvelope(ctx context.Context, path string, query url.Values) (RawEnvelope, RequestMetrics, error) {
	env, metrics, err := c.requestEnvelope(ctx, path, query)
	if err != nil {
		err = odds.AsProviderError(ProviderName, err)
	}
	c.recordRequestOutcome(metrics, err)
	return env, metrics, err
}

func (c *Client) requestEnvelope(ctx context.Context, path string, query url.Values) (RawEnvelope, RequestMetrics, error) {
	httpClient := c.HTTPClient
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 15 * time.Second}
	}
	fullURL := fmt.Sprintf("%s/api/%s/%s", c.BaseURL, c.Region, strings.TrimLeft(path, "/"))
	encodedQuery := query.Encode()
	if encodedQuery != "" {
		fullURL += "?" + encodedQuery
	}
	metrics := RequestMetrics{
		Endpoint: path,
		Query:    encodedQuery,
	}

	maxRetries := c.MaxRetries
	if maxRetries < 0 {
		maxRetries = 0
	}

	var lastErr error
	for attempt := 0; attempt <= maxRetries; attempt++ {
		metrics.Attempts = attempt + 1
		if err := c.waitForSlot(ctx); err != nil {
			metrics.Error = err.Error()
			return RawEnvelope{}, metrics, err
		}

		req, err := http.NewRequestWithContext(ctx, http.MethodGet, fullURL, nil)
		if err != nil {
			metrics.Error = err.Error()
			return RawEnvelope{}, metrics, err
		}
		req.Header.Set("User-Agent", defaultUserAgent)
		req.Header.Set("Accept", "application/json, text/plain, */*")
		req.Header.Set("clientid", "web")
		req.Header.Set("operid", "2")
		req.Header.Set("platform", "web")
		req.Header.Set("Referer", fmt.Sprintf("%s/%s/sport/football", c.BaseURL, c.Region))

		started := c.nowUTC()
		resp, err := httpClient.Do(req)
		metrics.LatencyMS = c.nowUTC().Sub(started).Milliseconds()
		metrics.RetrievedAtUTC = c.nowUTC()

		if err != nil {
			lastErr = err
			metrics.Error = err.Error()
			// The HTTP client's own per-request timeout also reads as DeadlineExceeded; only a
			// finished caller context makes another attempt pointless.
			if ctx.Err() != nil {
				return RawEnvelope{}, metrics, err
			}
			if attempt < maxRetries {
				if serr := c.sleepCtx(ctx, c.retryDelay(attempt, false)); serr != nil {
					return RawEnvelope{}, metrics, serr
				}
				continue
			}
			return RawEnvelope{}, metrics, err
		}

		metrics.HTTPStatus = resp.StatusCode
		body, readErr := io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes))
		_ = resp.Body.Close()
		metrics.Bytes = len(body)

		if readErr != nil {
			lastErr = readErr
			metrics.Error = readErr.Error()
			if attempt < maxRetries {
				if serr := c.sleepCtx(ctx, c.retryDelay(attempt, false)); serr != nil {
					return RawEnvelope{}, metrics, serr
				}
				continue
			}
			return RawEnvelope{}, metrics, readErr
		}

		if resp.StatusCode != http.StatusOK {
			rateLimited := resp.StatusCode == http.StatusTooManyRequests
			if rateLimited {
				metrics.RateLimitTriggered = true
			}
			lastErr = &odds.ProviderError{
				Provider: ProviderName,
				Status:   odds.StatusUnavailable,
				Code:     fmt.Sprintf("http_%d", resp.StatusCode),
				Message:  fmt.Sprintf("sportybet HTTP %d on %s", resp.StatusCode, path),
			}
			if rateLimited {
				lastErr.(*odds.ProviderError).Status = odds.StatusRateLimited
			}
			metrics.Error = lastErr.Error()
			if isRetryableHTTPStatus(resp.StatusCode) && attempt < maxRetries {
				if serr := c.sleepCtx(ctx, c.retryDelay(attempt, rateLimited)); serr != nil {
					return RawEnvelope{}, metrics, serr
				}
				continue
			}
			return RawEnvelope{}, metrics, lastErr
		}

		if len(strings.TrimSpace(string(body))) == 0 {
			err := &odds.ProviderError{
				Provider: ProviderName,
				Status:   odds.StatusUnavailable,
				Code:     "empty_body",
				Message:  fmt.Sprintf("sportybet returned empty body on %s", path),
			}
			metrics.Error = err.Error()
			return RawEnvelope{}, metrics, err
		}

		var env RawEnvelope
		if err := json.Unmarshal(body, &env); err != nil {
			perr := &odds.ProviderError{
				Provider: ProviderName,
				Status:   odds.StatusUnavailable,
				Code:     "malformed_json",
				Message:  fmt.Sprintf("sportybet malformed JSON on %s: %v", path, err),
				Err:      err,
			}
			metrics.Error = perr.Error()
			return RawEnvelope{}, metrics, perr
		}

		metrics.BizCode = env.BizCode
		metrics.Message = env.Message

		if env.BizCode != BizCodeOK {
			rateLimited := isRateLimitMessage(env.Message)
			status := odds.StatusUnavailable
			code := fmt.Sprintf("bizcode_%d", env.BizCode)
			if rateLimited {
				status = odds.StatusRateLimited
				code = "rate_limited"
				metrics.RateLimitTriggered = true
			}
			lastErr = &odds.ProviderError{
				Provider: ProviderName,
				Status:   status,
				Code:     code,
				Message:  fmt.Sprintf("sportybet bizCode=%d message=%s on %s", env.BizCode, env.Message, path),
			}
			metrics.Error = lastErr.Error()
			if rateLimited && attempt < maxRetries {
				if serr := c.sleepCtx(ctx, c.retryDelay(attempt, true)); serr != nil {
					return RawEnvelope{}, metrics, serr
				}
				continue
			}
			return RawEnvelope{}, metrics, lastErr
		}

		if len(env.Data) == 0 || string(env.Data) == "null" {
			err := &odds.ProviderError{
				Provider: ProviderName,
				Status:   odds.StatusUnavailable,
				Code:     "missing_data",
				Message:  fmt.Sprintf("sportybet response missing data field on %s", path),
			}
			metrics.Error = err.Error()
			return RawEnvelope{}, metrics, err
		}

		metrics.Error = ""
		return env, metrics, nil
	}

	return RawEnvelope{}, metrics, lastErr
}

// FetchUpcomingEvents pages through factsCenter/pcUpcomingEvents and deduplicates by eventId.
// When a later page fails after its retries, the events already read are returned with the error.
func (c *Client) FetchUpcomingEvents(ctx context.Context, timelineHours int, marketIDs string, maxPages int) ([]RawEvent, []RequestMetrics, error) {
	if strings.TrimSpace(marketIDs) == "" {
		marketIDs = c.MarketIDs
	}
	if strings.TrimSpace(marketIDs) == "" {
		marketIDs = DefaultMarketIDs
	}
	if timelineHours <= 0 {
		timelineHours = 24
	}
	pageSize := c.PageSize
	if pageSize <= 0 {
		pageSize = DefaultPageSize
	}
	if maxPages <= 0 {
		maxPages = c.MaxPages
	}
	if maxPages <= 0 {
		maxPages = DefaultMaxPages
	}

	seen := make(map[string]RawEvent)
	order := make([]string, 0, pageSize)
	var allMetrics []RequestMetrics

	for pageNum := 1; pageNum <= maxPages; pageNum++ {
		q := url.Values{}
		q.Set("sportId", DefaultSportID)
		q.Set("marketId", marketIDs)
		q.Set("pageSize", strconv.Itoa(pageSize))
		q.Set("pageNum", strconv.Itoa(pageNum))
		q.Set("option", "1")
		q.Set("timeline", strconv.Itoa(timelineHours))

		env, metrics, err := c.getEnvelope(ctx, "factsCenter/pcUpcomingEvents", q)
		allMetrics = append(allMetrics, metrics)
		if err != nil {
			return eventsInOrder(order, seen), allMetrics, err
		}

		var payload rawUpcomingData
		if err := json.Unmarshal(env.Data, &payload); err != nil {
			perr := &odds.ProviderError{
				Provider: ProviderName,
				Status:   odds.StatusUnavailable,
				Code:     "unexpected_schema",
				Message:  fmt.Sprintf("pcUpcomingEvents unexpected schema: %v", err),
				Err:      err,
			}
			allMetrics[len(allMetrics)-1].Error = perr.Error()
			return eventsInOrder(order, seen), allMetrics, perr
		}

		pageEvents := 0
		pageDupes := 0
		for _, tourn := range payload.Tournaments {
			for _, ev := range tourn.Events {
				if strings.TrimSpace(ev.EventID) == "" {
					continue
				}
				pageEvents++
				ev.TournamentID = firstNonEmpty(tourn.ID, ev.Sport.Category.Tournament.ID)
				ev.TournamentName = firstNonEmpty(tourn.Name, ev.Sport.Category.Tournament.Name)
				ev.CategoryID = firstNonEmpty(tourn.CategoryID, ev.Sport.Category.ID)
				ev.CategoryName = firstNonEmpty(tourn.CategoryName, ev.Sport.Category.Name)
				ev.RetrievedAtUTC = metrics.RetrievedAtUTC

				if prev, exists := seen[ev.EventID]; exists {
					pageDupes++
					// Keep the record with more markets (or newer retrieval timestamp on tie).
					if len(ev.Markets) > len(prev.Markets) ||
						(len(ev.Markets) == len(prev.Markets) && ev.RetrievedAtUTC.After(prev.RetrievedAtUTC)) {
						seen[ev.EventID] = ev
					}
					continue
				}
				seen[ev.EventID] = ev
				order = append(order, ev.EventID)
			}
		}

		allMetrics[len(allMetrics)-1].EventsReturned = pageEvents
		allMetrics[len(allMetrics)-1].DuplicateEvents = pageDupes

		if pageEvents == 0 {
			break
		}
		if payload.TotalNum > 0 && len(seen) >= payload.TotalNum {
			break
		}
	}

	return eventsInOrder(order, seen), allMetrics, nil
}

func eventsInOrder(order []string, byID map[string]RawEvent) []RawEvent {
	out := make([]RawEvent, 0, len(order))
	for _, id := range order {
		out = append(out, byID[id])
	}
	return out
}

// FetchEventDetail retrieves full market coverage for a single eventId.
// Set live=true to request productId=1 (in-play markets); false uses productId=3 (pre-match).
func (c *Client) FetchEventDetail(ctx context.Context, eventID string, live bool) (RawEvent, RequestMetrics, error) {
	eventID = strings.TrimSpace(eventID)
	if eventID == "" {
		return RawEvent{}, RequestMetrics{Endpoint: "factsCenter/event"}, fmt.Errorf("eventID is required")
	}
	productID := ProductIDPreMatch
	if live {
		productID = ProductIDLive
	}
	q := url.Values{}
	q.Set("eventId", eventID)
	q.Set("productId", strconv.Itoa(productID))

	env, metrics, err := c.getEnvelope(ctx, "factsCenter/event", q)
	if err != nil {
		return RawEvent{}, metrics, err
	}

	var ev RawEvent
	if err := json.Unmarshal(env.Data, &ev); err != nil {
		perr := &odds.ProviderError{
			Provider: ProviderName,
			Status:   odds.StatusUnavailable,
			Code:     "unexpected_schema",
			Message:  fmt.Sprintf("factsCenter/event unexpected schema: %v", err),
			Err:      err,
		}
		metrics.Error = perr.Error()
		return RawEvent{}, metrics, perr
	}
	ev.TournamentID = ev.Sport.Category.Tournament.ID
	ev.TournamentName = ev.Sport.Category.Tournament.Name
	ev.CategoryID = ev.Sport.Category.ID
	ev.CategoryName = ev.Sport.Category.Name
	ev.RetrievedAtUTC = metrics.RetrievedAtUTC
	if ev.EventID != "" {
		metrics.EventsReturned = 1
	}
	return ev, metrics, nil
}

// FetchLiveEvents retrieves active live/in-play football events from factsCenter/liveOrPrematchEvents.
func (c *Client) FetchLiveEvents(ctx context.Context) ([]RawEvent, RequestMetrics, error) {
	q := url.Values{}
	q.Set("sportId", DefaultSportID)

	env, metrics, err := c.getEnvelope(ctx, "factsCenter/liveOrPrematchEvents", q)
	if err != nil {
		return nil, metrics, err
	}

	var tournaments []RawTournament
	if err := json.Unmarshal(env.Data, &tournaments); err != nil {
		perr := &odds.ProviderError{
			Provider: ProviderName,
			Status:   odds.StatusUnavailable,
			Code:     "unexpected_schema",
			Message:  fmt.Sprintf("liveOrPrematchEvents unexpected schema: %v", err),
			Err:      err,
		}
		metrics.Error = perr.Error()
		return nil, metrics, perr
	}

	seen := make(map[string]struct{})
	out := make([]RawEvent, 0)
	dupes := 0
	for _, t := range tournaments {
		for _, ev := range t.Events {
			if strings.TrimSpace(ev.EventID) == "" {
				continue
			}
			if _, ok := seen[ev.EventID]; ok {
				dupes++
				continue
			}
			seen[ev.EventID] = struct{}{}
			ev.TournamentID = firstNonEmpty(t.ID, ev.Sport.Category.Tournament.ID)
			ev.TournamentName = firstNonEmpty(t.Name, ev.Sport.Category.Tournament.Name)
			ev.CategoryID = firstNonEmpty(t.CategoryID, ev.Sport.Category.ID)
			ev.CategoryName = firstNonEmpty(t.CategoryName, ev.Sport.Category.Name)
			ev.RetrievedAtUTC = metrics.RetrievedAtUTC
			out = append(out, ev)
		}
	}
	metrics.EventsReturned = len(out)
	metrics.DuplicateEvents = dupes
	return out, metrics, nil
}

// FetchEventOdds retrieves and normalizes one fixture's odds into the provider-neutral contract.
func (c *Client) FetchEventOdds(ctx context.Context, eventID string, live bool) (odds.EventOdds, error) {
	rev, _, err := c.FetchEventDetail(ctx, eventID, live)
	if err != nil {
		return odds.EventOdds{}, err
	}
	evOdds, rep := NormalizeEvent(rev, c.BookmakerKey, c.BookmakerName)
	c.healthMu.Lock()
	c.invalidSkipped += int64(rep.InvalidOddsCount)
	c.healthMu.Unlock()
	return evOdds, nil
}

// FetchLiveSoccerOdds implements odds.LiveProvider for active in-play football events.
func (c *Client) FetchLiveSoccerOdds(ctx context.Context) (odds.DayOddsSnapshot, error) {
	rawEvents, _, err := c.FetchLiveEvents(ctx)
	if err != nil {
		return odds.DayOddsSnapshot{}, err
	}
	events := make([]odds.EventOdds, 0, len(rawEvents))
	var invalid int64
	for _, rev := range rawEvents {
		evOdds, rep := NormalizeEvent(rev, c.BookmakerKey, c.BookmakerName)
		invalid += int64(rep.InvalidOddsCount)
		events = append(events, evOdds)
	}
	c.healthMu.Lock()
	c.liveCovered = len(events)
	c.invalidSkipped += invalid
	c.healthMu.Unlock()
	fetchedAt := c.nowUTC()
	return odds.DayOddsSnapshot{
		Provider:    ProviderName,
		Bookmaker:   c.BookmakerKey,
		Region:      c.Region,
		FetchedAt:   fetchedAt,
		ProcessedAt: fetchedAt,
		Cached:      false,
		Events:      events,
	}, nil
}

// FetchSoccerDayOdds implements odds.Provider for SportyBet Direct pre-match soccer odds.
func (c *Client) FetchSoccerDayOdds(ctx context.Context, startUTC, endUTC time.Time, _ bool) (odds.DayOddsSnapshot, error) {
	now := c.nowUTC()
	horizonHours := 24
	if !endUTC.IsZero() && endUTC.After(now) {
		h := int(math.Ceil(endUTC.Sub(now).Hours())) + 2
		if h > horizonHours {
			horizonHours = h
		}
		if horizonHours > 720 {
			horizonHours = 720
		}
	}
	rawEvents, _, err := c.FetchUpcomingEvents(ctx, horizonHours, c.MarketIDs, c.MaxPages)
	if err != nil && len(rawEvents) == 0 {
		return odds.DayOddsSnapshot{}, err
	}

	events := make([]odds.EventOdds, 0, len(rawEvents))
	exclCount := 0
	var invalid int64
	for _, rev := range rawEvents {
		kickoff := time.UnixMilli(rev.EstimateStartTime).UTC()
		if !startUTC.IsZero() && kickoff.Before(startUTC.UTC()) {
			continue
		}
		if !endUTC.IsZero() && kickoff.After(endUTC.UTC()) {
			continue
		}
		evOdds, rep := NormalizeEvent(rev, c.BookmakerKey, c.BookmakerName)
		if rep.HasExcludedTotal || rep.HasExcludedHome || rep.HasExcludedAway {
			exclCount++
		}
		invalid += int64(rep.InvalidOddsCount)
		events = append(events, evOdds)
	}

	fetchedAt := c.nowUTC()
	snap := odds.DayOddsSnapshot{
		Provider:    ProviderName,
		Bookmaker:   c.BookmakerKey,
		Region:      c.Region,
		FetchedAt:   fetchedAt,
		ProcessedAt: fetchedAt,
		Cached:      false,
		Partial:     err != nil,
		Events:      events,
	}
	c.healthMu.Lock()
	c.upcomingCovered = len(events)
	c.excludedCovered = exclCount
	c.invalidSkipped += invalid
	snapCopy := snap
	c.latestSnapshot = &snapCopy
	c.healthMu.Unlock()
	return snap, nil
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}
