package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

// Admin review of the display-only rivalry registry. Reads are private-local;
// every change needs owner approval, a confirmation and a reason, and is
// recorded in football.rivalry_events.

const rivalryAdminActor = "owner"

var (
	rivalryIDPattern   = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,159}$`)
	rivalryClubPattern = regexp.MustCompile(`^(wikidata:Q[1-9][0-9]*|team:[0-9a-f-]{36})$`)
	errRivalryRequest  = errors.New("invalid rivalry request")
	errRivalryConflict = errors.New("rivalry change conflicts with its current state")
	rivalryStatuses    = []string{"VERIFIED", "CANDIDATE", "REJECTED", "DISABLED"}
	rivalryTypes       = []string{"SAME_CITY", "REGIONAL", "HISTORIC", "CULTURAL_OR_POLITICAL", "INSTITUTIONAL"}
	rivalryScopes      = []string{"LEAGUE", "CUP", "FRIENDLY"}
)

type RivalryClub struct {
	Key        string `json:"key"`
	Name       string `json:"name"`
	Country    string `json:"country"`
	BoundTeams int    `json:"bound_teams"`
}

type RivalrySummary struct {
	ID               string        `json:"id"`
	Name             string        `json:"name"`
	Kind             string        `json:"kind"`
	Types            []string      `json:"types"`
	GeographicScope  string        `json:"geographic_scope"`
	CompetitionScope []string      `json:"competition_scope"`
	ValidFrom        string        `json:"valid_from"`
	ValidTo          *string       `json:"valid_to"`
	Status           string        `json:"status"`
	Origin           string        `json:"origin"`
	Summary          string        `json:"summary"`
	Clubs            []RivalryClub `json:"clubs"`
	ReviewedBy       *string       `json:"reviewed_by"`
	ReviewedAt       *time.Time    `json:"reviewed_at"`
	UpdatedAt        time.Time     `json:"updated_at"`
	Revision         int           `json:"revision"`
	ReviewHint       *string       `json:"review_hint"`
	// DedicatedSource is true when a reference is about this rivalry itself:
	// a press or federation report, an owner-added link, or a Wikipedia
	// article that is not a list page.
	DedicatedSource bool `json:"dedicated_source"`
}

type RivalryPage struct {
	Rivalries  []RivalrySummary `json:"rivalries"`
	Counts     map[string]int   `json:"counts"`
	Pagination Pagination       `json:"pagination"`
}

type RivalryBinding struct {
	ClubKey   string          `json:"club_key"`
	TeamID    string          `json:"team_id"`
	TeamName  string          `json:"team_name"`
	Country   *string         `json:"country"`
	Status    string          `json:"status"`
	Method    string          `json:"method"`
	Evidence  json.RawMessage `json:"evidence"`
	DecidedBy string          `json:"decided_by"`
	DecidedAt time.Time       `json:"decided_at"`
}

type RivalryEvent struct {
	ID        int64           `json:"id"`
	Action    string          `json:"action"`
	Actor     string          `json:"actor"`
	Reason    *string         `json:"reason"`
	Before    json.RawMessage `json:"before"`
	After     json.RawMessage `json:"after"`
	CreatedAt time.Time       `json:"created_at"`
}

type RivalryDetail struct {
	RivalrySummary
	Notes      *string          `json:"notes"`
	References json.RawMessage  `json:"source_references"`
	Bindings   []RivalryBinding `json:"bindings"`
	Events     []RivalryEvent   `json:"events"`
	EventCount int              `json:"event_count"`
}

type rivalryChanges struct {
	Name             *string  `json:"name"`
	Kind             *string  `json:"kind"`
	Types            []string `json:"types"`
	CompetitionScope []string `json:"competition_scope"`
	ValidFrom        *string  `json:"valid_from"`
	ValidTo          *string  `json:"valid_to"`
	ClearValidTo     bool     `json:"clear_valid_to"`
	Summary          *string  `json:"summary"`
	Notes            *string  `json:"notes"`
}

type rivalryActionInput struct {
	Action    string          `json:"action"`
	Reason    string          `json:"reason"`
	Confirmed bool            `json:"confirmed"`
	SourceURL string          `json:"source_url"`
	Changes   *rivalryChanges `json:"changes"`
}

type rivalryBindingInput struct {
	Action    string `json:"action"`
	ClubKey   string `json:"club_key"`
	TeamID    string `json:"team_id"`
	Reason    string `json:"reason"`
	Confirmed bool   `json:"confirmed"`
}

const rivalrySummarySelect = `SELECT d.rivalry_id,d.name,d.display_kind,d.rivalry_types,d.geographic_scope,
       d.competition_scope,d.valid_from::text,d.valid_to::text,d.review_status,d.origin,d.summary,
       d.reviewed_by,d.reviewed_at,d.updated_at,d.revision,d.review_hint,
       jsonb_path_exists(d.source_references, '$[*] ? (@.kind == "PRESS" || @.kind == "FEDERATION"
         || @.kind == "ADMIN_REFERENCE" || (@.kind == "WIKIPEDIA" && !(@.url like_regex "/List_of_")))'),
       ca.club_key,ca.name,ca.country,
       (SELECT count(*) FROM football.rivalry_team_bindings b WHERE b.club_key=ca.club_key AND b.status='ACTIVE'),
       cb.club_key,cb.name,cb.country,
       (SELECT count(*) FROM football.rivalry_team_bindings b WHERE b.club_key=cb.club_key AND b.status='ACTIVE')
  FROM football.rivalry_definitions d
  JOIN football.rivalry_clubs ca ON ca.club_key=d.club_a
  JOIN football.rivalry_clubs cb ON cb.club_key=d.club_b`

func scanRivalrySummary(row pgx.Row) (RivalrySummary, error) {
	var item RivalrySummary
	item.Clubs = make([]RivalryClub, 2)
	err := row.Scan(&item.ID, &item.Name, &item.Kind, &item.Types, &item.GeographicScope,
		&item.CompetitionScope, &item.ValidFrom, &item.ValidTo, &item.Status, &item.Origin, &item.Summary,
		&item.ReviewedBy, &item.ReviewedAt, &item.UpdatedAt, &item.Revision, &item.ReviewHint, &item.DedicatedSource,
		&item.Clubs[0].Key, &item.Clubs[0].Name, &item.Clubs[0].Country, &item.Clubs[0].BoundTeams,
		&item.Clubs[1].Key, &item.Clubs[1].Name, &item.Clubs[1].Country, &item.Clubs[1].BoundTeams)
	return item, err
}

func (store *PostgresProductStore) Rivalries(ctx context.Context, status, search string, page, size int) (RivalryPage, error) {
	where, args := " WHERE true", []any{}
	if status != "" {
		args = append(args, status)
		where += fmt.Sprintf(" AND d.review_status=$%d", len(args))
	}
	if search != "" {
		args = append(args, search)
		where += fmt.Sprintf(" AND strpos(lower(concat_ws(' ',d.name,ca.name,cb.name,ca.country)),lower($%d))>0", len(args))
	}
	result := RivalryPage{Rivalries: []RivalrySummary{}, Counts: map[string]int{}}
	var total int
	countQuery := "SELECT count(*) FROM football.rivalry_definitions d JOIN football.rivalry_clubs ca ON ca.club_key=d.club_a JOIN football.rivalry_clubs cb ON cb.club_key=d.club_b" + where
	if err := store.pool.QueryRow(ctx, countQuery, args...).Scan(&total); err != nil {
		return result, err
	}
	result.Pagination = externalPagination(total, page, size)
	args = append(args, result.Pagination.PageSize, (result.Pagination.Page-1)*result.Pagination.PageSize)
	rows, err := store.pool.Query(ctx, rivalrySummarySelect+where+
		fmt.Sprintf(" ORDER BY d.review_status='CANDIDATE' DESC,d.name,d.rivalry_id LIMIT $%d OFFSET $%d", len(args)-1, len(args)), args...)
	if err != nil {
		return result, err
	}
	result.Rivalries, err = pgx.CollectRows(rows, func(row pgx.CollectableRow) (RivalrySummary, error) { return scanRivalrySummary(row) })
	if err != nil {
		return result, err
	}
	counts, err := store.pool.Query(ctx, "SELECT review_status,count(*) FROM football.rivalry_definitions GROUP BY review_status")
	if err != nil {
		return result, err
	}
	defer counts.Close()
	for counts.Next() {
		var key string
		var count int
		if err := counts.Scan(&key, &count); err != nil {
			return result, err
		}
		result.Counts[key] = count
	}
	return result, counts.Err()
}

func (store *PostgresProductStore) Rivalry(ctx context.Context, rivalryID string) (RivalryDetail, error) {
	var detail RivalryDetail
	summary, err := scanRivalrySummary(store.pool.QueryRow(ctx, rivalrySummarySelect+" WHERE d.rivalry_id=$1", rivalryID))
	if errors.Is(err, pgx.ErrNoRows) {
		return detail, errProductNotFound
	}
	if err != nil {
		return detail, err
	}
	detail.RivalrySummary = summary
	err = store.pool.QueryRow(ctx, `SELECT notes,source_references,
		    (SELECT count(*) FROM football.rivalry_events WHERE subject_type='RIVALRY' AND subject_id=$1)
		FROM football.rivalry_definitions WHERE rivalry_id=$1`,
		rivalryID).Scan(&detail.Notes, &detail.References, &detail.EventCount)
	if err != nil {
		return detail, err
	}
	rows, err := store.pool.Query(ctx, `SELECT b.club_key,b.team_id::text,t.name,t.country,b.status,b.method,b.evidence,
	        b.decided_by,b.decided_at
	   FROM football.rivalry_team_bindings b JOIN football.product_teams t ON t.team_id=b.team_id
	  WHERE b.club_key=ANY($1) ORDER BY b.club_key,b.status,t.name`, []string{summary.Clubs[0].Key, summary.Clubs[1].Key})
	if err != nil {
		return detail, err
	}
	detail.Bindings, err = pgx.CollectRows(rows, pgx.RowToStructByPos[RivalryBinding])
	if err != nil {
		return detail, err
	}
	rows, err = store.pool.Query(ctx, `SELECT event_id,action,actor,reason,before,after,created_at
	   FROM football.rivalry_events WHERE subject_type='RIVALRY' AND subject_id=$1
	  ORDER BY event_id DESC LIMIT 50`, rivalryID)
	if err != nil {
		return detail, err
	}
	detail.Events, err = pgx.CollectRows(rows, pgx.RowToStructByPos[RivalryEvent])
	return detail, err
}

type RivalryTeam struct {
	TeamID  string  `json:"team_id"`
	Name    string  `json:"name"`
	Country *string `json:"country"`
	ClubKey *string `json:"bound_club"`
}

func (store *PostgresProductStore) RivalryTeams(ctx context.Context, search string) ([]RivalryTeam, error) {
	rows, err := store.pool.Query(ctx, `SELECT t.team_id::text,t.name,t.country,b.club_key
	   FROM football.product_teams t
	   LEFT JOIN football.rivalry_team_bindings b ON b.team_id=t.team_id AND b.status='ACTIVE'
	  WHERE strpos(lower(t.name),lower($1))>0 ORDER BY t.name,t.team_id LIMIT 25`, search)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowToStructByPos[RivalryTeam])
}

func (application *App) rivalryStore(response http.ResponseWriter) (*PostgresProductStore, bool) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.respondProduct(response, nil, errProductUnavailable)
	}
	return store, ok
}

func (application *App) listRivalries(response http.ResponseWriter, request *http.Request) {
	store, ok := application.rivalryStore(response)
	if !ok {
		return
	}
	query := request.URL.Query()
	status, search := query.Get("status"), strings.TrimSpace(query.Get("q"))
	if (status != "" && !slices.Contains(rivalryStatuses, status)) || len(search) > 120 {
		application.publicError(response, http.StatusBadRequest, "invalid rivalry filter")
		return
	}
	if teamSearch := strings.TrimSpace(query.Get("team")); teamSearch != "" {
		if len(teamSearch) < 2 || len(teamSearch) > 80 {
			application.publicError(response, http.StatusBadRequest, "team search needs 2 to 80 characters")
			return
		}
		teams, err := store.RivalryTeams(request.Context(), teamSearch)
		application.respondProduct(response, map[string]any{"teams": teams}, err)
		return
	}
	page, size, err := performancePagination(request)
	if err != nil {
		application.publicError(response, http.StatusBadRequest, err.Error())
		return
	}
	result, err := store.Rivalries(request.Context(), status, search, page, size)
	application.respondProduct(response, result, err)
}

func (application *App) rivalryDetail(response http.ResponseWriter, request *http.Request) {
	store, ok := application.rivalryStore(response)
	if !ok {
		return
	}
	id := request.PathValue("rivalry_id")
	if !rivalryIDPattern.MatchString(id) {
		application.publicError(response, http.StatusBadRequest, "invalid rivalry_id")
		return
	}
	detail, err := store.Rivalry(request.Context(), id)
	if errors.Is(err, errProductNotFound) {
		application.publicError(response, http.StatusNotFound, "rivalry not found")
		return
	}
	application.respondProduct(response, detail, err)
}

// authorizeOwnerChange requires owner approval, a confirmation and a reason for registry changes.
// authorizeOwnerChange needs an unlocked owner session (or the owner credential).
// Reversible changes are one click; rejecting or disabling also needs an
// explicit confirmation. An empty note gets a plain default for the audit log.
func (application *App) authorizeOwnerChange(response http.ResponseWriter, request *http.Request, action string, confirmed bool, reason *string) bool {
	if !application.ownerApproved(request) {
		application.resolutionError(response, http.StatusForbidden, "owner_approval_required", "Unlock owner actions to continue", false, "")
		return false
	}
	if rivalryConfirmedActions[action] && !confirmed {
		application.publicError(response, http.StatusBadRequest, "Confirm this decision before continuing")
		return false
	}
	if strings.TrimSpace(*reason) == "" {
		*reason = "Owner decision in Admin: " + action
	}
	if len(*reason) > 1000 {
		application.publicError(response, http.StatusBadRequest, "Keep the note under 1000 bytes")
		return false
	}
	return true
}

var rivalryConfirmedActions = map[string]bool{"reject": true, "disable": true}

func (application *App) rivalryAction(response http.ResponseWriter, request *http.Request) {
	store, ok := application.rivalryStore(response)
	if !ok {
		return
	}
	id := request.PathValue("rivalry_id")
	var input rivalryActionInput
	if !rivalryIDPattern.MatchString(id) || !application.decodeResolution(response, request, &input) {
		if !rivalryIDPattern.MatchString(id) {
			application.publicError(response, http.StatusBadRequest, "invalid rivalry_id")
		}
		return
	}
	if !application.authorizeOwnerChange(response, request, input.Action, input.Confirmed, &input.Reason) {
		return
	}
	err := store.changeRivalry(request.Context(), id, input)
	application.writeRivalryResult(response, map[string]string{"rivalry_id": id}, err)
}

func (application *App) rivalryBindingAction(response http.ResponseWriter, request *http.Request) {
	store, ok := application.rivalryStore(response)
	if !ok {
		return
	}
	var input rivalryBindingInput
	if !application.decodeResolution(response, request, &input) {
		return
	}
	if !application.authorizeOwnerChange(response, request, "link "+input.Action, input.Confirmed, &input.Reason) {
		return
	}
	err := store.changeRivalryBinding(request.Context(), input)
	application.writeRivalryResult(response, map[string]string{"club_key": input.ClubKey, "team_id": input.TeamID}, err)
}

func (application *App) writeRivalryResult(response http.ResponseWriter, value any, err error) {
	var postgres *pgconn.PgError
	switch {
	case err == nil:
		application.writeJSON(response, http.StatusOK, value)
	case errors.Is(err, errProductNotFound):
		application.publicError(response, http.StatusNotFound, "rivalry or team not found")
	case errors.Is(err, errRivalryRequest):
		application.publicError(response, http.StatusBadRequest, err.Error())
	case errors.Is(err, errRivalryConflict), errors.As(err, &postgres) && (postgres.Code == "23505" || postgres.Code == "23514" || postgres.Code == "23503"):
		application.publicError(response, http.StatusConflict, "The change conflicts with the current registry state (a verified rivalry needs a linked reference; a team can belong to one club)")
	default:
		application.respondProduct(response, nil, err)
	}
}

var rivalryTransitions = map[string]struct {
	from []string
	to   string
}{
	"approve": {[]string{"CANDIDATE", "DISABLED", "REJECTED"}, "VERIFIED"},
	"reject":  {[]string{"CANDIDATE", "VERIFIED", "DISABLED"}, "REJECTED"},
	"disable": {[]string{"VERIFIED"}, "DISABLED"},
	"reopen":  {[]string{"REJECTED", "DISABLED"}, "CANDIDATE"},
	"update":  {rivalryStatuses, ""},
}

func (store *PostgresProductStore) changeRivalry(ctx context.Context, id string, input rivalryActionInput) error {
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	if err := changeRivalryInTx(ctx, tx, id, input); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

func changeRivalryInTx(ctx context.Context, tx pgx.Tx, id string, input rivalryActionInput) error {
	transition, ok := rivalryTransitions[input.Action]
	if !ok || (input.Action == "update") != (input.Changes != nil) {
		return fmt.Errorf("%w: unknown action or misplaced changes", errRivalryRequest)
	}
	var before json.RawMessage
	var status string
	err := tx.QueryRow(ctx, `SELECT to_jsonb(d),review_status FROM football.rivalry_definitions d WHERE rivalry_id=$1 FOR UPDATE`, id).Scan(&before, &status)
	if errors.Is(err, pgx.ErrNoRows) {
		return errProductNotFound
	}
	if err != nil {
		return err
	}
	if !slices.Contains(transition.from, status) {
		return errRivalryConflict
	}
	if err := applyRivalryChange(ctx, tx, id, input, transition.to); err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,reason,before,after)
		SELECT 'RIVALRY',$1,$2,$3,$4,$5,to_jsonb(d) FROM football.rivalry_definitions d WHERE rivalry_id=$1`,
		id, strings.ToUpper(input.Action), rivalryAdminActor, input.Reason, before)
	return err
}

