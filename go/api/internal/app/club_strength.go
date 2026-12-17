package app

import (
	"context"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

type ClubStrengthEntry struct {
	ProviderCode           string   `json:"provider_code"`
	Gender                 string   `json:"gender,omitempty"`
	ObservedDate           string   `json:"observed_date"`
	SourcePublishedDate    *string  `json:"source_published_date,omitempty"`
	SourceUpdatedAt        *string  `json:"source_updated_at,omitempty"`
	ProviderClubKey        string   `json:"provider_club_key"`
	ClubName               string   `json:"club_name"`
	ClubAbbreviation       *string  `json:"club_abbreviation,omitempty"`
	LeagueName             string   `json:"league_name"`
	CountryName            string   `json:"country_name"`
	CountryCode            *string  `json:"country_code,omitempty"`
	Confederation          *string  `json:"confederation,omitempty"`
	CanonicalTeamID        *string  `json:"canonical_team_id,omitempty"`
	CanonicalCompetitionID *string  `json:"canonical_competition_id,omitempty"`
	MappingStatus          string   `json:"mapping_status,omitempty"`
	OverallRating          float64  `json:"overall_rating"`
	AttackRating           *float64 `json:"attack_rating,omitempty"`
	DefenceRating          *float64 `json:"defence_rating,omitempty"`
	GlobalRank             int      `json:"global_rank"`
	AttackRank             *int     `json:"attack_rank,omitempty"`
	DefenceRank            *int     `json:"defence_rank,omitempty"`
	LeagueRank             *int     `json:"league_rank,omitempty"`
	LeagueSize             *int     `json:"league_size,omitempty"`
	Rank7dDelta            *int     `json:"rank_7d_delta,omitempty"`
	Rating7dDelta          *float64 `json:"rating_7d_delta,omitempty"`
	Rating90dDelta         *float64 `json:"rating_90d_delta,omitempty"`
}

type ClubStrengthSyncSummary struct {
	Status                string  `json:"status"`
	DatasetScope          string  `json:"dataset_scope,omitempty"`
	Gender                *string `json:"gender,omitempty"`
	FreshnessStatus       string  `json:"freshness_status,omitempty"`
	ObservedDate          string  `json:"observed_date"`
	SourcePublishedDate   *string `json:"source_published_date,omitempty"`
	SourceUpdatedAt       *string `json:"source_updated_at,omitempty"`
	LastSuccessfulFetchAt *string `json:"last_successful_fetch_at,omitempty"`
	ExpectedClubCount     *int    `json:"expected_club_count,omitempty"`
	DiscoveredClubCount   int     `json:"discovered_club_count"`
	ImportedCount         int     `json:"imported_count"`
	UpdatedCount          int     `json:"updated_count"`
	UnchangedCount        int     `json:"unchanged_count"`
	ResolvedClubCount     int     `json:"resolved_club_count"`
	UnresolvedClubCount   int     `json:"unresolved_club_count"`
	QuarantinedCount      int     `json:"quarantined_count,omitempty"`
	MissingClubCount      int     `json:"missing_club_count"`
	ErrorMessage          *string `json:"error_message,omitempty"`
}

type ClubStrengthResponse struct {
	Provider string                   `json:"provider"`
	Date     string                   `json:"date"`
	Count    int                      `json:"count"`
	Sync     *ClubStrengthSyncSummary `json:"sync,omitempty"`
	Clubs    []ClubStrengthEntry      `json:"clubs"`
}

type LeagueStrengthEntry struct {
	ProviderCode           string   `json:"provider_code"`
	Gender                 string   `json:"gender"`
	ObservedDate           string   `json:"observed_date"`
	SourcePublishedDate    *string  `json:"source_published_date,omitempty"`
	SourceUpdatedAt        *string  `json:"source_updated_at,omitempty"`
	ProviderCompetitionKey string   `json:"provider_competition_key"`
	CompetitionName        string   `json:"competition_name"`
	CountryName            *string  `json:"country_name,omitempty"`
	Confederation          *string  `json:"confederation,omitempty"`
	CanonicalCompetitionID *string  `json:"canonical_competition_id,omitempty"`
	MappingStatus          string   `json:"mapping_status"`
	LeagueRank             *int     `json:"league_rank,omitempty"`
	AverageRating          float64  `json:"average_rating"`
	Top10AverageRating     *float64 `json:"top_10_average_rating,omitempty"`
	Top5AverageRating      *float64 `json:"top_5_average_rating,omitempty"`
	ClubCount              int      `json:"club_count"`
	RankDelta              *int     `json:"rank_delta,omitempty"`
	RatingSource           string   `json:"rating_source"`
	DerivationMethod       *string  `json:"derivation_method,omitempty"`
	CompletenessRatio      *float64 `json:"completeness_ratio,omitempty"`
}

type LeagueStrengthResponse struct {
	Provider string                `json:"provider"`
	Gender   string                `json:"gender,omitempty"`
	Date     string                `json:"date"`
	Count    int                   `json:"count"`
	Leagues  []LeagueStrengthEntry `json:"leagues"`
}

type clubStrengthFilter struct {
	Provider     string
	Gender       string
	Date         string
	League       string
	Country      string
	Search       string
	RatingSource string
	Limit        int
}

func parseClubStrengthFilter(r *http.Request) (clubStrengthFilter, error) {
	q := r.URL.Query()
	provider := strings.TrimSpace(q.Get("provider"))
	if provider == "" {
		provider = "statsultra"
	}
	gender := strings.ToUpper(strings.TrimSpace(q.Get("gender")))
	if gender != "" && gender != "MEN" && gender != "WOMEN" {
		return clubStrengthFilter{}, strconv.ErrSyntax
	}
	day := strings.TrimSpace(q.Get("date"))
	if day != "" {
		if _, err := time.Parse("2006-01-02", day); err != nil {
			return clubStrengthFilter{}, err
		}
	}
	limit := 100
	if raw := strings.TrimSpace(q.Get("limit")); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 1 || n > 1000 {
			return clubStrengthFilter{}, strconv.ErrRange
		}
		limit = n
	}
	return clubStrengthFilter{
		Provider:     provider,
		Gender:       gender,
		Date:         day,
		League:       strings.TrimSpace(q.Get("league")),
		Country:      strings.TrimSpace(q.Get("country")),
		Search:       strings.TrimSpace(q.Get("search")),
		RatingSource: strings.TrimSpace(q.Get("rating_source")),
		Limit:        limit,
	}, nil
}

