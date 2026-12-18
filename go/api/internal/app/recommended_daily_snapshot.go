package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"regexp"
	"strings"
	"time"

	"football-forecasting/go/api/internal/sportybetdirect"

	"github.com/jackc/pgx/v5"
)

const (
	dailySnapshotDefaultScope = "DEFAULT"
	dailyStrategyVersion      = "v1"

	SnapshotStatusNotStarted     = "NOT_STARTED"
	SnapshotStatusNotEvaluated   = "NOT_EVALUATED"
	SnapshotStatusGenerating     = "GENERATING"
	SnapshotStatusFailed         = "FAILED"
	SnapshotStatusPublished      = "PUBLISHED"
	SnapshotStatusPublishedEmpty = "PUBLISHED_EMPTY"

	OddsStateDynamic                = "DYNAMIC"
	OddsStateTemporarilyUnavailable = "TEMPORARILY_UNAVAILABLE"
	OddsStateLocked                 = "LOCKED"
	OddsStateUnavailable            = "UNAVAILABLE"

	EvaluationTriggerExplicitUser        = "EXPLICIT_USER"
	EvaluationTriggerAuditedRevision     = "AUDITED_REVISION"
	EvaluationTriggerHistoricalRecovery = "HISTORICAL_RECOVERY"

	LockReasonFixtureStarted            = "FIXTURE_STARTED"
	LockReasonFixtureFinished           = "FIXTURE_FINISHED"
	LockReasonFixtureCancelled          = "FIXTURE_CANCELLED"
	LockReasonFixtureAbandoned          = "FIXTURE_ABANDONED"
	LockReasonMarketPermanentlyClosed   = "MARKET_PERMANENTLY_CLOSED"
	LockReasonKickoffEvidenceConfirmed  = "KICKOFF_EVIDENCE_CONFIRMED"
	LockReasonKickoffElapsedUnconfirmed = "KICKOFF_TIME_ELAPSED_UNCONFIRMED_STATUS"

	staleSnapshotGenerationTimeout = 2 * time.Minute
	delayedStatusKickoffGrace      = 15 * time.Minute
)

var marketLinePattern = regexp.MustCompile(`(\d+)_(\d+)$`)

// DailyRecommendationSnapshot is the authoritative per-day, per-scope snapshot header.
type DailyRecommendationSnapshot struct {
	SnapshotID                 string
	RecommendationDate         string
	Timezone                   string
	Scope                      string
	GenerationStatus           string
	PolicyVersion              int64
	GlobalDefaultThresholdPct  float64
	ModelVersionSummary        string
	StrategyVersion            string
	OddsProvider               string
	OddsBookmakerKey           string
	OddsBookmakerName          string
	TotalFixtures              int
	QualifyingFixtures         int
	RecommendedFixtures        int
	TotalRecommendations       int
	QualifyingMarketsEvaluated int
	OddsMatchedMarkets         int
	ProbabilityOnlyFixtures    []ProbabilityOnlyFixture
	SummaryMetadataJSON        json.RawMessage
	IsEmpty                    bool
	GenerationStartedAt        *time.Time
	GeneratedAt                *time.Time
	PublishedAt                *time.Time
	FailureReason              *string
	GenerationAttempt          int
	RevisionNumber             int
	IsActive                   bool
	SupersedesSnapshotID       *string
	SupersededBySnapshotID     *string
	SupersededAt               *time.Time
	RevisionReason             *string
	RevisionAuthorizedBy       *string
	DataCutoffAt               *time.Time
	EvaluationTrigger          string
}

// DailyRecommendationItem is an immutable published recommendation decision for either
// STANDARD (Recommended Fixtures) or ONE_PICK_PER_FEATURE (Recommended Bets).
type DailyRecommendationItem struct {
	ItemID                        string
	SnapshotID                    string
	StrategyID                    string
	FixtureID                     string
	RecommendationDate            string
	Timezone                      string
	CompetitionID                 string
	CompetitionName               string
	CompetitionCountry            string
	CompetitionContinent          string
	CompetitionSeason             string
	CompetitionSnapshot           Competition
	HomeTeamID                    string
	HomeTeamName                  string
	AwayTeamID                    string
	AwayTeamName                  string
	OriginalKickoffAt             time.Time
	FixtureSnapshot               Fixture
	FeatureKey                    string
	FeatureLabel                  string
	SelectionNote                 string
	FeatureCandidateCount         int
	MarketID                      string
	MarketName                    string
	MarketCategory                string
	MarketLine                    *string
	SelectionKey                  string
	SelectionLabel                string
	MarketQualifiersJSON          json.RawMessage
	FixtureRankOrder              int
	RankPosition                  int
	EligibleMarketCount           int
	OddsMatchedCount              int
	QualifyingMarketsCount        int
	ModelProbability              float64
	ProbabilityPct                float64
	ConfidenceScore               *float64
	ThresholdPct                  float64
	ThresholdSource               string
	ModelID                       string
	ModelVersion                  string
	ForecastID                    string
	ModelAgreementCount           int
	StrategyVersion               string
	Reasons                       []string
	ComparisonNote                string
	Alignment                     *AlignmentScores
	MetadataJSON                  json.RawMessage
	OriginalRecommendedOdds       *float64
	OriginalOddsProvider          *string
	OriginalBookmakerKey          *string
	OriginalBookmakerName         *string
	OriginalOddsObservedAt        *time.Time
	OriginalImpliedProbabilityPct *float64
	OriginalEstimatedEVPct        *float64
	GeneratedAt                   time.Time
	PublishedAt                   time.Time
}

// DailyRecommendationOddsState tracks the independent dynamic/locked odds lifecycle
// for a single published recommendation item.
type DailyRecommendationOddsState struct {
	ItemID                       string
	FixtureID                    string
	MarketID                     string
	SelectionKey                 string
	OddsLifecycleState           string
	OriginalRecommendedOdds      *float64
	OriginalOddsProvider         *string
	OriginalBookmakerKey         *string
	OriginalBookmakerName        *string
	OriginalOddsObservedAt       *time.Time
	CurrentOdds                  *float64
	CurrentOddsProvider          *string
	CurrentBookmakerKey          *string
	CurrentBookmakerName         *string
	CurrentOddsObservedAt        *time.Time
	CurrentOddsUpdatedAt         *time.Time
	CurrentImpliedProbabilityPct *float64
	CurrentEstimatedEVPct        *float64
	AvailabilityNote             *string
	LockedOdds                   *float64
	LockedOddsProvider           *string
	LockedBookmakerKey           *string
	LockedBookmakerName          *string
	LockedOddsObservedAt         *time.Time
	OddsLockedAt                 *time.Time
	LockReason                   *string
	UpdatedAt                    time.Time
}

// DailyRecommendationSnapshotBundle groups a snapshot header with its immutable items
// and current odds lifecycle states.
type DailyRecommendationSnapshotBundle struct {
	Snapshot   DailyRecommendationSnapshot
	Items      []DailyRecommendationItem
	OddsByItem map[string]DailyRecommendationOddsState
}

// LiveFixtureOperationalState carries current operational fixture metadata (never mutating
// the original recommendation identity) for display, settlement, and odds locking.
type LiveFixtureOperationalState struct {
	FixtureID            string
	Status               string
	KickoffAt            time.Time
	HomeScore            *int
	AwayScore            *int
	ResultScoreBasis     string
	MatchMinute          *int
	Period               *string
	Disputed             bool
	PersistedSettlements map[persistedSettlementKey]string
	HomeAliases          []string
	AwayAliases          []string
}

// ActiveDynamicRecommendationItem is one non-locked recommendation item queued for
// independent background odds refresh or kickoff locking.
type ActiveDynamicRecommendationItem struct {
	Item              DailyRecommendationItem
	OddsState         DailyRecommendationOddsState
	EffectiveProvider string
}

// OddsUpdateInput describes a validated dynamic pre-match price update.
type OddsUpdateInput struct {
	ItemID                       string
	FixtureID                    string
	MarketID                     string
	SelectionKey                 string
	DecimalOdds                  float64
	Provider                     string
	BookmakerKey                 string
	BookmakerName                string
	QuoteObservedAt              time.Time
	UpdatedAt                    time.Time
	CurrentImpliedProbabilityPct float64
	CurrentEstimatedEVPct        float64
}

// OddsLockInput describes an atomic permanent odds-locking transition.
type OddsLockInput struct {
	ItemID           string
	FixtureID        string
	LockedOdds       *float64
	Provider         *string
	BookmakerKey     *string
	BookmakerName    *string
	QuoteObservedAt  *time.Time
	LockedAt         time.Time
	LockReason       string
	AvailabilityNote *string
}

type dailySnapshotClaimOutcome string

const (
	claimOutcomePublished dailySnapshotClaimOutcome = "PUBLISHED"
	claimOutcomeClaimed   dailySnapshotClaimOutcome = "CLAIMED"
	claimOutcomeWait      dailySnapshotClaimOutcome = "WAIT"
)

type dailySnapshotClaimResult struct {
	Outcome    dailySnapshotClaimOutcome
	SnapshotID string
	Attempt    int
	Bundle     *DailyRecommendationSnapshotBundle
}

type dailyRecommendationSnapshotStore interface {
	LoadPublishedDailyRecommendationSnapshot(ctx context.Context, date, timezone, scope string) (*DailyRecommendationSnapshotBundle, error)
	LoadActiveDailyRecommendationSnapshotState(ctx context.Context, date, timezone, scope string) (*DailyRecommendationSnapshotBundle, error)
	ClaimDailyRecommendationGeneration(ctx context.Context, date, timezone, scope string, now time.Time, staleTimeout time.Duration) (dailySnapshotClaimResult, error)
	PublishDailyRecommendationSnapshot(ctx context.Context, snapshotID string, attempt int, header DailyRecommendationSnapshot, items []DailyRecommendationItem, oddsStates []DailyRecommendationOddsState) (*DailyRecommendationSnapshotBundle, error)
	MarkDailyRecommendationGenerationFailed(ctx context.Context, snapshotID string, attempt int, reason string) error
	LoadFixtureOperationalStates(ctx context.Context, fixtureIDs []string) (map[string]LiveFixtureOperationalState, error)
	UpdateDynamicRecommendationOdds(ctx context.Context, update OddsUpdateInput) (bool, error)
	MarkRecommendationOddsTemporarilyUnavailable(ctx context.Context, itemID, note string, now time.Time) (bool, error)
	LockRecommendationOdds(ctx context.Context, lock OddsLockInput) (bool, error)
	ListActiveDynamicRecommendationItems(ctx context.Context, limit int) ([]ActiveDynamicRecommendationItem, error)
}

