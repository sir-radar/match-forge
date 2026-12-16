package app

import (
	"context"
	"fmt"
	"regexp"
	"strings"
	"time"
)

const (
	standingScopeLeague      = "LEAGUE"
	standingScopeLeaguePhase = "LEAGUE_PHASE"
	standingScopeGroup       = "GROUP"
)

var (
	standingSeparatorRe = regexp.MustCompile(`[\s_\-\x{2010}-\x{2014}:]+`)
	standingGroupRe     = regexp.MustCompile(`\b(?:group|grupo|groupe|gruppe|girone|grp) ([a-z0-9]+)\b`)
	standingKnockoutRe  = regexp.MustCompile(
		`\b(?:knockout|playoffs?|play offs?|round of (?:128|64|32|16)|last (?:32|16)|quarter ?finals?|1/4 finals?|semi ?finals?|1/2 finals?|third place|3rd place|preliminary|qualifying|qualification|replays?|finals?)\b`,
	)
	standingLeaguePhaseRe = regexp.MustCompile(`\b(?:league phase|league stage)\b`)
	standingGroupStageRe  = regexp.MustCompile(`\b(?:group stage|group phase|fase de grupos|phase de groupes)\b`)
	standingFourDigitYear = regexp.MustCompile(`^\d{4}$`)
)

func normalizeStandingLabel(value string) string {
	return strings.TrimSpace(standingSeparatorRe.ReplaceAllString(strings.ToLower(value), " "))
}

// classifyFixtureStandingScope determines whether a fixture's competition and
// stage/round support a standings table, and which scope/group applies.
func classifyFixtureStandingScope(
	comp Competition,
	round *string,
) (eligible bool, scope string, groupKey string, groupDisplay string) {
	roundNorm := ""
	if round != nil {
		roundNorm = normalizeStandingLabel(*round)
	}
	if roundNorm != "" && standingKnockoutRe.MatchString(roundNorm) {
		return false, "", "", ""
	}

	compNorm := normalizeStandingLabel(comp.Name)
	if (roundNorm != "" && standingLeaguePhaseRe.MatchString(roundNorm)) ||
		standingLeaguePhaseRe.MatchString(compNorm) {
		return true, standingScopeLeaguePhase, "", ""
	}

	if roundNorm != "" {
		if standingGroupStageRe.MatchString(roundNorm) {
			return true, standingScopeGroup, "", ""
		}
		if matches := standingGroupRe.FindStringSubmatch(roundNorm); len(matches) == 2 {
			id := matches[1]
			if id != "stage" && id != "phase" {
				return true, standingScopeGroup, "group " + id, "Group " + strings.ToUpper(id)
			}
		}
	}

	if strings.EqualFold(comp.Type, "LEAGUE") {
		return true, standingScopeLeague, "", ""
	}

	return false, "", "", ""
}

func seasonMatches(competitionSeason, standingSeason string) bool {
	comp := strings.TrimSpace(strings.ToLower(competitionSeason))
	stand := strings.TrimSpace(strings.ToLower(standingSeason))
	if comp == "" || stand == "" {
		return true
	}
	if comp == stand {
		return true
	}
	if standingFourDigitYear.MatchString(stand) &&
		(strings.HasPrefix(comp, stand+"/") || strings.HasPrefix(comp, stand+"-")) {
		return true
	}
	if standingFourDigitYear.MatchString(comp) &&
		(strings.HasPrefix(stand, comp+"/") || strings.HasPrefix(stand, comp+"-")) {
		return true
	}
	return false
}

func standingEligibleForFixture(fixture Fixture, updatedAt time.Time) bool {
	switch fixture.Status {
	case "FINISHED", "AWARDED", "CANCELLED", "ABANDONED":
		// Historical fixtures only display a snapshot recorded strictly before kickoff.
		return updatedAt.Before(fixture.KickoffAt)
	default:
		return true
	}
}

func ordinalPosition(n int) string {
	if n <= 0 {
		return ""
	}
	mod100 := n % 100
	if mod100 >= 11 && mod100 <= 13 {
		return fmt.Sprintf("%dth", n)
	}
	switch n % 10 {
	case 1:
		return fmt.Sprintf("%dst", n)
	case 2:
		return fmt.Sprintf("%dnd", n)
	case 3:
		return fmt.Sprintf("%drd", n)
	default:
		return fmt.Sprintf("%dth", n)
	}
}

func standingLabel(position int, scope, groupDisplay string) string {
	ord := ordinalPosition(position)
	switch scope {
	case standingScopeLeaguePhase:
		return fmt.Sprintf("%s in league phase standings", ord)
	case standingScopeGroup:
		if groupDisplay != "" {
			return fmt.Sprintf("%s in %s standings", ord, groupDisplay)
		}
		return fmt.Sprintf("%s in group standings", ord)
	default:
		return fmt.Sprintf("%s in league standings", ord)
	}
}

type standingEntry struct {
	position  int
	stage     string
	groupKey  string
	season    string
	updatedAt time.Time
}

type standingTableIndex struct {
	// competitionID -> groupKey -> teamID -> entry (or nil if ambiguous)
	entries   map[string]map[string]map[string]*standingEntry
	ambiguous map[string]map[string]map[string]bool
}

func newStandingTableIndex() *standingTableIndex {
	return &standingTableIndex{
		entries:   make(map[string]map[string]map[string]*standingEntry),
		ambiguous: make(map[string]map[string]map[string]bool),
	}
}

