package sportybetdirect

import (
	"fmt"
	"math"
	"strconv"
	"strings"
	"time"

	"football-forecasting/go/api/internal/odds"
)

// NormalizationReport summarizes which markets mapped cleanly into MatchForge's
// canonical taxonomy versus which were inactive, invalid, missing, or unsupported.
type NormalizationReport struct {
	EventID             string         `json:"event_id"`
	RawMarkets          int            `json:"raw_markets"`
	MappedMarkets       int            `json:"mapped_markets"`
	MappedOutcomes      int            `json:"mapped_outcomes"`
	InactiveMarkets     int            `json:"inactive_markets"`
	InactiveOutcomes    int            `json:"inactive_outcomes"`
	InvalidOddsCount    int            `json:"invalid_odds_count"`
	NonFullTimeSkipped  int            `json:"non_full_time_skipped"`
	UnsupportedMarkets  map[string]int `json:"unsupported_markets,omitempty"`
	MissingCoreMarkets  []string       `json:"missing_core_markets,omitempty"`
	CanonicalMarketIDs  []string       `json:"canonical_market_ids,omitempty"`
	HasExcludedTotal    bool           `json:"has_excluded_total_goals"`
	HasExcludedHome     bool           `json:"has_excluded_home_goals"`
	HasExcludedAway     bool           `json:"has_excluded_away_goals"`
	ExcludedSelections  []string       `json:"excluded_selections,omitempty"`
}

// ParseSpecifier parses SportyBet's pipe-separated specifier string (e.g. "total=2.5|hcp=-1.5").
func ParseSpecifier(spec string) map[string]string {
	spec = strings.TrimSpace(spec)
	if spec == "" {
		return nil
	}
	out := make(map[string]string)
	for _, part := range strings.Split(spec, "|") {
		k, v, ok := strings.Cut(part, "=")
		if !ok {
			continue
		}
		k = strings.ToLower(strings.TrimSpace(k))
		v = strings.TrimSpace(v)
		if k != "" {
			out[k] = v
		}
	}
	return out
}

func parseDecimalOdds(raw string) (float64, bool) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return 0, false
	}
	v, err := strconv.ParseFloat(s, 64)
	if err != nil || !odds.IsValidDecimalOdds(v) {
		return 0, false
	}
	return v, true
}

func parseFloatPtr(raw string) (*float64, bool) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return nil, false
	}
	v, err := strconv.ParseFloat(s, 64)
	if err != nil || math.IsNaN(v) || math.IsInf(v, 0) {
		return nil, false
	}
	return &v, true
}

func isFirstOrSecondHalfMarket(m RawMarket) bool {
	id := strings.TrimSpace(m.ID)
	if id == "810002" {
		return true
	}
	d := strings.ToLower(strings.TrimSpace(m.Desc + " " + m.Name))
	return strings.Contains(d, "first half") ||
		strings.Contains(d, "1st half") ||
		strings.Contains(d, "second half") ||
		strings.Contains(d, "2nd half") ||
		strings.Contains(d, "half time")
}

