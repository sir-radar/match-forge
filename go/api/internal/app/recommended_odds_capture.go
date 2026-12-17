package app

import (
	"context"
	"log"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"football-forecasting/go/api/internal/oddsrelay"
)

const (
	quoteStatusAvailable   = "AVAILABLE"
	quoteStatusMissing     = "MISSING"
	quoteStatusUnavailable = "UNAVAILABLE"
	quoteStatusStale       = "STALE"
	quoteStatusUnsupported = "UNSUPPORTED"

	oddsCaptureBucketInterval = 15 * time.Minute
	oddsCaptureQueueCapacity  = 64
	oddsCaptureMaxRetries     = 2
	oddsCaptureRetryBaseDelay = 50 * time.Millisecond
)

// RecommendationOddsQuote records one prospective decision-time bookmaker price
// observation (or explicit missing/unavailable/stale/unsupported status).
type RecommendationOddsQuote struct {
	QuoteID          string     `json:"quote_id,omitempty"`
	FixtureID        string     `json:"fixture_id"`
	MatchdayDate     string     `json:"matchday_date"`
	Provider         string     `json:"provider"`
	BookmakerKey     string     `json:"bookmaker_key"`
	BookmakerName    string     `json:"bookmaker_name"`
	MarketID         string     `json:"market_id"`
	SelectionKey     string     `json:"selection_key"`
	QuoteStatus      string     `json:"quote_status"`
	DecimalOdds      *float64   `json:"decimal_odds,omitempty"`
	QuoteObservedAt  *time.Time `json:"quote_observed_at,omitempty"`
	CapturedAt       time.Time  `json:"captured_at"`
	CaptureBucketUTC time.Time  `json:"capture_bucket_utc"`
	ErrorCode        *string    `json:"error_code,omitempty"`
	ProviderEventID  *string    `json:"provider_event_id,omitempty"`
	ProviderQuoteID  *string    `json:"provider_quote_id,omitempty"`
	MarketPeriod     *string    `json:"market_period,omitempty"`
	QuoteClosedAt    *time.Time `json:"quote_closed_at,omitempty"`
}

// OddsQuoteCaptureWriterStats exposes observability counters for async quote capture.
type OddsQuoteCaptureWriterStats struct {
	Enqueued int64 `json:"enqueued"`
	Written  int64 `json:"written"`
	Retried  int64 `json:"retried"`
	Failed   int64 `json:"failed"`
	Dropped  int64 `json:"dropped"`
}

type oddsQuoteRecorder interface {
	RecordRecommendationOddsQuotes(ctx context.Context, quotes []RecommendationOddsQuote) (int, error)
}

// OddsQuoteCaptureWriter persists prospective odds quotes asynchronously with
// bounded concurrency, bounded retries, and graceful flush on shutdown.
type OddsQuoteCaptureWriter struct {
	recorder   oddsQuoteRecorder
	queue      chan []RecommendationOddsQuote
	done       chan struct{}
	closeOnce  sync.Once
	timeout    time.Duration
	retryDelay time.Duration
	enqueued   atomic.Int64
	written    atomic.Int64
	retried    atomic.Int64
	failed     atomic.Int64
	dropped    atomic.Int64
}

// NewOddsQuoteCaptureWriter creates and starts a bounded async quote capture writer.
func NewOddsQuoteCaptureWriter(recorder oddsQuoteRecorder) *OddsQuoteCaptureWriter {
	w := &OddsQuoteCaptureWriter{
		recorder:   recorder,
		queue:      make(chan []RecommendationOddsQuote, oddsCaptureQueueCapacity),
		done:       make(chan struct{}),
		timeout:    defaultSnapshotBatchTimeout,
		retryDelay: oddsCaptureRetryBaseDelay,
	}
	go w.run()
	return w
}