func (application *App) clubStrengthRankings(w http.ResponseWriter, r *http.Request) {
	filter, err := parseClubStrengthFilter(r)
	if err != nil {
		application.publicError(w, http.StatusBadRequest, "invalid club-strength query parameter")
		return
	}
	if application.storagePool == nil {
		writeJSON(w, http.StatusOK, ClubStrengthResponse{
			Provider: filter.Provider,
			Date:     filter.Date,
			Clubs:    []ClubStrengthEntry{},
		})
		return
	}
	var resp ClubStrengthResponse
	if filter.Provider == "opta_power_rankings" {
		resp, err = queryOptaClubRankings(r.Context(), application.storagePool, filter)
	} else {
		resp, err = queryClubStrengthRankings(r.Context(), application.storagePool, filter)
	}
	if err != nil {
		application.publicError(w, http.StatusInternalServerError, "failed to load club strength rankings")
		return
	}
	writeJSON(w, http.StatusOK, resp)
}

func queryClubStrengthRankings(ctx context.Context, pool *pgxpool.Pool, filter clubStrengthFilter) (ClubStrengthResponse, error) {
	targetDate := filter.Date
	if targetDate == "" {
		var latest *time.Time
		if err := pool.QueryRow(ctx, `
			SELECT MAX(observed_date)
			FROM football.club_strength_observations
			WHERE provider_code = $1`, filter.Provider).Scan(&latest); err != nil {
			return ClubStrengthResponse{}, err
		}
		if latest != nil {
			targetDate = latest.Format("2006-01-02")
		}
	}
	resp := ClubStrengthResponse{
		Provider: filter.Provider,
		Date:     targetDate,
		Clubs:    []ClubStrengthEntry{},
	}
	if targetDate == "" {
		return resp, nil
	}

	var syncSummary ClubStrengthSyncSummary
	var syncObserved time.Time
	var syncUpdated *time.Time
	err := pool.QueryRow(ctx, `
		SELECT status, observed_date, source_updated_at, expected_club_count,
		       discovered_club_count, imported_count, updated_count, unchanged_count,
		       resolved_club_count, unresolved_club_count, missing_club_count, error_message
		FROM football.club_strength_sync_runs
		WHERE provider_code = $1 AND observed_date = $2
		ORDER BY started_at DESC
		LIMIT 1`, filter.Provider, targetDate).Scan(
		&syncSummary.Status, &syncObserved, &syncUpdated, &syncSummary.ExpectedClubCount,
		&syncSummary.DiscoveredClubCount, &syncSummary.ImportedCount, &syncSummary.UpdatedCount,
		&syncSummary.UnchangedCount, &syncSummary.ResolvedClubCount, &syncSummary.UnresolvedClubCount,
		&syncSummary.MissingClubCount, &syncSummary.ErrorMessage,
	)
	if err == nil {
		syncSummary.ObservedDate = syncObserved.Format("2006-01-02")
		if syncUpdated != nil {
			s := syncUpdated.UTC().Format(time.RFC3339)
			syncSummary.SourceUpdatedAt = &s
		}
		resp.Sync = &syncSummary
	}

	rows, err := pool.Query(ctx, `
		SELECT provider_code, observed_date, source_updated_at, provider_club_key,
		       club_name, club_abbreviation, league_name, country_name, country_code,
		       canonical_team_id::text, canonical_competition_id::text,
		       overall_rating, attack_rating, defence_rating,
		       global_rank, attack_rank, defence_rank, league_rank, league_size,
		       rank_7d_delta, rating_7d_delta, rating_90d_delta
		FROM football.club_strength_observations
		WHERE provider_code = $1
		  AND observed_date = $2
		  AND ($3 = '' OR lower(league_name) = lower($3))
		  AND ($4 = '' OR lower(country_name) = lower($4))
		  AND ($5 = '' OR club_name ILIKE '%' || $5 || '%' OR league_name ILIKE '%' || $5 || '%')
		ORDER BY global_rank ASC
		LIMIT $6`,
		filter.Provider, targetDate, filter.League, filter.Country, filter.Search, filter.Limit)
	if err != nil {
		return ClubStrengthResponse{}, err
	}
	defer rows.Close()

	for rows.Next() {
		var item ClubStrengthEntry
		var obsDate time.Time
		var updatedAt *time.Time
		if err := rows.Scan(
			&item.ProviderCode, &obsDate, &updatedAt, &item.ProviderClubKey,
			&item.ClubName, &item.ClubAbbreviation, &item.LeagueName, &item.CountryName, &item.CountryCode,
			&item.CanonicalTeamID, &item.CanonicalCompetitionID,
			&item.OverallRating, &item.AttackRating, &item.DefenceRating,
			&item.GlobalRank, &item.AttackRank, &item.DefenceRank, &item.LeagueRank, &item.LeagueSize,
			&item.Rank7dDelta, &item.Rating7dDelta, &item.Rating90dDelta,
		); err != nil {
			return ClubStrengthResponse{}, err
		}
		item.ObservedDate = obsDate.Format("2006-01-02")
		if updatedAt != nil {
			s := updatedAt.UTC().Format(time.RFC3339)
			item.SourceUpdatedAt = &s
		}
		resp.Clubs = append(resp.Clubs, item)
	}
	resp.Count = len(resp.Clubs)
	return resp, rows.Err()
}