func applyRivalryChange(ctx context.Context, tx pgx.Tx, id string, input rivalryActionInput, status string) error {
	if input.SourceURL != "" {
		if err := addRivalryReference(ctx, tx, id, input.SourceURL); err != nil {
			return err
		}
	}
	if input.Changes != nil {
		if err := updateRivalryFields(ctx, tx, id, *input.Changes); err != nil {
			return err
		}
	}
	_, err := tx.Exec(ctx, `UPDATE football.rivalry_definitions SET
		review_status=COALESCE(NULLIF($2,''),review_status),reviewed_by=$3,reviewed_at=clock_timestamp(),
		review_hint=NULL,revision=revision+1,updated_at=clock_timestamp() WHERE rivalry_id=$1`, id, status, rivalryAdminActor)
	return err
}

func addRivalryReference(ctx context.Context, tx pgx.Tx, id, raw string) error {
	link, err := url.Parse(raw)
	if err != nil || link.Scheme != "https" || link.Hostname() == "" || link.User != nil || len(raw) > 1024 {
		return fmt.Errorf("%w: the source must be a public HTTPS link", errRivalryRequest)
	}
	reference := map[string]string{"kind": "ADMIN_REFERENCE", "url": link.String(), "retrieved_at": time.Now().UTC().Format("2006-01-02")}
	encoded, _ := json.Marshal([]map[string]string{reference})
	_, err = tx.Exec(ctx, `UPDATE football.rivalry_definitions SET source_references=source_references||$2::jsonb WHERE rivalry_id=$1`, id, encoded)
	return err
}

