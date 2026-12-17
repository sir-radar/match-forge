package oddsrelay

import (
	"compress/gzip"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const (
	DefaultBaseURL   = "https://api.oddsrelay.io"
	DefaultRegion    = "ng"
	DefaultBookmaker = "sportybet_ng"
	DefaultBookTitle = "SportyBet NG"
	defaultMaxPages  = 10
	maxResponseBytes = 32 << 20
)

// Provider status codes for OddsRelay availability and degradation reporting.
const (
	StatusOK           = "OK"
	StatusUnconfigured = "UNCONFIGURED"
	StatusAuthFailed   = "AUTH_FAILED"
	StatusExpired      = "EXPIRED"
	StatusRateLimited  = "RATE_LIMITED"
	StatusUnavailable  = "UNAVAILABLE"
)

// Provider is the narrow server-side boundary for retrieving SportyBet NG odds.
// It is used exclusively by the Recommended feature.
type Provider interface {
	FetchSoccerDayOdds(ctx context.Context, startUTC, endUTC time.Time, forceRefresh bool) (DayOddsSnapshot, error)
}

// ProviderError represents a sanitized OddsRelay failure that never exposes credentials.
type ProviderError struct {
	Status  string
	Code    string
	Message string
	Err     error
}

func (e *ProviderError) Error() string {
	if e.Message != "" {
		return fmt.Sprintf("oddsrelay (%s): %s", e.Status, e.Message)
	}
	return fmt.Sprintf("oddsrelay (%s)", e.Status)
}

func (e *ProviderError) Unwrap() error {
	return e.Err
}

// OutcomeOdds is one priced selection returned by a bookmaker.
type OutcomeOdds struct {
	Name    string   `json:"name"`
	Price   float64  `json:"price"`
	Side    string   `json:"side,omitempty"`
	Point   *float64 `json:"point,omitempty"`
	Team    string   `json:"team,omitempty"`
	Unit    string   `json:"unit,omitempty"`
	QuoteID string   `json:"quote_id,omitempty"`
	Period  string   `json:"period,omitempty"`
}

// MarketOdds is one market block for a bookmaker on an event.
type MarketOdds struct {
	Key        string        `json:"key"`
	LastUpdate time.Time     `json:"last_update"`
	Outcomes   []OutcomeOdds `json:"outcomes"`
}

// EventOdds holds the SportyBet NG odds for one soccer fixture from OddsRelay.
type EventOdds struct {
	EventID        string       `json:"event_id"`
	SportKey       string       `json:"sport_key"`
	SportTitle     string       `json:"sport_title"`
	CompetitionKey string       `json:"competition_key"`
	CommenceTime   time.Time    `json:"commence_time"`
	HomeTeam       string       `json:"home_team"`
	AwayTeam       string       `json:"away_team"`
	BookmakerKey   string       `json:"bookmaker_key"`
	BookmakerName  string       `json:"bookmaker_name"`
	LastUpdate     time.Time    `json:"last_update"`
	LastRead       time.Time    `json:"last_read"`
	Markets        []MarketOdds `json:"markets"`
}

// DayOddsSnapshot is the normalized, cached odds payload for a match-day window.
type DayOddsSnapshot struct {
	Provider    string      `json:"provider"`
	Bookmaker   string      `json:"bookmaker"`
	Region      string      `json:"region"`
	FetchedAt   time.Time   `json:"fetched_at"`
	ProcessedAt time.Time   `json:"processed_at"`
	Cached      bool        `json:"cached"`
	Events      []EventOdds `json:"events"`
}

// Client calls the OddsRelay v2 REST API.
type Client struct {
	APIKey         string
	BaseURL        string
	Region         string
	Bookmaker      string
	BookmakerTitle string
	HTTPClient     *http.Client
	MaxPages       int
	Now            func() time.Time
}

// NewClient constructs an OddsRelay client with safe defaults.
func NewClient(apiKey, baseURL string) *Client {
	trimmedBase := strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if trimmedBase == "" {
		trimmedBase = DefaultBaseURL
	}
	return &Client{
		APIKey:         strings.TrimSpace(apiKey),
		BaseURL:        trimmedBase,
		Region:         DefaultRegion,
		Bookmaker:      DefaultBookmaker,
		BookmakerTitle: DefaultBookTitle,
		HTTPClient:     &http.Client{Timeout: 15 * time.Second},
		MaxPages:       defaultMaxPages,
		Now:            func() time.Time { return time.Now().UTC() },
	}
}

// FetchSoccerDayOdds retrieves all soccer events with SportyBet NG odds in [startUTC, endUTC].
func (c *Client) FetchSoccerDayOdds(ctx context.Context, startUTC, endUTC time.Time, _ bool) (DayOddsSnapshot, error) {
	if strings.TrimSpace(c.APIKey) == "" {
		return DayOddsSnapshot{}, &ProviderError{
			Status:  StatusUnconfigured,
			Code:    "missing_api_key",
			Message: "ODDS_RELAY_API_KEY is not configured",
		}
	}

	maxPages := c.MaxPages
	if maxPages <= 0 {
		maxPages = defaultMaxPages
	}
	nowFn := c.Now
	if nowFn == nil {
		nowFn = func() time.Time { return time.Now().UTC() }
	}

	events := make([]EventOdds, 0)
	var processedAt time.Time
	cursor := ""
	for page := 0; page < maxPages; page++ {
		respPayload, err := c.fetchRawPage(ctx, startUTC, endUTC, cursor)
		if err != nil {
			return DayOddsSnapshot{}, err
		}
		if processedAt.IsZero() && !respPayload.Meta.ProcessedAt.IsZero() {
			processedAt = respPayload.Meta.ProcessedAt.UTC()
		}
		for _, rawEv := range respPayload.Data {
			ev, ok := c.extractBookmakerEvent(rawEv)
			if ok {
				events = append(events, ev)
			}
		}
		cursor = strings.TrimSpace(respPayload.Meta.NextCursor)
		if cursor == "" {
			break
		}
	}

	fetchedAt := nowFn().UTC()
	if processedAt.IsZero() {
		processedAt = fetchedAt
	}
	return DayOddsSnapshot{
		Provider:    "oddsrelay",
		Bookmaker:   c.Bookmaker,
		Region:      c.Region,
		FetchedAt:   fetchedAt,
		ProcessedAt: processedAt,
		Cached:      false,
		Events:      events,
	}, nil
}

func (c *Client) fetchRawPage(ctx context.Context, startUTC, endUTC time.Time, cursor string) (rawOddsResponse, error) {
	q := url.Values{}
	q.Set("region", c.Region)
	q.Set("sports", "soccer")
	q.Set("bookmakers", c.Bookmaker)
	q.Set("commenceTimeFrom", startUTC.UTC().Format(time.RFC3339))
	q.Set("commenceTimeTo", endUTC.UTC().Format(time.RFC3339))
	q.Set("includeReadTimes", "true")
	if cursor != "" {
		q.Set("cursor", cursor)
	}
	endpoint := strings.TrimRight(c.BaseURL, "/") + "/v2/odds/raw?" + q.Encode()

	backoffs := []time.Duration{0, 150 * time.Millisecond, 400 * time.Millisecond}
	var lastErr error
	for attempt, wait := range backoffs {
		if attempt > 0 {
			timer := time.NewTimer(wait)
			select {
			case <-ctx.Done():
				timer.Stop()
				return rawOddsResponse{}, &ProviderError{
					Status:  StatusUnavailable,
					Code:    "context_cancelled",
					Message: "OddsRelay request cancelled",
					Err:     ctx.Err(),
				}
			case <-timer.C:
			}
		}

		payload, retryable, err := c.doRawRequest(ctx, endpoint)
		if err == nil {
			return payload, nil
		}
		lastErr = err
		if !retryable {
			return rawOddsResponse{}, err
		}
	}
	return rawOddsResponse{}, lastErr
}

func (c *Client) doRawRequest(ctx context.Context, endpoint string) (rawOddsResponse, bool, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return rawOddsResponse{}, false, &ProviderError{
			Status:  StatusUnavailable,
			Code:    "invalid_request",
			Message: "failed to construct OddsRelay request",
			Err:     err,
		}
	}
	req.Header.Set("Authorization", "Bearer "+c.APIKey)
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Accept-Encoding", "gzip")
	req.Header.Set("User-Agent", "MatchForge-Recommended/1.0")

	httpClient := c.HTTPClient
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 15 * time.Second}
	}
	resp, err := httpClient.Do(req)
	if err != nil {
		return rawOddsResponse{}, true, &ProviderError{
			Status:  StatusUnavailable,
			Code:    "network_error",
			Message: "OddsRelay request failed",
			Err:     sanitizeError(err, c.APIKey),
		}
	}
	defer resp.Body.Close()

	bodyBytes, readErr := readBody(resp)
	if readErr != nil {
		return rawOddsResponse{}, true, &ProviderError{
			Status:  StatusUnavailable,
			Code:    "read_error",
			Message: "failed to read OddsRelay response",
			Err:     readErr,
		}
	}

	if resp.StatusCode != http.StatusOK {
		return rawOddsResponse{}, resp.StatusCode >= 500, classifyHTTPError(resp.StatusCode, bodyBytes, c.APIKey)
	}

	var parsed rawOddsResponse
	if err := json.Unmarshal(bodyBytes, &parsed); err != nil {
		return rawOddsResponse{}, false, &ProviderError{
			Status:  StatusUnavailable,
			Code:    "malformed_response",
			Message: "OddsRelay returned invalid JSON",
			Err:     err,
		}
	}
	return parsed, false, nil
}

