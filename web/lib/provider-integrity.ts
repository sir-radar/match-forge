export type ProviderOverviewItem = {
  code: string;
  name: string;
  source_type: string;
  control_seq: number;
  fetch_level: string;
  canonical_level: string;
  model_input_level: string;
  open_incidents: number;
  latest_assessment_at?: string | null;
  latest_health?: Record<string, unknown>;
  coverage?: Record<string, unknown>;
};

export type ProvidersOverviewResponse = {
  providers: ProviderOverviewItem[];
};

export type ProviderDetailResponse = {
  code: string;
  name: string;
  source_type: string;
  control_seq: number;
  approved_revision: string;
  effective: {
    fetch: string;
    canonical: string;
    model_input: string;
  };
  decisions: Array<{
    decision_id: string;
    kind: string;
    channel: string;
    scope_kind: string;
    scope_value: string;
    state: string;
    canonical_level?: string | null;
    model_input_level?: string | null;
    cause: string;
    origin: string;
    actor: string;
    reason: string;
    decided_at: string;
    control_seq: number;
  }>;
};

export type ProviderMetricAssessment = {
  assessment_id: string;
  kind: string;
  policy_version: number;
  population_count?: number | null;
  outcome_counts?: Record<string, unknown>;
  flag_counts?: Record<string, unknown>;
  coverage?: Record<string, unknown>;
  health?: Record<string, unknown>;
  finished_at?: string | null;
};

export type ProviderMetricsResponse = {
  provider: string;
  assessments: ProviderMetricAssessment[];
};

export type ProviderFindingItem = {
  finding_id: string;
  assessment_id: string;
  subject_kind: string;
  subject_id: string;
  fixture_id?: string | null;
  provider_native_id?: string | null;
  scope_key?: string | null;
  check_code: string;
  outcome?: string | null;
  flags?: string[];
  field?: string | null;
  status: string;
  status_reason?: string | null;
  root_cause_layer?: string | null;
  root_cause_key?: string | null;
  impact_status?: string | null;
  created_at: string;
};

export type ProviderConflictItem = {
  fixture_id: string;
  home_score?: number | null;
  away_score?: number | null;
  disagreeing_finals?: unknown;
};

export type ProviderIncidentItem = {
  incident_id: string;
  provider_code: string;
  root_cause_key: string;
  scope_kind: string;
  scope_value: string;
  severity: string;
  policy_version?: number;
  current_state: string;
  acknowledged_at?: string | null;
  opened_at: string;
  updated_at?: string | null;
};

export type ProviderAlertsResponse = {
  alerts: ProviderIncidentItem[];
};

export type ProviderRemediationEvent = {
  event_id: string;
  incident_id: string;
  provider_code: string;
  kind: string;
  actor: string;
  reason: string;
  evidence?: Record<string, unknown>;
  created_at: string;
};

export type ProviderDeletionManifest = {
  manifest_sha256: string;
  status: string;
  fixture_count: number;
  created_at: string;
  executed_at?: string | null;
};

export type ProviderRemediationResponse = {
  events: ProviderRemediationEvent[];
  deletion_manifests: ProviderDeletionManifest[];
};

export type ProviderReinstatementResponse = {
  provider: string;
  control_seq: number;
  requirements: Array<{
    key: string;
    met: boolean;
    count?: number;
    open?: number;
  }>;
};

export async function postProviderIntegrity(path: string, body: object): Promise<Record<string, unknown>> {
  const response = await fetch(`/admin/api/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok) {
    const message = typeof payload.error === "string" ? payload.error : `Request failed (${response.status})`;
    throw new Error(message);
  }
  return payload;
}
