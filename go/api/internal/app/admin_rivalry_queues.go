package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"time"

	"github.com/jackc/pgx/v5"
)

// Action-oriented views of the rivalry registry for Admin: what needs a person,
// which clubs still lack a team, and whether automatic maintenance is healthy.

type RivalryOverview struct {
	NeedsReview      int               `json:"needs_review"`
	MissingLinks     int               `json:"missing_team_links"`
	Suggestions      int               `json:"link_suggestions"`
	Verified         int               `json:"verified"`
	Disabled         int               `json:"disabled"`
	Rejected         int               `json:"rejected"`
	LabelledUpcoming int               `json:"labelled_upcoming_fixtures"`
	Maintenance      *RivalryRunStatus `json:"maintenance"`
	Discovery        *RivalryRunStatus `json:"discovery"`
	Study            *RivalryRunStatus `json:"study"`
}

// RivalryRunStatus is the last recorded run of one automatic step.
type RivalryRunStatus struct {
	Status string          `json:"status"`
	At     time.Time       `json:"at"`
	Detail json.RawMessage `json:"detail"`
}

type RivalryLinkSuggestion struct {
	TeamID      string  `json:"team_id"`
	TeamName    string  `json:"team_name"`
	Country     *string `json:"country"`
	Reason      string  `json:"reason"`
	Explanation string  `json:"explanation"`
}

type RivalryMissingClub struct {
	ClubKey     string                  `json:"club_key"`
	Name        string                  `json:"name"`
	Country     string                  `json:"country"`
	Rivalries   []string                `json:"rivalries"`
	Suggestions []RivalryLinkSuggestion `json:"suggestions"`
}

type RivalryLinkQueue struct {
	Clubs      []RivalryMissingClub `json:"clubs"`
	Pagination Pagination           `json:"pagination"`
}

const missingClubsSQL = `FROM football.rivalry_clubs c
	JOIN football.rivalry_definitions d ON c.club_key IN (d.club_a,d.club_b) AND d.review_status='VERIFIED'
	WHERE NOT EXISTS (SELECT 1 FROM football.rivalry_team_bindings b
	                  WHERE b.club_key=c.club_key AND b.status='ACTIVE')`

func (store *PostgresProductStore) RivalryOverview(ctx context.Context) (RivalryOverview, error) {
	var item RivalryOverview
	err := store.pool.QueryRow(ctx, `SELECT
		count(*) FILTER (WHERE review_status='CANDIDATE'), count(*) FILTER (WHERE review_status='VERIFIED'),
		count(*) FILTER (WHERE review_status='DISABLED'), count(*) FILTER (WHERE review_status='REJECTED'),
		(SELECT count(DISTINCT c.club_key) `+missingClubsSQL+`),
		(SELECT count(*) FROM football.rivalry_link_suggestions)
		FROM football.rivalry_definitions`).Scan(&item.NeedsReview, &item.Verified, &item.Disabled,
		&item.Rejected, &item.MissingLinks, &item.Suggestions)
	if err != nil {
		return item, err
	}
	err = store.pool.QueryRow(ctx, `SELECT count(*) FROM football.product_fixtures pf
		JOIN football.product_competitions pc ON pc.competition_id=pf.competition_id
		JOIN LATERAL football.fixture_rivalry(pf.home_team_id,pf.away_team_id,pf.kickoff_at,
			pc.competition_type,pc.name) r ON true
		WHERE pf.kickoff_at >= now()`).Scan(&item.LabelledUpcoming)
	if err != nil {
		return item, err
	}
	if item.Maintenance, err = lastRivalryRun(ctx, store, `SELECT status,COALESCE(finished_at,requested_at),
		COALESCE(summary,'{}'::jsonb) FROM football.product_sync_runs WHERE sync_type='RIVALRY_MAINTENANCE'
		ORDER BY requested_at DESC LIMIT 1`); err != nil {
		return item, err
	}
	if item.Discovery, err = lastRivalryRun(ctx, store, `SELECT action,created_at,after FROM football.rivalry_events
		WHERE subject_type='DISCOVERY' ORDER BY event_id DESC LIMIT 1`); err != nil {
		return item, err
	}
	item.Study, err = lastRivalryRun(ctx, store, `SELECT action,created_at,
		after - 'result' FROM football.rivalry_events WHERE subject_type='STUDY' ORDER BY event_id DESC LIMIT 1`)
	return item, err
}

func lastRivalryRun(ctx context.Context, store *PostgresProductStore, query string) (*RivalryRunStatus, error) {
	var run RivalryRunStatus
	err := store.pool.QueryRow(ctx, query).Scan(&run.Status, &run.At, &run.Detail)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &run, nil
}