func updateRivalryFields(ctx context.Context, tx pgx.Tx, id string, changes rivalryChanges) error {
	if err := validateRivalryChanges(changes); err != nil {
		return err
	}
	var types, scope any
	if changes.Types != nil {
		types = changes.Types
	}
	if changes.CompetitionScope != nil {
		scope = changes.CompetitionScope
	}
	_, err := tx.Exec(ctx, `UPDATE football.rivalry_definitions SET
		name=COALESCE($2,name),
		-- A corrected type sets the badge and scope unless a label is given.
		display_kind=COALESCE($3,CASE WHEN $4::text[] IS NULL THEN display_kind
			WHEN $4::text[] && ARRAY['SAME_CITY','REGIONAL'] THEN 'DERBY' ELSE 'RIVALRY' END),
		geographic_scope=CASE WHEN $4::text[] IS NULL OR geographic_scope='INTERNATIONAL' THEN geographic_scope
			WHEN 'SAME_CITY'=ANY($4::text[]) THEN 'CITY' WHEN 'REGIONAL'=ANY($4::text[]) THEN 'REGION'
			ELSE 'NATIONAL' END,
		rivalry_types=COALESCE($4::text[],rivalry_types),competition_scope=COALESCE($5::text[],competition_scope),
		valid_from=COALESCE($6::date,valid_from),
		valid_to=CASE WHEN $8 THEN NULL ELSE COALESCE($7::date,valid_to) END,
		summary=COALESCE($9,summary),notes=COALESCE($10,notes)
		WHERE rivalry_id=$1`, id, changes.Name, changes.Kind, types, scope,
		changes.ValidFrom, changes.ValidTo, changes.ClearValidTo, changes.Summary, changes.Notes)
	return err
}

