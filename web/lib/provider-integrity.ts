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
  provider: {
    code: string;
    name: string;
    source_type: string;
    control_seq: number;
  };
  permissions: Record<string, { level?: string; reason?: string }>;
  controls: Array<{
    control_id: string;
    channel: string;
    scope_kind: string;
    scope_value: string;
    state: string;
    canonical_level?: string | null;
    model_input_level?: string | null;
    cause: string;
    reason: string;
    created_at: string;
  }>;
  assessments: Array<{
    assessment_id: string;
    mode: string;
    status: string;
    method_version: string;
    started_at: string;
    finished_at?: string | null;
    health?: Record<string, unknown>;
    coverage?: Record<string, unknown>;
  }>;
};

export type ProviderIncidentItem = {
  incident_id: string;
  provider_code: string;
  category: string;
  severity: string;
  current_state: string;
  summary: string;
  detected_at: string;
  resolved_at?: string | null;
};

export type ProviderConflictItem = {
  finding_id: string;
  provider_code: string;
  assessment_id: string;
  category: string;
  severity: string;
  status: string;
  subject_kind: string;
  subject_id: string;
  summary: string;
  created_at: string;
};

export type ProviderRemediationItem = {
  case_id: string;
  provider_code: string;
  incident_id?: string | null;
  action_kind: string;
  status: string;
  reason: string;
  created_at: string;
  completed_at?: string | null;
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