func (idx *standingTableIndex) add(compID, teamID string, entry standingEntry) {
	if _, ok := idx.entries[compID]; !ok {
		idx.entries[compID] = make(map[string]map[string]*standingEntry)
		idx.ambiguous[compID] = make(map[string]map[string]bool)
	}
	if _, ok := idx.entries[compID][entry.groupKey]; !ok {
		idx.entries[compID][entry.groupKey] = make(map[string]*standingEntry)
		idx.ambiguous[compID][entry.groupKey] = make(map[string]bool)
	}
	if idx.ambiguous[compID][entry.groupKey][teamID] {
		return
	}
	if existing, exists := idx.entries[compID][entry.groupKey][teamID]; exists {
		if existing.position != entry.position {
			idx.ambiguous[compID][entry.groupKey][teamID] = true
			delete(idx.entries[compID][entry.groupKey], teamID)
		}
		return
	}
	copyEntry := entry
	idx.entries[compID][entry.groupKey][teamID] = &copyEntry
}

func (idx *standingTableIndex) lookup(
	compID, groupKey, teamID, compSeason string,
	fixture Fixture,
) *standingEntry {
	table := idx.entries[compID][groupKey]
	if len(table) < 2 {
		return nil
	}
	entry := table[teamID]
	if entry == nil {
		return nil
	}
	if !seasonMatches(compSeason, entry.season) || !standingEligibleForFixture(fixture, entry.updatedAt) {
		return nil
	}
	return entry
}

func (idx *standingTableIndex) resolveSharedGroup(
	compID, homeID, awayID, compSeason string,
	fixture Fixture,
) (groupKey string, homeEntry *standingEntry, awayEntry *standingEntry) {
	groups := idx.entries[compID]
	matchedKey := ""
	var matchedHome, matchedAway *standingEntry
	for key, table := range groups {
		if key == "" || len(table) < 2 {
			continue
		}
		home := idx.lookup(compID, key, homeID, compSeason, fixture)
		away := idx.lookup(compID, key, awayID, compSeason, fixture)
		if home == nil || away == nil {
			continue
		}
		if matchedKey != "" {
			return "", nil, nil
		}
		matchedKey = key
		matchedHome = home
		matchedAway = away
	}
	return matchedKey, matchedHome, matchedAway
}

func formatGroupDisplay(groupKey string) string {
	if matches := standingGroupRe.FindStringSubmatch(groupKey); len(matches) == 2 {
		return "Group " + strings.ToUpper(matches[1])
	}
	return groupKey
}

func (store *PostgresProductStore) attachFixtureStandings(
	ctx context.Context,
	querier productQuerier,
	groups []FixtureGroup,
) error {
	compIDs := make([]string, 0)
	seen := make(map[string]struct{})
	for _, group := range groups {
		for _, fixture := range group.Fixtures {
			eligible, _, _, _ := classifyFixtureStandingScope(group.Competition, fixture.Round)
			if !eligible {
				continue
			}
			if _, ok := seen[group.Competition.ID]; !ok {
				seen[group.Competition.ID] = struct{}{}
				compIDs = append(compIDs, group.Competition.ID)
			}
			break
		}
	}
	if len(compIDs) == 0 {
		return nil
	}

	rows, err := querier.Query(ctx, `
		SELECT s.competition_id::text,
		       football.product_team_merge_at(s.team_id, statement_timestamp())::text,
		       s.position, s.stage, s.group_name, s.season_label, s.updated_at
		FROM football.product_standings s
		WHERE s.competition_id = ANY($1::uuid[])
		  AND s.source_provider_code <> $2
		  AND s.position > 0
	`, compIDs, calculatedStandingsProvider)
	if err != nil {
		return err
	}
	defer rows.Close()

	index := newStandingTableIndex()
	for rows.Next() {
		var compID, teamID, stage, groupName, seasonLabel string
		var position int
		var updatedAt time.Time
		if err := rows.Scan(&compID, &teamID, &position, &stage, &groupName, &seasonLabel, &updatedAt); err != nil {
			return err
		}
		index.add(compID, teamID, standingEntry{
			position:  position,
			stage:     stage,
			groupKey:  normalizeStandingLabel(groupName),
			season:    seasonLabel,
			updatedAt: updatedAt,
		})
	}
	if err := rows.Err(); err != nil {
		return err
	}

	for gi := range groups {
		comp := groups[gi].Competition
		for fi := range groups[gi].Fixtures {
			fix := &groups[gi].Fixtures[fi]
			eligible, scope, groupKey, groupDisplay := classifyFixtureStandingScope(comp, fix.Round)
			if !eligible {
				continue
			}
			var homeEntry, awayEntry *standingEntry
			if scope == standingScopeGroup && groupKey == "" {
				var sharedKey string
				sharedKey, homeEntry, awayEntry = index.resolveSharedGroup(
					comp.ID, fix.Home.ID, fix.Away.ID, comp.Season, *fix,
				)
				if sharedKey != "" {
					groupDisplay = formatGroupDisplay(sharedKey)
				}
			} else {
				homeEntry = index.lookup(comp.ID, groupKey, fix.Home.ID, comp.Season, *fix)
				awayEntry = index.lookup(comp.ID, groupKey, fix.Away.ID, comp.Season, *fix)
			}
			if homeEntry != nil {
				fix.Home.Standing = &TeamStanding{
					Position: homeEntry.position,
					Label:    standingLabel(homeEntry.position, scope, groupDisplay),
					Scope:    scope,
					Group:    groupDisplay,
				}
			}
			if awayEntry != nil {
				fix.Away.Standing = &TeamStanding{
					Position: awayEntry.position,
					Label:    standingLabel(awayEntry.position, scope, groupDisplay),
					Scope:    scope,
					Group:    groupDisplay,
				}
			}
		}
	}
	return nil
}
