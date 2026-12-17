package oddfeeds

import (
	"fmt"
	"math"
	"strings"
	"time"
	"unicode"

	"football-forecasting/go/api/internal/oddsrelay"
)

const (
	ProviderName = "oddfeeds"

	TypeAH1          = 0
	TypeAH2          = 1
	Type1X2Home      = 2
	Type1X2Draw      = 3
	Type1X2Away      = 4
	TypeDC1X         = 5
	TypeDC12         = 6
	TypeDCX2         = 7
	TypeOver         = 8
	TypeUnder        = 9
	TypeBTTSYes      = 10
	TypeBTTSNo       = 11
	TypeHomeOver     = 25
	TypeHomeUnder    = 26
	TypeAwayOver     = 27
	TypeAwayUnder    = 28
	PeriodFirstHalf  = 0
	PeriodFullTime   = 1
	PeriodSecondHalf = 6
)

// SupportedOddTypeIDs returns the documented full-time football market type_ids
// mapped by MatchForge.
func SupportedOddTypeIDs() []int {
	return []int{
		TypeAH1, TypeAH2,
		Type1X2Home, Type1X2Draw, Type1X2Away,
		TypeDC1X, TypeDC12, TypeDCX2,
		TypeOver, TypeUnder,
		TypeBTTSYes, TypeBTTSNo,
		TypeHomeOver, TypeHomeUnder,
		TypeAwayOver, TypeAwayUnder,
	}
}

// BookmakerInfo identifies the source bookmaker on an OddFeeds quote.
type BookmakerInfo struct {
	ID   int    `json:"id"`
	Name string `json:"name"`
}

// RawOdd is one pre-match or in-play quote item from OddFeeds scope="odds".
type RawOdd struct {
	ID        int64         `json:"id"`
	Active    int           `json:"active"`
	MatchID   int64         `json:"match_id"`
	EventID   int64         `json:"event_id"`
	Bookmaker BookmakerInfo `json:"bookmaker"`
	Datetime  string        `json:"datetime"`
	PeriodID  int           `json:"period_id"`
	TypeID    int           `json:"type_id"`
	Order     int           `json:"order"`
	BackLayID int           `json:"back_lay_id"`
	Liquidity float64       `json:"liquidity"`
	HC        float64       `json:"hc"`
	HCAsDraw  int           `json:"hc_as_draw"`
	Price     float64       `json:"price"`
	Nav       string        `json:"nav"`
}

// NormalizedQuote preserves full OddFeeds source metadata alongside MatchForge's
// canonical market/selection identifiers.
type NormalizedQuote struct {
	Provider          string     `json:"provider"`
	BookmakerID       int        `json:"bookmaker_id"`
	BookmakerKey      string     `json:"bookmaker_key"`
	BookmakerName     string     `json:"bookmaker_name"`
	MatchID           int64      `json:"match_id"`
	EventID           int64      `json:"event_id"`
	QuoteID           int64      `json:"quote_id"`
	RawTypeID         int        `json:"raw_type_id"`
	PeriodID          int        `json:"period_id"`
	MarketKey         string     `json:"market_key"`
	MarketID          string     `json:"market_id"`
	SelectionKey      string     `json:"selection_key"`
	Side              string     `json:"side,omitempty"`
	Line              *float64   `json:"line,omitempty"`
	DecimalOdds       float64    `json:"decimal_odds"`
	PriceChangedAtUTC time.Time  `json:"price_changed_at_utc"`
	CapturedAtUTC     time.Time  `json:"captured_at_utc"`
	Active            int        `json:"active"`
	BackLayID         int        `json:"back_lay_id"`
	Order             int        `json:"order"`
	Liquidity         float64    `json:"liquidity"`
	Nav               string     `json:"nav,omitempty"`
	SeenOpenUTC       *time.Time `json:"seen_open_utc,omitempty"`
	SeenLastUTC       *time.Time `json:"seen_last_utc,omitempty"`
	SeenClosedUTC     *time.Time `json:"seen_closed_utc,omitempty"`
}