// Enqueue submits a quote batch without blocking the HTTP request path.
func (w *OddsQuoteCaptureWriter) Enqueue(quotes []RecommendationOddsQuote) bool {
	if w == nil || w.recorder == nil || len(quotes) == 0 {
		return false
	}
	select {
	case w.queue <- quotes:
		w.enqueued.Add(int64(len(quotes)))
		return true
	default:
		w.dropped.Add(int64(len(quotes)))
		log.Printf("recommended odds capture queue full; dropped %d quotes", len(quotes))
		return false
	}
}

// Stats returns a point-in-time copy of writer observability counters.
func (w *OddsQuoteCaptureWriter) Stats() OddsQuoteCaptureWriterStats {
	if w == nil {
		return OddsQuoteCaptureWriterStats{}
	}
	return OddsQuoteCaptureWriterStats{
		Enqueued: w.enqueued.Load(),
		Written:  w.written.Load(),
		Retried:  w.retried.Load(),
		Failed:   w.failed.Load(),
		Dropped:  w.dropped.Load(),
	}
}

// Flush closes the queue and waits for pending quote writes up to ctx.Done().
func (w *OddsQuoteCaptureWriter) Flush(ctx context.Context) error {
	if w == nil {
		return nil
	}
	w.closeOnce.Do(func() {
		close(w.queue)
	})
	select {
	case <-w.done:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (w *OddsQuoteCaptureWriter) run() {
	defer close(w.done)
	for batch := range w.queue {
		w.persistWithRetry(batch)
	}
}

func (w *OddsQuoteCaptureWriter) persistWithRetry(batch []RecommendationOddsQuote) {
	for attempt := 0; attempt <= oddsCaptureMaxRetries; attempt++ {
		if attempt > 0 {
			w.retried.Add(1)
			time.Sleep(w.retryDelay * time.Duration(attempt))
		}
		ctx, cancel := context.WithTimeout(context.Background(), w.timeout)
		_, err := w.recorder.RecordRecommendationOddsQuotes(ctx, batch)
		cancel()
		if err == nil {
			w.written.Add(int64(len(batch)))
			return
		}
		if attempt == oddsCaptureMaxRetries {
			w.failed.Add(int64(len(batch)))
			log.Printf("recommended odds quote write failed after %d retries: %v", oddsCaptureMaxRetries, err)
		}
	}
}

func (application *App) enqueueOddsQuotes(quotes []RecommendationOddsQuote) {
	if application == nil || len(quotes) == 0 {
		return
	}
	recorder, ok := application.product.(oddsQuoteRecorder)
	if !ok {
		return
	}
	application.oddsCaptureMu.Lock()
	if application.oddsCaptureWriter == nil {
		application.oddsCaptureWriter = NewOddsQuoteCaptureWriter(recorder)
	}
	writer := application.oddsCaptureWriter
	application.oddsCaptureMu.Unlock()
	writer.Enqueue(quotes)
}

func (application *App) flushOddsCaptureWriter() {
	if application == nil {
		return
	}
	application.oddsCaptureMu.Lock()
	writer := application.oddsCaptureWriter
	application.oddsCaptureMu.Unlock()
	if writer == nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), defaultSnapshotBatchTimeout)
	defer cancel()
	_ = writer.Flush(ctx)
}

