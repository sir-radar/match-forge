package app

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"time"
)

// SyncRunHistory is one backend page of the shared sync-run audit log, newest first.
// Data Sync and Live Sync read the same history with different filters.
type SyncRunHistory struct {
	Items      []SyncRunHistoryItem `json:"items"`
	PageSize   int                  `json:"page_size"`
	Total      int                  `json:"total"`
	NextCursor *string              `json:"next_cursor"`
	Checkpoint string               `json:"checkpoint,omitempty"`
	ObservedAt time.Time            `json:"observed_at"`
}

// SyncRunHistoryItem adds whether the backend would accept a retry of the run.
// The browser never infers it; a busy lane still rejects the retry with 409.
type SyncRunHistoryItem struct {
	SyncRun
	Retryable bool `json:"retryable"`
}

type SyncRunHistoryFilters struct {
	PageSize int
	After    *syncRunCursor
	Types    []SyncType
	Status   string
	Since    time.Duration
	Search   string
}

type syncRunCursor struct {
	RequestedAt time.Time
	RunID       string
}

type syncHistoryReader interface {
	History(context.Context, SyncRunHistoryFilters) (SyncRunHistory, error)
}

var (
	historyPageSizes = []int{10, 25, 50}
	historyWindows   = map[string]time.Duration{"1h": time.Hour, "24h": 24 * time.Hour, "7d": 7 * 24 * time.Hour, "30d": 30 * 24 * time.Hour}
	historyStatuses  = []string{"QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"}
	// Live Sync filters by provider; each provider owns one acquisition sync type.
	providerSyncTypes = map[string]SyncType{"fotmob": SyncFotMob, "pitchapi": SyncPitchAPI,
		"soccerway": SyncSoccerwayLive, "soccervital": SyncSoccerVitalLive, "btfscores": SyncBTFScoresLive, "api_football": SyncMVP}
	historySyncTypes = []SyncType{SyncMVP, SyncOpenFootball, SyncFootballDataUK, SyncHistoryBackfill, SyncForecastRefresh,
		SyncContextReports, SyncPublicReports, SyncExternalPredictions, SyncExternalSettlement, SyncExternalMatchRecovery, SyncHighProbabilitySettlement, SyncFotMob, SyncPitchAPI,
		SyncAllData, SyncStorageLifecycle, SyncResultRecovery, SyncRivalryMaintenance, SyncOfficialSources,
		SyncSoccerwayLive, SyncSoccerwayBackfill, SyncSoccerwayFixtures, SyncSoccerwayStandings, SyncStatisticsRecovery,
		SyncProviderIntegrity, SyncProviderCoverageAudit, SyncCoverageGapRepair,
		SyncRetryRecoverableMappings, SyncSoccerVital, SyncSoccerVitalLive, SyncBTFScores, SyncBTFScoresLive, SyncClubStrength, SyncOptaPowerRankings}
)

func parseSyncRunHistoryFilters(request *http.Request) (SyncRunHistoryFilters, error) {
	query := request.URL.Query()
	filters := SyncRunHistoryFilters{Status: query.Get("status"), Search: strings.TrimSpace(query.Get("q"))}
	if filters.Status != "" && !slices.Contains(historyStatuses, filters.Status) {
		return filters, errors.New("unsupported status")
	}
	if len(filters.Search) > 100 {
		return filters, errors.New("search must be at most 100 characters")
	}
	var err error
	if filters.PageSize, err = historyPageSize(query.Get("page_size")); err != nil {
		return filters, err
	}
	if filters.Since, err = historyWindow(query.Get("window")); err != nil {
		return filters, err
	}
	if filters.Types, err = historyTypes(query.Get("type"), query.Get("provider")); err != nil {
		return filters, err
	}
	if value := query.Get("cursor"); value != "" {
		cursor, cursorErr := decodeSyncRunCursor(value)
		if cursorErr != nil {
			return filters, cursorErr
		}
		filters.After = &cursor
	}
	return filters, nil
}

func historyPageSize(value string) (int, error) {
	if value == "" {
		return 25, nil
	}
	size, err := strconv.Atoi(value)
	if err != nil || !slices.Contains(historyPageSizes, size) {
		return 0, errors.New("page_size must be 10, 25 or 50")
	}
	return size, nil
}

func historyWindow(value string) (time.Duration, error) {
	if value == "" {
		return 0, nil
	}
	since, ok := historyWindows[value]
	if !ok {
		return 0, errors.New("window must be 1h, 24h, 7d or 30d")
	}
	return since, nil
}

func historyTypes(typeList, provider string) ([]SyncType, error) {
	types := []SyncType{}
	for _, value := range strings.Split(typeList, ",") {
		if value == "" {
			continue
		}
		if !slices.Contains(historySyncTypes, SyncType(value)) {
			return nil, fmt.Errorf("unsupported sync type %q", value)
		}
		types = append(types, SyncType(value))
	}
	if provider != "" {
		syncType, ok := providerSyncTypes[provider]
		if !ok {
			return nil, errors.New("provider must be fotmob, pitchapi or api_football")
		}
		types = append(types, syncType)
	}
	return types, nil
}

func encodeSyncRunCursor(cursor syncRunCursor) string {
	raw := cursor.RequestedAt.UTC().Format(time.RFC3339Nano) + "|" + cursor.RunID
	return base64.RawURLEncoding.EncodeToString([]byte(raw))
}