// ExtractMarketLine extracts a normalized line/handicap string (e.g. "2.5") when present.
func ExtractMarketLine(marketID, selectionKey string) *string {
	for _, raw := range []string{strings.TrimSpace(selectionKey), strings.TrimSpace(marketID)} {
		if m := marketLinePattern.FindStringSubmatch(raw); len(m) == 3 {
			line := m[1] + "." + m[2]
			return &line
		}
	}
	return nil
}

// BuildDailySnapshotRecords converts a one-time BuildRecommendedDay output into immutable
// snapshot items and their separated initial odds lifecycle states.
func BuildDailySnapshotRecords(
	snapshotID string,
	dayInput RecommendedDayInput,
	resp RecommendedDayResponse,
	generatedAt, publishedAt time.Time,
) (DailyRecommendationSnapshot, []DailyRecommendationItem, []DailyRecommendationOddsState) {
	genUTC := generatedAt.UTC()
	pubUTC := publishedAt.UTC()
	probOnlyJSON, _ := json.Marshal(resp.ProbabilityOnlyFixtures)
	if len(probOnlyJSON) == 0 {
		probOnlyJSON = []byte("[]")
	}

	modelSet := make(map[string]struct{})
	items := make([]DailyRecommendationItem, 0, len(resp.Fixtures)*2+len(resp.FeaturePicks))
	oddsStates := make([]DailyRecommendationOddsState, 0, len(resp.Fixtures)*2+len(resp.FeaturePicks))

	for cardIdx, card := range resp.Fixtures {
		for _, sel := range card.Selections {
			modelSet[sel.ModelID+":"+sel.ModelVersion] = struct{}{}
			item, odds := buildDailyItemAndOdds(
				snapshotID,
				strategyStandardID,
				dayInput.Date,
				dayInput.Timezone,
				resp.OddsProvider.Provider,
				card.Competition,
				card.Fixture,
				card.QualifyingMarketsCount,
				cardIdx+1,
				"", "", "", 0,
				sel,
				genUTC,
				pubUTC,
			)
			items = append(items, item)
			oddsStates = append(oddsStates, odds)
		}
	}

	for pickIdx, fp := range resp.FeaturePicks {
		modelSet[fp.Selection.ModelID+":"+fp.Selection.ModelVersion] = struct{}{}
		item, odds := buildDailyItemAndOdds(
			snapshotID,
			strategyFeaturePickID,
			dayInput.Date,
			dayInput.Timezone,
			resp.OddsProvider.Provider,
			fp.Competition,
			fp.Fixture,
			fp.Selection.EligibleMarketCount,
			pickIdx+1,
			fp.FeatureKey,
			fp.FeatureLabel,
			fp.SelectionNote,
			fp.FeatureCandidateCount,
			fp.Selection,
			genUTC,
			pubUTC,
		)
		items = append(items, item)
		oddsStates = append(oddsStates, odds)
	}

	modelSummary := summarizeModelVersions(modelSet)
	isEmpty := len(items) == 0
	header := DailyRecommendationSnapshot{
		SnapshotID:                 snapshotID,
		RecommendationDate:         dayInput.Date,
		Timezone:                   dayInput.Timezone,
		Scope:                      dailySnapshotDefaultScope,
		GenerationStatus:           SnapshotStatusPublished,
		PolicyVersion:              resp.PolicyVersion,
		GlobalDefaultThresholdPct:  resp.GlobalDefaultThresholdPct,
		ModelVersionSummary:        modelSummary,
		StrategyVersion:            dailyStrategyVersion,
		OddsProvider:               resp.OddsProvider.Provider,
		OddsBookmakerKey:           resp.OddsProvider.Bookmaker,
		OddsBookmakerName:          resp.OddsProvider.BookmakerName,
		TotalFixtures:              resp.Summary.TotalFixtures,
		QualifyingFixtures:         resp.Summary.QualifyingFixtures,
		RecommendedFixtures:        resp.Summary.RecommendedFixtures,
		TotalRecommendations:       resp.Summary.TotalRecommendations,
		QualifyingMarketsEvaluated: resp.Summary.QualifyingMarketsEvaluated,
		OddsMatchedMarkets:         resp.Summary.OddsMatchedMarkets,
		ProbabilityOnlyFixtures:    resp.ProbabilityOnlyFixtures,
		SummaryMetadataJSON:        json.RawMessage(`{}`),
		IsEmpty:                    isEmpty,
		GeneratedAt:                &genUTC,
		PublishedAt:                &pubUTC,
	}
	return header, items, oddsStates
}

func buildDailyItemAndOdds(
	snapshotID, strategyID, recDate, tz, providerName string,
	comp Competition,
	fix Fixture,
	qualifyingCount, fixtureRankOrder int,
	featureKey, featureLabel, selectionNote string,
	featureCandidateCount int,
	sel RecommendedSelection,
	genUTC, pubUTC time.Time,
) (DailyRecommendationItem, DailyRecommendationOddsState) {
	compJSON, _ := json.Marshal(comp)
	fixJSON, _ := json.Marshal(fix)
	reasonsJSON, _ := json.Marshal(sel.Reasons)
	if len(reasonsJSON) == 0 {
		reasonsJSON = []byte("[]")
	}
	var alignmentCopy *AlignmentScores
	if sel.Alignment != nil {
		al := *sel.Alignment
		alignmentCopy = &al
	}
	conf := sel.Probability
	if sel.Alignment != nil && sel.Alignment.FinalAlignmentScore > 0 {
		conf = math.Round(((sel.Probability*0.7)+(sel.Alignment.FinalAlignmentScore*0.3))*10000.0) / 10000.0
	}

	var origOdds, origImplied, origEV *float64
	var origProvider, origBkKey, origBkName *string
	var origObserved *time.Time
	if sel.DecimalOdds > 0 {
		o := sel.DecimalOdds
		imp := sel.ImpliedProbabilityPct
		ev := sel.EstimatedEVPct
		p := strings.TrimSpace(providerName)
		if p == "" {
			p = sportybetdirect.ProviderName
		}
		bkKey := strings.TrimSpace(sel.BookmakerKey)
		bkName := strings.TrimSpace(sel.Bookmaker)
		obs := sel.OddsUpdatedAt.UTC()
		origOdds = &o
		origImplied = &imp
		origEV = &ev
		origProvider = &p
		origBkKey = &bkKey
		origBkName = &bkName
		origObserved = &obs
	}

	item := DailyRecommendationItem{
		SnapshotID:                    snapshotID,
		StrategyID:                    strategyID,
		FixtureID:                     fix.ID,
		RecommendationDate:            recDate,
		Timezone:                      tz,
		CompetitionID:                 comp.ID,
		CompetitionName:               comp.Name,
		CompetitionCountry:            comp.Country,
		CompetitionContinent:          comp.Continent,
		CompetitionSeason:             comp.Season,
		CompetitionSnapshot:           comp,
		HomeTeamID:                    fix.Home.ID,
		HomeTeamName:                  fix.Home.Name,
		AwayTeamID:                    fix.Away.ID,
		AwayTeamName:                  fix.Away.Name,
		OriginalKickoffAt:             fix.KickoffAt.UTC(),
		FixtureSnapshot:               fix,
		FeatureKey:                    featureKey,
		FeatureLabel:                  featureLabel,
		SelectionNote:                 selectionNote,
		FeatureCandidateCount:         featureCandidateCount,
		MarketID:                      sel.MarketID,
		MarketName:                    sel.MarketName,
		MarketCategory:                sel.Category,
		MarketLine:                    ExtractMarketLine(sel.MarketID, sel.SelectionKey),
		SelectionKey:                  sel.SelectionKey,
		SelectionLabel:                sel.SelectionLabel,
		MarketQualifiersJSON:          json.RawMessage(`{}`),
		FixtureRankOrder:              fixtureRankOrder,
		RankPosition:                  sel.RankPosition,
		EligibleMarketCount:           max(sel.EligibleMarketCount, 1),
		OddsMatchedCount:              max(sel.OddsMatchedCount, 1),
		QualifyingMarketsCount:        max(qualifyingCount, 1),
		ModelProbability:              sel.Probability,
		ProbabilityPct:                sel.ProbabilityPct,
		ConfidenceScore:               &conf,
		ThresholdPct:                  sel.ThresholdPct,
		ThresholdSource:               sel.ThresholdSource,
		ModelID:                       sel.ModelID,
		ModelVersion:                  sel.ModelVersion,
		ForecastID:                    sel.ForecastID,
		ModelAgreementCount:           max(sel.ModelAgreementCount, 1),
		StrategyVersion:               dailyStrategyVersion,
		Reasons:                       append([]string(nil), sel.Reasons...),
		ComparisonNote:                sel.ComparisonNote,
		Alignment:                     alignmentCopy,
		MetadataJSON:                  json.RawMessage(`{}`),
		OriginalRecommendedOdds:       origOdds,
		OriginalOddsProvider:          origProvider,
		OriginalBookmakerKey:          origBkKey,
		OriginalBookmakerName:         origBkName,
		OriginalOddsObservedAt:        origObserved,
		OriginalImpliedProbabilityPct: origImplied,
		OriginalEstimatedEVPct:        origEV,
		GeneratedAt:                   genUTC,
		PublishedAt:                   pubUTC,
	}
	_ = compJSON
	_ = fixJSON

	oddsState := DailyRecommendationOddsState{
		FixtureID:                    fix.ID,
		MarketID:                     sel.MarketID,
		SelectionKey:                 sel.SelectionKey,
		OddsLifecycleState:           OddsStateDynamic,
		OriginalRecommendedOdds:      origOdds,
		OriginalOddsProvider:         origProvider,
		OriginalBookmakerKey:         origBkKey,
		OriginalBookmakerName:        origBkName,
		OriginalOddsObservedAt:       origObserved,
		CurrentOdds:                  origOdds,
		CurrentOddsProvider:          origProvider,
		CurrentBookmakerKey:          origBkKey,
		CurrentBookmakerName:         origBkName,
		CurrentOddsObservedAt:        origObserved,
		CurrentOddsUpdatedAt:         origObserved,
		CurrentImpliedProbabilityPct: origImplied,
		CurrentEstimatedEVPct:        origEV,
		UpdatedAt:                    pubUTC,
	}
	return item, oddsState
}

