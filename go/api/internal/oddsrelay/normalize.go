package oddsrelay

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

// NormalizeMarketSelection maps an OddsRelay SportyBet NG market/outcome into MatchForge's
// canonical (market_id, selection_key) pair. Returns ok=false for unsupported markets,
// non-goal units, missing lines, or unrecognized selections.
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
		switch name {
		case "draw":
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
		// (HOME_<home_hcap>, AWAY_<home_hcap>), whereas OddsRelay's away outcome.Point
		// is expressed from the away team's perspective (-home_handicap).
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
	}

	return "", "", false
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