func validateRivalryChanges(changes rivalryChanges) error {
	checks := []struct {
		bad    bool
		reason string
	}{
		{textOutOfRange(changes.Name, 160), "name needs 1 to 160 characters"},
		{textOutOfRange(changes.Summary, 500), "summary needs 1 to 500 characters"},
		{changes.Kind != nil && *changes.Kind != "DERBY" && *changes.Kind != "RIVALRY", "kind must be DERBY or RIVALRY"},
		{changes.Types != nil && !subsetOf(changes.Types, rivalryTypes), "unknown rivalry type"},
		{changes.CompetitionScope != nil && !subsetOf(changes.CompetitionScope, rivalryScopes), "competition scope must use LEAGUE, CUP or FRIENDLY"},
		{!optionalDate(changes.ValidFrom) || !optionalDate(changes.ValidTo), "dates use YYYY-MM-DD"},
	}
	for _, check := range checks {
		if check.bad {
			return fmt.Errorf("%w: %s", errRivalryRequest, check.reason)
		}
	}
	return nil
}

func textOutOfRange(value *string, limit int) bool {
	return value != nil && (strings.TrimSpace(*value) == "" || len(*value) > limit)
}

func optionalDate(value *string) bool {
	if value == nil {
		return true
	}
	_, err := time.Parse("2006-01-02", *value)
	return err == nil
}