func (store *PostgresProductStore) RivalryLinkQueue(ctx context.Context, page, size int) (RivalryLinkQueue, error) {
	queue := RivalryLinkQueue{Clubs: []RivalryMissingClub{}}
	var total int
	if err := store.pool.QueryRow(ctx, `SELECT count(DISTINCT c.club_key) `+missingClubsSQL).Scan(&total); err != nil {
		return queue, err
	}
	queue.Pagination = externalPagination(total, page, size)
	rows, err := store.pool.Query(ctx, `SELECT c.club_key,c.name,c.country,array_agg(DISTINCT d.name ORDER BY d.name),
		  COALESCE((SELECT jsonb_agg(jsonb_build_object('team_id',s.team_id,'team_name',t.name,'country',t.country,
		     'reason',s.reason,'explanation',s.explanation) ORDER BY t.name,s.team_id)
		     FROM football.rivalry_link_suggestions s JOIN football.product_teams t ON t.team_id=s.team_id
		     WHERE s.club_key=c.club_key),'[]'::jsonb)
		`+missingClubsSQL+`
		GROUP BY c.club_key,c.name,c.country
		ORDER BY count(*) DESC,c.name,c.club_key LIMIT $1 OFFSET $2`,
		queue.Pagination.PageSize, (queue.Pagination.Page-1)*queue.Pagination.PageSize)
	if err != nil {
		return queue, err
	}
	defer rows.Close()
	for rows.Next() {
		var club RivalryMissingClub
		var suggestions []byte
		if err := rows.Scan(&club.ClubKey, &club.Name, &club.Country, &club.Rivalries, &suggestions); err != nil {
			return queue, err
		}
		if err := json.Unmarshal(suggestions, &club.Suggestions); err != nil {
			return queue, err
		}
		queue.Clubs = append(queue.Clubs, club)
	}
	return queue, rows.Err()
}

func (application *App) rivalryOverview(response http.ResponseWriter, request *http.Request) {
	store, ok := application.rivalryStore(response)
	if !ok {
		return
	}
	item, err := store.RivalryOverview(request.Context())
	application.respondProduct(response, item, err)
}

func (application *App) rivalryLinkQueue(response http.ResponseWriter, request *http.Request) {
	store, ok := application.rivalryStore(response)
	if !ok {
		return
	}
	page, size, err := performancePagination(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	queue, err := store.RivalryLinkQueue(request.Context(), page, size)
	application.respondProduct(response, queue, err)
}

type rivalryBulkInput struct {
	Action     string   `json:"action"`
	RivalryIDs []string `json:"rivalry_ids"`
	Reason     string   `json:"reason"`
	Confirmed  bool     `json:"confirmed"`
}

// rivalryBulkAction approves or rejects several candidates in one transaction.
// Every row follows the single-item rules, so a verified rivalry still needs a
// linked reference; one failure applies nothing.
func (application *App) rivalryBulkAction(response http.ResponseWriter, request *http.Request) {
	store, ok := application.rivalryStore(response)
	if !ok {
		return
	}
	var input rivalryBulkInput
	if !application.decodeResolution(response, request, &input) {
		return
	}
	invalidID := slices.IndexFunc(input.RivalryIDs, func(id string) bool { return !rivalryIDPattern.MatchString(id) }) >= 0
	if (input.Action != "approve" && input.Action != "reject") || len(input.RivalryIDs) == 0 ||
		len(input.RivalryIDs) > 100 || invalidID {
		application.publicError(response, http.StatusBadRequest, "Choose approve or reject for 1 to 100 rivalries")
		return
	}
	if !application.authorizeOwnerChange(response, request, input.Action, input.Confirmed, &input.Reason) {
		return
	}
	ids := slices.Clone(input.RivalryIDs)
	slices.Sort(ids)
	ids = slices.Compact(ids)
	input.RivalryIDs = ids
	err := store.changeRivalries(request.Context(), input)
	application.writeRivalryResult(response, map[string]int{"changed": len(ids)}, err)
}

func (store *PostgresProductStore) changeRivalries(ctx context.Context, input rivalryBulkInput) error {
	ids := slices.Clone(input.RivalryIDs)
	slices.Sort(ids)
	ids = slices.Compact(ids)
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	single := rivalryActionInput{Action: input.Action, Reason: input.Reason, Confirmed: input.Confirmed}
	for _, id := range ids {
		if err := changeRivalryInTx(ctx, tx, id, single); err != nil {
			return fmt.Errorf("%s: %w", id, err)
		}
	}
	return tx.Commit(ctx)
}
