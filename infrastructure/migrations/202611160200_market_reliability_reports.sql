-- +goose Up

-- Per-competition history of headline market selections, built from the same
-- settled-forecast rows as the LATEST performance report and refreshed with it.
-- The frozen performance report itself is unchanged.

ALTER TABLE football.product_read_reports
    DROP CONSTRAINT product_read_reports_report_kind_check,
    ADD CONSTRAINT product_read_reports_report_kind_check CHECK (report_kind IN
        ('PERFORMANCE','CONTEXT','COMPARISON','INTERPRETATION','MARKET_RELIABILITY'));
ALTER TABLE football.product_report_refresh_work
    DROP CONSTRAINT product_report_refresh_work_report_kind_check,
    ADD CONSTRAINT product_report_refresh_work_report_kind_check CHECK (report_kind IN
        ('PERFORMANCE','COMPARISON','INTERPRETATION','MARKET_RELIABILITY'));

-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_product_performance(competition uuid)
RETURNS void LANGUAGE sql AS $$
    SELECT football.enqueue_product_report('PERFORMANCE',competition,horizon)
    FROM unnest(ARRAY['LATEST','7D','3D','24H','6H','1H','15M']) horizon;
    SELECT football.enqueue_product_report('MARKET_RELIABILITY',competition,'LATEST');
$$;
-- +goose StatementEnd

SELECT football.enqueue_product_report('MARKET_RELIABILITY',competition_id,'LATEST') FROM (
    SELECT DISTINCT fixture.competition_id FROM football.product_fixtures fixture
    JOIN football.product_forecasts forecast USING (fixture_id)
) competitions;

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM football.product_read_reports WHERE report_kind='MARKET_RELIABILITY') THEN
        RAISE EXCEPTION 'registered market reliability reports are immutable; roll forward';
    END IF;
END $$;
-- +goose StatementEnd
-- +goose StatementBegin
CREATE OR REPLACE FUNCTION football.enqueue_product_performance(competition uuid)
RETURNS void LANGUAGE sql AS $$
    SELECT football.enqueue_product_report('PERFORMANCE',competition,horizon)
    FROM unnest(ARRAY['LATEST','7D','3D','24H','6H','1H','15M']) horizon;
$$;
-- +goose StatementEnd
DELETE FROM football.product_report_refresh_work WHERE report_kind='MARKET_RELIABILITY';
ALTER TABLE football.product_report_refresh_work
    DROP CONSTRAINT product_report_refresh_work_report_kind_check,
    ADD CONSTRAINT product_report_refresh_work_report_kind_check
        CHECK (report_kind IN ('PERFORMANCE','COMPARISON','INTERPRETATION'));
ALTER TABLE football.product_read_reports
    DROP CONSTRAINT product_read_reports_report_kind_check,
    ADD CONSTRAINT product_read_reports_report_kind_check
        CHECK (report_kind IN ('PERFORMANCE','CONTEXT','COMPARISON','INTERPRETATION'));
