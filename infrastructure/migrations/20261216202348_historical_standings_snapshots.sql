-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds append-only football.product_standings_snapshots and football.product_standings_snapshot_entries tables with CHECK, UNIQUE, FOREIGN KEY constraints and immutability triggers. Existing football.product_standings and all previous-build reads/writes are untouched."}
-- +goose Up

CREATE TABLE football.product_standings_snapshots (
    snapshot_id uuid PRIMARY KEY DEFAULT uuidv7(),
    competition_id uuid NOT NULL REFERENCES football.product_competitions (competition_id),
    season_label text NOT NULL CHECK (season_label <> ''),
    stage text NOT NULL DEFAULT '',
    group_name text NOT NULL DEFAULT '',
    source_provider_code text NOT NULL CHECK (source_provider_code <> ''),
    source_kind text NOT NULL DEFAULT 'PROVIDER_OBSERVED'
        CHECK (source_kind IN ('PROVIDER_OBSERVED', 'RECONSTRUCTED')),
    source_snapshot_id uuid REFERENCES football.source_snapshots (id),
    captured_at timestamptz NOT NULL,
    provider_updated_at timestamptz,
    validation_status text NOT NULL CHECK (validation_status IN ('COMPLETE', 'INCOMPLETE', 'INVALID')),
    team_count smallint NOT NULL CHECK (team_count >= 0),
    content_sha256 football.sha256_hex NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE football.product_standings_snapshot_entries (
    snapshot_id uuid NOT NULL
        REFERENCES football.product_standings_snapshots (snapshot_id) ON DELETE CASCADE,
    team_id uuid NOT NULL REFERENCES football.product_teams (team_id),
    position smallint NOT NULL CHECK (position > 0),
    played smallint NOT NULL CHECK (played >= 0),
    won smallint NOT NULL CHECK (won >= 0),
    drawn smallint NOT NULL CHECK (drawn >= 0),
    lost smallint NOT NULL CHECK (lost >= 0),
    goals_for smallint NOT NULL CHECK (goals_for >= 0),
    goals_against smallint NOT NULL CHECK (goals_against >= 0),
    goal_difference smallint NOT NULL,
    points smallint NOT NULL CHECK (points >= 0),
    provider_updated_at timestamptz,
    PRIMARY KEY (snapshot_id, team_id),
    UNIQUE (snapshot_id, position)
);

CREATE INDEX product_standings_snapshots_lookup_idx
    ON football.product_standings_snapshots (
        competition_id, source_kind, validation_status, captured_at DESC
    )
    INCLUDE (season_label, stage, group_name, source_provider_code, team_count);

CREATE UNIQUE INDEX product_standings_snapshots_source_scope_uidx
    ON football.product_standings_snapshots (
        source_snapshot_id, competition_id, season_label, stage, group_name
    )
    WHERE source_snapshot_id IS NOT NULL;

CREATE UNIQUE INDEX product_standings_snapshots_content_dedup_uidx
    ON football.product_standings_snapshots (
        competition_id,
        season_label,
        stage,
        group_name,
        source_provider_code,
        source_kind,
        captured_at,
        content_sha256
    );

-- +goose StatementBegin
CREATE FUNCTION football.prevent_standings_snapshot_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.validation_status = 'COMPLETE' THEN
        RAISE EXCEPTION 'accepted standings snapshots are immutable';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER product_standings_snapshots_immutable_trg
    BEFORE UPDATE ON football.product_standings_snapshots
    FOR EACH ROW
    EXECUTE FUNCTION football.prevent_standings_snapshot_mutation();

-- +goose StatementBegin
CREATE FUNCTION football.prevent_standings_snapshot_entry_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM football.product_standings_snapshots s
        WHERE s.snapshot_id = OLD.snapshot_id
          AND s.validation_status = 'COMPLETE'
    ) THEN
        RAISE EXCEPTION 'accepted standings snapshot entries are immutable';
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER product_standings_snapshot_entries_immutable_trg
    BEFORE UPDATE ON football.product_standings_snapshot_entries
    FOR EACH ROW
    EXECUTE FUNCTION football.prevent_standings_snapshot_entry_mutation();

-- +goose Down

DROP TRIGGER product_standings_snapshot_entries_immutable_trg
    ON football.product_standings_snapshot_entries;
DROP FUNCTION football.prevent_standings_snapshot_entry_mutation();

DROP TRIGGER product_standings_snapshots_immutable_trg
    ON football.product_standings_snapshots;
DROP FUNCTION football.prevent_standings_snapshot_mutation();

DROP TABLE football.product_standings_snapshot_entries;
DROP TABLE football.product_standings_snapshots;