// NormalizeEvent translates a SportyBet RawEvent into an odds.EventOdds using
// MatchForge's canonical odds.NormalizeMarketSelection rules.
func NormalizeEvent(rev RawEvent, bookmakerKey, bookmakerName string) (odds.EventOdds, NormalizationReport) {
	if strings.TrimSpace(bookmakerKey) == "" {
		bookmakerKey = DefaultBookmakerKey
	}
	if strings.TrimSpace(bookmakerName) == "" {
		bookmakerName = DefaultBookmakerName
	}

	retrievedAt := rev.RetrievedAtUTC.UTC()
	if retrievedAt.IsZero() {
		retrievedAt = time.Now().UTC()
	}
	var lastUpdate time.Time
	report := NormalizationReport{
		EventID:            rev.EventID,
		RawMarkets:         len(rev.Markets),
		UnsupportedMarkets: make(map[string]int),
	}

	canonicalSeen := make(map[string]struct{})
	exclSeen := make(map[string]struct{})
	marketsByKey := make(map[string]*odds.MarketOdds)
	marketOrder := make([]string, 0, 12)

	addOutcome := func(marketKey string, ts time.Time, outcome odds.OutcomeOdds) (string, string, bool) {
		cid, sel, ok := odds.NormalizeMarketSelection(marketKey, outcome)
		if !ok {
			return "", "", false
		}
		mo, exists := marketsByKey[marketKey]
		if !exists {
			mo = &odds.MarketOdds{
				Key:        marketKey,
				LastUpdate: ts,
			}
			marketsByKey[marketKey] = mo
			marketOrder = append(marketOrder, marketKey)
		} else if ts.After(mo.LastUpdate) {
			mo.LastUpdate = ts
		}
		mo.Outcomes = append(mo.Outcomes, outcome)
		report.MappedOutcomes++
		canonicalSeen[cid] = struct{}{}
		switch cid {
		case "EXCLUDED_TOTAL_GOALS":
			report.HasExcludedTotal = true
			exclSeen[cid+":"+sel] = struct{}{}
		case "EXCLUDED_HOME_GOALS":
			report.HasExcludedHome = true
			exclSeen[cid+":"+sel] = struct{}{}
		case "EXCLUDED_AWAY_GOALS":
			report.HasExcludedAway = true
			exclSeen[cid+":"+sel] = struct{}{}
		}
		return cid, sel, true
	}

	for _, rm := range rev.Markets {
		if rm.Status != 0 {
			report.InactiveMarkets++
			continue
		}
		if isFirstOrSecondHalfMarket(rm) {
			report.NonFullTimeSkipped++
			continue
		}
		mid := strings.TrimSpace(rm.ID)
		spec := ParseSpecifier(rm.Specifier)
		mTime := retrievedAt
		if rm.LastOddsChangeTime > 0 {
			mTime = time.UnixMilli(rm.LastOddsChangeTime).UTC()
			if mTime.After(lastUpdate) {
				lastUpdate = mTime
			}
		}

		marketKey, ok := translateMarketKey(mid, rm)
		if !ok {
			label := mid
			if desc := strings.TrimSpace(rm.Desc); desc != "" {
				label = mid + ":" + desc
			}
			report.UnsupportedMarkets[label]++
			continue
		}

		mappedAny := false
		for _, ro := range rm.Outcomes {
			if ro.IsActive != 1 {
				report.InactiveOutcomes++
				continue
			}
			price, valid := parseDecimalOdds(ro.Odds)
			if !valid {
				report.InvalidOddsCount++
				continue
			}
			outcome, ok := translateOutcome(mid, spec, ro, price)
			if !ok {
				continue
			}
			outcome.QuoteID = fmt.Sprintf("sb:%s:%s:%s:%s", rev.EventID, mid, rm.Specifier, ro.ID)
			if _, _, ok := addOutcome(marketKey, mTime, outcome); ok {
				mappedAny = true
			}
		}
		if mappedAny {
			report.MappedMarkets++
		}
	}

	if lastUpdate.IsZero() {
		lastUpdate = retrievedAt
	}

	markets := make([]odds.MarketOdds, 0, len(marketOrder))
	for _, k := range marketOrder {
		markets = append(markets, *marketsByKey[k])
	}

	for cid := range canonicalSeen {
		report.CanonicalMarketIDs = append(report.CanonicalMarketIDs, cid)
	}
	for es := range exclSeen {
		report.ExcludedSelections = append(report.ExcludedSelections, es)
	}
	sortStrings(report.CanonicalMarketIDs)
	sortStrings(report.ExcludedSelections)

	for _, core := range []string{
		"RESULT_1X2",
		"DOUBLE_CHANCE",
		"DRAW_NO_BET",
		"BTTS",
		"EXCLUDED_TOTAL_GOALS",
		"EXCLUDED_HOME_GOALS",
		"EXCLUDED_AWAY_GOALS",
	} {
		if _, ok := canonicalSeen[core]; !ok {
			report.MissingCoreMarkets = append(report.MissingCoreMarkets, core)
		}
	}

	return odds.EventOdds{
		EventID:        rev.EventID,
		SportKey:       "soccer",
		SportTitle:     "Football",
		CompetitionKey: rev.TournamentID,
		CommenceTime:   time.UnixMilli(rev.EstimateStartTime).UTC(),
		HomeTeam:       rev.HomeTeamName,
		AwayTeam:       rev.AwayTeamName,
		BookmakerKey:   bookmakerKey,
		BookmakerName:  bookmakerName,
		LastUpdate:     lastUpdate,
		LastRead:       retrievedAt,
		Markets:        markets,
	}, report
}

func translateMarketKey(mid string, rm RawMarket) (string, bool) {
	switch mid {
	case "1":
		return "h2h", true
	case "10":
		return "double_chance", true
	case "11":
		return "draw_no_bet", true
	case "16":
		return "handicap", true
	case "18":
		return "over_under", true
	case "19":
		return "team_total_home", true
	case "20":
		return "team_total_away", true
	case "29":
		return "btts", true
	case "450004":
		return "excluded_total_goals", true
	case "450005":
		return "excluded_home_goals", true
	case "450006":
		return "excluded_away_goals", true
	default:
		// Guard against unrecognized IDs even if descriptions resemble Excluded Goals.
		_ = rm
		return "", false
	}
}