// ParseOddFeedsTimestamp parses an OddFeeds timestamp string (which is UTC even
// when no Z offset is present) into a UTC time.Time.
func ParseOddFeedsTimestamp(raw string) (time.Time, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return time.Time{}, fmt.Errorf("empty timestamp")
	}
	layouts := []string{
		time.RFC3339Nano,
		time.RFC3339,
		"2006-01-02T15:04:05.999999999",
		"2006-01-02T15:04:05",
		"2006-01-02 15:04:05",
	}
	for _, layout := range layouts {
		if ts, err := time.Parse(layout, trimmed); err == nil {
			return ts.UTC(), nil
		}
	}
	return time.Time{}, fmt.Errorf("unsupported OddFeeds timestamp %q", raw)
}

// BookmakerKey builds a deterministic, provider-scoped bookmaker key so OddFeeds
// bookmakers never collide with OddsRelay bookmakers (e.g., sportybet_ng).
func BookmakerKey(id int, name string) string {
	slug := slugify(name)
	if slug == "" {
		slug = "unknown"
	}
	if id > 0 {
		return fmt.Sprintf("oddfeeds_%d_%s", id, slug)
	}
	return "oddfeeds_" + slug
}

func slugify(s string) string {
	var b strings.Builder
	lastUnderscore := true
	for _, r := range strings.ToLower(strings.TrimSpace(s)) {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			b.WriteRune(r)
			lastUnderscore = false
		} else if !lastUnderscore {
			b.WriteByte('_')
			lastUnderscore = true
		}
	}
	return strings.Trim(b.String(), "_")
}

// NormalizeRawOdd converts one OddFeeds RawOdd into a NormalizedQuote, an
// oddsrelay.OutcomeOdds, and the intermediate marketKey. Returns ok=false for
// non-full-time, lay, inactive, non-best exchange levels, invalid prices, or
// unknown/ambiguous type_ids.
func NormalizeRawOdd(raw RawOdd, capturedAt time.Time) (NormalizedQuote, oddsrelay.OutcomeOdds, string, bool) {
	if raw.Active != 1 {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}
	if raw.PeriodID != PeriodFullTime {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}
	if raw.BackLayID != 0 {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}
	// On exchanges (liquidity >= 0), keep only best price level (order == 1).
	if raw.Liquidity >= 0 && raw.Order > 1 {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}
	if !oddsrelay.IsValidDecimalOdds(raw.Price) {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}
	if math.IsNaN(raw.HC) || math.IsInf(raw.HC, 0) {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}

	changedAt, err := ParseOddFeedsTimestamp(raw.Datetime)
	if err != nil {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}

	marketKey, outcome, linePtr, ok := mapOddType(raw)
	if !ok {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}

	marketID, selectionKey, normOK := oddsrelay.NormalizeMarketSelection(marketKey, outcome)
	if !normOK {
		return NormalizedQuote{}, oddsrelay.OutcomeOdds{}, "", false
	}

	bkName := strings.TrimSpace(raw.Bookmaker.Name)
	if bkName == "" {
		bkName = fmt.Sprintf("Bookmaker %d", raw.Bookmaker.ID)
	}

	q := NormalizedQuote{
		Provider:          ProviderName,
		BookmakerID:       raw.Bookmaker.ID,
		BookmakerKey:      BookmakerKey(raw.Bookmaker.ID, bkName),
		BookmakerName:     bkName,
		MatchID:           raw.MatchID,
		EventID:           raw.EventID,
		QuoteID:           raw.ID,
		RawTypeID:         raw.TypeID,
		PeriodID:          raw.PeriodID,
		MarketKey:         marketKey,
		MarketID:          marketID,
		SelectionKey:      selectionKey,
		Side:              outcome.Side,
		Line:              linePtr,
		DecimalOdds:       raw.Price,
		PriceChangedAtUTC: changedAt,
		CapturedAtUTC:     capturedAt.UTC(),
		Active:            raw.Active,
		BackLayID:         raw.BackLayID,
		Order:             raw.Order,
		Liquidity:         raw.Liquidity,
		Nav:               raw.Nav,
	}
	return q, outcome, marketKey, true
}