func summarizeModelVersions(set map[string]struct{}) string {
	if len(set) == 0 {
		return ""
	}
	out := make([]string, 0, len(set))
	for k := range set {
		out = append(out, k)
	}
	// Deterministic ordering.
	for i := 0; i < len(out); i++ {
		for j := i + 1; j < len(out); j++ {
			if out[j] < out[i] {
				out[i], out[j] = out[j], out[i]
			}
		}
	}
	return strings.Join(out, ",")
}

func dailySnapshotLockKey(date, timezone, scope string) string {
	return "daily_rec_snapshot:" + date + "|" + timezone + "|" + scope
}

// LoadPublishedDailyRecommendationSnapshot loads the authoritative active PUBLISHED snapshot
// for (date, timezone, scope), or returns nil, nil if none is published yet.
func (store *PostgresProductStore) LoadPublishedDailyRecommendationSnapshot(
	ctx context.Context,
	date, timezone, scope string,
) (*DailyRecommendationSnapshotBundle, error) {
	return loadPublishedSnapshotWithQuerier(ctx, store.pool, date, timezone, scope)
}

// LoadActiveDailyRecommendationSnapshotState loads the active snapshot header (any status:
// GENERATING, FAILED, or PUBLISHED) for (date, timezone, scope), and loads its items when PUBLISHED.
// Returns nil, nil when the date has never been evaluated.
func (store *PostgresProductStore) LoadActiveDailyRecommendationSnapshotState(
	ctx context.Context,
	date, timezone, scope string,
) (*DailyRecommendationSnapshotBundle, error) {
	return loadActiveSnapshotStateWithQuerier(ctx, store.pool, date, timezone, scope, false)
}

func loadPublishedSnapshotWithQuerier(
	ctx context.Context,
	q interface {
		QueryRow(context.Context, string, ...any) pgx.Row
		Query(context.Context, string, ...any) (pgx.Rows, error)
	},
	date, timezone, scope string,
) (*DailyRecommendationSnapshotBundle, error) {
	return loadActiveSnapshotStateWithQuerier(ctx, q, date, timezone, scope, true)
}