// BuildRecommendationOddsQuotes captures pre-kickoff bookmaker prices and explicit
// unavailability/missing/stale/unsupported statuses without fabricating odds.
func BuildRecommendationOddsQuotes(
	input RecommendedDayInput,
	snapshot oddsrelay.DayOddsSnapshot,
	providerErr error,
	capturedAt time.Time,
	maxStaleness time.Duration,
) []RecommendationOddsQuote {
	if len(input.Fixtures) == 0 {
		return nil
	}
	if maxStaleness <= 0 {
		maxStaleness = 6 * time.Hour
	}
	capturedUTC := capturedAt.UTC()
	bucketUTC := capturedUTC.Truncate(oddsCaptureBucketInterval)
	providerErrCode := extractProviderErrorCode(providerErr)

	var eventIndex *oddsEventIndex
	if providerErr == nil && len(snapshot.Events) > 0 {
		eventIndex = newOddsEventIndex(snapshot.Events)
	}

	providerName := strings.TrimSpace(snapshot.Provider)
	if providerName == "" {
		providerName = "oddsrelay"
	}
	defaultBookKey := strings.TrimSpace(snapshot.Bookmaker)
	defaultBookName := oddsrelay.DefaultBookTitle
	if providerName == "oddfeeds" {
		if defaultBookKey == "" {
			defaultBookKey = "multi"
		}
		defaultBookName = "OddFeeds"
	} else if defaultBookKey == "" {
		defaultBookKey = oddsrelay.DefaultBookmaker
	}

	quotes := make([]RecommendationOddsQuote, 0, len(input.Fixtures)*2)
	for _, item := range input.Fixtures {
		if !item.Fixture.KickoffAt.After(capturedUTC) {
			continue
		}
		quotes = appendFixtureOddsQuotes(
			quotes, input.Date, providerName, defaultBookKey, defaultBookName, item, eventIndex, providerErr != nil, providerErrCode, capturedUTC, bucketUTC, maxStaleness,
		)
	}
	return quotes
}

func extractProviderErrorCode(err error) *string {
	if err == nil {
		return nil
	}
	if pe, ok := err.(*oddsrelay.ProviderError); ok && strings.TrimSpace(pe.Code) != "" {
		code := pe.Code
		return &code
	}
	code := "provider_unavailable"
	return &code
}

func appendFixtureOddsQuotes(
	dst []RecommendationOddsQuote,
	matchdayDate, providerName, defaultBookKey, defaultBookName string,
	item RecommendedFixtureInput,
	eventIndex *oddsEventIndex,
	providerUnavailable bool,
	providerErrCode *string,
	capturedUTC, bucketUTC time.Time,
	maxStaleness time.Duration,
) []RecommendationOddsQuote {
	var matchedEvents []*oddsrelay.EventOdds
	var fixtureErrCode *string
	if !providerUnavailable && eventIndex != nil {
		var ambiguous bool
		matchedEvents, ambiguous = matchProviderEvents(item, eventIndex)
		switch {
		case ambiguous:
			code := "AMBIGUOUS_FIXTURE_MATCH"
			fixtureErrCode = &code
		case len(matchedEvents) == 0:
			code := "FIXTURE_NOT_COVERED"
			fixtureErrCode = &code
		}
	}

	seen := make(map[string]struct{}, len(item.Markets))
	uniqueEntries := make([]QualifyingMarketEntry, 0, len(item.Markets))
	for _, entry := range item.Markets {
		key := strings.ToUpper(strings.TrimSpace(entry.MarketID)) + "|" + strings.ToUpper(strings.TrimSpace(entry.SelectionKey))
		if _, dup := seen[key]; dup {
			continue
		}
		seen[key] = struct{}{}
		uniqueEntries = append(uniqueEntries, entry)
	}

	if providerUnavailable || fixtureErrCode != nil || len(matchedEvents) == 0 {
		for _, entry := range uniqueEntries {
			dst = append(dst, buildSingleOddsQuote(
				item.Fixture.ID, matchdayDate, providerName, defaultBookKey, defaultBookName, "",
				entry, nil, providerUnavailable, providerErrCode, fixtureErrCode, capturedUTC, bucketUTC,
			))
		}
		return dst
	}

	for _, ev := range matchedEvents {
		bkKey := strings.TrimSpace(ev.BookmakerKey)
		if bkKey == "" {
			bkKey = defaultBookKey
		}
		bkName := strings.TrimSpace(ev.BookmakerName)
		if bkName == "" {
			bkName = defaultBookName
		}
		priceIndex := indexEventMarketPrices(*ev, capturedUTC, maxStaleness)
		for _, entry := range uniqueEntries {
			dst = append(dst, buildSingleOddsQuote(
				item.Fixture.ID, matchdayDate, providerName, bkKey, bkName, ev.EventID,
				entry, priceIndex, false, nil, nil, capturedUTC, bucketUTC,
			))
		}
	}
	return dst
}

