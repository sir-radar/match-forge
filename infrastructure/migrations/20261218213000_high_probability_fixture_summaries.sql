-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Adds incrementally maintained high_probability_fixture_summaries table with covering competition/kickoff index and backfills from existing high_probability_prediction_settlements. Existing reads and writes continue unchanged."}
-- +goose Up

CREATE TABLE football.high_probability_fixture_summaries (
    fixture_id uuid PRIMARY KEY REFERENCES football.product_fixtures(fixture_id) ON DELETE CASCADE,
    competition_id uuid NOT NULL,
    kickoff_at timestamptz NOT NULL,
    settled_selections integer NOT NULL DEFAULT 0 CHECK (settled_selections >= 0),
    won_selections integer NOT NULL DEFAULT 0 CHECK (won_selections >= 0),
    lost_selections integer NOT NULL DEFAULT 0 CHECK (lost_selections >= 0),
    void_selections integer NOT NULL DEFAULT 0 CHECK (void_selections >= 0),
    pending_selections integer NOT NULL DEFAULT 0 CHECK (pending_selections >= 0),
    score_sum double precision NOT NULL DEFAULT 0 CHECK (score_sum >= 0),
    fixture_score double precision CHECK (fixture_score IS NULL OR (fixture_score >= 0 AND fixture_score <= 1)),
    market_breakdown jsonb NOT NULL DEFAULT '{}'::jsonb,
    policy_version bigint NOT NULL DEFAULT 1,
    settled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX high_probability_fixture_summaries_comp_idx
    ON football.high_probability_fixture_summaries (competition_id, kickoff_at)
    WHERE fixture_score IS NOT NULL;

INSERT INTO football.high_probability_fixture_summaries (
    fixture_id,
    competition_id,
    kickoff_at,
    settled_selections,
    won_selections,
    lost_selections,
    void_selections,
    pending_selections,
    score_sum,
    fixture_score,
    market_breakdown,
    policy_version,
    settled_at,
    updated_at
)
WITH dedup AS (
    SELECT DISTINCT ON (hp.fixture_id, hp.market_id, hp.selection_key)
        hp.fixture_id,
        hp.market_id,
        hp.outcome,
        hp.outcome_detail,
        hp.policy_version,
        hp.settled_at,
        hp.updated_at
    FROM football.high_probability_prediction_settlements hp
    ORDER BY hp.fixture_id, hp.market_id, hp.selection_key,
             hp.updated_at DESC, hp.settled_at DESC, hp.forecast_id DESC
),
by_market AS (
    SELECT
        d.fixture_id,
        d.market_id,
        COUNT(*) FILTER (WHERE d.outcome = 'WON')::int AS won_count,
        COUNT(*) FILTER (WHERE d.outcome = 'LOST')::int AS lost_count,
        COUNT(*) FILTER (WHERE d.outcome = 'VOID')::int AS void_count,
        COUNT(*) FILTER (WHERE d.outcome = 'PENDING')::int AS pending_count,
        COUNT(*) FILTER (WHERE d.outcome IN ('WON', 'LOST'))::int AS settled_count,
        COALESCE(SUM(CASE
            WHEN d.outcome = 'WON' AND d.outcome_detail = 'HALF_WON' THEN 0.75
            WHEN d.outcome = 'WON' THEN 1.0
            WHEN d.outcome = 'LOST' AND d.outcome_detail = 'HALF_LOST' THEN 0.25
            WHEN d.outcome = 'LOST' THEN 0.0
            ELSE 0.0
        END), 0.0)::double precision AS score_sum,
        MAX(d.policy_version) AS policy_version,
        MAX(d.settled_at) AS settled_at,
        MAX(d.updated_at) AS updated_at
    FROM dedup d
    GROUP BY d.fixture_id, d.market_id
),
by_fixture AS (
    SELECT
        m.fixture_id,
        SUM(m.settled_count)::int AS settled_selections,
        SUM(m.won_count)::int AS won_selections,
        SUM(m.lost_count)::int AS lost_selections,
        SUM(m.void_count)::int AS void_selections,
        SUM(m.pending_count)::int AS pending_selections,
        COALESCE(SUM(m.score_sum), 0.0)::double precision AS score_sum,
        CASE
            WHEN SUM(m.settled_count) > 0
            THEN (SUM(m.score_sum) / SUM(m.settled_count)::double precision)
            ELSE NULL
        END AS fixture_score,
        jsonb_object_agg(
            m.market_id,
            jsonb_build_object(
                'won', m.won_count,
                'lost', m.lost_count,
                'void', m.void_count,
                'pending', m.pending_count,
                'settled', m.settled_count,
                'score_sum', m.score_sum
            )
        ) AS market_breakdown,
        MAX(m.policy_version) AS policy_version,
        MAX(m.settled_at) AS settled_at,
        MAX(m.updated_at) AS updated_at
    FROM by_market m
    GROUP BY m.fixture_id
)
SELECT
    f.fixture_id,
    pf.competition_id,
    pf.kickoff_at,
    f.settled_selections,
    f.won_selections,
    f.lost_selections,
    f.void_selections,
    f.pending_selections,
    f.score_sum,
    f.fixture_score,
    f.market_breakdown,
    f.policy_version,
    f.settled_at,
    f.updated_at
FROM by_fixture f
JOIN football.product_fixtures pf ON pf.fixture_id = f.fixture_id
ON CONFLICT (fixture_id) DO UPDATE SET
    competition_id = EXCLUDED.competition_id,
    kickoff_at = EXCLUDED.kickoff_at,
    settled_selections = EXCLUDED.settled_selections,
    won_selections = EXCLUDED.won_selections,
    lost_selections = EXCLUDED.lost_selections,
    void_selections = EXCLUDED.void_selections,
    pending_selections = EXCLUDED.pending_selections,
    score_sum = EXCLUDED.score_sum,
    fixture_score = EXCLUDED.fixture_score,
    market_breakdown = EXCLUDED.market_breakdown,
    policy_version = EXCLUDED.policy_version,
    settled_at = EXCLUDED.settled_at,
    updated_at = EXCLUDED.updated_at;

-- +goose Down
DROP TABLE IF EXISTS football.high_probability_fixture_summaries;