func loadActiveSnapshotStateWithQuerier(
	ctx context.Context,
	q interface {
		QueryRow(context.Context, string, ...any) pgx.Row
		Query(context.Context, string, ...any) (pgx.Rows, error)
	},
	date, timezone, scope string,
	publishedOnly bool,
) (*DailyRecommendationSnapshotBundle, error) {
	var snap DailyRecommendationSnapshot
	var probOnlyRaw, summaryMetaRaw []byte
	statusClause := ""
	if publishedOnly {
		statusClause = "AND generation_status = 'PUBLISHED'"
	}
	err := q.QueryRow(ctx, `
		SELECT snapshot_id::text, recommendation_date::text, timezone, scope, generation_status,
		       policy_version, global_default_threshold_pct, model_version_summary, strategy_version,
		       odds_provider, odds_bookmaker_key, odds_bookmaker_name,
		       total_fixtures, qualifying_fixtures, recommended_fixtures, total_recommendations,
		       qualifying_markets_evaluated, odds_matched_markets,
		       probability_only_fixtures_json, summary_metadata_json, is_empty,
		       generation_started_at, generated_at, published_at, failure_reason, generation_attempt,
		       revision_number, is_active, supersedes_snapshot_id::text, superseded_by_snapshot_id::text,
		       superseded_at, revision_reason, revision_authorized_by, data_cutoff_at, evaluation_trigger
		FROM football.daily_recommendation_snapshots
		WHERE recommendation_date = $1::date
		  AND timezone = $2
		  AND scope = $3
		  AND is_active = true
		  `+statusClause+`
	`, date, timezone, scope).Scan(
		&snap.SnapshotID, &snap.RecommendationDate, &snap.Timezone, &snap.Scope, &snap.GenerationStatus,
		&snap.PolicyVersion, &snap.GlobalDefaultThresholdPct, &snap.ModelVersionSummary, &snap.StrategyVersion,
		&snap.OddsProvider, &snap.OddsBookmakerKey, &snap.OddsBookmakerName,
		&snap.TotalFixtures, &snap.QualifyingFixtures, &snap.RecommendedFixtures, &snap.TotalRecommendations,
		&snap.QualifyingMarketsEvaluated, &snap.OddsMatchedMarkets,
		&probOnlyRaw, &summaryMetaRaw, &snap.IsEmpty,
		&snap.GenerationStartedAt, &snap.GeneratedAt, &snap.PublishedAt, &snap.FailureReason, &snap.GenerationAttempt,
		&snap.RevisionNumber, &snap.IsActive, &snap.SupersedesSnapshotID, &snap.SupersededBySnapshotID,
		&snap.SupersededAt, &snap.RevisionReason, &snap.RevisionAuthorizedBy, &snap.DataCutoffAt, &snap.EvaluationTrigger,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, productQueryError(err)
	}
	if len(probOnlyRaw) > 0 {
		if uErr := json.Unmarshal(probOnlyRaw, &snap.ProbabilityOnlyFixtures); uErr != nil {
			return nil, uErr
		}
	}
	if snap.ProbabilityOnlyFixtures == nil {
		snap.ProbabilityOnlyFixtures = []ProbabilityOnlyFixture{}
	}
	snap.SummaryMetadataJSON = summaryMetaRaw

	bundle := &DailyRecommendationSnapshotBundle{
		Snapshot:   snap,
		Items:      make([]DailyRecommendationItem, 0),
		OddsByItem: make(map[string]DailyRecommendationOddsState),
	}
	if snap.GenerationStatus != SnapshotStatusPublished {
		return bundle, nil
	}

	rows, err := q.Query(ctx, `
		SELECT i.item_id::text, i.snapshot_id::text, i.strategy_id, i.fixture_id::text,
		       i.recommendation_date::text, i.timezone,
		       i.competition_id::text, i.competition_name, i.competition_country, i.competition_continent, i.competition_season,
		       i.competition_snapshot_json,
		       i.home_team_id::text, i.home_team_name, i.away_team_id::text, i.away_team_name,
		       i.original_kickoff_at, i.fixture_snapshot_json,
		       i.feature_key, i.feature_label, i.selection_note, i.feature_candidate_count,
		       i.market_id, i.market_name, i.market_category, i.market_line, i.selection_key, i.selection_label,
		       i.market_qualifiers_json,
		       i.fixture_rank_order, i.rank_position, i.eligible_market_count, i.odds_matched_count, i.qualifying_markets_count,
		       i.model_probability, i.probability_pct, i.confidence_score, i.threshold_pct, i.threshold_source,
		       i.model_id, i.model_version, i.forecast_id::text, i.model_agreement_count, i.strategy_version,
		       i.reasons_json, i.comparison_note, i.alignment_json, i.metadata_json,
		       i.original_recommended_odds, i.original_odds_provider, i.original_bookmaker_key, i.original_bookmaker_name,
		       i.original_odds_observed_at, i.original_implied_probability_pct, i.original_estimated_ev_pct,
		       i.generated_at, i.published_at,
		       o.odds_lifecycle_state,
		       o.current_odds, o.current_odds_provider, o.current_bookmaker_key, o.current_bookmaker_name,
		       o.current_odds_observed_at, o.current_odds_updated_at, o.current_implied_probability_pct, o.current_estimated_ev_pct,
		       o.availability_note,
		       o.locked_odds, o.locked_odds_provider, o.locked_bookmaker_key, o.locked_bookmaker_name,
		       o.locked_odds_observed_at, o.odds_locked_at, o.lock_reason, o.updated_at
		FROM football.daily_recommendation_items i
		LEFT JOIN football.daily_recommendation_odds_state o ON o.item_id = i.item_id
		WHERE i.snapshot_id = $1::uuid
		ORDER BY i.strategy_id ASC, i.fixture_rank_order ASC, i.rank_position ASC, i.item_id ASC
	`, snap.SnapshotID)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	for rows.Next() {
		item, odds, scanErr := scanDailySnapshotItemRow(rows)
		if scanErr != nil {
			return nil, scanErr
		}
		bundle.Items = append(bundle.Items, item)
		bundle.OddsByItem[item.ItemID] = odds
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return bundle, nil
}

func scanDailySnapshotItemRow(row interface{ Scan(...any) error }) (DailyRecommendationItem, DailyRecommendationOddsState, error) {
	var item DailyRecommendationItem
	var odds DailyRecommendationOddsState
	var compRaw, fixRaw, qualRaw, reasonsRaw, alignRaw, metaRaw []byte
	var oddsLifecycleState *string
	var oddsUpdatedAt *time.Time
	if err := row.Scan(
		&item.ItemID, &item.SnapshotID, &item.StrategyID, &item.FixtureID,
		&item.RecommendationDate, &item.Timezone,
		&item.CompetitionID, &item.CompetitionName, &item.CompetitionCountry, &item.CompetitionContinent, &item.CompetitionSeason,
		&compRaw,
		&item.HomeTeamID, &item.HomeTeamName, &item.AwayTeamID, &item.AwayTeamName,
		&item.OriginalKickoffAt, &fixRaw,
		&item.FeatureKey, &item.FeatureLabel, &item.SelectionNote, &item.FeatureCandidateCount,
		&item.MarketID, &item.MarketName, &item.MarketCategory, &item.MarketLine, &item.SelectionKey, &item.SelectionLabel,
		&qualRaw,
		&item.FixtureRankOrder, &item.RankPosition, &item.EligibleMarketCount, &item.OddsMatchedCount, &item.QualifyingMarketsCount,
		&item.ModelProbability, &item.ProbabilityPct, &item.ConfidenceScore, &item.ThresholdPct, &item.ThresholdSource,
		&item.ModelID, &item.ModelVersion, &item.ForecastID, &item.ModelAgreementCount, &item.StrategyVersion,
		&reasonsRaw, &item.ComparisonNote, &alignRaw, &metaRaw,
		&item.OriginalRecommendedOdds, &item.OriginalOddsProvider, &item.OriginalBookmakerKey, &item.OriginalBookmakerName,
		&item.OriginalOddsObservedAt, &item.OriginalImpliedProbabilityPct, &item.OriginalEstimatedEVPct,
		&item.GeneratedAt, &item.PublishedAt,
		&oddsLifecycleState,
		&odds.CurrentOdds, &odds.CurrentOddsProvider, &odds.CurrentBookmakerKey, &odds.CurrentBookmakerName,
		&odds.CurrentOddsObservedAt, &odds.CurrentOddsUpdatedAt, &odds.CurrentImpliedProbabilityPct, &odds.CurrentEstimatedEVPct,
		&odds.AvailabilityNote,
		&odds.LockedOdds, &odds.LockedOddsProvider, &odds.LockedBookmakerKey, &odds.LockedBookmakerName,
		&odds.LockedOddsObservedAt, &odds.OddsLockedAt, &odds.LockReason, &oddsUpdatedAt,
	); err != nil {
		return DailyRecommendationItem{}, DailyRecommendationOddsState{}, err
	}
	if oddsLifecycleState != nil && strings.TrimSpace(*oddsLifecycleState) != "" {
		odds.OddsLifecycleState = *oddsLifecycleState
	} else {
		odds.OddsLifecycleState = OddsStateUnavailable
		if odds.AvailabilityNote == nil {
			note := "Odds state record unavailable."
			odds.AvailabilityNote = &note
		}
	}
	if oddsUpdatedAt != nil {
		odds.UpdatedAt = *oddsUpdatedAt
	} else {
		odds.UpdatedAt = item.PublishedAt
	}
	if len(compRaw) > 0 {
		_ = json.Unmarshal(compRaw, &item.CompetitionSnapshot)
	}
	if len(fixRaw) > 0 {
		_ = json.Unmarshal(fixRaw, &item.FixtureSnapshot)
	}
	if item.FixtureSnapshot.GoalScorers == nil {
		item.FixtureSnapshot.GoalScorers = []LiveEvent{}
	}
	if item.CompetitionSnapshot.Sources == nil {
		item.CompetitionSnapshot.Sources = map[string][]string{}
	}
	if len(reasonsRaw) > 0 {
		_ = json.Unmarshal(reasonsRaw, &item.Reasons)
	}
	if item.Reasons == nil {
		item.Reasons = []string{}
	}
	if len(alignRaw) > 0 && string(alignRaw) != "null" {
		var al AlignmentScores
		if json.Unmarshal(alignRaw, &al) == nil {
			item.Alignment = &al
		}
	}
	item.MarketQualifiersJSON = qualRaw
	item.MetadataJSON = metaRaw

	odds.ItemID = item.ItemID
	odds.FixtureID = item.FixtureID
	odds.MarketID = item.MarketID
	odds.SelectionKey = item.SelectionKey
	odds.OriginalRecommendedOdds = item.OriginalRecommendedOdds
	odds.OriginalOddsProvider = item.OriginalOddsProvider
	odds.OriginalBookmakerKey = item.OriginalBookmakerKey
	odds.OriginalBookmakerName = item.OriginalBookmakerName
	odds.OriginalOddsObservedAt = item.OriginalOddsObservedAt
	return item, odds, nil
}

// ClaimDailyRecommendationGeneration coordinates concurrent daily generation attempts using a
// transaction-scoped PostgreSQL advisory lock. It never holds the lock across external HTTP calls.
func (store *PostgresProductStore) ClaimDailyRecommendationGeneration(
	ctx context.Context,
	date, timezone, scope string,
	now time.Time,
	staleTimeout time.Duration,
) (dailySnapshotClaimResult, error) {
	if staleTimeout <= 0 {
		staleTimeout = staleSnapshotGenerationTimeout
	}
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return dailySnapshotClaimResult{}, productQueryError(err)
	}
	defer func() {
		_ = tx.Rollback(ctx)
	}()

	if _, err := tx.Exec(ctx, `SELECT pg_advisory_xact_lock(hashtext($1))`, dailySnapshotLockKey(date, timezone, scope)); err != nil {
		return dailySnapshotClaimResult{}, productQueryError(err)
	}

	var snapshotID, status string
	var startedAt *time.Time
	var attempt int
	err = tx.QueryRow(ctx, `
		SELECT snapshot_id::text, generation_status, generation_started_at, generation_attempt
		FROM football.daily_recommendation_snapshots
		WHERE recommendation_date = $1::date
		  AND timezone = $2
		  AND scope = $3
		  AND is_active = true
	`, date, timezone, scope).Scan(&snapshotID, &status, &startedAt, &attempt)

	nowUTC := now.UTC()
	if errors.Is(err, pgx.ErrNoRows) {
		attempt = 1
		err = tx.QueryRow(ctx, `
			INSERT INTO football.daily_recommendation_snapshots (
				recommendation_date, timezone, scope, generation_status,
				generation_started_at, data_cutoff_at, evaluation_trigger, generation_attempt, updated_at
			) VALUES ($1::date, $2, $3, 'GENERATING', $4, $4, $5, $6, $4)
			RETURNING snapshot_id::text
		`, date, timezone, scope, nowUTC, EvaluationTriggerExplicitUser, attempt).Scan(&snapshotID)
		if err != nil {
			return dailySnapshotClaimResult{}, productQueryError(err)
		}
		if err := tx.Commit(ctx); err != nil {
			return dailySnapshotClaimResult{}, productQueryError(err)
		}
		return dailySnapshotClaimResult{Outcome: claimOutcomeClaimed, SnapshotID: snapshotID, Attempt: attempt}, nil
	}
	if err != nil {
		return dailySnapshotClaimResult{}, productQueryError(err)
	}

	if status == SnapshotStatusPublished {
		bundle, loadErr := loadPublishedSnapshotWithQuerier(ctx, tx, date, timezone, scope)
		if loadErr != nil {
			return dailySnapshotClaimResult{}, loadErr
		}
		if err := tx.Commit(ctx); err != nil {
			return dailySnapshotClaimResult{}, productQueryError(err)
		}
		return dailySnapshotClaimResult{Outcome: claimOutcomePublished, SnapshotID: snapshotID, Attempt: attempt, Bundle: bundle}, nil
	}

	if status == SnapshotStatusGenerating && startedAt != nil && nowUTC.Sub(startedAt.UTC()) < staleTimeout {
		if err := tx.Commit(ctx); err != nil {
			return dailySnapshotClaimResult{}, productQueryError(err)
		}
		return dailySnapshotClaimResult{Outcome: claimOutcomeWait, SnapshotID: snapshotID, Attempt: attempt}, nil
	}

	nextAttempt := attempt + 1
	if _, err := tx.Exec(ctx, `
		UPDATE football.daily_recommendation_snapshots
		SET generation_status = 'GENERATING',
		    generation_started_at = $2,
		    data_cutoff_at = $2,
		    evaluation_trigger = $4,
		    failure_reason = NULL,
		    generation_attempt = $3,
		    updated_at = $2
		WHERE snapshot_id = $1::uuid
		  AND generation_status <> 'PUBLISHED'
		  AND is_active = true
	`, snapshotID, nowUTC, nextAttempt, EvaluationTriggerExplicitUser); err != nil {
		return dailySnapshotClaimResult{}, productQueryError(err)
	}
	if err := tx.Commit(ctx); err != nil {
		return dailySnapshotClaimResult{}, productQueryError(err)
	}
	return dailySnapshotClaimResult{Outcome: claimOutcomeClaimed, SnapshotID: snapshotID, Attempt: nextAttempt}, nil
}

// PublishDailyRecommendationSnapshot atomically persists all immutable items, separated
// odds lifecycle rows, and marks the snapshot PUBLISHED.
func (store *PostgresProductStore) PublishDailyRecommendationSnapshot(
	ctx context.Context,
	snapshotID string,
	attempt int,
	header DailyRecommendationSnapshot,
	items []DailyRecommendationItem,
	oddsStates []DailyRecommendationOddsState,
) (*DailyRecommendationSnapshotBundle, error) {
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer func() {
		_ = tx.Rollback(ctx)
	}()

	if _, err := tx.Exec(ctx, `SELECT pg_advisory_xact_lock(hashtext($1))`, dailySnapshotLockKey(header.RecommendationDate, header.Timezone, header.Scope)); err != nil {
		return nil, productQueryError(err)
	}

	var currentStatus string
	var currentAttempt int
	err = tx.QueryRow(ctx, `
		SELECT generation_status, generation_attempt
		FROM football.daily_recommendation_snapshots
		WHERE snapshot_id = $1::uuid
	`, snapshotID).Scan(&currentStatus, &currentAttempt)
	if err != nil {
		return nil, productQueryError(err)
	}
	if currentStatus == SnapshotStatusPublished {
		bundle, loadErr := loadPublishedSnapshotWithQuerier(ctx, tx, header.RecommendationDate, header.Timezone, header.Scope)
		if loadErr != nil {
			return nil, loadErr
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, productQueryError(err)
		}
		return bundle, nil
	}
	if currentAttempt != attempt {
		return nil, fmt.Errorf("snapshot generation attempt %d superseded by attempt %d", attempt, currentAttempt)
	}

	if err := insertSnapshotItemsAndOdds(ctx, tx, snapshotID, items, oddsStates); err != nil {
		return nil, err
	}

	probOnlyJSON, _ := json.Marshal(header.ProbabilityOnlyFixtures)
	if len(probOnlyJSON) == 0 {
		probOnlyJSON = []byte("[]")
	}
	trigger := fallbackNonEmpty(header.EvaluationTrigger, EvaluationTriggerExplicitUser)
	if _, err := tx.Exec(ctx, `
		UPDATE football.daily_recommendation_snapshots
		SET generation_status = 'PUBLISHED',
		    policy_version = $2,
		    global_default_threshold_pct = $3,
		    model_version_summary = $4,
		    strategy_version = $5,
		    odds_provider = $6,
		    odds_bookmaker_key = $7,
		    odds_bookmaker_name = $8,
		    total_fixtures = $9,
		    qualifying_fixtures = $10,
		    recommended_fixtures = $11,
		    total_recommendations = $12,
		    qualifying_markets_evaluated = $13,
		    odds_matched_markets = $14,
		    probability_only_fixtures_json = $15::jsonb,
		    summary_metadata_json = $16::jsonb,
		    is_empty = $17,
		    generated_at = $18,
		    published_at = $19,
		    data_cutoff_at = COALESCE($21, data_cutoff_at, $18),
		    evaluation_trigger = $22,
		    failure_reason = NULL,
		    updated_at = $19
		WHERE snapshot_id = $1::uuid
		  AND generation_status = 'GENERATING'
		  AND generation_attempt = $20
	`,
		snapshotID,
		header.PolicyVersion, header.GlobalDefaultThresholdPct, header.ModelVersionSummary, header.StrategyVersion,
		header.OddsProvider, header.OddsBookmakerKey, header.OddsBookmakerName,
		header.TotalFixtures, header.QualifyingFixtures, header.RecommendedFixtures, header.TotalRecommendations,
		header.QualifyingMarketsEvaluated, header.OddsMatchedMarkets,
		string(probOnlyJSON), defaultJSONString(header.SummaryMetadataJSON, "{}"), header.IsEmpty,
		header.GeneratedAt, header.PublishedAt, attempt, header.DataCutoffAt, trigger,
	); err != nil {
		return nil, productQueryError(err)
	}

	bundle, err := loadPublishedSnapshotWithQuerier(ctx, tx, header.RecommendationDate, header.Timezone, header.Scope)
	if err != nil {
		return nil, err
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, productQueryError(err)
	}
	return bundle, nil
}

