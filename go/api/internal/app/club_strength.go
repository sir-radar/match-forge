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
	ObservedDate           string   `json:"observed_date"`
	SourceUpdatedAt        *string  `json:"source_updated_at,omitempty"`
	ProviderClubKey        string   `json:"provider_club_key"`
	ClubName               string   `json:"club_name"`
	ClubAbbreviation       *string  `json:"club_abbreviation,omitempty"`
	LeagueName             string   `json:"league_name"`
	CountryName            string   `json:"country_name"`
	CountryCode            *string  `json:"country_code,omitempty"`
	CanonicalTeamID        *string  `json:"canonical_team_id,omitempty"`
	CanonicalCompetitionID *string  `json:"canonical_competition_id,omitempty"`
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
	Status              string  `json:"status"`
	ObservedDate        string  `json:"observed_date"`
	SourceUpdatedAt     *string `json:"source_updated_at,omitempty"`
	ExpectedClubCount   *int    `json:"expected_club_count,omitempty"`
	DiscoveredClubCount int     `json:"discovered_club_count"`
	ImportedCount       int     `json:"imported_count"`
	UpdatedCount        int     `json:"updated_count"`
	UnchangedCount      int     `json:"unchanged_count"`
	ResolvedClubCount   int     `json:"resolved_club_count"`
	UnresolvedClubCount int     `json:"unresolved_club_count"`
	MissingClubCount    int     `json:"missing_club_count"`
	ErrorMessage        *string `json:"error_message,omitempty"`
}

type ClubStrengthResponse struct {
	Provider string                   `json:"provider"`
	Date     string                   `json:"date"`
	Count    int                      `json:"count"`
	Sync     *ClubStrengthSyncSummary `json:"sync,omitempty"`
	Clubs    []ClubStrengthEntry      `json:"clubs"`
}

type clubStrengthFilter struct {
	Provider string
	Date     string
	League   string
	Country  string
	Search   string
	Limit    int
}

func parseClubStrengthFilter(r *http.Request) (clubStrengthFilter, error) {
	q := r.URL.Query()
	provider := strings.TrimSpace(q.Get("provider"))
	if provider == "" {
		provider = "statsultra"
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
		Provider: provider,
		Date:     day,
		League:   strings.TrimSpace(q.Get("league")),
		Country:  strings.TrimSpace(q.Get("country")),
		Search:   strings.TrimSpace(q.Get("search")),
		Limit:    limit,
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
	resp, err := queryClubStrengthRankings(r.Context(), application.storagePool, filter)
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

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
