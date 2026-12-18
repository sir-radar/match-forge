package app

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5"
)

type providerIntegrityOverviewItem struct {
	Code               string          `json:"code"`
	Name               string          `json:"name"`
	SourceType         string          `json:"source_type"`
	ControlSeq         int64           `json:"control_seq"`
	FetchLevel         string          `json:"fetch_level"`
	CanonicalLevel     string          `json:"canonical_level"`
	ModelInputLevel    string          `json:"model_input_level"`
	OpenIncidents      int             `json:"open_incidents"`
	LatestAssessmentAt *time.Time      `json:"latest_assessment_at"`
	LatestHealth       json.RawMessage `json:"latest_health"`
	Coverage           json.RawMessage `json:"coverage"`
}

func (application *App) withAdminIntegrityRead(
	response http.ResponseWriter,
	request *http.Request,
	fn func(context.Context, pgx.Tx) (any, error),
) {
	response.Header().Set("Cache-Control", "private, no-store")
	store, ok := application.product.(*PostgresProductStore)
	if !ok {
		application.publicError(response, http.StatusServiceUnavailable, "provider integrity store unavailable")
		return
	}
	tx, err := store.pool.BeginTx(request.Context(), pgx.TxOptions{
		IsoLevel:   pgx.RepeatableRead,
		AccessMode: pgx.ReadOnly,
	})
	if err != nil {
		application.respondProduct(response, nil, err)
		return
	}
	defer func() { _ = tx.Rollback(request.Context()) }()
	payload, err := fn(request.Context(), tx)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			application.publicError(response, http.StatusNotFound, "not found")
			return
		}
		application.respondProduct(response, nil, err)
		return
	}
	application.writeJSON(response, http.StatusOK, payload)
}

func (application *App) getAdminProviders(response http.ResponseWriter, request *http.Request) {
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		rows, err := tx.Query(ctx, `
			SELECT p.code, p.name, p.source_type, p.control_seq,
			       fp.level, cp.level, mp.level,
			       (SELECT count(*) FROM football.provider_integrity_incidents i
			         WHERE i.provider_code = p.code AND i.current_state <> 'RESOLVED'),
			       a.finished_at,
			       coalesce(a.health, '{}'::jsonb),
			       coalesce(a.coverage, '{}'::jsonb)
			FROM football.providers p
			CROSS JOIN LATERAL football.provider_permission(p.code, 'FETCH', NULL, '{}'::jsonb) fp
			CROSS JOIN LATERAL football.provider_permission(p.code, 'CANONICAL', NULL, '{}'::jsonb) cp
			CROSS JOIN LATERAL football.provider_permission(p.code, 'MODEL_INPUT', NULL, '{}'::jsonb) mp
			LEFT JOIN LATERAL (
				SELECT finished_at, health, coverage
				FROM football.provider_integrity_assessments
				WHERE provider_code = p.code AND status = 'COMPLETED'
				ORDER BY finished_at DESC NULLS LAST, started_at DESC LIMIT 1
			) a ON true
			ORDER BY p.code`)
		if err != nil {
			return nil, err
		}
		defer rows.Close()
		items := make([]providerIntegrityOverviewItem, 0)
		for rows.Next() {
			var item providerIntegrityOverviewItem
			if err := rows.Scan(
				&item.Code, &item.Name, &item.SourceType, &item.ControlSeq,
				&item.FetchLevel, &item.CanonicalLevel, &item.ModelInputLevel,
				&item.OpenIncidents, &item.LatestAssessmentAt, &item.LatestHealth, &item.Coverage,
			); err != nil {
				return nil, err
			}
			items = append(items, item)
		}
		return map[string]any{"providers": items}, rows.Err()
	})
}