func buildSingleOddsQuote(
	fixtureID, matchdayDate, providerName, bookmakerKey, bookmakerName, providerEventID string,
	entry QualifyingMarketEntry,
	priceIndex map[string]matchedOutcomePrice,
	providerUnavailable bool,
	providerErrCode, fixtureErrCode *string,
	capturedUTC, bucketUTC time.Time,
) RecommendationOddsQuote {
	q := RecommendationOddsQuote{
		FixtureID:        fixtureID,
		MatchdayDate:     matchdayDate,
		Provider:         providerName,
		BookmakerKey:     bookmakerKey,
		BookmakerName:    bookmakerName,
		MarketID:         entry.MarketID,
		SelectionKey:     entry.SelectionKey,
		CapturedAt:       capturedUTC,
		CaptureBucketUTC: bucketUTC,
	}
	if strings.TrimSpace(providerEventID) != "" {
		evID := strings.TrimSpace(providerEventID)
		q.ProviderEventID = &evID
	}
	if !isOddsRelaySupportedMarketID(entry.MarketID) {
		q.QuoteStatus = quoteStatusUnsupported
		return q
	}
	if providerUnavailable {
		q.QuoteStatus = quoteStatusUnavailable
		q.ErrorCode = providerErrCode
		return q
	}
	if fixtureErrCode != nil || priceIndex == nil {
		q.QuoteStatus = quoteStatusMissing
		q.ErrorCode = fixtureErrCode
		return q
	}
	key := strings.ToUpper(strings.TrimSpace(entry.MarketID)) + "|" + strings.ToUpper(strings.TrimSpace(entry.SelectionKey))
	price, found := priceIndex[key]
	if !found {
		q.QuoteStatus = quoteStatusMissing
		return q
	}
	if price.ProviderQuoteID != "" {
		qid := price.ProviderQuoteID
		q.ProviderQuoteID = &qid
	}
	if price.MarketPeriod != "" {
		mp := price.MarketPeriod
		q.MarketPeriod = &mp
	}
	if price.Stale {
		q.QuoteStatus = quoteStatusStale
		obs := price.UpdatedAt.UTC()
		q.QuoteObservedAt = &obs
		return q
	}
	q.QuoteStatus = quoteStatusAvailable
	odds := price.DecimalOdds
	obs := price.UpdatedAt.UTC()
	q.DecimalOdds = &odds
	q.QuoteObservedAt = &obs
	return q
}

func isOddsRelaySupportedMarketID(marketID string) bool {
	id := strings.ToUpper(strings.TrimSpace(marketID))
	if strings.HasPrefix(id, "TOTAL_GOALS_") {
		return true
	}
	switch id {
	case "RESULT_1X2", "DOUBLE_CHANCE", "DRAW_NO_BET", "BTTS", "ASIAN_GOAL_HANDICAP", "TEAM_GOALS":
		return true
	default:
		return false
	}
}