func queryOptaClubRankings(ctx context.Context, pool *pgxpool.Pool, filter clubStrengthFilter) (ClubStrengthResponse, error) {
	table := "football.opta_men_club_rankings"
	scope := "MEN_CLUBS"
	if filter.Gender == "WOMEN" {
		table = "football.opta_women_club_rankings"
		scope = "WOMEN_CLUBS"
	}

	targetDate := filter.Date
	if targetDate == "" {
		var latest *time.Time
		if err := pool.QueryRow(ctx, "SELECT MAX(observed_date) FROM "+table).Scan(&latest); err != nil {
			return ClubStrengthResponse{}, err
		}
		if latest != nil {
			targetDate = latest.Format("2006-01-02")
		}
	}
	resp := ClubStrengthResponse{
		Provider: filter.Provider,
		Date:     targetDate,
		Clubs:    []ClubStrengthEntry{},
	}
	if targetDate == "" {
		return resp, nil
	}

	var syncSummary ClubStrengthSyncSummary
	var syncObserved time.Time
	var syncPublished *time.Time
	var syncUpdated *time.Time
	var syncFinished *time.Time
	err := pool.QueryRow(ctx, `
		SELECT status, dataset_scope, gender, freshness_status, observed_date,
		       source_published_date, source_updated_at, finished_at,
		       accepted_count, imported_count, updated_count, unchanged_count,
		       matched_count, unmatched_count, ambiguous_count, missing_count, error_message
		FROM football.opta_power_rankings_sync_runs
		WHERE dataset_scope = $1 AND observed_date = $2
		ORDER BY started_at DESC
		LIMIT 1`, scope, targetDate).Scan(
		&syncSummary.Status, &syncSummary.DatasetScope, &syncSummary.Gender, &syncSummary.FreshnessStatus,
		&syncObserved, &syncPublished, &syncUpdated, &syncFinished,
		&syncSummary.DiscoveredClubCount, &syncSummary.ImportedCount, &syncSummary.UpdatedCount,
		&syncSummary.UnchangedCount, &syncSummary.ResolvedClubCount, &syncSummary.UnresolvedClubCount,
		&syncSummary.QuarantinedCount, &syncSummary.MissingClubCount, &syncSummary.ErrorMessage,
	)
	if err == nil {
		syncSummary.ObservedDate = syncObserved.Format("2006-01-02")
		if syncPublished != nil {
			s := syncPublished.Format("2006-01-02")
			syncSummary.SourcePublishedDate = &s
		}
		if syncUpdated != nil {
			s := syncUpdated.UTC().Format(time.RFC3339)
			syncSummary.SourceUpdatedAt = &s
		}
		if syncFinished != nil {
			s := syncFinished.UTC().Format(time.RFC3339)
			syncSummary.LastSuccessfulFetchAt = &s
		}
		resp.Sync = &syncSummary
	}

	rows, err := pool.Query(ctx, `
		SELECT provider_code, gender, observed_date, source_published_date, source_updated_at,
		       contestant_id, coalesce(club_name, ''), club_code, coalesce(league_name, ''), coalesce(country_name, ''),
		       confederation_name, canonical_team_id::text, canonical_competition_id::text,
		       mapping_status, current_rating, global_rank, rank_7d_delta, rating_7d_delta
		FROM `+table+`
		WHERE observed_date = $1
		  AND ($2 = '' OR lower(coalesce(league_name, '')) = lower($2))
		  AND ($3 = '' OR lower(coalesce(country_name, '')) = lower($3))
		  AND ($4 = '' OR club_name ILIKE '%' || $4 || '%' OR coalesce(league_name, '') ILIKE '%' || $4 || '%')
		ORDER BY global_rank ASC
		LIMIT $5`,
		targetDate, filter.League, filter.Country, filter.Search, filter.Limit)
	if err != nil {
		return ClubStrengthResponse{}, err
	}
	defer rows.Close()

	for rows.Next() {
		var item ClubStrengthEntry
		var obsDate time.Time
		var pubDate *time.Time
		var updatedAt *time.Time
		if err := rows.Scan(
			&item.ProviderCode, &item.Gender, &obsDate, &pubDate, &updatedAt,
			&item.ProviderClubKey, &item.ClubName, &item.ClubAbbreviation, &item.LeagueName, &item.CountryName,
			&item.Confederation, &item.CanonicalTeamID, &item.CanonicalCompetitionID,
			&item.MappingStatus, &item.OverallRating, &item.GlobalRank, &item.Rank7dDelta, &item.Rating7dDelta,
		); err != nil {
			return ClubStrengthResponse{}, err
		}
		item.ObservedDate = obsDate.Format("2006-01-02")
		if pubDate != nil {
			s := pubDate.Format("2006-01-02")
			item.SourcePublishedDate = &s
		}
		if updatedAt != nil {
			s := updatedAt.UTC().Format(time.RFC3339)
			item.SourceUpdatedAt = &s
		}
		resp.Clubs = append(resp.Clubs, item)
	}
	resp.Count = len(resp.Clubs)
	return resp, rows.Err()
}

