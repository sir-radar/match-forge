package app

import (
	"context"
	"fmt"
	"regexp"
	"strings"
	"time"
)

const (
	standingScopeLeague        = "LEAGUE"
	standingScopeLeaguePhase   = "LEAGUE_PHASE"
	standingScopeGroup         = "GROUP"
	standingSourceKindObserved = "PROVIDER_OBSERVED"
	standingMaxSnapshotAge     = 14 * 24 * time.Hour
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

func extractStandingGroup(norm string) (groupKey, groupDisplay string) {
	if norm == "" {
		return "", ""
	}
	if matches := standingGroupRe.FindStringSubmatch(norm); len(matches) == 2 {
		id := matches[1]
		if id != "stage" && id != "phase" {
			return "group " + id, "Group " + strings.ToUpper(id)
		}
	}
	return "", ""
}

// classifyFixtureStandingScope determines whether a fixture's competition and
// stage/round support a standings table, and which scope/group applies.
func classifyFixtureStandingScope(
	comp Competition,
	round *string,
) (eligible bool, scope string, groupKey string, groupDisplay string) {
	eligible, scope, groupKey, groupDisplay, _ = classifyFixtureStandingScopeWithFallback(comp, round)
	return eligible, scope, groupKey, groupDisplay
}

func classifyFixtureStandingScopeWithFallback(
	comp Competition,
	round *string,
) (eligible bool, scope string, groupKey string, groupDisplay string, allowUngroupedFallback bool) {
	roundNorm := ""
	if round != nil {
		roundNorm = normalizeStandingLabel(*round)
	}
	if roundNorm != "" && standingKnockoutRe.MatchString(roundNorm) {
		return false, "", "", "", false
	}

	compNorm := normalizeStandingLabel(comp.Name)
	if (roundNorm != "" && standingLeaguePhaseRe.MatchString(roundNorm)) ||
		standingLeaguePhaseRe.MatchString(compNorm) {
		return true, standingScopeLeaguePhase, "", "", false
	}

	if roundNorm != "" {
		if standingGroupStageRe.MatchString(roundNorm) {
			return true, standingScopeGroup, "", "", false
		}
		if rKey, rDisplay := extractStandingGroup(roundNorm); rKey != "" {
			cKey, _ := extractStandingGroup(compNorm)
			return true, standingScopeGroup, rKey, rDisplay, cKey != "" && cKey == rKey
		}
	}

	if strings.EqualFold(comp.Type, "LEAGUE") || strings.EqualFold(comp.Type, "UNKNOWN") {
		return true, standingScopeLeague, "", "", false
	}

	return false, "", "", "", false
}

func seasonMatchesStrict(competitionSeason, standingSeason string) bool {
	comp := strings.TrimSpace(strings.ToLower(competitionSeason))
	stand := strings.TrimSpace(strings.ToLower(standingSeason))
	if comp == "" || stand == "" {
		return false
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

func seasonMatches(competitionSeason, standingSeason string) bool {
	comp := strings.TrimSpace(strings.ToLower(competitionSeason))
	stand := strings.TrimSpace(strings.ToLower(standingSeason))
	if stand == "" {
		return true
	}
	if comp == "" {
		return false
	}
	return seasonMatchesStrict(comp, stand)
}

func stageMatchesScope(scope, snapshotStage, groupKey string) bool {
	normStage := strings.ToUpper(strings.TrimSpace(snapshotStage))
	switch scope {
	case standingScopeLeague:
		if groupKey == "" {
			return normStage != standingScopeGroup &&
				normStage != standingScopeLeaguePhase &&
				!standingKnockoutRe.MatchString(strings.ToLower(normStage))
		}
		return normStage == standingScopeGroup || normStage == standingScopeLeague || normStage == ""
	case standingScopeLeaguePhase:
		return normStage == standingScopeLeaguePhase
	case standingScopeGroup:
		return normStage == standingScopeGroup || groupKey != ""
	default:
		return false
	}
}

func standingReferenceTime(fixture Fixture, now time.Time) time.Time {
	if (fixture.Status == "SCHEDULED" || fixture.Status == "POSTPONED") && fixture.KickoffAt.After(now) {
		return now
	}
	return fixture.KickoffAt
}

func standingSnapshotEligible(fixture Fixture, capturedAt, now time.Time) bool {
	if !capturedAt.Before(fixture.KickoffAt) {
		return false
	}
	refTime := standingReferenceTime(fixture, now)
	if capturedAt.After(refTime) {
		return false
	}
	return refTime.Sub(capturedAt) <= standingMaxSnapshotAge
}

func standingAtKickoffStatus(status string) bool {
	return status != "SCHEDULED" && status != "POSTPONED"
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

func standingLabel(position int, scope, groupDisplay string, atKickoff bool) string {
	ord := ordinalPosition(position)
	var base string
	switch scope {
	case standingScopeLeaguePhase:
		base = fmt.Sprintf("%s in league phase standings", ord)
	case standingScopeGroup:
		if groupDisplay != "" {
			base = fmt.Sprintf("%s in %s standings", ord, groupDisplay)
		} else {
			base = fmt.Sprintf("%s in group standings", ord)
		}
	default:
		base = fmt.Sprintf("%s in league standings", ord)
	}
	if atKickoff {
		return base + " at kickoff"
	}
	return base
}

type standingSnapshot struct {
	snapshotID string
	compID     string
	season     string
	stage      string
	groupKey   string
	capturedAt time.Time
	positions  map[string]int
	ambiguous  map[string]bool
}

func newStandingSnapshot(
	snapshotID, compID, season, stage, groupKey string,
	capturedAt time.Time,
) *standingSnapshot {
	return &standingSnapshot{
		snapshotID: snapshotID,
		compID:     compID,
		season:     season,
		stage:      stage,
		groupKey:   groupKey,
		capturedAt: capturedAt,
		positions:  make(map[string]int),
		ambiguous:  make(map[string]bool),
	}
}

func (s *standingSnapshot) addEntry(teamID string, position int) {
	if s.ambiguous[teamID] {
		return
	}
	if existing, ok := s.positions[teamID]; ok {
		if existing != position {
			s.ambiguous[teamID] = true
			delete(s.positions, teamID)
		}
		return
	}
	s.positions[teamID] = position
}

func (s *standingSnapshot) positionFor(teamID string) (int, bool) {
	if s.ambiguous[teamID] {
		return 0, false
	}
	pos, ok := s.positions[teamID]
	return pos, ok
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
	compID, scope, groupKey, teamID, compSeason string,
	fixture Fixture,
	now time.Time,
) *standingEntry {
	table := idx.entries[compID][groupKey]
	if len(table) < 2 {
		return nil
	}
	entry := table[teamID]
	if entry == nil {
		return nil
	}
	if !stageMatchesScope(scope, entry.stage, entry.groupKey) ||
		!seasonMatches(compSeason, entry.season) ||
		!standingSnapshotEligible(fixture, entry.updatedAt, now) {
		return nil
	}
	return entry
}

func (idx *standingTableIndex) resolveSharedGroup(
	compID, scope, homeID, awayID, compSeason string,
	fixture Fixture,
	now time.Time,
) (groupKey string, homeEntry *standingEntry, awayEntry *standingEntry) {
	groups := idx.entries[compID]
	matchedKey := ""
	var matchedHome, matchedAway *standingEntry
	for key, table := range groups {
		if key == "" || len(table) < 2 {
			continue
		}
		home := idx.lookup(compID, scope, key, homeID, compSeason, fixture, now)
		away := idx.lookup(compID, scope, key, awayID, compSeason, fixture, now)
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

func resolveTeamPositionFromSnapshots(snapshots []*standingSnapshot, teamID string) int {
	resolved := 0
	for _, snap := range snapshots {
		pos, ok := snap.positionFor(teamID)
		if !ok {
			return 0
		}
		if resolved == 0 {
			resolved = pos
		} else if resolved != pos {
			return 0
		}
	}
	return resolved
}

func latestEligibleSnapshots(
	snapshots []*standingSnapshot,
	scope, groupKey, compSeason string,
	fixture Fixture,
	now time.Time,
) []*standingSnapshot {
	var latest []*standingSnapshot
	var latestTime time.Time
	for _, snap := range snapshots {
		if snap.groupKey != groupKey ||
			!stageMatchesScope(scope, snap.stage, snap.groupKey) ||
			!seasonMatchesStrict(compSeason, snap.season) ||
			!standingSnapshotEligible(fixture, snap.capturedAt, now) {
			continue
		}
		if len(latest) == 0 || snap.capturedAt.After(latestTime) {
			latest = []*standingSnapshot{snap}
			latestTime = snap.capturedAt
		} else if snap.capturedAt.Equal(latestTime) {
			latest = append(latest, snap)
		}
	}
	return latest
}

func hasEligibleSnapshot(
	snapshots []*standingSnapshot,
	scope, groupKey, compSeason string,
	fixture Fixture,
	now time.Time,
) bool {
	if len(latestEligibleSnapshots(snapshots, scope, groupKey, compSeason, fixture, now)) > 0 {
		return true
	}
	if groupKey == "" {
		for _, snap := range snapshots {
			if snap.groupKey != "" &&
				stageMatchesScope(scope, snap.stage, snap.groupKey) &&
				seasonMatchesStrict(compSeason, snap.season) &&
				standingSnapshotEligible(fixture, snap.capturedAt, now) {
				return true
			}
		}
	}
	return false
}

func resolveUniqueGroupSnapshot(
	snapshots []*standingSnapshot,
	scope, compSeason string,
	fixture Fixture,
	now time.Time,
) (matchedKey string, homePos, awayPos int, capturedAt, maxConflictTime time.Time, conflict bool) {
	groupKeys := make(map[string]struct{})
	for _, snap := range snapshots {
		if snap.groupKey != "" {
			groupKeys[snap.groupKey] = struct{}{}
		}
	}
	for candidateKey := range groupKeys {
		candLatest := latestEligibleSnapshots(snapshots, scope, candidateKey, compSeason, fixture, now)
		if len(candLatest) == 0 {
			continue
		}
		h := resolveTeamPositionFromSnapshots(candLatest, fixture.Home.ID)
		a := resolveTeamPositionFromSnapshots(candLatest, fixture.Away.ID)
		if h == 0 || a == 0 {
			continue
		}
		candTime := candLatest[0].capturedAt
		if maxConflictTime.IsZero() || candTime.After(maxConflictTime) {
			maxConflictTime = candTime
		}
		if matchedKey != "" {
			conflict = true
			continue
		}
		matchedKey = candidateKey
		homePos = h
		awayPos = a
		capturedAt = candTime
	}
	if conflict {
		return "", 0, 0, time.Time{}, maxConflictTime, true
	}
	return matchedKey, homePos, awayPos, capturedAt, maxConflictTime, false
}

func resolveFromSnapshots(
	snapshots []*standingSnapshot,
	scope, groupKey, compSeason string,
	fixture Fixture,
	now time.Time,
) (resolvedGroupKey string, homePos int, awayPos int) {
	latest := latestEligibleSnapshots(snapshots, scope, groupKey, compSeason, fixture, now)
	if groupKey != "" {
		if len(latest) > 0 {
			return groupKey,
				resolveTeamPositionFromSnapshots(latest, fixture.Home.ID),
				resolveTeamPositionFromSnapshots(latest, fixture.Away.ID)
		}
		return groupKey, 0, 0
	}

	var ungroupedHome, ungroupedAway int
	var ungroupedTime time.Time
	if len(latest) > 0 {
		ungroupedHome = resolveTeamPositionFromSnapshots(latest, fixture.Home.ID)
		ungroupedAway = resolveTeamPositionFromSnapshots(latest, fixture.Away.ID)
		ungroupedTime = latest[0].capturedAt
	}

	matchedKey, matchedHome, matchedAway, matchedTime, maxConflictTime, conflict :=
		resolveUniqueGroupSnapshot(snapshots, scope, compSeason, fixture, now)
	if conflict {
		if len(latest) > 0 && ungroupedHome > 0 && ungroupedAway > 0 && ungroupedTime.After(maxConflictTime) {
			return "", ungroupedHome, ungroupedAway
		}
		return "", 0, 0
	}
	if matchedKey != "" &&
		(len(latest) == 0 || ungroupedHome == 0 || ungroupedAway == 0 || matchedTime.After(ungroupedTime)) {
		return matchedKey, matchedHome, matchedAway
	}
	if len(latest) > 0 {
		return "", ungroupedHome, ungroupedAway
	}
	return "", 0, 0
}

func (store *PostgresProductStore) attachFixtureStandings(
	ctx context.Context,
	querier productQuerier,
	groups []FixtureGroup,
) error {
	now := time.Now().UTC()
	compIDs := make([]string, 0)
	seen := make(map[string]struct{})
	var minWindowStart, maxKickoff time.Time
	hasWindow := false

	for _, group := range groups {
		compEligible := false
		for _, fixture := range group.Fixtures {
			eligible, _, _, _ := classifyFixtureStandingScope(group.Competition, fixture.Round)
			if !eligible {
				continue
			}
			compEligible = true
			windowStart := standingReferenceTime(fixture, now).Add(-standingMaxSnapshotAge)
			if !hasWindow || windowStart.Before(minWindowStart) {
				minWindowStart = windowStart
			}
			if !hasWindow || fixture.KickoffAt.After(maxKickoff) {
				maxKickoff = fixture.KickoffAt
			}
			hasWindow = true
		}
		if compEligible {
			if _, ok := seen[group.Competition.ID]; !ok {
				seen[group.Competition.ID] = struct{}{}
				compIDs = append(compIDs, group.Competition.ID)
			}
		}
	}
	if len(compIDs) == 0 || !hasWindow {
		return nil
	}

	snapshotsByComp, err := loadObservedStandingsSnapshots(
		ctx, querier, compIDs, minWindowStart, maxKickoff,
	)
	if err != nil {
		return err
	}

	legacyIndex, err := loadLegacyStandingsFallback(ctx, querier, compIDs)
	if err != nil {
		return err
	}

	for gi := range groups {
		comp := groups[gi].Competition
		compSnapshots := snapshotsByComp[comp.ID]
		for fi := range groups[gi].Fixtures {
			fix := &groups[gi].Fixtures[fi]
			eligible, scope, groupKey, groupDisplay, allowUngroupedFallback := classifyFixtureStandingScopeWithFallback(comp, fix.Round)
			if !eligible {
				continue
			}

			var homePos, awayPos int
			usedSnapshots := false
			if len(compSnapshots) > 0 {
				if hasEligibleSnapshot(compSnapshots, scope, groupKey, comp.Season, *fix, now) {
					usedSnapshots = true
					var resolvedKey string
					resolvedKey, homePos, awayPos = resolveFromSnapshots(
						compSnapshots, scope, groupKey, comp.Season, *fix, now,
					)
					if scope == standingScopeGroup && groupKey == "" && resolvedKey != "" {
						groupDisplay = formatGroupDisplay(resolvedKey)
					}
				} else if allowUngroupedFallback && hasEligibleSnapshot(compSnapshots, standingScopeLeague, "", comp.Season, *fix, now) {
					usedSnapshots = true
					_, homePos, awayPos = resolveFromSnapshots(
						compSnapshots, standingScopeLeague, "", comp.Season, *fix, now,
					)
				}
			}
			if !usedSnapshots {
				homeEntry := legacyIndex.lookup(comp.ID, scope, groupKey, fix.Home.ID, comp.Season, *fix, now)
				awayEntry := legacyIndex.lookup(comp.ID, scope, groupKey, fix.Away.ID, comp.Season, *fix, now)
				if homeEntry == nil && awayEntry == nil && allowUngroupedFallback {
					homeEntry = legacyIndex.lookup(comp.ID, standingScopeLeague, "", fix.Home.ID, comp.Season, *fix, now)
					awayEntry = legacyIndex.lookup(comp.ID, standingScopeLeague, "", fix.Away.ID, comp.Season, *fix, now)
				}
				if (homeEntry == nil || awayEntry == nil) && groupKey == "" {
					var sharedKey string
					var sharedHome, sharedAway *standingEntry
					sharedKey, sharedHome, sharedAway = legacyIndex.resolveSharedGroup(
						comp.ID, scope, fix.Home.ID, fix.Away.ID, comp.Season, *fix, now,
					)
					if sharedHome != nil && sharedAway != nil {
						homeEntry = sharedHome
						awayEntry = sharedAway
						if scope == standingScopeGroup && sharedKey != "" {
							groupDisplay = formatGroupDisplay(sharedKey)
						}
					}
				}
				if homeEntry != nil {
					homePos = homeEntry.position
				}
				if awayEntry != nil {
					awayPos = awayEntry.position
				}
			}

			atKickoff := standingAtKickoffStatus(fix.Status)
			if homePos > 0 {
				fix.Home.Standing = &TeamStanding{
					Position: homePos,
					Label:    standingLabel(homePos, scope, groupDisplay, atKickoff),
					Scope:    scope,
					Group:    groupDisplay,
				}
			}
			if awayPos > 0 {
				fix.Away.Standing = &TeamStanding{
					Position: awayPos,
					Label:    standingLabel(awayPos, scope, groupDisplay, atKickoff),
					Scope:    scope,
					Group:    groupDisplay,
				}
			}
		}
	}
	return nil
}

func loadObservedStandingsSnapshots(
	ctx context.Context,
	querier productQuerier,
	compIDs []string,
	minWindowStart, maxKickoff time.Time,
) (map[string][]*standingSnapshot, error) {
	rows, err := querier.Query(ctx, `
		WITH current_merges AS (
			SELECT absorbed_team_id, survivor_team_id
			FROM (
				SELECT DISTINCT ON (absorbed_team_id) absorbed_team_id, survivor_team_id, disposition
				FROM football.product_team_merge_decisions
				WHERE decided_at <= statement_timestamp()
				ORDER BY absorbed_team_id, decided_at DESC, decision_id DESC
			) latest
			WHERE disposition = 'MERGED'
		)
		SELECT s.snapshot_id::text,
		       s.competition_id::text,
		       s.season_label,
		       s.stage,
		       s.group_name,
		       s.captured_at,
		       COALESCE(cm.survivor_team_id, e.team_id)::text,
		       e.position
		FROM football.product_standings_snapshots s
		JOIN football.product_standings_snapshot_entries e
		  ON e.snapshot_id = s.snapshot_id
		LEFT JOIN current_merges cm
		  ON cm.absorbed_team_id = e.team_id
		WHERE s.competition_id = ANY($1::uuid[])
		  AND s.source_kind = $2
		  AND s.validation_status = 'COMPLETE'
		  AND s.source_provider_code <> $3
		  AND s.team_count >= 2
		  AND s.captured_at >= $4
		  AND s.captured_at < $5
		  AND e.position > 0
	`, compIDs, standingSourceKindObserved, calculatedStandingsProvider, minWindowStart, maxKickoff)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	bySnapshotID := make(map[string]*standingSnapshot)
	byComp := make(map[string][]*standingSnapshot)
	for rows.Next() {
		var snapshotID, compID, seasonLabel, stage, groupName, teamID string
		var capturedAt time.Time
		var position int
		if err := rows.Scan(
			&snapshotID, &compID, &seasonLabel, &stage, &groupName, &capturedAt, &teamID, &position,
		); err != nil {
			return nil, err
		}
		snap, exists := bySnapshotID[snapshotID]
		if !exists {
			snap = newStandingSnapshot(
				snapshotID, compID, seasonLabel, stage, normalizeStandingLabel(groupName), capturedAt,
			)
			bySnapshotID[snapshotID] = snap
			byComp[compID] = append(byComp[compID], snap)
		}
		snap.addEntry(teamID, position)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return byComp, nil
}

func loadLegacyStandingsFallback(
	ctx context.Context,
	querier productQuerier,
	compIDs []string,
) (*standingTableIndex, error) {
	rows, err := querier.Query(ctx, `
		WITH current_merges AS (
			SELECT absorbed_team_id, survivor_team_id
			FROM (
				SELECT DISTINCT ON (absorbed_team_id) absorbed_team_id, survivor_team_id, disposition
				FROM football.product_team_merge_decisions
				WHERE decided_at <= statement_timestamp()
				ORDER BY absorbed_team_id, decided_at DESC, decision_id DESC
			) latest
			WHERE disposition = 'MERGED'
		)
		SELECT s.competition_id::text,
		       COALESCE(cm.survivor_team_id, s.team_id)::text,
		       s.position, s.stage, s.group_name, s.season_label, s.updated_at
		FROM football.product_standings s
		LEFT JOIN current_merges cm
		  ON cm.absorbed_team_id = s.team_id
		WHERE s.competition_id = ANY($1::uuid[])
		  AND s.source_provider_code <> $2
		  AND s.position > 0
	`, compIDs, calculatedStandingsProvider)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	index := newStandingTableIndex()
	for rows.Next() {
		var compID, teamID, stage, groupName, seasonLabel string
		var position int
		var updatedAt time.Time
		if err := rows.Scan(&compID, &teamID, &position, &stage, &groupName, &seasonLabel, &updatedAt); err != nil {
			return nil, err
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
		return nil, err
	}
	return index, nil
}
