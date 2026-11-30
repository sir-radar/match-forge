-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Football-Data.co.uk main-league kick-off times are UK local time, but parser versions v1 and v2 read them in the host country's zone, so every exact French, German, Italian, Spanish, Dutch, Belgian, Greek and Turkish kickoff sits one to three hours early and never meets the same match from FotMob, openfootball or Soccerway (about 4,000 served duplicates). This re-reads each such stored kickoff as the UK wall time it came from, in product_team_match_history (lineage decisions are appended by the existing trigger) and in product_fixtures rows that still carry that FD kickoff (journaled in product_fixture_effects, downstream refresh enqueued). Rows from parser v3 and date-only rows are untouched, so the repair cannot shift a row twice. The previous build would keep writing country-zone kickoffs for newly imported rows until the release restarts it; those rows are v2 and a later rerun of this logic would fix them."}
-- +goose Up
-- The zone each wrong kickoff was read in, by the competition country the parser used.
CREATE TEMPORARY TABLE football_data_uk_kickoff_repair ON COMMIT DROP AS
WITH zones(country, zone) AS (VALUES
    ('Germany', 'Europe/Berlin'), ('Spain', 'Europe/Madrid'), ('Italy', 'Europe/Rome'),
    ('France', 'Europe/Paris'), ('Netherlands', 'Europe/Amsterdam'),
    ('Belgium', 'Europe/Brussels'), ('Greece', 'Europe/Athens'), ('Turkey', 'Europe/Istanbul'),
    ('Portugal', 'Europe/Lisbon'), ('Austria', 'Europe/Vienna'), ('Denmark', 'Europe/Copenhagen'),
    ('Finland', 'Europe/Helsinki'), ('Norway', 'Europe/Oslo'), ('Poland', 'Europe/Warsaw'),
    ('Romania', 'Europe/Bucharest'), ('Sweden', 'Europe/Stockholm'),
    ('Switzerland', 'Europe/Zurich'))
SELECT h.fixture_id, h.kickoff_at AS wrong_kickoff,
       (h.kickoff_at AT TIME ZONE z.zone) AT TIME ZONE 'Europe/London' AS kickoff
FROM football.product_team_match_history h
JOIN football.product_competitions c ON c.competition_id = h.competition_id
JOIN zones z ON z.country = c.country
WHERE h.source_provider_code = 'football_data_uk'
  AND h.source_kickoff_precision = 'EXACT'
  AND NOT EXISTS (
      SELECT 1 FROM football.source_resources r
      WHERE r.source_snapshot_id = h.source_snapshot_id
        AND r.parser_version NOT IN ('football-data-uk-product-v1', 'football-data-uk-product-v2'))
  AND (h.kickoff_at AT TIME ZONE z.zone) AT TIME ZONE 'Europe/London' <> h.kickoff_at;

UPDATE football.product_fixtures f
SET kickoff_at = r.kickoff, updated_at = clock_timestamp()
FROM football_data_uk_kickoff_repair r
WHERE f.fixture_id = r.fixture_id AND f.kickoff_at = r.wrong_kickoff;

UPDATE football.product_team_match_history h
SET kickoff_at = r.kickoff
FROM football_data_uk_kickoff_repair r
WHERE h.fixture_id = r.fixture_id AND h.kickoff_at = r.wrong_kickoff;

-- +goose Down
-- The wrong kickoffs are not restored: they misstate when the matches were played.
SELECT 1;
