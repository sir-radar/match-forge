-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Set-based replacement for 20261129155821, which the operating ledger records as superseded (infrastructure/release/applied-only-migrations.json): its row trigger ran the history-decision query once per row and kept the API stopped for 49 minutes before it was cancelled. Football-Data.co.uk main-league kick-off times are UK local time; parser v1/v2 read them in the host country's zone. This re-reads each such exact kickoff once as UK wall time in product_team_match_history and in the product fixtures still carrying it, records every correction in kickoff_zone_repairs, and appends the history decisions in batches of 5,000 through record_product_history_decisions under one identity-admission lock. Product-fixture triggers (effects journal, refresh queues, same-event queue) fire as usual. A fixture whose decision lineage already shows the correction is skipped, so the shift can never apply twice, including on a database where 20261129155821 itself ran."}
-- +goose Up
CREATE TABLE football.kickoff_zone_repairs (
    fixture_id uuid PRIMARY KEY,
    repair text NOT NULL CHECK (repair = 'FOOTBALL_DATA_UK_LOCAL_TIME_V1'),
    source_zone text NOT NULL,
    wrong_kickoff timestamptz NOT NULL,
    kickoff timestamptz NOT NULL CHECK (kickoff <> wrong_kickoff),
    product_fixture_corrected boolean NOT NULL,
    repaired_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
COMMENT ON TABLE football.kickoff_zone_repairs IS
    'Audit of one-time kickoff corrections (migration 20261130041139); append-only evidence.';

-- The zone each wrong kickoff was read in, by the competition country the parser used.
CREATE TEMPORARY TABLE football_data_uk_zone (country text PRIMARY KEY, zone text NOT NULL)
    ON COMMIT DROP;
INSERT INTO football_data_uk_zone VALUES
    ('Germany', 'Europe/Berlin'), ('Spain', 'Europe/Madrid'), ('Italy', 'Europe/Rome'),
    ('France', 'Europe/Paris'), ('Netherlands', 'Europe/Amsterdam'),
    ('Belgium', 'Europe/Brussels'), ('Greece', 'Europe/Athens'), ('Turkey', 'Europe/Istanbul'),
    ('Portugal', 'Europe/Lisbon'), ('Austria', 'Europe/Vienna'), ('Denmark', 'Europe/Copenhagen'),
    ('Finland', 'Europe/Helsinki'), ('Norway', 'Europe/Oslo'), ('Poland', 'Europe/Warsaw'),
    ('Romania', 'Europe/Bucharest'), ('Sweden', 'Europe/Stockholm'),
    ('Switzerland', 'Europe/Zurich');

INSERT INTO football.kickoff_zone_repairs
    (fixture_id, repair, source_zone, wrong_kickoff, kickoff, product_fixture_corrected)
SELECT h.fixture_id, 'FOOTBALL_DATA_UK_LOCAL_TIME_V1', z.zone, h.kickoff_at,
       (h.kickoff_at AT TIME ZONE z.zone) AT TIME ZONE 'Europe/London',
       EXISTS (SELECT 1 FROM football.product_fixtures f
               WHERE f.fixture_id = h.fixture_id AND f.kickoff_at = h.kickoff_at)
FROM football.product_team_match_history h
JOIN football.product_competitions c ON c.competition_id = h.competition_id
JOIN football_data_uk_zone z ON z.country = c.country
WHERE h.source_provider_code = 'football_data_uk'
  AND h.source_kickoff_precision = 'EXACT'
  AND NOT EXISTS (
      SELECT 1 FROM football.source_resources r
      WHERE r.source_snapshot_id = h.source_snapshot_id
        AND r.parser_version NOT IN ('football-data-uk-product-v1', 'football-data-uk-product-v2'))
  AND (h.kickoff_at AT TIME ZONE z.zone) AT TIME ZONE 'Europe/London' <> h.kickoff_at
  -- Already corrected (by 20261129155821 or an earlier run): the lineage holds a decision
  -- at the kickoff this one would have been read from.
  AND NOT EXISTS (
      SELECT 1 FROM football.product_match_history_decisions d
      WHERE d.fixture_id = h.fixture_id
        AND d.kickoff_at = (h.kickoff_at AT TIME ZONE 'Europe/London') AT TIME ZONE z.zone)
ON CONFLICT (fixture_id) DO NOTHING;

-- Product fixtures keep every trigger: the effects journal, the context, forecast,
-- report and external refresh queues and the same-event queue.
UPDATE football.product_fixtures f
SET kickoff_at = r.kickoff, updated_at = clock_timestamp()
FROM football.kickoff_zone_repairs r
WHERE r.product_fixture_corrected AND f.fixture_id = r.fixture_id
  AND f.kickoff_at = r.wrong_kickoff;

-- History: the row trigger would run the full decision query once per row under a
-- separate lock call. Take the lock once, update set-based, then append the same
-- decisions in batches. The trigger is disabled only inside this transaction.
SELECT football.acquire_transaction_lock(20, 'product-identity-admission');
ALTER TABLE football.product_team_match_history DISABLE TRIGGER record_product_history_change;
UPDATE football.product_team_match_history h
SET kickoff_at = r.kickoff
FROM football.kickoff_zone_repairs r
WHERE h.fixture_id = r.fixture_id AND h.kickoff_at = r.wrong_kickoff;
ALTER TABLE football.product_team_match_history ENABLE TRIGGER record_product_history_change;

-- +goose StatementBegin
DO $$
DECLARE batch uuid[];
BEGIN
    FOR batch IN
        SELECT array_agg(fixture_id ORDER BY fixture_id)
        FROM (SELECT fixture_id, (row_number() OVER (ORDER BY fixture_id) - 1) / 5000 AS chunk
              FROM football.kickoff_zone_repairs) numbered
        GROUP BY chunk ORDER BY chunk
    LOOP
        PERFORM football.record_product_history_decisions(batch);
    END LOOP;
END;
$$;
-- +goose StatementEnd

-- +goose Down
-- The wrong kickoffs are not restored: they misstate when the matches were played.
-- The audit table stays with its rows.
SELECT 1;
