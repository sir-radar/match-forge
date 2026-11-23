-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", "previous_build_compatible": true, "reason": "Adds two new tables only (#505): live score discrepancies held by the cross-provider resolver, and the latest schedule-corroboration outcome per provider competition for Resolution Center. No existing row, write, trigger or function changes; previous builds never read or write them."}
-- +goose Up
-- A live observation the cross-provider resolver refused to apply: it would take
-- a goal back without proof, or a final that a newer in-play clock contradicts
-- (#505). The canonical fixture keeps its state; one row per disagreement, and it
-- is resolved when a later ordered state replaces the one it disputed.
CREATE TABLE football.product_live_score_discrepancies (
    discrepancy_id uuid PRIMARY KEY DEFAULT uuidv7(),
    fixture_id uuid NOT NULL REFERENCES football.product_fixtures (fixture_id),
    kind text NOT NULL CHECK (kind IN ('SCORE_CONFLICT','FINAL_CONTRADICTED')),
    current_provider_code text NOT NULL,
    current_status text NOT NULL,
    current_home_score smallint,
    current_away_score smallint,
    incoming_provider_code text NOT NULL CHECK (incoming_provider_code <> ''),
    incoming_status text NOT NULL,
    incoming_home_score smallint,
    incoming_away_score smallint,
    incoming_source_updated_at timestamptz,
    incoming_snapshot_id uuid NOT NULL REFERENCES football.source_snapshots (id),
    discrepancy_key sha256_hex NOT NULL UNIQUE,
    detected_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    resolved_at timestamptz
);
CREATE INDEX product_live_score_discrepancies_open_idx
    ON football.product_live_score_discrepancies (fixture_id) WHERE resolved_at IS NULL;
CREATE INDEX product_live_score_discrepancies_detected_idx
    ON football.product_live_score_discrepancies (detected_at DESC);

-- The latest schedule-corroboration outcome of one provider competition that
-- names teams of a MatchForge competition with missing finals (#505). Names only
-- proposed it; ALIGNED records what corroboration admitted, and any other reason
-- is an unresolved case in Resolution Center until a later check aligns it.
CREATE TABLE football.product_provider_competition_alignments (
    provider_code text NOT NULL CHECK (provider_code <> ''),
    provider_competition_id text NOT NULL CHECK (provider_competition_id <> ''),
    provider_competition_name text,
    candidate_competition_id uuid REFERENCES football.product_competitions (competition_id),
    status text NOT NULL CHECK (status IN ('ALIGNED','UNRESOLVED','CONFLICTING')),
    reason text NOT NULL CHECK (reason <> ''),
    evidence jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(evidence) = 'object'),
    first_checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (provider_code, provider_competition_id)
);

-- +goose Down
DROP TABLE football.product_provider_competition_alignments;
DROP TABLE football.product_live_score_discrepancies;
