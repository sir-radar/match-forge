package app

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

// External Predictions shows the whole selected scope without page controls.
// The browser reads it in bounded chunks: each chunk is the next rows after a
// keyset cursor in the archive order (prediction date, collection time and
// prediction id, newest first), limited to predictions collected at or before
// the first chunk's snapshot time. Predictions collected later never shift,
// repeat or skip rows of an open read, and the total stays the same across its
// chunks. A chunk shows each prediction's current settlement, which can be newer
// than the snapshot; committed prediction events refresh it.

// ExternalPredictionChunk carries one bounded part of the selected scope.
type ExternalPredictionChunk struct {
	Size  int
	After *externalPredictionCursor
	AsOf  time.Time
	Total int
	Next  *string
}

type externalPredictionCursor struct {
	PredictionDate string
	CollectedAt    time.Time
	PredictionID   string
}

const (
	minExternalChunk          = 10
	maxExternalChunk          = 500
	defaultDedicatedChunkSize = 100
)

var (
	dedicatedExternalSources = []string{"predictz", "soccervital", "eaglepredict", "statarea", "btfstats"}
	overviewExcludedSources  = dedicatedExternalSources
)

func mergeExcludedSources(existing, required []string) []string {
	seen := make(map[string]struct{}, len(existing)+len(required))
	out := make([]string, 0, len(existing)+len(required))
	for _, list := range [][]string{existing, required} {
		for _, code := range list {
			if code == "" {
				continue
			}
			if _, ok := seen[code]; ok {
				continue
			}
			seen[code] = struct{}{}
			out = append(out, code)
		}
	}
	return out
}

var errInvalidExternalCursor = errors.New("invalid cursor")

func encodeExternalCursor(item ExternalPrediction) string {
	raw := item.PredictionDate + "|" + item.CollectedAt.UTC().Format(time.RFC3339Nano) + "|" + item.ID
	return base64.RawURLEncoding.EncodeToString([]byte(raw))
}

func decodeExternalCursor(value string) (*externalPredictionCursor, error) {
	raw, err := base64.RawURLEncoding.DecodeString(value)
	parts := strings.Split(string(raw), "|")
	if err != nil || len(parts) != 3 {
		return nil, errInvalidExternalCursor
	}
	if _, err = time.Parse("2006-01-02", parts[0]); err != nil {
		return nil, errInvalidExternalCursor
	}
	collected, err := time.Parse(time.RFC3339Nano, parts[1])
	if err != nil || !canonicalIDPattern.MatchString(parts[2]) {
		return nil, errInvalidExternalCursor
	}
	return &externalPredictionCursor{PredictionDate: parts[0], CollectedAt: collected, PredictionID: parts[2]}, nil
}

// parseExternalChunk reads limit, cursor and as_of. Without limit the archive
// keeps its earlier single-response behaviour. A cursor needs the as_of of the
// read it continues.
func parseExternalChunk(request *http.Request) (*ExternalPredictionChunk, error) {
	query := request.URL.Query()
	if query.Get("limit") == "" {
		if query.Get("cursor") != "" || query.Get("as_of") != "" {
			return nil, errors.New("cursor and as_of require limit")
		}
		return nil, nil
	}
	size, err := strconv.Atoi(query.Get("limit"))
	if err != nil || size < minExternalChunk || size > maxExternalChunk {
		return nil, fmt.Errorf("limit must be between %d and %d", minExternalChunk, maxExternalChunk)
	}
	chunk := &ExternalPredictionChunk{Size: size}
	return chunk, parseExternalChunkPosition(query.Get("as_of"), query.Get("cursor"), chunk)
}

func parseExternalChunkPosition(asOf, cursor string, chunk *ExternalPredictionChunk) error {
	var err error
	if asOf != "" {
		if chunk.AsOf, err = time.Parse(time.RFC3339Nano, asOf); err != nil || chunk.AsOf.After(time.Now().Add(time.Minute)) {
			return errors.New("as_of must be an RFC 3339 time that is not in the future")
		}
	}
	if cursor == "" {
		return nil
	}
	if chunk.AsOf.IsZero() {
		return errors.New("cursor requires the as_of of its first chunk")
	}
	chunk.After, err = decodeExternalCursor(cursor)
	return err
}

// readExternalArchiveChunk reads one chunk; only the first chunk carries the
// consensus and source summaries, which describe the whole current scope.
func readExternalArchiveChunk(ctx context.Context, tx pgx.Tx, filters ExternalPredictionFilters) (ExternalPredictionPage, error) {
	chunk := *filters.Chunk
	query, args := filteredExternalPredictionsLight(filters)
	query, args, err := readExternalSnapshot(ctx, tx, &chunk, query, args)
	if err != nil {
		return ExternalPredictionPage{}, err
	}
	if chunk.After != nil {
		args = append(args, chunk.After.PredictionDate, chunk.After.CollectedAt, chunk.After.PredictionID)
		query += fmt.Sprintf(" AND (ep.prediction_date,ep.collected_at,ep.prediction_id)<($%d::date,$%d,$%d::uuid)",
			len(args)-2, len(args)-1, len(args))
	}
	items, err := externalPredictionRows(ctx, tx, query, args, nil, chunk.Size+1, filters.Archive)
	if err != nil {
		return ExternalPredictionPage{}, err
	}
	if len(items) > chunk.Size {
		items = items[:chunk.Size]
		next := encodeExternalCursor(items[len(items)-1])
		chunk.Next = &next
	}
	page := ExternalPredictionPage{Predictions: items, Chunk: &chunk}
	if chunk.After == nil {
		if err := readExternalScopeSummary(ctx, tx, filters, &page); err != nil {
			return ExternalPredictionPage{}, err
		}
	}
	return page, tx.Commit(ctx)
}

// readExternalSnapshot sets the chunk's snapshot time and total, and limits the
// query to that snapshot.
func readExternalSnapshot(ctx context.Context, tx pgx.Tx, chunk *ExternalPredictionChunk, query string, args []any) (string, []any, error) {
	if chunk.AsOf.IsZero() {
		// The snapshot covers every row in scope now, including one stamped
		// later than this read, so the same scan also gives the total.
		err := tx.QueryRow(ctx, "SELECT GREATEST(transaction_timestamp(),max(ep.collected_at)),count(*)"+query, args...).Scan(&chunk.AsOf, &chunk.Total)
		return query, args, err
	}
	args = append(args, chunk.AsOf)
	query += fmt.Sprintf(" AND ep.collected_at<=$%d", len(args))
	err := tx.QueryRow(ctx, "SELECT count(*)"+query, args...).Scan(&chunk.Total)
	return query, args, err
}

// readExternalScopeSummary adds the first chunk's source counts and consensus. The
// consensus is last because its time limit lasts until the transaction ends.
func readExternalScopeSummary(ctx context.Context, tx pgx.Tx, filters ExternalPredictionFilters, page *ExternalPredictionPage) error {
	var err error
	if filters.IncludeSources {
		if page.Sources, err = readExternalSourceSummaries(ctx, tx, filters); err != nil {
			return err
		}
	}
	page.Consensus = []ExternalConsensus{}
	if filters.SkipConsensus || filters.Source != "" {
		return nil
	}
	filters.Archive = false
	consensus, available, err := readOptionalConsensus(ctx, tx, filters, externalConsensusTimeout)
	if err != nil {
		return err
	}
	page.Consensus, page.ConsensusUnavailable = consensus, !available
	return nil
}