func decodeSyncRunCursor(value string) (syncRunCursor, error) {
	invalid := errors.New("invalid cursor")
	raw, err := base64.RawURLEncoding.DecodeString(value)
	if err != nil {
		return syncRunCursor{}, invalid
	}
	at, id, found := strings.Cut(string(raw), "|")
	requestedAt, err := time.Parse(time.RFC3339Nano, at)
	if !found || err != nil || !canonicalIDPattern.MatchString(id) {
		return syncRunCursor{}, invalid
	}
	return syncRunCursor{RequestedAt: requestedAt, RunID: id}, nil
}

// syncRunHistoryWhere builds the filter shared by the page and its total. Values are
// always bind parameters; manual backups belong to Backup & Recovery.
func syncRunHistoryWhere(filters SyncRunHistoryFilters) (string, []any) {
	clauses, args := []string{"sync_type <> 'MANUAL_BACKUP'"}, []any{}
	add := func(clause string, value any) {
		args = append(args, value)
		clauses = append(clauses, fmt.Sprintf(clause, len(args)))
	}
	if len(filters.Types) > 0 {
		names := make([]string, len(filters.Types))
		for index, syncType := range filters.Types {
			names[index] = string(syncType)
		}
		add("sync_type = ANY($%d::text[])", names)
	}
	if filters.Status != "" {
		add("status = $%d", filters.Status)
	}
	if filters.Since > 0 {
		add("requested_at >= clock_timestamp() - make_interval(secs => $%d)", filters.Since.Seconds())
	}
	if filters.Search != "" {
		add("strpos(lower(concat_ws(' ', sync_type, error_message, parameters::text)), lower($%d)) > 0", filters.Search)
	}
	return " WHERE " + strings.Join(clauses, " AND "), args
}

func (runner *CommandSyncRunner) History(ctx context.Context, filters SyncRunHistoryFilters) (SyncRunHistory, error) {
	where, args := syncRunHistoryWhere(filters)
	history := SyncRunHistory{Items: []SyncRunHistoryItem{}, PageSize: filters.PageSize, ObservedAt: time.Now().UTC()}
	if err := runner.pool.QueryRow(ctx, "SELECT count(*) FROM football.product_sync_runs"+where, args...).Scan(&history.Total); err != nil {
		return history, err
	}
	page := where
	if filters.After != nil {
		args = append(args, filters.After.RequestedAt, filters.After.RunID)
		page += fmt.Sprintf(" AND (requested_at, run_id) < ($%d, $%d::uuid)", len(args)-1, len(args))
	}
	args = append(args, filters.PageSize+1)
	rows, err := runner.pool.Query(ctx, syncRunSelect+page+fmt.Sprintf(" ORDER BY requested_at DESC, run_id DESC LIMIT $%d", len(args)), args...)
	if err != nil {
		return history, err
	}
	defer rows.Close()
	for rows.Next() {
		run, scanErr := scanSyncRun(rows)
		if scanErr != nil {
			return history, scanErr
		}
		history.Items = append(history.Items, SyncRunHistoryItem{SyncRun: run, Retryable: run.Status == "FAILED" || run.Status == "CANCELLED"})
	}
	if err = rows.Err(); err != nil {
		return history, err
	}
	if len(history.Items) > filters.PageSize {
		history.Items = history.Items[:filters.PageSize]
		last := history.Items[len(history.Items)-1]
		next := encodeSyncRunCursor(syncRunCursor{RequestedAt: last.RequestedAt, RunID: last.ID})
		history.NextCursor = &next
	}
	return history, nil
}

func (application *App) syncRunHistory(response http.ResponseWriter, request *http.Request) {
	response.Header().Set("Cache-Control", "private, no-store")
	filters, err := parseSyncRunHistoryFilters(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	reader, ok := application.syncRunner.(syncHistoryReader)
	if !ok {
		application.writeSyncError(response, errProductUnavailable)
		return
	}
	checkpoint := application.eventCheckpoint(request.Context(), adminSyncScope)
	history, err := reader.History(request.Context(), filters)
	if err != nil {
		application.writeSyncError(response, err)
		return
	}
	history.Checkpoint = checkpoint
	application.writeJSON(response, http.StatusOK, history)
}

// SyncOperationCounts counts every non-backup run requested in the window by
// status. Data Sync shows these instead of counting its loaded page of runs.
type SyncOperationCounts struct {
	WindowHours int       `json:"window_hours"`
	Since       time.Time `json:"since"`
	Queued      int       `json:"queued"`
	Running     int       `json:"running"`
	Succeeded   int       `json:"succeeded"`
	Failed      int       `json:"failed"`
	Cancelled   int       `json:"cancelled"`
}

type syncOperationCounter interface {
	RecentOperations(context.Context) (SyncOperationCounts, error)
}

const recentOperationsWindow = 24 * time.Hour

func (runner *CommandSyncRunner) RecentOperations(ctx context.Context) (SyncOperationCounts, error) {
	counts := SyncOperationCounts{WindowHours: int(recentOperationsWindow.Hours())}
	err := runner.pool.QueryRow(ctx, `WITH window_start AS (
		    SELECT clock_timestamp() - make_interval(secs => $1) AS since)
		SELECT since,
		    count(*) FILTER (WHERE status = 'QUEUED'), count(*) FILTER (WHERE status = 'RUNNING'),
		    count(*) FILTER (WHERE status = 'SUCCEEDED'), count(*) FILTER (WHERE status = 'FAILED'),
		    count(*) FILTER (WHERE status = 'CANCELLED')
		FROM window_start LEFT JOIN football.product_sync_runs
		  ON sync_type <> 'MANUAL_BACKUP' AND requested_at >= since
		GROUP BY since`, recentOperationsWindow.Seconds()).Scan(&counts.Since, &counts.Queued,
		&counts.Running, &counts.Succeeded, &counts.Failed, &counts.Cancelled)
	return counts, err
}