// RecordRecommendationOddsQuotes persists prospective odds quotes idempotently.
func (store *PostgresProductStore) RecordRecommendationOddsQuotes(
	ctx context.Context,
	quotes []RecommendationOddsQuote,
) (int, error) {
	if len(quotes) == 0 {
		return 0, nil
	}
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return 0, productQueryError(err)
	}
	defer func() {
		_ = tx.Rollback(ctx)
	}()

	inserted := 0
	const insertSQL = `
		INSERT INTO football.recommendation_odds_quotes (
			fixture_id, matchday_date, provider, bookmaker_key, bookmaker_name,
			market_id, selection_key, quote_status, decimal_odds,
			quote_observed_at, captured_at, capture_bucket_utc, error_code,
			provider_event_id, provider_quote_id, market_period, quote_closed_at
		) VALUES (
			$1::uuid, $2::date, $3, $4, $5,
			$6, $7, $8, $9,
			$10, $11, $12, $13,
			$14, $15, $16, $17
		)
		ON CONFLICT (
			fixture_id, provider, bookmaker_key,
			market_id, selection_key, capture_bucket_utc
		) DO NOTHING
	`
	for _, q := range quotes {
		tag, execErr := tx.Exec(ctx, insertSQL,
			q.FixtureID, q.MatchdayDate, q.Provider, q.BookmakerKey, q.BookmakerName,
			q.MarketID, q.SelectionKey, q.QuoteStatus, q.DecimalOdds,
			q.QuoteObservedAt, q.CapturedAt, q.CaptureBucketUTC, q.ErrorCode,
			q.ProviderEventID, q.ProviderQuoteID, q.MarketPeriod, q.QuoteClosedAt,
		)
		if execErr != nil {
			return inserted, productQueryError(execErr)
		}
		inserted += int(tag.RowsAffected())
	}
	if err := tx.Commit(ctx); err != nil {
		return inserted, productQueryError(err)
	}
	return inserted, nil
}

// ListUncapturedPreKickoffFixtures returns pre-kickoff verified fixtures on matchdayDate
// that do not yet have a quote recorded in captureBucket, supporting resumable collection.
func (store *PostgresProductStore) ListUncapturedPreKickoffFixtures(
	ctx context.Context,
	matchdayDate string,
	captureBucket time.Time,
	limit int,
) ([]string, error) {
	if limit <= 0 {
		limit = 200
	}
	rows, err := store.pool.Query(ctx, `
		SELECT pf.fixture_id::text
		FROM football.product_fixtures pf
		WHERE pf.identity_status = 'VERIFIED'
		  AND pf.status NOT IN ('FINISHED', 'POSTPONED', 'CANCELLED', 'ABANDONED', 'AWARDED')
		  AND pf.kickoff_at > clock_timestamp()
		  AND (pf.kickoff_at AT TIME ZONE 'Africa/Lagos')::date = $1::date
		  AND NOT EXISTS (
			SELECT 1
			FROM football.recommendation_odds_quotes q
			WHERE q.fixture_id = pf.fixture_id
			  AND q.capture_bucket_utc = $2
		  )
		ORDER BY pf.kickoff_at ASC, pf.fixture_id ASC
		LIMIT $3
	`, matchdayDate, captureBucket.UTC(), limit)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	var ids []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return nil, err
		}
		ids = append(ids, id)
	}
	return ids, rows.Err()
}

// RecordOddsProviderUsage appends one durable request-unit usage entry for monthly budget tracking.
func (store *PostgresProductStore) RecordOddsProviderUsage(
	ctx context.Context,
	provider string,
	monthStartUTC time.Time,
	scope string,
	requestUnits, httpRequests int,
	status string,
) error {
	monthDate := time.Date(monthStartUTC.UTC().Year(), monthStartUTC.UTC().Month(), 1, 0, 0, 0, 0, time.UTC).Format("2006-01-02")
	_, err := store.pool.Exec(ctx, `
		INSERT INTO football.odds_provider_request_usage (
			provider, usage_month, scope, request_units, http_requests, status
		) VALUES ($1, $2::date, $3, $4, $5, $6)
	`, provider, monthDate, scope, requestUnits, httpRequests, status)
	if err != nil {
		return productQueryError(err)
	}
	return nil
}

// MonthlyOddsProviderUnitsUsed returns total request units recorded for provider in the UTC month of monthStartUTC.
func (store *PostgresProductStore) MonthlyOddsProviderUnitsUsed(
	ctx context.Context,
	provider string,
	monthStartUTC time.Time,
) (int, error) {
	monthDate := time.Date(monthStartUTC.UTC().Year(), monthStartUTC.UTC().Month(), 1, 0, 0, 0, 0, time.UTC).Format("2006-01-02")
	var total int
	err := store.pool.QueryRow(ctx, `
		SELECT COALESCE(SUM(request_units), 0)::int
		FROM football.odds_provider_request_usage
		WHERE provider = $1
		  AND usage_month = $2::date
	`, provider, monthDate).Scan(&total)
	if err != nil {
		return 0, productQueryError(err)
	}
	return total, nil
}