func (application *App) leagueStrengthRankings(w http.ResponseWriter, r *http.Request) {
	filter, err := parseClubStrengthFilter(r)
	if err != nil {
		application.publicError(w, http.StatusBadRequest, "invalid league-strength query parameter")
		return
	}
	if strings.TrimSpace(r.URL.Query().Get("provider")) == "" {
		filter.Provider = "opta_power_rankings"
	}
	if application.storagePool == nil {
		writeJSON(w, http.StatusOK, LeagueStrengthResponse{
			Provider: filter.Provider,
			Gender:   filter.Gender,
			Date:     filter.Date,
			Leagues:  []LeagueStrengthEntry{},
		})
		return
	}
	resp, err := queryLeagueStrengthRankings(r.Context(), application.storagePool, filter)
	if err != nil {
		application.publicError(w, http.StatusInternalServerError, "failed to load league strength rankings")
		return
	}
	writeJSON(w, http.StatusOK, resp)
}

func queryLeagueStrengthRankings(ctx context.Context, pool *pgxpool.Pool, filter clubStrengthFilter) (LeagueStrengthResponse, error) {
	table := "football.opta_men_league_rankings"
	if filter.Gender == "WOMEN" {
		table = "football.opta_women_league_rankings"
	}
	targetDate := filter.Date
	if targetDate == "" {
		var latest *time.Time
		if err := pool.QueryRow(ctx, "SELECT MAX(observed_date) FROM "+table).Scan(&latest); err != nil {
			return LeagueStrengthResponse{}, err
		}
		if latest != nil {
			targetDate = latest.Format("2006-01-02")
		}
	}
	resp := LeagueStrengthResponse{
		Provider: filter.Provider,
		Gender:   filter.Gender,
		Date:     targetDate,
		Leagues:  []LeagueStrengthEntry{},
	}
	if targetDate == "" {
		return resp, nil
	}

	rows, err := pool.Query(ctx, `
		SELECT provider_code, gender, observed_date, source_published_date, source_updated_at,
		       league_id, league_name, country_name, confederation_name,
		       canonical_competition_id::text, mapping_status, global_rank,
		       season_average_rating, top_10_rating, top_5_rating,
		       league_size, rank_7d_delta, rating_source, derivation_method, completeness_ratio
		FROM `+table+`
		WHERE observed_date = $1
		  AND ($2 = '' OR rating_source = $2)
		ORDER BY global_rank ASC NULLS LAST, season_average_rating DESC
		LIMIT $3`,
		targetDate, filter.RatingSource, filter.Limit)
	if err != nil {
		return LeagueStrengthResponse{}, err
	}
	defer rows.Close()

	for rows.Next() {
		var item LeagueStrengthEntry
		var obsDate time.Time
		var pubDate *time.Time
		var updatedAt *time.Time
		if err := rows.Scan(
			&item.ProviderCode, &item.Gender, &obsDate, &pubDate, &updatedAt,
			&item.ProviderCompetitionKey, &item.CompetitionName, &item.CountryName,
			&item.Confederation, &item.CanonicalCompetitionID, &item.MappingStatus,
			&item.LeagueRank, &item.AverageRating, &item.Top10AverageRating, &item.Top5AverageRating,
			&item.ClubCount, &item.RankDelta, &item.RatingSource, &item.DerivationMethod, &item.CompletenessRatio,
		); err != nil {
			return LeagueStrengthResponse{}, err
		}
		item.ObservedDate = obsDate.Format("2006-01-02")
		if pubDate != nil {
			s := pubDate.Format("2006-01-02")
			item.SourcePublishedDate = &s
		}
		if updatedAt != nil {
			s := updatedAt.UTC().Format(time.RFC3339)
			item.SourceUpdatedAt = &s
		}
		resp.Leagues = append(resp.Leagues, item)
	}
	resp.Count = len(resp.Leagues)
	return resp, rows.Err()
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