func (application *App) getAdminProviderDetail(response http.ResponseWriter, request *http.Request) {
	code := request.PathValue("code")
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var name, sourceType, approvedRev string
		var controlSeq int64
		var fetchLevel, canonicalLevel, modelInputLevel string
		err := tx.QueryRow(ctx, `
			SELECT p.name, p.source_type, p.control_seq,
			       coalesce((SELECT d.approved_revision FROM football.provider_admission_current d
			                  WHERE d.provider_code = p.code AND d.kind = 'TRUST' AND d.scope_kind = 'PROVIDER'
			                  LIMIT 1), ''),
			       fp.level, cp.level, mp.level
			FROM football.providers p
			CROSS JOIN LATERAL football.provider_permission(p.code, 'FETCH', NULL, '{}'::jsonb) fp
			CROSS JOIN LATERAL football.provider_permission(p.code, 'CANONICAL', NULL, '{}'::jsonb) cp
			CROSS JOIN LATERAL football.provider_permission(p.code, 'MODEL_INPUT', NULL, '{}'::jsonb) mp
			WHERE p.code = $1`, code).Scan(
			&name, &sourceType, &controlSeq, &approvedRev,
			&fetchLevel, &canonicalLevel, &modelInputLevel,
		)
		if err != nil {
			return nil, err
		}
		var decisions json.RawMessage
		if err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(jsonb_build_object(
				'decision_id', decision_id, 'kind', kind, 'channel', channel,
				'scope_kind', scope_kind, 'scope_value', scope_value, 'state', state,
				'canonical_level', canonical_level, 'model_input_level', model_input_level,
				'cause', cause, 'origin', origin, 'actor', actor, 'reason', reason,
				'decided_at', decided_at, 'control_seq', control_seq
			) ORDER BY kind, scope_kind, scope_value), '[]'::jsonb)
			FROM football.provider_admission_current WHERE provider_code = $1`, code).Scan(&decisions); err != nil {
			return nil, err
		}
		return map[string]any{
			"code": code, "name": name, "source_type": sourceType,
			"control_seq": controlSeq, "approved_revision": approvedRev,
			"effective": map[string]string{
				"fetch": fetchLevel, "canonical": canonicalLevel, "model_input": modelInputLevel,
			},
			"decisions": decisions,
		}, nil
	})
}

func (application *App) getAdminProviderMetrics(response http.ResponseWriter, request *http.Request) {
	code := request.PathValue("code")
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var payload json.RawMessage
		err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(jsonb_build_object(
				'assessment_id', assessment_id, 'kind', kind, 'policy_version', policy_version,
				'population_count', population_count, 'outcome_counts', outcome_counts,
				'flag_counts', flag_counts, 'coverage', coverage, 'health', health,
				'finished_at', finished_at
			) ORDER BY finished_at DESC NULLS LAST), '[]'::jsonb)
			FROM football.provider_integrity_assessments
			WHERE provider_code = $1 AND status = 'COMPLETED'
			LIMIT 20`, code).Scan(&payload)
		return map[string]any{"provider": code, "assessments": payload}, err
	})
}

func (application *App) getAdminProviderFindings(response http.ResponseWriter, request *http.Request) {
	code := request.PathValue("code")
	limit := 50
	if raw := request.URL.Query().Get("page_size"); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 && n <= 200 {
			limit = n
		}
	}
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var payload json.RawMessage
		err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb)
			FROM (
				SELECT f.finding_id, f.assessment_id, f.subject_kind, f.subject_id,
				       f.fixture_id, f.provider_native_id, f.scope_key, f.check_code,
				       f.outcome, f.flags, f.field, f.stored_value, f.raw_value,
				       f.status, f.status_reason, f.root_cause_layer, f.root_cause_key,
				       f.impact_status, f.created_at
				FROM football.provider_integrity_findings f
				JOIN football.provider_integrity_assessments a ON a.assessment_id = f.assessment_id
				WHERE a.provider_code = $1
				ORDER BY f.created_at DESC
				LIMIT $2
			) t`, code, limit).Scan(&payload)
		return map[string]any{"provider": code, "findings": payload}, err
	})
}

func (application *App) getAdminProviderHistory(response http.ResponseWriter, request *http.Request) {
	code := request.PathValue("code")
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var decisions, events json.RawMessage
		if err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb)
			FROM (
				SELECT decision_id, kind, channel, scope_kind, scope_value, state,
				       canonical_level, model_input_level, cause, origin, actor, reason,
				       control_seq, decided_at
				FROM football.provider_admission_decisions
				WHERE provider_code = $1
				ORDER BY decided_at DESC LIMIT 100
			) t`, code).Scan(&decisions); err != nil {
			return nil, err
		}
		if err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb)
			FROM (
				SELECT e.event_id, e.incident_id, e.kind, e.actor, e.reason,
				       e.evidence, e.created_at
				FROM football.provider_integrity_incident_events e
				JOIN football.provider_integrity_incidents i ON i.incident_id = e.incident_id
				WHERE i.provider_code = $1
				ORDER BY e.created_at DESC LIMIT 100
			) t`, code).Scan(&events); err != nil {
			return nil, err
		}
		return map[string]any{"provider": code, "decisions": decisions, "incident_events": events}, nil
	})
}

func (application *App) getAdminProviderReinstatement(response http.ResponseWriter, request *http.Request) {
	code := request.PathValue("code")
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var openIncidents, linkedIncidents int
		var controlSeq int64
		if err := tx.QueryRow(ctx, `SELECT control_seq FROM football.providers WHERE code = $1`, code).Scan(&controlSeq); err != nil {
			return nil, err
		}
		if err := tx.QueryRow(ctx, `
			SELECT count(*) FILTER (WHERE current_state <> 'RESOLVED'), count(*)
			FROM football.provider_integrity_incidents WHERE provider_code = $1`,
			code).Scan(&openIncidents, &linkedIncidents); err != nil {
			return nil, err
		}
		var trialCount int
		if err := tx.QueryRow(ctx, `
			SELECT count(*) FROM football.provider_integrity_assessments a
			WHERE a.provider_code = $1 AND a.kind = 'TRIAL' AND a.status = 'COMPLETED'
			  AND NOT EXISTS (
			      SELECT 1 FROM football.provider_integrity_findings f
			      WHERE f.assessment_id = a.assessment_id AND f.status IN ('CONFIRMED', 'SUSPECTED')
			  )`, code).Scan(&trialCount); err != nil {
			return nil, err
		}
		return map[string]any{
			"provider": code, "control_seq": controlSeq,
			"requirements": []map[string]any{
				{"key": "linked_incidents_exist", "met": linkedIncidents > 0, "count": linkedIncidents},
				{"key": "all_incidents_resolved", "met": linkedIncidents > 0 && openIncidents == 0, "open": openIncidents},
				{"key": "clean_trial_assessment", "met": trialCount > 0, "count": trialCount},
			},
		}, nil
	})
}

func (application *App) getAdminProviderConflicts(response http.ResponseWriter, request *http.Request) {
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var payload json.RawMessage
		err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb)
			FROM (
				SELECT fixture_id, home_score, away_score, disagreeing_finals
				FROM football.product_result_disputes
				LIMIT 100
			) t`).Scan(&payload)
		return map[string]any{"conflicts": payload}, err
	})
}

