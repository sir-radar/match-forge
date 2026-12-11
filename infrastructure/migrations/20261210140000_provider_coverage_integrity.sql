-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds three new provider-independent coverage audit, gap ledger, and discovery knowledge tables and uses a guarded DO block to grant worker/API role privileges; no existing table, row, write path, or trigger changes."}
-- +goose Up
CREATE TABLE football.product_provider_coverage_audits (
    audit_id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL CHECK (provider_code <> ''),
    scope_from date NOT NULL,
    scope_to date NOT NULL,
    timezone text NOT NULL DEFAULT 'UTC',
    filters jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(filters) = 'object'),
    metrics jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metrics) = 'object'),
    status text NOT NULL CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    sync_run_id uuid,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    duration_seconds double precision,
    CHECK (scope_to >= scope_from)
);

CREATE INDEX product_provider_coverage_audits_provider_idx
    ON football.product_provider_coverage_audits (provider_code, started_at DESC);
CREATE INDEX product_provider_coverage_audits_scope_idx
    ON football.product_provider_coverage_audits (scope_from, scope_to);

CREATE TABLE football.product_provider_coverage_gaps (
    gap_id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL CHECK (provider_code <> ''),
    gap_key text NOT NULL UNIQUE,
    entity_kind text NOT NULL CHECK (entity_kind IN (
        'FIXTURE', 'COMPETITION', 'SEASON', 'STAGE', 'TEAM', 'ALIAS', 'EXTERNAL_PREDICTION'
    )),
    gap_type text NOT NULL CHECK (gap_type IN (
        'LISTED_NOT_ACQUIRED', 'ACQUIRED_UNMAPPED', 'CANONICAL_MISSING_PROVIDER',
        'INCORRECT_MAPPING', 'HELD_RECONCILIATION', 'MISSING_COMPETITION',
        'MISSING_SEASON_STAGE', 'MISSING_TEAM_ALIAS', 'STALE_SCORE_STATUS',
        'UNMATCHED_EXTERNAL_PREDICTION'
    )),
    matchday date,
    country text,
    competition_name text,
    season_label text,
    stage_label text,
    fixture_status text,
    canonical_fixture_id uuid,
    canonical_competition_id uuid,
    provider_match_id text,
    provider_competition_id text,
    status text NOT NULL CHECK (status IN (
        'QUEUED', 'INVESTIGATING', 'RETRYING', 'AWAITING_EVIDENCE',
        'BLOCKED', 'RECOVERED', 'CONFIRMED_NOT_COVERED', 'COVERAGE_UNKNOWN',
        'ENGINEERING_ISSUE'
    )),
    failure_reason text NOT NULL CHECK (failure_reason <> ''),
    next_action text NOT NULL CHECK (next_action <> ''),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evidence) = 'object'),
    attempted_methods text[] NOT NULL DEFAULT ARRAY[]::text[],
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    retry_eligible boolean NOT NULL DEFAULT true,
    next_attempt_at timestamptz,
    first_seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    resolved_at timestamptz,
    last_audit_id uuid REFERENCES football.product_provider_coverage_audits (audit_id)
);

CREATE INDEX product_provider_coverage_gaps_scope_idx
    ON football.product_provider_coverage_gaps (provider_code, status, matchday);
CREATE INDEX product_provider_coverage_gaps_matchday_idx
    ON football.product_provider_coverage_gaps (matchday, provider_code);
CREATE INDEX product_provider_coverage_gaps_open_retry_idx
    ON football.product_provider_coverage_gaps (status, next_attempt_at)
    WHERE resolved_at IS NULL;

CREATE TABLE football.product_provider_discovery_knowledge (
    knowledge_id uuid PRIMARY KEY DEFAULT uuidv7(),
    provider_code text NOT NULL CHECK (provider_code <> ''),
    kind text NOT NULL CHECK (kind IN (
        'ALIAS', 'COMPETITION_ROUTE', 'SEASON_STAGE_ROUTE',
        'STRATEGY', 'NEGATIVE_FINDING', 'ENGINEERING_DIAGNOSTIC'
    )),
    scope_key text NOT NULL CHECK (scope_key <> ''),
    scope_kind text NOT NULL DEFAULT 'COMPETITION',
    payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(payload) = 'object'),
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evidence) = 'object'),
    status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'REVERTED', 'EXPIRED')),
    requalified_count integer NOT NULL DEFAULT 0 CHECK (requalified_count >= 0),
    recovered_count integer NOT NULL DEFAULT 0 CHECK (recovered_count >= 0),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (provider_code, kind, scope_key)
);

-- +goose StatementBegin
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'matchforge_worker') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON
            football.product_provider_coverage_audits,
            football.product_provider_coverage_gaps,
            football.product_provider_discovery_knowledge
        TO matchforge_worker;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'matchforge_api') THEN
        GRANT SELECT ON
            football.product_provider_coverage_audits,
            football.product_provider_coverage_gaps,
            football.product_provider_discovery_knowledge
        TO matchforge_api;
    END IF;
END
$$;
-- +goose StatementEnd

-- +goose Down
DROP TABLE football.product_provider_discovery_knowledge;
DROP TABLE football.product_provider_coverage_gaps;
DROP TABLE football.product_provider_coverage_audits;