func subsetOf(values, allowed []string) bool {
	if len(values) == 0 {
		return false
	}
	for _, value := range values {
		if !slices.Contains(allowed, value) {
			return false
		}
	}
	return true
}

func (store *PostgresProductStore) changeRivalryBinding(ctx context.Context, input rivalryBindingInput) error {
	if !rivalryClubPattern.MatchString(input.ClubKey) || !canonicalIDPattern.MatchString(input.TeamID) {
		return fmt.Errorf("%w: club_key or team_id is malformed", errRivalryRequest)
	}
	statement, ok := map[string]string{
		"bind": `INSERT INTO football.rivalry_team_bindings (club_key,team_id,status,method,evidence,decided_by)
			VALUES ($1,$2,'ACTIVE','ADMIN',jsonb_build_object('reason',$3::text),$4)
			ON CONFLICT (club_key,team_id) DO UPDATE SET status='ACTIVE',method='ADMIN',
			evidence=EXCLUDED.evidence,decided_by=EXCLUDED.decided_by,decided_at=clock_timestamp()`,
		"reject": `INSERT INTO football.rivalry_team_bindings (club_key,team_id,status,method,evidence,decided_by)
			VALUES ($1,$2,'REJECTED','ADMIN',jsonb_build_object('reason',$3::text),$4)
			ON CONFLICT (club_key,team_id) DO UPDATE SET status='REJECTED',method='ADMIN',
			evidence=EXCLUDED.evidence,decided_by=EXCLUDED.decided_by,decided_at=clock_timestamp()`,
		"release": `DELETE FROM football.rivalry_team_bindings WHERE club_key=$1 AND team_id=$2`,
	}[input.Action]
	if !ok {
		return fmt.Errorf("%w: action must be bind, reject or release", errRivalryRequest)
	}
	tx, err := store.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	args := []any{input.ClubKey, input.TeamID}
	if input.Action != "release" {
		args = append(args, input.Reason, rivalryAdminActor)
	}
	tag, err := tx.Exec(ctx, statement, args...)
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		return errProductNotFound
	}
	// A decided team is not suggested again; the next maintenance pass agrees.
	if _, err = tx.Exec(ctx, `DELETE FROM football.rivalry_link_suggestions WHERE team_id=$1`, input.TeamID); err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,reason,after)
		VALUES ('BINDING',$1,$2,$3,$4,jsonb_build_object('action',$5::text))`,
		input.ClubKey+"|"+input.TeamID, strings.ToUpper(input.Action), rivalryAdminActor, input.Reason, input.Action)
	if err != nil {
		return err
	}
	return tx.Commit(ctx)
}
