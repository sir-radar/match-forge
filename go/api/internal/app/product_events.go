package app

import (
	"context"
	"encoding/json"
	"errors"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Committed product events (product-event-v1). Offsets are gapless and ordered
// per scope; see football.publish_product_events.

const (
	adminSyncScope       = "admin:sync"
	maxEventScopes       = 8
	eventBatchLimit      = 500
	checkpointVersion    = "v1"
	productEventsChannel = "matchforge_product_events"
)

var eventScopePattern = regexp.MustCompile(`^(fixtures:[0-9]{4}-[0-9]{2}-[0-9]{2}|reports|predictions|admin:sync)$`)

var errInvalidEventScope = errors.New("invalid event scope")

// ProductEvent is one committed change as sent to browsers.
type ProductEvent struct {
	SchemaVersion   int             `json:"schema_version"`
	ChangeID        string          `json:"change_id"`
	Scope           string          `json:"scope"`
	Offset          int64           `json:"offset"`
	EntityType      string          `json:"entity_type"`
	EntityID        string          `json:"entity_id"`
	Version         int64           `json:"version"`
	PreviousVersion *int64          `json:"previous_version"`
	Changes         []string        `json:"changes"`
	Invalidates     []string        `json:"invalidates"`
	Payload         json.RawMessage `json:"payload"`
	PublishedAt     time.Time       `json:"published_at"`
}

// eventStreamHead is a scope's latest committed offset and pruned prefix.
type eventStreamHead struct {
	Head          int64
	RetainedAfter int64
}

// parseEventScopes returns sorted, unique scopes. Admin scopes need admin access.
func parseEventScopes(value string, admin bool) ([]string, error) {
	scopes := []string{}
	for _, scope := range strings.Split(value, ",") {
		scope = strings.TrimSpace(scope)
		if !eventScopePattern.MatchString(scope) || (scope == adminSyncScope && !admin) {
			return nil, errInvalidEventScope
		}
		if day, found := strings.CutPrefix(scope, "fixtures:"); found {
			if _, err := time.Parse("2006-01-02", day); err != nil {
				return nil, errInvalidEventScope
			}
		}
		if !slices.Contains(scopes, scope) {
			scopes = append(scopes, scope)
		}
	}
	if len(scopes) == 0 || len(scopes) > maxEventScopes {
		return nil, errInvalidEventScope
	}
	slices.Sort(scopes)
	return scopes, nil
}

// parseCheckpoint reads "v1;scope=offset;...". Scopes outside the requested set
// are ignored, so a resume token can never widen a subscription.
func parseCheckpoint(value string, scopes []string) (map[string]int64, error) {
	offsets := map[string]int64{}
	if value == "" {
		return offsets, nil
	}
	parts := strings.Split(value, ";")
	if len(value) > 512 || parts[0] != checkpointVersion {
		return nil, errInvalidEventScope
	}
	for _, part := range parts[1:] {
		scope, offset, found := strings.Cut(part, "=")
		parsed, err := strconv.ParseInt(offset, 10, 64)
		if !found || err != nil || parsed < 0 || !eventScopePattern.MatchString(scope) {
			return nil, errInvalidEventScope
		}
		if slices.Contains(scopes, scope) {
			offsets[scope] = parsed
		}
	}
	return offsets, nil
}

func formatCheckpoint(scopes []string, offsets map[string]int64) string {
	var builder strings.Builder
	builder.WriteString(checkpointVersion)
	for _, scope := range scopes {
		builder.WriteString(";" + scope + "=" + strconv.FormatInt(offsets[scope], 10))
	}
	return builder.String()
}

type eventQuerier interface {
	Query(context.Context, string, ...any) (pgx.Rows, error)
}

// readEventHeads reads scope heads; an unknown scope has published nothing.
func readEventHeads(ctx context.Context, querier eventQuerier, scopes []string) (map[string]eventStreamHead, error) {
	heads := make(map[string]eventStreamHead, len(scopes))
	for _, scope := range scopes {
		heads[scope] = eventStreamHead{}
	}
	rows, err := querier.Query(ctx, `SELECT scope, head_offset, retained_after
		FROM football.product_event_streams WHERE scope = ANY($1)`, scopes)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var scope string
		var head eventStreamHead
		if err := rows.Scan(&scope, &head.Head, &head.RetainedAfter); err != nil {
			return nil, err
		}
		heads[scope] = head
	}
	return heads, rows.Err()
}

// readEventCheckpoint returns the committed checkpoint for scopes, read with
// the caller's snapshot.
func readEventCheckpoint(ctx context.Context, querier eventQuerier, scopes []string) (string, error) {
	heads, err := readEventHeads(ctx, querier, scopes)
	if err != nil {
		return "", err
	}
	offsets := make(map[string]int64, len(heads))
	for scope, head := range heads {
		offsets[scope] = head.Head
	}
	return formatCheckpoint(scopes, offsets), nil
}

// productEventLog is the durable replay source.
type productEventLog interface {
	Heads(context.Context, []string) (map[string]eventStreamHead, error)
	After(context.Context, map[string]int64, int) ([]ProductEvent, error)
}

type postgresEventLog struct {
	pool *pgxpool.Pool
}

func (log postgresEventLog) Heads(ctx context.Context, scopes []string) (map[string]eventStreamHead, error) {
	return readEventHeads(ctx, log.pool, scopes)
}

// After returns committed events beyond each cursor, ordered by scope and offset.
func (log postgresEventLog) After(ctx context.Context, cursors map[string]int64, limit int) ([]ProductEvent, error) {
	scopes, offsets := make([]string, 0, len(cursors)), make([]int64, 0, len(cursors))
	for scope, offset := range cursors {
		scopes, offsets = append(scopes, scope), append(offsets, offset)
	}
	rows, err := log.pool.Query(ctx, `
		SELECT e.change_id::text, e.scope, e.stream_offset, e.entity_type, e.entity_id::text,
		       e.entity_version, e.previous_version, e.changes, e.invalidates, e.payload, e.published_at
		FROM unnest($1::text[], $2::bigint[]) cursor(scope, after)
		JOIN football.product_events e ON e.scope = cursor.scope AND e.stream_offset > cursor.after
		ORDER BY e.scope, e.stream_offset LIMIT $3`, scopes, offsets, limit)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (ProductEvent, error) {
		event := ProductEvent{SchemaVersion: 1}
		err := row.Scan(&event.ChangeID, &event.Scope, &event.Offset, &event.EntityType, &event.EntityID,
			&event.Version, &event.PreviousVersion, &event.Changes, &event.Invalidates, &event.Payload,
			&event.PublishedAt)
		return event, err
	})
}

// pruneProductEvents deletes events older than the retention window in bounded batches.
func pruneProductEvents(ctx context.Context, pool *pgxpool.Pool, retain time.Duration, batch int) (int64, error) {
	var removed int64
	err := pool.QueryRow(ctx, `SELECT football.prune_product_events($1::interval, $2)`,
		retain.String(), batch).Scan(&removed)
	return removed, err
}
