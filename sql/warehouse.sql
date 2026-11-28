CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS stage;
CREATE SCHEMA IF NOT EXISTS mart;

CREATE TABLE IF NOT EXISTS raw.plans (
    record_id VARCHAR, revision INTEGER, shift_start TIMESTAMP NOT NULL,
    fleet VARCHAR NOT NULL, target_tonnes INTEGER NOT NULL,
    PRIMARY KEY (record_id, revision), CHECK (target_tonnes >= 0)
);
CREATE TABLE IF NOT EXISTS raw.trips (
    record_id VARCHAR, revision INTEGER, event_at TIMESTAMP NOT NULL,
    fleet VARCHAR NOT NULL, tonnes INTEGER NOT NULL,
    PRIMARY KEY (record_id, revision), CHECK (tonnes > 0)
);
CREATE TABLE IF NOT EXISTS raw.delays (
    record_id VARCHAR, revision INTEGER, event_at TIMESTAMP NOT NULL,
    fleet VARCHAR NOT NULL, minutes INTEGER NOT NULL, reason VARCHAR NOT NULL,
    PRIMARY KEY (record_id, revision), CHECK (minutes BETWEEN 1 AND 720)
);
CREATE TABLE IF NOT EXISTS raw.rejects (
    fingerprint VARCHAR PRIMARY KEY, source VARCHAR NOT NULL,
    payload VARCHAR NOT NULL, error VARCHAR NOT NULL
);

CREATE OR REPLACE VIEW stage.plans AS
SELECT * FROM raw.plans
QUALIFY row_number() OVER (PARTITION BY record_id ORDER BY revision DESC) = 1;

CREATE OR REPLACE VIEW stage.trips AS
SELECT * FROM raw.trips
QUALIFY row_number() OVER (PARTITION BY record_id ORDER BY revision DESC) = 1;

CREATE OR REPLACE VIEW stage.delays AS
SELECT * FROM raw.delays
QUALIFY row_number() OVER (PARTITION BY record_id ORDER BY revision DESC) = 1;

CREATE OR REPLACE VIEW mart.dim_shift AS
SELECT DISTINCT shift_start, shift_start + INTERVAL 12 HOURS AS shift_end,
    CAST(shift_start AS DATE) AS operating_date,
    CASE WHEN hour(shift_start) = 6 THEN 'Day' ELSE 'Night' END AS shift_name
FROM stage.plans;

CREATE OR REPLACE VIEW mart.dim_fleet AS
SELECT DISTINCT fleet FROM stage.plans;

CREATE OR REPLACE VIEW mart.fact_shift_plan AS
SELECT record_id, shift_start, fleet, target_tonnes FROM stage.plans;

CREATE OR REPLACE VIEW mart.fact_trip AS
SELECT events.*, shifts.shift_start
FROM stage.trips AS events
LEFT JOIN mart.dim_shift AS shifts
    ON events.event_at >= shifts.shift_start AND events.event_at < shifts.shift_end;

CREATE OR REPLACE VIEW mart.fact_delay AS
SELECT events.*, shifts.shift_start
FROM stage.delays AS events
LEFT JOIN mart.dim_shift AS shifts
    ON events.event_at >= shifts.shift_start AND events.event_at < shifts.shift_end;

CREATE OR REPLACE VIEW mart.delay_by_reason AS
SELECT shift_start, fleet, reason, sum(minutes) AS minutes, count(*) AS events
FROM mart.fact_delay GROUP BY shift_start, fleet, reason;

CREATE OR REPLACE VIEW mart.shift_performance AS
WITH trips AS (
    SELECT shift_start, fleet, sum(tonnes) AS tonnes, count(*) AS trips
    FROM mart.fact_trip GROUP BY shift_start, fleet
), delays AS (
    SELECT shift_start, fleet, sum(minutes) AS minutes, count(*) AS events
    FROM mart.fact_delay GROUP BY shift_start, fleet
)
-- Aggregate each event fact to the plan grain before joining.
SELECT plan.shift_start, shift.operating_date, shift.shift_name, plan.fleet,
    plan.target_tonnes, coalesce(trips.tonnes, 0) AS hauled_tonnes,
    coalesce(trips.tonnes, 0) - plan.target_tonnes AS variance_tonnes,
    100.0 * coalesce(trips.tonnes, 0) / nullif(plan.target_tonnes, 0) AS attainment_pct,
    coalesce(trips.trips, 0) AS trip_count,
    coalesce(delays.minutes, 0) AS delay_minutes,
    coalesce(delays.events, 0) AS delay_count
FROM mart.fact_shift_plan AS plan
JOIN mart.dim_shift AS shift USING (shift_start)
LEFT JOIN trips USING (shift_start, fleet)
LEFT JOIN delays USING (shift_start, fleet);

-- Publish one compact snapshot for filtered reads as part of the load transaction.
CREATE TABLE IF NOT EXISTS mart.shift_snapshot AS
SELECT * FROM mart.shift_performance WHERE false;