func insertSnapshotItemsAndOdds(
	ctx context.Context,
	tx pgx.Tx,
	snapshotID string,
	items []DailyRecommendationItem,
	oddsStates []DailyRecommendationOddsState,
) error {
	for idx, item := range items {
		compJSON, _ := json.Marshal(item.CompetitionSnapshot)
		fixJSON, _ := json.Marshal(item.FixtureSnapshot)
		reasonsJSON, _ := json.Marshal(item.Reasons)
		var alignJSON []byte
		if item.Alignment != nil {
			alignJSON, _ = json.Marshal(item.Alignment)
		}
		var itemID string
		err := tx.QueryRow(ctx, `
			INSERT INTO football.daily_recommendation_items (
				snapshot_id, strategy_id, fixture_id, recommendation_date, timezone,
				competition_id, competition_name, competition_country, competition_continent, competition_season, competition_snapshot_json,
				home_team_id, home_team_name, away_team_id, away_team_name, original_kickoff_at, fixture_snapshot_json,
				feature_key, feature_label, selection_note, feature_candidate_count,
				market_id, market_name, market_category, market_line, selection_key, selection_label, market_qualifiers_json,
				fixture_rank_order, rank_position, eligible_market_count, odds_matched_count, qualifying_markets_count,
				model_probability, probability_pct, confidence_score, threshold_pct, threshold_source,
				model_id, model_version, forecast_id, model_agreement_count, strategy_version,
				reasons_json, comparison_note, alignment_json, metadata_json,
				original_recommended_odds, original_odds_provider, original_bookmaker_key, original_bookmaker_name,
				original_odds_observed_at, original_implied_probability_pct, original_estimated_ev_pct,
				generated_at, published_at
			) VALUES (
				$1::uuid, $2, $3::uuid, $4::date, $5,
				$6::uuid, $7, $8, $9, $10, $11::jsonb,
				$12::uuid, $13, $14::uuid, $15, $16, $17::jsonb,
				$18, $19, $20, $21,
				$22, $23, $24, $25, $26, $27, $28::jsonb,
				$29, $30, $31, $32, $33,
				$34, $35, $36, $37, $38,
				$39, $40, $41::uuid, $42, $43,
				$44::jsonb, $45, $46::jsonb, $47::jsonb,
				$48, $49, $50, $51,
				$52, $53, $54,
				$55, $56
			)
			RETURNING item_id::text
		`,
			snapshotID, item.StrategyID, item.FixtureID, item.RecommendationDate, item.Timezone,
			item.CompetitionID, item.CompetitionName, item.CompetitionCountry, item.CompetitionContinent, item.CompetitionSeason, string(compJSON),
			item.HomeTeamID, item.HomeTeamName, item.AwayTeamID, item.AwayTeamName, item.OriginalKickoffAt.UTC(), string(fixJSON),
			item.FeatureKey, item.FeatureLabel, item.SelectionNote, item.FeatureCandidateCount,
			item.MarketID, item.MarketName, item.MarketCategory, item.MarketLine, item.SelectionKey, item.SelectionLabel, defaultJSONString(item.MarketQualifiersJSON, "{}"),
			item.FixtureRankOrder, item.RankPosition, item.EligibleMarketCount, item.OddsMatchedCount, item.QualifyingMarketsCount,
			item.ModelProbability, item.ProbabilityPct, item.ConfidenceScore, item.ThresholdPct, item.ThresholdSource,
			item.ModelID, item.ModelVersion, item.ForecastID, item.ModelAgreementCount, item.StrategyVersion,
			string(reasonsJSON), item.ComparisonNote, nullableJSONString(alignJSON), defaultJSONString(item.MetadataJSON, "{}"),
			item.OriginalRecommendedOdds, item.OriginalOddsProvider, item.OriginalBookmakerKey, item.OriginalBookmakerName,
			item.OriginalOddsObservedAt, item.OriginalImpliedProbabilityPct, item.OriginalEstimatedEVPct,
			item.GeneratedAt.UTC(), item.PublishedAt.UTC(),
		).Scan(&itemID)
		if err != nil {
			return productQueryError(err)
		}

		odds := oddsStates[idx]
		if _, err := tx.Exec(ctx, `
			INSERT INTO football.daily_recommendation_odds_state (
				item_id, fixture_id, market_id, selection_key, odds_lifecycle_state,
				original_recommended_odds, original_odds_provider, original_bookmaker_key, original_bookmaker_name, original_odds_observed_at,
				current_odds, current_odds_provider, current_bookmaker_key, current_bookmaker_name,
				current_odds_observed_at, current_odds_updated_at, current_implied_probability_pct, current_estimated_ev_pct,
				availability_note, locked_odds, locked_odds_provider, locked_bookmaker_key, locked_bookmaker_name,
				locked_odds_observed_at, odds_locked_at, lock_reason, updated_at
			) VALUES (
				$1::uuid, $2::uuid, $3, $4, $5,
				$6, $7, $8, $9, $10,
				$11, $12, $13, $14,
				$15, $16, $17, $18,
				$19, $20, $21, $22, $23,
				$24, $25, $26, $27
			)
		`,
			itemID, item.FixtureID, item.MarketID, item.SelectionKey, odds.OddsLifecycleState,
			odds.OriginalRecommendedOdds, odds.OriginalOddsProvider, odds.OriginalBookmakerKey, odds.OriginalBookmakerName, odds.OriginalOddsObservedAt,
			odds.CurrentOdds, odds.CurrentOddsProvider, odds.CurrentBookmakerKey, odds.CurrentBookmakerName,
			odds.CurrentOddsObservedAt, odds.CurrentOddsUpdatedAt, odds.CurrentImpliedProbabilityPct, odds.CurrentEstimatedEVPct,
			odds.AvailabilityNote, odds.LockedOdds, odds.LockedOddsProvider, odds.LockedBookmakerKey, odds.LockedBookmakerName,
			odds.LockedOddsObservedAt, odds.OddsLockedAt, odds.LockReason, odds.UpdatedAt.UTC(),
		); err != nil {
			return productQueryError(err)
		}
	}
	return nil
}