// TargetPreKickoffFixture is a canonical upcoming fixture with approved team aliases.
type TargetPreKickoffFixture struct {
	FixtureID       string
	MatchdayDate    string
	CompetitionID   string
	CompetitionName string
	CountryName     string
	KickoffAtUTC    time.Time
	HomeTeamID      string
	HomeTeamName    string
	HomeAliases     []string
	AwayTeamID      string
	AwayTeamName    string
	AwayAliases     []string
}

// ListUpcomingPreKickoffTargetFixtures returns verified upcoming fixtures and their canonical/product aliases.
func (store *PostgresProductStore) ListUpcomingPreKickoffTargetFixtures(
	ctx context.Context,
	startUTC, endUTC time.Time,
	limit int,
) ([]TargetPreKickoffFixture, error) {
	if limit <= 0 {
		limit = 200
	}
	rows, err := store.pool.Query(ctx, `
		SELECT
			pf.fixture_id::text,
			(pf.kickoff_at AT TIME ZONE 'Africa/Lagos')::date::text AS matchday_date,
			pf.competition_id::text,
			COALESCE(pc.name, '') AS competition_name,
			COALESCE(pc.geographic_scope, pc.country, '') AS country_name,
			pf.kickoff_at,
			ht.team_id::text,
			ht.name,
			at.team_id::text,
			at.name
		FROM football.product_fixtures pf
		LEFT JOIN football.product_competitions pc
		  ON pc.competition_id = pf.competition_id
		JOIN football.product_teams ht
		  ON ht.team_id = pf.home_team_id
		JOIN football.product_teams at
		  ON at.team_id = pf.away_team_id
		WHERE pf.identity_status = 'VERIFIED'
		  AND pf.status NOT IN ('FINISHED', 'POSTPONED', 'CANCELLED', 'ABANDONED', 'AWARDED')
		  AND pf.kickoff_at >= $1
		  AND pf.kickoff_at <= $2
		ORDER BY pf.kickoff_at ASC, pf.fixture_id ASC
		LIMIT $3
	`, startUTC.UTC(), endUTC.UTC(), limit)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	var targets []TargetPreKickoffFixture
	teamIDSet := make(map[string]struct{})
	for rows.Next() {
		var tf TargetPreKickoffFixture
		if err := rows.Scan(
			&tf.FixtureID, &tf.MatchdayDate, &tf.CompetitionID, &tf.CompetitionName, &tf.CountryName,
			&tf.KickoffAtUTC, &tf.HomeTeamID, &tf.HomeTeamName, &tf.AwayTeamID, &tf.AwayTeamName,
		); err != nil {
			return nil, err
		}
		tf.KickoffAtUTC = tf.KickoffAtUTC.UTC()
		tf.HomeAliases = []string{tf.HomeTeamName}
		tf.AwayAliases = []string{tf.AwayTeamName}
		targets = append(targets, tf)
		if tf.HomeTeamID != "" {
			teamIDSet[tf.HomeTeamID] = struct{}{}
		}
		if tf.AwayTeamID != "" {
			teamIDSet[tf.AwayTeamID] = struct{}{}
		}
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(targets) == 0 {
		return targets, nil
	}

	teamIDs := make([]string, 0, len(teamIDSet))
	for id := range teamIDSet {
		teamIDs = append(teamIDs, id)
	}
	aliasesByTeam, err := store.loadCanonicalTeamAliases(ctx, teamIDs)
	if err == nil {
		for i := range targets {
			targets[i].HomeAliases = append(targets[i].HomeAliases, aliasesByTeam[targets[i].HomeTeamID]...)
			targets[i].AwayAliases = append(targets[i].AwayAliases, aliasesByTeam[targets[i].AwayTeamID]...)
		}
	}
	return targets, nil
}