func (application *App) getAdminProviderIncidents(response http.ResponseWriter, request *http.Request) {
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var payload json.RawMessage
		err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb)
			FROM (
				SELECT incident_id, provider_code, root_cause_key, scope_kind, scope_value,
				       severity, policy_version, current_state, acknowledged_at, opened_at, updated_at
				FROM football.provider_integrity_incidents
				ORDER BY opened_at DESC LIMIT 100
			) t`).Scan(&payload)
		return map[string]any{"incidents": payload}, err
	})
}

func (application *App) getAdminProviderIncidentDetail(response http.ResponseWriter, request *http.Request) {
	id := request.PathValue("id")
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var incident, events json.RawMessage
		if err := tx.QueryRow(ctx, `
			SELECT row_to_json(i) FROM football.provider_integrity_incidents i WHERE i.incident_id = $1::uuid`,
			id).Scan(&incident); err != nil {
			return nil, err
		}
		if err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(e) ORDER BY e.created_at, e.event_id), '[]'::jsonb)
			FROM football.provider_integrity_incident_events e WHERE e.incident_id = $1::uuid`,
			id).Scan(&events); err != nil {
			return nil, err
		}
		return map[string]any{"incident": incident, "events": events}, nil
	})
}

func (application *App) getAdminProviderIncidentImpact(response http.ResponseWriter, request *http.Request) {
	id := request.PathValue("id")
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var payload json.RawMessage
		err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(f) ORDER BY f.created_at DESC), '[]'::jsonb)
			FROM football.provider_integrity_findings f WHERE f.incident_id = $1::uuid`,
			id).Scan(&payload)
		return map[string]any{"incident_id": id, "impact": payload}, err
	})
}

func (application *App) getAdminProviderRemediation(response http.ResponseWriter, request *http.Request) {
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var receipts, manifests json.RawMessage
		if err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb)
			FROM (
				SELECT e.event_id, e.incident_id, i.provider_code, e.kind, e.actor,
				       e.reason, e.evidence, e.created_at
				FROM football.provider_integrity_incident_events e
				JOIN football.provider_integrity_incidents i ON i.incident_id = e.incident_id
				WHERE e.kind IN ('REMEDIATION_PLANNED', 'REMEDIATION_STARTED', 'REMEDIATION_EXECUTED')
				ORDER BY e.created_at DESC LIMIT 100
			) t`).Scan(&receipts); err != nil {
			return nil, err
		}
		if err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(m)), '[]'::jsonb)
			FROM (
				SELECT manifest_sha256, status, fixture_count, created_at, executed_at
				FROM football.fixture_deletion_manifests
				ORDER BY created_at DESC LIMIT 50
			) m`).Scan(&manifests); err != nil {
			return nil, err
		}
		return map[string]any{"events": receipts, "deletion_manifests": manifests}, nil
	})
}

func (application *App) getAdminProviderIntegrityAlerts(response http.ResponseWriter, request *http.Request) {
	application.withAdminIntegrityRead(response, request, func(ctx context.Context, tx pgx.Tx) (any, error) {
		var payload json.RawMessage
		err := tx.QueryRow(ctx, `
			SELECT coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb)
			FROM (
				SELECT incident_id, provider_code, root_cause_key, scope_kind, scope_value,
				       severity, current_state, acknowledged_at, opened_at
				FROM football.provider_integrity_incidents
				WHERE current_state <> 'RESOLVED'
				ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1
				                       WHEN 'MEDIUM' THEN 2 ELSE 3 END, opened_at
			) t`).Scan(&payload)
		return map[string]any{"alerts": payload}, err
	})
}
