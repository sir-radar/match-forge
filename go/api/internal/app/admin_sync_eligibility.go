package app

import (
	"context"
	"slices"
	"time"
)

type syncLaneClaim struct {
	Lane   string   `json:"lane"`
	RunID  string   `json:"run_id"`
	Type   SyncType `json:"sync_type"`
	Status string   `json:"status"`
}

type syncOperationEligibility struct {
	Lanes     []string        `json:"lanes"`
	Conflicts []syncLaneClaim `json:"conflicts"`
	Eligible  bool            `json:"eligible"`
	Queues    bool            `json:"queues"`
	Reason    string          `json:"reason,omitempty"`
}

type syncEligibility struct {
	Operations map[SyncType]syncOperationEligibility `json:"operations"`
	Claims     []syncLaneClaim                       `json:"claims"`
}

type syncEligibilityReader interface {
	Eligibility(context.Context) (syncEligibility, error)
}

// Read the same parameter-aware lane function and live claims that enforce
// admission. Scope-specific retries carry their own lanes in the run record.
func (runner *CommandSyncRunner) Eligibility(ctx context.Context) (syncEligibility, error) {
	var snapshot struct {
		Lanes           map[SyncType][]string `json:"lanes"`
		Claims          []syncLaneClaim       `json:"claims"`
		QueueReady      bool                  `json:"queue_ready"`
		RetryAt         *time.Time            `json:"retry_at"`
		ProviderRetryAt *time.Time            `json:"provider_retry_at"`
		ProviderLevels  map[string]string     `json:"provider_levels"`
	}
	types := append(append([]SyncType{}, historySyncTypes...), SyncOfficialSources, SyncManualBackup)
	err := runner.pool.QueryRow(ctx, `
		SELECT jsonb_build_object(
			'lanes', (SELECT jsonb_object_agg(t,football.sync_run_lanes(t,'{}'))
			          FROM unnest($2::text[]) AS t),
			'claims', coalesce((
				SELECT jsonb_agg(jsonb_build_object('lane',c.lane,'run_id',r.run_id,
				    'sync_type',r.sync_type,'status',r.status) ORDER BY c.lane)
				FROM football.product_sync_run_lane_claims c
				JOIN football.product_sync_runs r USING (run_id)
			),'[]'::jsonb),
			'queue_ready', to_regclass('football.product_sync_runs_soccerway_waiting') IS NOT NULL,
			'retry_at', (SELECT retry_at FROM (`+soccerwayBackfillRetryAt+`) retry
			             WHERE retry_at > clock_timestamp()),
            'provider_retry_at', (SELECT retry_at FROM (`+soccerwayProviderRetryAt+`) AS retry(retry_at)
                                  WHERE retry_at > clock_timestamp()),
			'provider_levels', (`+providerFetchLevels("$3")+`)
		)`, int64(soccerwayBackfillCooldown/time.Second), types, syncProviders).Scan(&snapshot)
	if err != nil {
		return syncEligibility{}, err
	}
	result := syncEligibility{Operations: make(map[SyncType]syncOperationEligibility), Claims: snapshot.Claims}
	for kind, lanes := range snapshot.Lanes {
		operation := operationEligibility(lanes, snapshot.Claims, isSoccerwaySync(kind), snapshot.QueueReady)
		operation = withProviderPermission(operation, kind, snapshot.ProviderLevels)
		if operation.Queues && operation.Reason == "" && snapshot.ProviderRetryAt != nil {
			operation.Reason = "Soccerway requests are deferred until " + snapshot.ProviderRetryAt.UTC().Format("15:04:05 UTC on 2 Jan") + ". Requests can queue."
		} else if kind == SyncSoccerwayBackfill && operation.Queues && operation.Reason == "" && snapshot.RetryAt != nil {
			operation.Reason = "Soccerway backfill is cooling down until " + snapshot.RetryAt.UTC().Format("15:04:05 UTC on 2 Jan") + ". Requests can queue."
		}
		result.Operations[kind] = operation
	}
	return result, nil
}

func operationEligibility(lanes []string, claims []syncLaneClaim, soccerway, queueReady bool) syncOperationEligibility {
	operation := syncOperationEligibility{
		Lanes: lanes, Conflicts: []syncLaneClaim{}, Queues: soccerway && queueReady,
	}
	for _, claim := range claims {
		if slices.Contains(lanes, claim.Lane) {
			operation.Conflicts = append(operation.Conflicts, claim)
		}
	}
	switch {
	case len(lanes) == 0:
		operation.Lanes = []string{}
		operation.Reason = "This operation has no configured execution lane."
	case soccerway && !queueReady:
		operation.Reason = "The Soccerway queue migration is required."
	case len(operation.Conflicts) > 0:
		operation.Eligible = operation.Queues
		if operation.Queues {
			claim := operation.Conflicts[0]
			operation.Reason = "Request will queue behind " + string(claim.Type) + " (" + shortRunID(claim.RunID) + ") and start automatically when the lane clears."
		} else {
			operation.Reason = "Another operation is using the required execution lane."
		}
	default:
		operation.Eligible = true
	}
	return operation
}
