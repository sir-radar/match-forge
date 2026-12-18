package app

import (
	"context"
	"errors"
	"fmt"
	"slices"

	"github.com/jackc/pgx/v5"
)

// errProviderNotPermitted refuses a single-provider sync whose provider may not
// fetch now. Composite syncs start, and each of their steps skips the provider
// with the same PROVIDER_NOT_PERMITTED status (product/provider_admission.py).
var errProviderNotPermitted = errors.New("PROVIDER_NOT_PERMITTED")

type rowQuerier interface {
	QueryRow(context.Context, string, ...any) pgx.Row
}

// providerFetchLevels reads the effective FETCH level of each registered
// provider in codes. An unregistered provider is absent and passes, as in
// require_provider_permission: its registration decision governs every write.
// param is the query placeholder holding the codes array.
func providerFetchLevels(param string) string {
	return `
	SELECT coalesce(jsonb_object_agg(r.code, p.level), '{}'::jsonb)
	FROM football.providers r
	CROSS JOIN LATERAL football.provider_permission(r.code, 'FETCH', NULL, '{}'::jsonb) p
	WHERE r.code = ANY(` + param + `::text[])`
}

// syncProviders are the providers a single-provider sync type can fetch from,
// derived from syncTypeProviders so newly registered sync providers are included.
var syncProviders = func() []string {
	seen := make(map[string]struct{}, len(syncTypeProviders))
	for _, provider := range syncTypeProviders {
		seen[provider] = struct{}{}
	}
	providers := make([]string, 0, len(seen))
	for provider := range seen {
		providers = append(providers, provider)
	}
	slices.Sort(providers)
	return providers
}()

// syncTypeProviders names the provider of each sync type tied to exactly one.
var syncTypeProviders = map[SyncType]string{
	SyncMVP:                "api_football",
	SyncOpenFootball:       "openfootball",
	SyncFootballDataUK:     "football_data_uk",
	SyncFotMob:             "fotmob",
	SyncPitchAPI:           "pitchapi",
	SyncSoccerwayLive:      "soccerway",
	SyncSoccerwayBackfill:  "soccerway",
	SyncSoccerwayFixtures:  "soccerway",
	SyncSoccerwayStandings: "soccerway",
	SyncSoccerVital:        "soccervital",
	SyncSoccerVitalLive:    "soccervital",
	SyncBTFScores:          "btfscores",
	SyncBTFScoresLive:      "btfscores",
	SyncClubStrength:       "statsultra",
	SyncOptaPowerRankings:  "opta_power_rankings",
}

// syncProvider names the one provider a sync fetches from, or "" for composite
// and provider-neutral types.
func syncProvider(request SyncRequest) string {
	switch request.Type {
	case SyncHistoryBackfill:
		return request.HistoryProvider
	case SyncProviderCoverageAudit, SyncCoverageGapRepair, SyncRetryRecoverableMappings:
		if request.HistoryProvider == "all" {
			return ""
		}
		return request.HistoryProvider
	}
	return syncTypeProviders[request.Type]
}

// fetchPermitted matches ProviderPermission.allows("STAGING_ONLY"): only NONE refuses.
func fetchPermitted(level string) bool {
	return level == "FULL" || level == "CONFIRMED_ONLY" || level == "STAGING_ONLY"
}

func providerNotPermittedReason(provider, level string) string {
	return fmt.Sprintf("Provider %s may not fetch now (FETCH level %s, PROVIDER_NOT_PERMITTED). "+
		"Requests resume once a provider decision permits fetching.", provider, level)
}

func readProviderFetchLevels(ctx context.Context, db rowQuerier, codes []string) (map[string]string, error) {
	levels := map[string]string{}
	if err := db.QueryRow(ctx, providerFetchLevels("$1"), codes).Scan(&levels); err != nil {
		return nil, err
	}
	return levels, nil
}

// withProviderPermission marks a single-provider operation unavailable, with
// the reason, while its provider may not fetch; Start refuses it the same way.
func withProviderPermission(
	operation syncOperationEligibility, kind SyncType, levels map[string]string,
) syncOperationEligibility {
	provider := syncProvider(SyncRequest{Type: kind})
	if level, registered := levels[provider]; provider != "" && registered && !fetchPermitted(level) {
		operation.Eligible, operation.Queues = false, false
		operation.Reason = providerNotPermittedReason(provider, level)
	}
	return operation
}

// requireProviderFetch refuses a sync whose single provider may not fetch now.
func requireProviderFetch(ctx context.Context, db rowQuerier, provider string) error {
	if provider == "" {
		return nil
	}
	levels, err := readProviderFetchLevels(ctx, db, []string{provider})
	if err != nil {
		return err
	}
	if level, registered := levels[provider]; registered && !fetchPermitted(level) {
		return fmt.Errorf("%w: %s", errProviderNotPermitted, providerNotPermittedReason(provider, level))
	}
	return nil
}

// routineStartRefusal is a scheduled start that waits for the next tick: a busy
// lane, or a provider that may not fetch now (Data Sync shows the reason).
func routineStartRefusal(err error) bool {
	return errors.Is(err, errSyncAlreadyRunning) || errors.Is(err, errProviderNotPermitted)
}