func mapOddType(raw RawOdd) (marketKey string, outcome oddsrelay.OutcomeOdds, linePtr *float64, ok bool) {
	hc := raw.HC
	isZeroHC := math.Abs(hc) < 1e-9

	switch raw.TypeID {
	case Type1X2Home:
		if !isZeroHC {
			// Non-zero hc on type_id 2..4 is European Handicap, not 1X2.
			return "", oddsrelay.OutcomeOdds{}, nil, false
		}
		return "h2h", oddsrelay.OutcomeOdds{Name: "Home", Side: "home", Price: raw.Price}, nil, true
	case Type1X2Draw:
		if !isZeroHC {
			return "", oddsrelay.OutcomeOdds{}, nil, false
		}
		return "h2h", oddsrelay.OutcomeOdds{Name: "Draw", Side: "draw", Price: raw.Price}, nil, true
	case Type1X2Away:
		if !isZeroHC {
			return "", oddsrelay.OutcomeOdds{}, nil, false
		}
		return "h2h", oddsrelay.OutcomeOdds{Name: "Away", Side: "away", Price: raw.Price}, nil, true

	case TypeDC1X:
		return "double_chance", oddsrelay.OutcomeOdds{Name: "1X", Price: raw.Price}, nil, true
	case TypeDC12:
		return "double_chance", oddsrelay.OutcomeOdds{Name: "12", Price: raw.Price}, nil, true
	case TypeDCX2:
		return "double_chance", oddsrelay.OutcomeOdds{Name: "X2", Price: raw.Price}, nil, true

	case TypeBTTSYes:
		return "btts", oddsrelay.OutcomeOdds{Name: "Yes", Price: raw.Price}, nil, true
	case TypeBTTSNo:
		return "btts", oddsrelay.OutcomeOdds{Name: "No", Price: raw.Price}, nil, true

	case TypeOver:
		pt := hc
		return "over_under", oddsrelay.OutcomeOdds{Name: "Over", Side: "over", Point: &pt, Unit: "goals", Price: raw.Price}, &pt, true
	case TypeUnder:
		pt := hc
		return "over_under", oddsrelay.OutcomeOdds{Name: "Under", Side: "under", Point: &pt, Unit: "goals", Price: raw.Price}, &pt, true

	case TypeHomeOver:
		pt := hc
		return "team_total_home", oddsrelay.OutcomeOdds{Name: "Over", Side: "over", Point: &pt, Team: "home", Unit: "goals", Price: raw.Price}, &pt, true
	case TypeHomeUnder:
		pt := hc
		return "team_total_home", oddsrelay.OutcomeOdds{Name: "Under", Side: "under", Point: &pt, Team: "home", Unit: "goals", Price: raw.Price}, &pt, true
	case TypeAwayOver:
		pt := hc
		return "team_total_away", oddsrelay.OutcomeOdds{Name: "Over", Side: "over", Point: &pt, Team: "away", Unit: "goals", Price: raw.Price}, &pt, true
	case TypeAwayUnder:
		pt := hc
		return "team_total_away", oddsrelay.OutcomeOdds{Name: "Under", Side: "under", Point: &pt, Team: "away", Unit: "goals", Price: raw.Price}, &pt, true

	case TypeAH1:
		if isZeroHC {
			return "draw_no_bet", oddsrelay.OutcomeOdds{Name: "Home", Side: "home", Price: raw.Price}, nil, true
		}
		pt := hc
		return "handicap", oddsrelay.OutcomeOdds{Name: "Home", Side: "home", Point: &pt, Unit: "goals", Price: raw.Price}, &pt, true
	case TypeAH2:
		if isZeroHC {
			return "draw_no_bet", oddsrelay.OutcomeOdds{Name: "Away", Side: "away", Price: raw.Price}, nil, true
		}
		pt := hc
		return "handicap", oddsrelay.OutcomeOdds{Name: "Away", Side: "away", Point: &pt, Unit: "goals", Price: raw.Price}, &pt, true

	default:
		return "", oddsrelay.OutcomeOdds{}, nil, false
	}
}