func translateOutcome(mid string, spec map[string]string, ro RawOutcome, price float64) (odds.OutcomeOdds, bool) {
	oid := strings.TrimSpace(ro.ID)
	desc := strings.TrimSpace(ro.Desc)
	lowerDesc := strings.ToLower(desc)

	switch mid {
	case "1": // 1X2
		side := ""
		switch oid {
		case "1":
			side = "home"
		case "2":
			side = "draw"
		case "3":
			side = "away"
		default:
			switch lowerDesc {
			case "home":
				side = "home"
			case "draw":
				side = "draw"
			case "away":
				side = "away"
			}
		}
		if side == "" {
			return odds.OutcomeOdds{}, false
		}
		return odds.OutcomeOdds{Name: desc, Side: side, Price: price, Period: "ft"}, true

	case "10": // Double Chance
		name := desc
		switch oid {
		case "9":
			name = "Home or Draw"
		case "10":
			name = "Home or Away"
		case "11":
			name = "Draw or Away"
		}
		return odds.OutcomeOdds{Name: name, Price: price, Period: "ft"}, true

	case "11": // Draw No Bet
		side := ""
		switch oid {
		case "4":
			side = "home"
		case "5":
			side = "away"
		default:
			if lowerDesc == "home" || lowerDesc == "away" {
				side = lowerDesc
			}
		}
		if side == "" {
			return odds.OutcomeOdds{}, false
		}
		return odds.OutcomeOdds{Name: desc, Side: side, Price: price, Period: "ft"}, true

	case "29": // BTTS (GG/NG)
		name := ""
		switch oid {
		case "74":
			name = "Yes"
		case "76":
			name = "No"
		default:
			if lowerDesc == "yes" || lowerDesc == "no" {
				name = desc
			}
		}
		if name == "" {
			return odds.OutcomeOdds{}, false
		}
		return odds.OutcomeOdds{Name: name, Price: price, Period: "ft"}, true

	case "18", "19", "20": // Over/Under, Home Team O/U, Away Team O/U
		pt, ok := parseFloatPtr(spec["total"])
		if !ok {
			return odds.OutcomeOdds{}, false
		}
		side := ""
		switch oid {
		case "12":
			side = "over"
		case "13":
			side = "under"
		default:
			if strings.HasPrefix(lowerDesc, "over") {
				side = "over"
			} else if strings.HasPrefix(lowerDesc, "under") {
				side = "under"
			}
		}
		if side == "" {
			return odds.OutcomeOdds{}, false
		}
		team := ""
		if mid == "19" {
			team = "home"
		} else if mid == "20" {
			team = "away"
		}
		return odds.OutcomeOdds{
			Name:   desc,
			Side:   side,
			Point:  pt,
			Team:   team,
			Unit:   "goals",
			Price:  price,
			Period: "ft",
		}, true

	case "16": // Asian Handicap: SportyBet specifier hcp=<home_hcap>
		hcapPtr, ok := parseFloatPtr(spec["hcp"])
		if !ok {
			return odds.OutcomeOdds{}, false
		}
		homeHcap := *hcapPtr
		switch oid {
		case "1714": // Home (homeHcap)
			return odds.OutcomeOdds{
				Name:   desc,
				Side:   "home",
				Point:  &homeHcap,
				Unit:   "goals",
				Price:  price,
				Period: "ft",
			}, true
		case "1715": // Away (-homeHcap) — matches OddsRelay's away perspective so NormalizeMarketSelection negates back to home_hcap
			awayHcap := -homeHcap
			return odds.OutcomeOdds{
				Name:   desc,
				Side:   "away",
				Point:  &awayHcap,
				Unit:   "goals",
				Price:  price,
				Period: "ft",
			}, true
		default:
			return odds.OutcomeOdds{}, false
		}

	case "450004", "450005", "450006": // Excluded Number of Goals (Full-Time)
		if desc == "" {
			return odds.OutcomeOdds{}, false
		}
		return odds.OutcomeOdds{
			Name:   desc,
			Price:  price,
			Unit:   "goals",
			Period: "ft",
		}, true
	}

	return odds.OutcomeOdds{}, false
}

func sortStrings(s []string) {
	if len(s) <= 1 {
		return
	}
	for i := 1; i < len(s); i++ {
		for j := i; j > 0 && s[j-1] > s[j]; j-- {
			s[j-1], s[j] = s[j], s[j-1]
		}
	}
}