func readBody(resp *http.Response) ([]byte, error) {
	var reader io.Reader = resp.Body
	if strings.EqualFold(strings.TrimSpace(resp.Header.Get("Content-Encoding")), "gzip") {
		gz, err := gzip.NewReader(resp.Body)
		if err != nil {
			return nil, err
		}
		defer gz.Close()
		reader = gz
	}
	return io.ReadAll(io.LimitReader(reader, maxResponseBytes))
}

func classifyHTTPError(statusCode int, body []byte, secret string) error {
	var errPayload struct {
		Error struct {
			Code    string `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}
	_ = json.Unmarshal(body, &errPayload)
	code := strings.TrimSpace(errPayload.Error.Code)
	msg := sanitizeString(strings.TrimSpace(errPayload.Error.Message), secret)
	if msg == "" {
		msg = fmt.Sprintf("OddsRelay HTTP %d", statusCode)
	}

	lowerCode := strings.ToLower(code)
	lowerMsg := strings.ToLower(msg)
	switch statusCode {
	case http.StatusUnauthorized:
		return &ProviderError{Status: StatusAuthFailed, Code: code, Message: msg}
	case http.StatusPaymentRequired, http.StatusForbidden:
		if strings.Contains(lowerCode, "auth") || strings.Contains(lowerMsg, "invalid api key") {
			return &ProviderError{Status: StatusAuthFailed, Code: code, Message: msg}
		}
		return &ProviderError{Status: StatusExpired, Code: code, Message: msg}
	case http.StatusTooManyRequests:
		return &ProviderError{Status: StatusRateLimited, Code: code, Message: msg}
	default:
		if strings.Contains(lowerMsg, "expired") || strings.Contains(lowerCode, "expired") || strings.Contains(lowerMsg, "subscription") {
			return &ProviderError{Status: StatusExpired, Code: code, Message: msg}
		}
		return &ProviderError{Status: StatusUnavailable, Code: code, Message: msg}
	}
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

func (c *Client) extractBookmakerEvent(raw rawEvent) (EventOdds, bool) {
	for _, bk := range raw.Bookmakers {
		if !strings.EqualFold(strings.TrimSpace(bk.Key), c.Bookmaker) {
			continue
		}
		title := strings.TrimSpace(bk.Title)
		if title == "" {
			title = c.BookmakerTitle
		}
		markets := make([]MarketOdds, 0, len(bk.Markets))
		for _, mk := range bk.Markets {
			outcomes := make([]OutcomeOdds, 0, len(mk.Outcomes))
			for _, oc := range mk.Outcomes {
				outcomes = append(outcomes, OutcomeOdds{
					Name:  oc.Name,
					Price: oc.Price,
					Side:  oc.Side,
					Point: oc.Point,
					Team:  oc.Team,
					Unit:  oc.Unit,
				})
			}
			markets = append(markets, MarketOdds{
				Key:        strings.TrimSpace(mk.Key),
				LastUpdate: mk.LastUpdate.UTC(),
				Outcomes:   outcomes,
			})
		}
		return EventOdds{
			EventID:        strings.TrimSpace(raw.ID),
			SportKey:       strings.TrimSpace(raw.SportKey),
			SportTitle:     strings.TrimSpace(raw.SportTitle),
			CompetitionKey: strings.TrimSpace(raw.CompetitionKey),
			CommenceTime:   raw.CommenceTime.UTC(),
			HomeTeam:       strings.TrimSpace(raw.HomeTeam),
			AwayTeam:       strings.TrimSpace(raw.AwayTeam),
			BookmakerKey:   c.Bookmaker,
			BookmakerName:  title,
			LastUpdate:     bk.LastUpdate.UTC(),
			LastRead:       bk.LastRead.UTC(),
			Markets:        markets,
		}, true
	}
	return EventOdds{}, false
}

type rawOddsResponse struct {
	Meta struct {
		ProcessedAt time.Time `json:"processed_at"`
		NextCursor  string    `json:"next_cursor"`
	} `json:"meta"`
	Data []rawEvent `json:"data"`
}

type rawEvent struct {
	ID             string         `json:"id"`
	SportKey       string         `json:"sport_key"`
	SportTitle     string         `json:"sport_title"`
	CompetitionKey string         `json:"competition_key"`
	CommenceTime   time.Time      `json:"commence_time"`
	HomeTeam       string         `json:"home_team"`
	AwayTeam       string         `json:"away_team"`
	Bookmakers     []rawBookmaker `json:"bookmakers"`
}

type rawBookmaker struct {
	Key        string      `json:"key"`
	Title      string      `json:"title"`
	Region     string      `json:"region"`
	LastUpdate time.Time   `json:"last_update"`
	LastRead   time.Time   `json:"last_read"`
	Markets    []rawMarket `json:"markets"`
}

type rawMarket struct {
	Key        string       `json:"key"`
	LastUpdate time.Time    `json:"last_update"`
	Outcomes   []rawOutcome `json:"outcomes"`
}

type rawOutcome struct {
	Name  string   `json:"name"`
	Price float64  `json:"price"`
	Side  string   `json:"side"`
	Point *float64 `json:"point"`
	Team  string   `json:"team"`
	Unit  string   `json:"unit"`
}