// SupersedeAndPublishDailyRecommendationSnapshot performs an explicit, auditable revision of an
// existing active snapshot while preserving the original snapshot and its full lineage.
func (store *PostgresProductStore) SupersedeAndPublishDailyRecommendationSnapshot(
	ctx context.Context,
	date, timezone, scope, reason, authorizedBy, trigger string,
	header DailyRecommendationSnapshot,
	items []DailyRecommendationItem,
	oddsStates []DailyRecommendationOddsState,
) (*DailyRecommendationSnapshotBundle, error) {
	reason = strings.TrimSpace(reason)
	authorizedBy = strings.TrimSpace(authorizedBy)
	if reason == "" || authorizedBy == "" {
		return nil, fmt.Errorf("revision_reason and revision_authorized_by are required")
	}
	if strings.TrimSpace(trigger) == "" {
		trigger = EvaluationTriggerAuditedRevision
	}

	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer func() {
		_ = tx.Rollback(ctx)
	}()

	if _, err := tx.Exec(ctx, `SELECT pg_advisory_xact_lock(hashtext($1))`, dailySnapshotLockKey(date, timezone, scope)); err != nil {
		return nil, productQueryError(err)
	}

	var prevID string
	var prevStatus string
	var prevRevision int
	err = tx.QueryRow(ctx, `
		SELECT snapshot_id::text, generation_status, revision_number
		FROM football.daily_recommendation_snapshots
		WHERE recommendation_date = $1::date
		  AND timezone = $2
		  AND scope = $3
		  AND is_active = true
	`, date, timezone, scope).Scan(&prevID, &prevStatus, &prevRevision)
	hasPrev := err == nil
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return nil, productQueryError(err)
	}

	nextRevision := 1
	var supersedesID *string
	if hasPrev {
		nextRevision = prevRevision + 1
		supersedesID = &prevID
	}

	nowUTC := time.Now().UTC()
	if header.GeneratedAt == nil {
		header.GeneratedAt = &nowUTC
	}
	if header.PublishedAt == nil {
		header.PublishedAt = &nowUTC
	}
	if header.DataCutoffAt == nil {
		header.DataCutoffAt = header.PublishedAt
	}
	probOnlyJSON, _ := json.Marshal(header.ProbabilityOnlyFixtures)
	if len(probOnlyJSON) == 0 {
		probOnlyJSON = []byte("[]")
	}

	var newSnapshotID string
	err = tx.QueryRow(ctx, `
		INSERT INTO football.daily_recommendation_snapshots (
			recommendation_date, timezone, scope, generation_status,
			policy_version, global_default_threshold_pct, model_version_summary, strategy_version,
			odds_provider, odds_bookmaker_key, odds_bookmaker_name,
			total_fixtures, qualifying_fixtures, recommended_fixtures, total_recommendations,
			qualifying_markets_evaluated, odds_matched_markets,
			probability_only_fixtures_json, summary_metadata_json, is_empty,
			generation_started_at, generated_at, published_at, data_cutoff_at,
			evaluation_trigger, generation_attempt, revision_number, is_active,
			supersedes_snapshot_id, revision_reason, revision_authorized_by, updated_at
		) VALUES (
			$1::date, $2, $3, 'GENERATING',
			$4, $5, $6, $7,
			$8, $9, $10,
			$11, $12, $13, $14,
			$15, $16,
			$17::jsonb, $18::jsonb, $19,
			$20, $21, $22, $23,
			$24, 1, $25, false,
			$26::uuid, $27, $28, $22
		)
		RETURNING snapshot_id::text
	`,
		date, timezone, scope,
		header.PolicyVersion, header.GlobalDefaultThresholdPct, header.ModelVersionSummary, fallbackNonEmpty(header.StrategyVersion, dailyStrategyVersion),
		header.OddsProvider, header.OddsBookmakerKey, header.OddsBookmakerName,
		header.TotalFixtures, header.QualifyingFixtures, header.RecommendedFixtures, header.TotalRecommendations,
		header.QualifyingMarketsEvaluated, header.OddsMatchedMarkets,
		string(probOnlyJSON), defaultJSONString(header.SummaryMetadataJSON, "{}"), len(items) == 0,
		header.GeneratedAt, header.GeneratedAt, header.PublishedAt, header.DataCutoffAt,
		trigger, nextRevision,
		supersedesID, reason, authorizedBy,
	).Scan(&newSnapshotID)
	if err != nil {
		return nil, productQueryError(err)
	}

	if hasPrev {
		if _, err := tx.Exec(ctx, `
			UPDATE football.daily_recommendation_snapshots
			SET is_active = false,
			    superseded_by_snapshot_id = $2::uuid,
			    superseded_at = $3,
			    revision_reason = $4,
			    revision_authorized_by = $5,
			    updated_at = $3
			WHERE snapshot_id = $1::uuid
		`, prevID, newSnapshotID, nowUTC, reason, authorizedBy); err != nil {
			return nil, productQueryError(err)
		}
	}

	if err := insertSnapshotItemsAndOdds(ctx, tx, newSnapshotID, items, oddsStates); err != nil {
		return nil, err
	}

	if _, err := tx.Exec(ctx, `
		UPDATE football.daily_recommendation_snapshots
		SET generation_status = 'PUBLISHED',
		    is_active = true,
		    updated_at = $2
		WHERE snapshot_id = $1::uuid
	`, newSnapshotID, nowUTC); err != nil {
		return nil, productQueryError(err)
	}

	bundle, err := loadPublishedSnapshotWithQuerier(ctx, tx, date, timezone, scope)
	if err != nil {
		return nil, err
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, productQueryError(err)
	}
	return bundle, nil
}

