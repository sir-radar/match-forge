package odds

import (
	"math"
	"strconv"
	"strings"
	"unicode"

	"golang.org/x/text/unicode/norm"
)

const (
	MinValidDecimalOdds = 1.01
	MaxValidDecimalOdds = 1000.0
)

// IsValidDecimalOdds validates that an odds price is a finite actionable decimal price.
func IsValidDecimalOdds(price float64) bool {
	return !math.IsNaN(price) && !math.IsInf(price, 0) && price > MinValidDecimalOdds && price < MaxValidDecimalOdds
}

// NormalizeMarketSelection maps a provider-neutral market/outcome into MatchForge's
// canonical (market_id, selection_key) pair. Returns ok=false for unsupported markets,
// non-goal units, missing lines, non-full-time periods on full-time markets, or unrecognized selections.
func NormalizeMarketSelection(marketKey string, outcome OutcomeOdds) (marketID, selectionKey string, ok bool) {
	if !IsValidDecimalOdds(outcome.Price) {
		return "", "", false
	}
	mk := strings.ToLower(strings.TrimSpace(marketKey))
	side := strings.ToLower(strings.TrimSpace(outcome.Side))
	name := strings.ToLower(strings.TrimSpace(outcome.Name))
	unit := strings.ToLower(strings.TrimSpace(outcome.Unit))

	switch mk {
	case "h2h":
		switch side {
		case "home":
			return "RESULT_1X2", "HOME", true
		case "draw":
			return "RESULT_1X2", "DRAW", true
		case "away":
			return "RESULT_1X2", "AWAY", true
		}
		if name == "draw" {
			return "RESULT_1X2", "DRAW", true
		}
		return "", "", false

	case "double_chance":
		switch name {
		case "home or draw", "1x":
			return "DOUBLE_CHANCE", "HOME_OR_DRAW", true
		case "draw or away", "away or draw", "x2":
			return "DOUBLE_CHANCE", "AWAY_OR_DRAW", true
		case "home or away", "12":
			return "DOUBLE_CHANCE", "HOME_OR_AWAY", true
		}
		return "", "", false

	case "draw_no_bet":
		switch side {
		case "home":
			return "DRAW_NO_BET", "HOME", true
		case "away":
			return "DRAW_NO_BET", "AWAY", true
		}
		return "", "", false

	case "btts":
		switch name {
		case "yes":
			return "BTTS", "YES", true
		case "no":
			return "BTTS", "NO", true
		}
		return "", "", false

	case "over_under":
		if unit != "" && unit != "goals" {
			return "", "", false
		}
		if outcome.Point == nil {
			return "", "", false
		}
		lineMarketID, matched := totalGoalsMarketID(*outcome.Point)
		if !matched {
			return "", "", false
		}
		switch side {
		case "over":
			return lineMarketID, "OVER", true
		case "under":
			return lineMarketID, "UNDER", true
		}
		return "", "", false

	case "handicap":
		if unit != "" && unit != "goals" {
			return "", "", false
		}
		if outcome.Point == nil || math.IsNaN(*outcome.Point) || math.IsInf(*outcome.Point, 0) {
			return "", "", false
		}
		// MatchForge's ASIAN_GOAL_HANDICAP SelectionKey stores home_handicap for BOTH sides
		// (HOME_<home_hcap>, AWAY_<home_hcap>), whereas away outcome.Point is expressed
		// from the away team's perspective (-home_handicap).
		switch side {
		case "home":
			hcap := normalizeZero(*outcome.Point)
			return "ASIAN_GOAL_HANDICAP", "HOME_" + formatNumber(hcap), true
		case "away":
			homeHcap := normalizeZero(-*outcome.Point)
			return "ASIAN_GOAL_HANDICAP", "AWAY_" + formatNumber(homeHcap), true
		}
		return "", "", false

	case "team_total_home", "team_total_away":
		if unit != "" && unit != "goals" {
			return "", "", false
		}
		if outcome.Point == nil || math.IsNaN(*outcome.Point) || math.IsInf(*outcome.Point, 0) {
			return "", "", false
		}
		teamPrefix := "HOME"
		if mk == "team_total_away" || strings.EqualFold(strings.TrimSpace(outcome.Team), "away") {
			teamPrefix = "AWAY"
		}
		if side != "over" && side != "under" {
			return "", "", false
		}
		lineSuffix := strings.ReplaceAll(formatNumber(normalizeZero(*outcome.Point)), ".", "_")
		return "TEAM_GOALS", teamPrefix + "_" + strings.ToUpper(side) + "_" + lineSuffix, true

	case "excluded_total_goals", "excluded_number_of_goals", "excluded_goals",
		"excluded number of goals", "excluded goals", "excluded total goals":
		if !isFullTimePeriod(outcome.Period) || (unit != "" && unit != "goals") {
			return "", "", false
		}
		if selKey, ok := normalizeExcludedTotalBucket(name, side); ok {
			return "EXCLUDED_TOTAL_GOALS", selKey, true
		}
		return "", "", false

	case "excluded_home_goals", "excluded_number_of_goals_home", "excluded_goals_home",
		"excluded number of goals - home", "excluded goals - home", "excluded home goals",
		"home excluded goals", "home excluded number of goals":
		if !isFullTimePeriod(outcome.Period) || (unit != "" && unit != "goals") {
			return "", "", false
		}
		if selKey, ok := normalizeExcludedTeamBucket(name, side); ok {
			return "EXCLUDED_HOME_GOALS", selKey, true
		}
		return "", "", false

	case "excluded_away_goals", "excluded_number_of_goals_away", "excluded_goals_away",
		"excluded number of goals - away", "excluded goals - away", "excluded away goals",
		"away excluded goals", "away excluded number of goals":
		if !isFullTimePeriod(outcome.Period) || (unit != "" && unit != "goals") {
			return "", "", false
		}
		if selKey, ok := normalizeExcludedTeamBucket(name, side); ok {
			return "EXCLUDED_AWAY_GOALS", selKey, true
		}
		return "", "", false
	}

	return "", "", false
}

