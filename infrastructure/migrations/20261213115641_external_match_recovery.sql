-- matchforge-release: {"effect": "BEHAVIOR_CHANGE", "previous_build_compatible": true, "reason": "Adds the empty table football.external_match_recovery, the retry state of external predictions that no fixture matches or several do. It also builds a partial index on product_provider_fixture_observations (kickoff_at) for observations not yet admitted, which recovery reads by day: without it every lookup scanned the 463 MB table (6 s per day, 13 December 2026). The release agent applies migrations with writers fenced, so a plain build blocks nothing a concurrent build would spare (as 20261207010000). No existing view, function, trigger or row changes, and the previous build never reads or writes the table."}
-- +goose Up

-- One row per external prediction whose current match decision is open (#1207). The
-- decision itself stays in external_prediction_context_matches; this row only says what
-- was tried, why the case is still open and when to look again. An attempt is counted,
-- and its next time set, before its work starts, so an interrupted run never repeats
-- one case in a loop. signature identifies the facts the attempts were made against
-- (reason, candidates, provider permissions): when they change, the case is due again.
CREATE TABLE football.external_match_recovery (
    prediction_id uuid PRIMARY KEY REFERENCES football.external_predictions (prediction_id),
    category text NOT NULL CHECK (category IN ('AMBIGUOUS', 'MISSING', 'MISMATCH')),
    signature text NOT NULL CHECK (signature <> ''),
    state text NOT NULL DEFAULT 'PENDING'
        CHECK (state IN ('PENDING', 'WAITING', 'NEEDS_REVIEW', 'HELD', 'RESOLVED')),
    cause text CHECK (cause <> ''),
    detail jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_attempt_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (state IN ('PENDING', 'RESOLVED') OR cause IS NOT NULL)
);
CREATE INDEX external_match_recovery_due
    ON football.external_match_recovery (next_attempt_at)
    WHERE state IN ('PENDING', 'WAITING', 'NEEDS_REVIEW');

-- Recovery reads observations not yet admitted by kickoff day.
CREATE INDEX IF NOT EXISTS product_provider_fixture_observations_unadmitted_kickoff
    ON football.product_provider_fixture_observations (kickoff_at)
    WHERE canonical_fixture_id IS NULL;

-- +goose Down
DROP INDEX IF EXISTS football.product_provider_fixture_observations_unadmitted_kickoff;
DROP TABLE football.external_match_recovery;