// RecoverDailySnapshotFromDecisionSnapshots idempotently reconstructs a daily snapshot
// (both STANDARD and ONE_PICK_PER_FEATURE) from retained immutable recommendation_decision_snapshots
// without rerunning current models. Returns an error if no retained selected decisions exist.
func (store *PostgresProductStore) RecoverDailySnapshotFromDecisionSnapshots(
	ctx context.Context,
	date, timezone, scope, reason, authorizedBy string,
	now time.Time,
) (*DailyRecommendationSnapshotBundle, error) {
	existing, err := store.LoadActiveDailyRecommendationSnapshotState(ctx, date, timezone, scope)
	if err != nil {
		return nil, err
	}
	if existing != nil && existing.Snapshot.GenerationStatus == SnapshotStatusPublished &&
		existing.Snapshot.EvaluationTrigger == EvaluationTriggerHistoricalRecovery &&
		!existing.Snapshot.IsEmpty {
		return existing, nil
	}

	rows, err := store.pool.Query(ctx, `
		SELECT d.strategy_id, d.policy_version, d.threshold_pct, d.fixture_id::text,
		       d.kickoff_at, d.decision_at, d.forecast_id::text, d.model_id, d.model_version,
		       d.feature_key, d.market_id, d.selection_key, d.raw_probability,
		       d.odds_provider, d.decimal_odds, d.odds_observed_at,
		       COALESCE(d.ranking_position, 1),
		       COALESCE(pf.competition_id::text, ''), COALESCE(c.name, 'Unknown Competition'),
		       COALESCE(c.country, ''), COALESCE(c.continent, ''), COALESCE(c.season_label, ''),
		       COALESCE(pf.home_team_id::text, ''), COALESCE(ht.name, 'Home Team'),
		       COALESCE(pf.away_team_id::text, ''), COALESCE(at.name, 'Away Team'),
		       COALESCE(pf.status, 'SCHEDULED'), pf.home_score, pf.away_score, COALESCE(pf.result_score_basis, '')
		FROM football.recommendation_decision_snapshots d
		LEFT JOIN football.product_fixtures pf ON pf.fixture_id = d.fixture_id
		LEFT JOIN football.product_competitions c ON c.competition_id = pf.competition_id
		LEFT JOIN football.product_teams ht ON ht.team_id = pf.home_team_id
		LEFT JOIN football.product_teams at ON at.team_id = pf.away_team_id
		WHERE d.matchday_date = $1::date
		  AND d.matchday_timezone = $2
		  AND d.decision_status = 'SELECTED'
		ORDER BY d.strategy_id ASC, d.kickoff_at ASC, COALESCE(d.ranking_position, 1) ASC, d.snapshot_id ASC
	`, date, timezone)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	nowUTC := now.UTC()
	var items []DailyRecommendationItem
	var oddsStates []DailyRecommendationOddsState
	var policyVer int64
	var thresholdPct float64
	modelSet := make(map[string]struct{})
	recFixSet := make(map[string]struct{})
	var earliestDecision *time.Time

	for rows.Next() {
		var strategyID, fixID, forecastID, modelID, modelVersion, featureKey, marketID, selKey string
		var kickoffAt, decisionAt time.Time
		var rawProb float64
		var oddsProvider *string
		var decOdds *float64
		var oddsObs *time.Time
		var rankPos int
		var compID, compName, compCountry, compContinent, compSeason string
		var homeID, homeName, awayID, awayName, fixStatus, scoreBasis string
		var homeScore, awayScore *int
		var pVer int64
		var thresh float64
		if scanErr := rows.Scan(
			&strategyID, &pVer, &thresh, &fixID,
			&kickoffAt, &decisionAt, &forecastID, &modelID, &modelVersion,
			&featureKey, &marketID, &selKey, &rawProb,
			&oddsProvider, &decOdds, &oddsObs,
			&rankPos,
			&compID, &compName, &compCountry, &compContinent, &compSeason,
			&homeID, &homeName, &awayID, &awayName,
			&fixStatus, &homeScore, &awayScore, &scoreBasis,
		); scanErr != nil {
			return nil, scanErr
		}
		if policyVer == 0 {
			policyVer = pVer
			thresholdPct = thresh
		}
		if earliestDecision == nil || decisionAt.Before(*earliestDecision) {
			t := decisionAt.UTC()
			earliestDecision = &t
		}
		modelSet[modelID+":"+modelVersion] = struct{}{}
		recFixSet[fixID] = struct{}{}
		if compID == "" {
			compID = fixID
		}
		if homeID == "" {
			homeID = fixID
		}
		if awayID == "" {
			awayID = fixID
		}
		comp := Competition{ID: compID, Name: compName, Country: compCountry, Continent: compContinent, Season: compSeason, Sources: map[string][]string{}}
		fix := Fixture{
			ID: fixID, KickoffAt: kickoffAt.UTC(), Status: fixStatus,
			Home: Team{ID: homeID, Name: homeName}, Away: Team{ID: awayID, Name: awayName},
			HomeScore: homeScore, AwayScore: awayScore, ResultScoreBasis: scoreBasis,
			GoalScorers: []LiveEvent{},
		}
		probPct := math.Round(rawProb*10000.0) / 100.0
		item := DailyRecommendationItem{
			StrategyID: strategyID, FixtureID: fixID, RecommendationDate: date, Timezone: timezone,
			CompetitionID: compID, CompetitionName: compName, CompetitionCountry: compCountry,
			CompetitionContinent: compContinent, CompetitionSeason: compSeason, CompetitionSnapshot: comp,
			HomeTeamID: homeID, HomeTeamName: homeName, AwayTeamID: awayID, AwayTeamName: awayName,
			OriginalKickoffAt: kickoffAt.UTC(), FixtureSnapshot: fix,
			FeatureKey: featureKey, FeatureLabel: featureKey,
			MarketID: marketID, MarketName: marketID, MarketCategory: "RECOVERED",
			MarketLine: ExtractMarketLine(marketID, selKey), SelectionKey: selKey, SelectionLabel: selKey,
			FixtureRankOrder: len(items) + 1, RankPosition: rankPos,
			EligibleMarketCount: 1, OddsMatchedCount: 1, QualifyingMarketsCount: 1,
			ModelProbability: rawProb, ProbabilityPct: probPct, ThresholdPct: thresh,
			ThresholdSource: "RECOVERED_SNAPSHOT", ModelID: modelID, ModelVersion: modelVersion,
			ForecastID: forecastID, ModelAgreementCount: 1, StrategyVersion: dailyStrategyVersion,
			Reasons: []string{"Recovered from immutable recommendation_decision_snapshots."},
			OriginalRecommendedOdds: decOdds, OriginalOddsProvider: oddsProvider, OriginalOddsObservedAt: oddsObs,
			GeneratedAt: decisionAt.UTC(), PublishedAt: nowUTC,
		}
		oddsState := DailyRecommendationOddsState{
			FixtureID: fixID, MarketID: marketID, SelectionKey: selKey,
			OddsLifecycleState: OddsStateLocked,
			OriginalRecommendedOdds: decOdds, OriginalOddsProvider: oddsProvider, OriginalOddsObservedAt: oddsObs,
			LockedOdds: decOdds, LockedOddsProvider: oddsProvider, LockedOddsObservedAt: oddsObs,
			OddsLockedAt: &nowUTC, LockReason: snapshotStrPtr(LockReasonFixtureFinished), UpdatedAt: nowUTC,
		}
		if fixStatus == "SCHEDULED" && kickoffAt.After(nowUTC) {
			oddsState.OddsLifecycleState = OddsStateDynamic
			oddsState.CurrentOdds = decOdds
			oddsState.CurrentOddsProvider = oddsProvider
			oddsState.CurrentOddsObservedAt = oddsObs
			oddsState.LockedOdds = nil
			oddsState.LockedOddsProvider = nil
			oddsState.LockedOddsObservedAt = nil
			oddsState.OddsLockedAt = nil
			oddsState.LockReason = nil
		}
		items = append(items, item)
		oddsStates = append(oddsStates, oddsState)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(items) == 0 {
		return nil, fmt.Errorf("no retained SELECTED recommendation_decision_snapshots found for %s (%s)", date, timezone)
	}

	header := DailyRecommendationSnapshot{
		RecommendationDate:        date,
		Timezone:                  timezone,
		Scope:                     scope,
		PolicyVersion:             policyVer,
		GlobalDefaultThresholdPct: thresholdPct,
		ModelVersionSummary:       summarizeModelVersions(modelSet),
		StrategyVersion:           dailyStrategyVersion,
		OddsProvider:              sportybetdirect.ProviderName,
		TotalFixtures:             len(recFixSet),
		QualifyingFixtures:        len(recFixSet),
		RecommendedFixtures:       len(recFixSet),
		TotalRecommendations:      len(items),
		OddsMatchedMarkets:        len(items),
		DataCutoffAt:              earliestDecision,
		GeneratedAt:               earliestDecision,
		PublishedAt:               &nowUTC,
		EvaluationTrigger:         EvaluationTriggerHistoricalRecovery,
	}
	return store.SupersedeAndPublishDailyRecommendationSnapshot(
		ctx, date, timezone, scope, reason, authorizedBy, EvaluationTriggerHistoricalRecovery,
		header, items, oddsStates,
	)
}

func snapshotStrPtr(s string) *string { return &s }

// MarkDailyRecommendationGenerationFailed records a failed generation attempt so a
// subsequent request can safely retry without publishing partial results.
func (store *PostgresProductStore) MarkDailyRecommendationGenerationFailed(
	ctx context.Context,
	snapshotID string,
	attempt int,
	reason string,
) error {
	_, err := store.pool.Exec(ctx, `
		UPDATE football.daily_recommendation_snapshots
		SET generation_status = 'FAILED',
		    failure_reason = $3,
		    updated_at = clock_timestamp()
		WHERE snapshot_id = $1::uuid
		  AND generation_status = 'GENERATING'
		  AND generation_attempt = $2
	`, snapshotID, attempt, reason)
	if err != nil {
		return productQueryError(err)
	}
	return nil
}

// LoadFixtureOperationalStates loads current operational fixture metadata (status, kickoff,
// scores, match_minute, settlements, team aliases) without re-evaluating recommendation models.
// It queries football.product_fixtures directly and follows product_fixture_successors so hidden
// or merged fixtures still reflect their canonical operational status, scores, and settlements.
func (store *PostgresProductStore) LoadFixtureOperationalStates(
	ctx context.Context,
	fixtureIDs []string,
) (map[string]LiveFixtureOperationalState, error) {
	out := make(map[string]LiveFixtureOperationalState, len(fixtureIDs))
	if len(fixtureIDs) == 0 {
		return out, nil
	}
	rows, err := store.pool.Query(ctx, `
		SELECT pf.fixture_id::text,
		       COALESCE(canon.fixture_id, pf.fixture_id)::text AS effective_fixture_id,
		       COALESCE(canon.status, pf.status),
		       COALESCE(canon.kickoff_at, pf.kickoff_at),
		       COALESCE(canon.home_score, pf.home_score),
		       COALESCE(canon.away_score, pf.away_score),
		       COALESCE(canon.result_score_basis, pf.result_score_basis),
		       NULL::integer AS match_minute, NULL::text AS period,
		       ht.team_id::text, ht.name,
		       at.team_id::text, at.name
		FROM football.product_fixtures pf
		LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id = pf.fixture_id
		LEFT JOIN football.product_fixtures canon ON canon.fixture_id = s.successor_fixture_id
		JOIN football.product_teams ht ON ht.team_id = COALESCE(canon.home_team_id, pf.home_team_id)
		JOIN football.product_teams at ON at.team_id = COALESCE(canon.away_team_id, pf.away_team_id)
		WHERE pf.fixture_id = ANY($1::uuid[])
	`, fixtureIDs)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	teamIDSet := make(map[string]struct{}, len(fixtureIDs)*2)
	homeByFixture := make(map[string]string, len(fixtureIDs))
	awayByFixture := make(map[string]string, len(fixtureIDs))
	effectiveByOriginal := make(map[string]string, len(fixtureIDs))
	queryIDSet := make(map[string]struct{}, len(fixtureIDs)*2)
	finishedIDSet := make(map[string]struct{})

	for rows.Next() {
		var st LiveFixtureOperationalState
		var effectiveID, homeID, homeName, awayID, awayName string
		if scanErr := rows.Scan(
			&st.FixtureID, &effectiveID, &st.Status, &st.KickoffAt,
			&st.HomeScore, &st.AwayScore, &st.ResultScoreBasis,
			&st.MatchMinute, &st.Period,
			&homeID, &homeName,
			&awayID, &awayName,
		); scanErr != nil {
			return nil, scanErr
		}
		st.KickoffAt = st.KickoffAt.UTC()
		st.HomeAliases = []string{homeName}
		st.AwayAliases = []string{awayName}
		out[st.FixtureID] = st
		homeByFixture[st.FixtureID] = homeID
		awayByFixture[st.FixtureID] = awayID
		effectiveByOriginal[st.FixtureID] = effectiveID
		queryIDSet[st.FixtureID] = struct{}{}
		queryIDSet[effectiveID] = struct{}{}
		if homeID != "" {
			teamIDSet[homeID] = struct{}{}
		}
		if awayID != "" {
			teamIDSet[awayID] = struct{}{}
		}
		if st.Status == "FINISHED" && st.ResultScoreBasis == "REGULATION_90" && st.HomeScore != nil && st.AwayScore != nil {
			finishedIDSet[st.FixtureID] = struct{}{}
			finishedIDSet[effectiveID] = struct{}{}
		}
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}

	teamIDs := make([]string, 0, len(teamIDSet))
	for id := range teamIDSet {
		teamIDs = append(teamIDs, id)
	}
	if aliasesByTeam, aliasErr := store.loadCanonicalTeamAliases(ctx, teamIDs); aliasErr == nil {
		for fixID, st := range out {
			st.HomeAliases = append(st.HomeAliases, aliasesByTeam[homeByFixture[fixID]]...)
			st.AwayAliases = append(st.AwayAliases, aliasesByTeam[awayByFixture[fixID]]...)
			out[fixID] = st
		}
	}
	finishedIDs := make([]string, 0, len(finishedIDSet))
	for id := range finishedIDSet {
		finishedIDs = append(finishedIDs, id)
	}
	if disputedByID, dispErr := store.loadDisputedFixtureIDs(ctx, store.pool, finishedIDs); dispErr == nil {
		for fixID, st := range out {
			effID := effectiveByOriginal[fixID]
			st.Disputed = disputedByID[fixID] || disputedByID[effID]
			out[fixID] = st
		}
	}
	queryIDs := make([]string, 0, len(queryIDSet))
	for id := range queryIDSet {
		queryIDs = append(queryIDs, id)
	}
	if settledByFix, settleErr := store.loadPersistedHighProbabilitySettlements(ctx, store.pool, queryIDs); settleErr == nil {
		for fixID, st := range out {
			if s, ok := settledByFix[fixID]; ok && len(s) > 0 {
				st.PersistedSettlements = s
			} else if effID := effectiveByOriginal[fixID]; effID != "" {
				st.PersistedSettlements = settledByFix[effID]
			}
			out[fixID] = st
		}
	}
	return out, nil
}

// UpdateDynamicRecommendationOdds updates current_odds only when the item is not LOCKED,
// matches the exact (fixture_id, market_id, selection_key), and has a strictly newer quote timestamp.
func (store *PostgresProductStore) UpdateDynamicRecommendationOdds(
	ctx context.Context,
	update OddsUpdateInput,
) (bool, error) {
	tag, err := store.pool.Exec(ctx, `
		UPDATE football.daily_recommendation_odds_state
		SET odds_lifecycle_state = 'DYNAMIC',
		    current_odds = $5,
		    current_odds_provider = $6,
		    current_bookmaker_key = $7,
		    current_bookmaker_name = $8,
		    current_odds_observed_at = $9,
		    current_odds_updated_at = $10,
		    current_implied_probability_pct = $11,
		    current_estimated_ev_pct = $12,
		    availability_note = NULL,
		    updated_at = $10
		WHERE item_id = $1::uuid
		  AND fixture_id = $2::uuid
		  AND market_id = $3
		  AND selection_key = $4
		  AND odds_lifecycle_state <> 'LOCKED'
		  AND (current_odds_observed_at IS NULL OR current_odds_observed_at < $9)
	`,
		update.ItemID, update.FixtureID, update.MarketID, update.SelectionKey,
		update.DecimalOdds, update.Provider, update.BookmakerKey, update.BookmakerName,
		update.QuoteObservedAt.UTC(), update.UpdatedAt.UTC(),
		update.CurrentImpliedProbabilityPct, update.CurrentEstimatedEVPct,
	)
	if err != nil {
		return false, productQueryError(err)
	}
	return tag.RowsAffected() > 0, nil
}

// MarkRecommendationOddsTemporarilyUnavailable transitions a DYNAMIC item to TEMPORARILY_UNAVAILABLE
// while preserving its last known valid price and timestamp.
func (store *PostgresProductStore) MarkRecommendationOddsTemporarilyUnavailable(
	ctx context.Context,
	itemID, note string,
	now time.Time,
) (bool, error) {
	tag, err := store.pool.Exec(ctx, `
		UPDATE football.daily_recommendation_odds_state
		SET odds_lifecycle_state = 'TEMPORARILY_UNAVAILABLE',
		    availability_note = $2,
		    updated_at = $3
		WHERE item_id = $1::uuid
		  AND odds_lifecycle_state <> 'LOCKED'
	`, itemID, note, now.UTC())
	if err != nil {
		return false, productQueryError(err)
	}
	return tag.RowsAffected() > 0, nil
}

// LockRecommendationOdds atomically and permanently freezes a recommendation's odds.
// Repeated lock calls are idempotent and never overwrite an already locked row.
func (store *PostgresProductStore) LockRecommendationOdds(
	ctx context.Context,
	lock OddsLockInput,
) (bool, error) {
	tag, err := store.pool.Exec(ctx, `
		UPDATE football.daily_recommendation_odds_state
		SET odds_lifecycle_state = 'LOCKED',
		    locked_odds = COALESCE($3, current_odds, original_recommended_odds),
		    locked_odds_provider = COALESCE($4, current_odds_provider, original_odds_provider),
		    locked_bookmaker_key = COALESCE($5, current_bookmaker_key, original_bookmaker_key),
		    locked_bookmaker_name = COALESCE($6, current_bookmaker_name, original_bookmaker_name),
		    locked_odds_observed_at = COALESCE($7, current_odds_observed_at, original_odds_observed_at),
		    odds_locked_at = $8,
		    lock_reason = $9,
		    availability_note = COALESCE($10, availability_note),
		    updated_at = $8
		WHERE item_id = $1::uuid
		  AND fixture_id = $2::uuid
		  AND odds_lifecycle_state <> 'LOCKED'
	`,
		lock.ItemID, lock.FixtureID,
		lock.LockedOdds, lock.Provider, lock.BookmakerKey, lock.BookmakerName,
		lock.QuoteObservedAt, lock.LockedAt.UTC(), lock.LockReason, lock.AvailabilityNote,
	)
	if err != nil {
		return false, productQueryError(err)
	}
	return tag.RowsAffected() > 0, nil
}

// ListActiveDynamicRecommendationItems returns non-locked recommendation items for
// independent background odds refresh and kickoff locking.
func (store *PostgresProductStore) ListActiveDynamicRecommendationItems(
	ctx context.Context,
	limit int,
) ([]ActiveDynamicRecommendationItem, error) {
	if limit <= 0 {
		limit = 500
	}
	rows, err := store.pool.Query(ctx, `
		SELECT i.item_id::text, i.snapshot_id::text, i.strategy_id, i.fixture_id::text,
		       i.recommendation_date::text, i.timezone,
		       i.competition_id::text, i.competition_name, i.competition_country, i.competition_continent, i.competition_season,
		       i.competition_snapshot_json,
		       i.home_team_id::text, i.home_team_name, i.away_team_id::text, i.away_team_name,
		       i.original_kickoff_at, i.fixture_snapshot_json,
		       i.feature_key, i.feature_label, i.selection_note, i.feature_candidate_count,
		       i.market_id, i.market_name, i.market_category, i.market_line, i.selection_key, i.selection_label,
		       i.market_qualifiers_json,
		       i.fixture_rank_order, i.rank_position, i.eligible_market_count, i.odds_matched_count, i.qualifying_markets_count,
		       i.model_probability, i.probability_pct, i.confidence_score, i.threshold_pct, i.threshold_source,
		       i.model_id, i.model_version, i.forecast_id::text, i.model_agreement_count, i.strategy_version,
		       i.reasons_json, i.comparison_note, i.alignment_json, i.metadata_json,
		       i.original_recommended_odds, i.original_odds_provider, i.original_bookmaker_key, i.original_bookmaker_name,
		       i.original_odds_observed_at, i.original_implied_probability_pct, i.original_estimated_ev_pct,
		       i.generated_at, i.published_at,
		       o.odds_lifecycle_state,
		       o.current_odds, o.current_odds_provider, o.current_bookmaker_key, o.current_bookmaker_name,
		       o.current_odds_observed_at, o.current_odds_updated_at, o.current_implied_probability_pct, o.current_estimated_ev_pct,
		       o.availability_note,
		       o.locked_odds, o.locked_odds_provider, o.locked_bookmaker_key, o.locked_bookmaker_name,
		       o.locked_odds_observed_at, o.odds_locked_at, o.lock_reason, o.updated_at,
		       s.odds_provider
		FROM football.daily_recommendation_odds_state o
		JOIN football.daily_recommendation_items i ON i.item_id = o.item_id
		JOIN football.daily_recommendation_snapshots s ON s.snapshot_id = i.snapshot_id
		WHERE o.odds_lifecycle_state <> 'LOCKED'
		  AND s.generation_status = 'PUBLISHED'
		  AND s.is_active = true
		ORDER BY i.original_kickoff_at ASC, i.item_id ASC
		LIMIT $1
	`, limit)
	if err != nil {
		return nil, productQueryError(err)
	}
	defer rows.Close()

	out := make([]ActiveDynamicRecommendationItem, 0)
	for rows.Next() {
		var item DailyRecommendationItem
		var odds DailyRecommendationOddsState
		var compRaw, fixRaw, qualRaw, reasonsRaw, alignRaw, metaRaw []byte
		var snapshotProvider string
		if scanErr := rows.Scan(
			&item.ItemID, &item.SnapshotID, &item.StrategyID, &item.FixtureID,
			&item.RecommendationDate, &item.Timezone,
			&item.CompetitionID, &item.CompetitionName, &item.CompetitionCountry, &item.CompetitionContinent, &item.CompetitionSeason,
			&compRaw,
			&item.HomeTeamID, &item.HomeTeamName, &item.AwayTeamID, &item.AwayTeamName,
			&item.OriginalKickoffAt, &fixRaw,
			&item.FeatureKey, &item.FeatureLabel, &item.SelectionNote, &item.FeatureCandidateCount,
			&item.MarketID, &item.MarketName, &item.MarketCategory, &item.MarketLine, &item.SelectionKey, &item.SelectionLabel,
			&qualRaw,
			&item.FixtureRankOrder, &item.RankPosition, &item.EligibleMarketCount, &item.OddsMatchedCount, &item.QualifyingMarketsCount,
			&item.ModelProbability, &item.ProbabilityPct, &item.ConfidenceScore, &item.ThresholdPct, &item.ThresholdSource,
			&item.ModelID, &item.ModelVersion, &item.ForecastID, &item.ModelAgreementCount, &item.StrategyVersion,
			&reasonsRaw, &item.ComparisonNote, &alignRaw, &metaRaw,
			&item.OriginalRecommendedOdds, &item.OriginalOddsProvider, &item.OriginalBookmakerKey, &item.OriginalBookmakerName,
			&item.OriginalOddsObservedAt, &item.OriginalImpliedProbabilityPct, &item.OriginalEstimatedEVPct,
			&item.GeneratedAt, &item.PublishedAt,
			&odds.OddsLifecycleState,
			&odds.CurrentOdds, &odds.CurrentOddsProvider, &odds.CurrentBookmakerKey, &odds.CurrentBookmakerName,
			&odds.CurrentOddsObservedAt, &odds.CurrentOddsUpdatedAt, &odds.CurrentImpliedProbabilityPct, &odds.CurrentEstimatedEVPct,
			&odds.AvailabilityNote,
			&odds.LockedOdds, &odds.LockedOddsProvider, &odds.LockedBookmakerKey, &odds.LockedBookmakerName,
			&odds.LockedOddsObservedAt, &odds.OddsLockedAt, &odds.LockReason, &odds.UpdatedAt,
			&snapshotProvider,
		); scanErr != nil {
			return nil, scanErr
		}
		if len(compRaw) > 0 {
			_ = json.Unmarshal(compRaw, &item.CompetitionSnapshot)
		}
		if len(fixRaw) > 0 {
			_ = json.Unmarshal(fixRaw, &item.FixtureSnapshot)
		}
		if item.FixtureSnapshot.GoalScorers == nil {
			item.FixtureSnapshot.GoalScorers = []LiveEvent{}
		}
		if item.CompetitionSnapshot.Sources == nil {
			item.CompetitionSnapshot.Sources = map[string][]string{}
		}
		if len(reasonsRaw) > 0 {
			_ = json.Unmarshal(reasonsRaw, &item.Reasons)
		}
		if len(alignRaw) > 0 && string(alignRaw) != "null" {
			var al AlignmentScores
			if json.Unmarshal(alignRaw, &al) == nil {
				item.Alignment = &al
			}
		}
		odds.ItemID = item.ItemID
		odds.FixtureID = item.FixtureID
		odds.MarketID = item.MarketID
		odds.SelectionKey = item.SelectionKey
		odds.OriginalRecommendedOdds = item.OriginalRecommendedOdds
		odds.OriginalOddsProvider = item.OriginalOddsProvider
		odds.OriginalBookmakerKey = item.OriginalBookmakerKey
		odds.OriginalBookmakerName = item.OriginalBookmakerName
		odds.OriginalOddsObservedAt = item.OriginalOddsObservedAt
		out = append(out, ActiveDynamicRecommendationItem{
			Item:              item,
			OddsState:         odds,
			EffectiveProvider: snapshotProvider,
		})
	}
	return out, rows.Err()
}

func defaultJSONString(raw json.RawMessage, fallback string) string {
	if len(raw) == 0 {
		return fallback
	}
	return string(raw)
}

func nullableJSONString(raw []byte) *string {
	if len(raw) == 0 {
		return nil
	}
	s := string(raw)
	return &s
}