func isFullTimePeriod(period string) bool {
	p := strings.ToLower(strings.TrimSpace(period))
	switch p {
	case "", "ft", "full_time", "fulltime", "regulation", "regulation_90", "match", "regular_time":
		return true
	default:
		return false
	}
}

func normalizeExcludedBucketToken(raw string) string {
	s := strings.ToLower(strings.TrimSpace(raw))
	s = strings.TrimPrefix(s, "not ")
	s = strings.TrimSuffix(s, " goals")
	s = strings.TrimSuffix(s, " goal")
	return strings.TrimSpace(s)
}

func normalizeExcludedTotalBucket(name, side string) (string, bool) {
	for _, candidate := range []string{name, side} {
		switch normalizeExcludedBucketToken(candidate) {
		case "0":
			return "NOT_0", true
		case "1":
			return "NOT_1", true
		case "2":
			return "NOT_2", true
		case "3":
			return "NOT_3", true
		case "4":
			return "NOT_4", true
		case "5+", "5_plus", "5 or more":
			return "NOT_5_PLUS", true
		}
	}
	return "", false
}

func normalizeExcludedTeamBucket(name, side string) (string, bool) {
	for _, candidate := range []string{name, side} {
		switch normalizeExcludedBucketToken(candidate) {
		case "0":
			return "NOT_0", true
		case "1":
			return "NOT_1", true
		case "2":
			return "NOT_2", true
		case "3+", "3_plus", "3 or more":
			return "NOT_3_PLUS", true
		}
	}
	return "", false
}

func totalGoalsMarketID(line float64) (string, bool) {
	switch {
	case math.Abs(line-1.5) < 1e-6:
		return "TOTAL_GOALS_1_5", true
	case math.Abs(line-2.5) < 1e-6:
		return "TOTAL_GOALS_2_5", true
	case math.Abs(line-3.5) < 1e-6:
		return "TOTAL_GOALS_3_5", true
	case math.Abs(line-4.5) < 1e-6:
		return "TOTAL_GOALS_4_5", true
	case math.Abs(line-5.5) < 1e-6:
		return "TOTAL_GOALS_5_5", true
	default:
		return "", false
	}
}

func normalizeZero(v float64) float64 {
	if math.Abs(v) < 1e-9 {
		return 0
	}
	return v
}

func formatNumber(v float64) string {
	return strconv.FormatFloat(v, 'f', -1, 64)
}

// NormalizeTeamName produces a deterministic ASCII-folded, lowercase, space-collapsed
// key for exact canonical/alias lookup.
func NormalizeTeamName(name string) string {
	decomposed := norm.NFD.String(strings.TrimSpace(name))
	var b strings.Builder
	b.Grow(len(decomposed))
	lastSpace := true
	for _, r := range decomposed {
		if unicode.Is(unicode.Mn, r) {
			continue
		}
		lower := unicode.ToLower(r)
		if unicode.IsLetter(lower) || unicode.IsDigit(lower) {
			b.WriteRune(lower)
			lastSpace = false
		} else if !lastSpace {
			b.WriteByte(' ')
			lastSpace = true
		}
	}
	return strings.TrimSpace(b.String())
}

// NormalizeTeamNameStripped removes common leading/trailing club suffixes (fc, cf, sc, afc, ac)
// as a secondary exact-match key when the full normalized name has no match.
func NormalizeTeamNameStripped(name string) string {
	base := NormalizeTeamName(name)
	if base == "" {
		return ""
	}
	tokens := strings.Fields(base)
	affixes := map[string]struct{}{
		"fc": {}, "cf": {}, "sc": {}, "afc": {}, "ac": {},
	}
	for len(tokens) > 1 {
		if _, ok := affixes[tokens[0]]; ok {
			tokens = tokens[1:]
			continue
		}
		break
	}
	for len(tokens) > 1 {
		if _, ok := affixes[tokens[len(tokens)-1]]; ok {
			tokens = tokens[:len(tokens)-1]
			continue
		}
		break
	}
	return strings.Join(tokens, " ")
}
