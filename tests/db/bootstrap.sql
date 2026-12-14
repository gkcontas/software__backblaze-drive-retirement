\set ON_ERROR_STOP on
CREATE ROLE agent LOGIN;
CREATE DATABASE retirement;
\connect retirement
REVOKE ALL ON DATABASE retirement FROM PUBLIC;
GRANT CONNECT ON DATABASE retirement TO agent;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA legacy;
CREATE SCHEMA maintenance AUTHORIZATION agent;
GRANT USAGE ON SCHEMA legacy TO agent;
SET search_path = legacy, pg_catalog;

CREATE TABLE calendar (date date PRIMARY KEY, covered smallint NOT NULL CHECK (covered IN (0,1)));
CREATE TABLE models (model_code text PRIMARY KEY, model text UNIQUE NOT NULL, family text NOT NULL, sku text NOT NULL);
CREATE TABLE smart (
    date date NOT NULL REFERENCES calendar, model text NOT NULL REFERENCES models(model),
    drive text NOT NULL, failure smallint NOT NULL CHECK (failure IN (0,1)),
    smart_5_raw bigint, smart_187_raw bigint, smart_197_raw bigint,
    PRIMARY KEY (date, model, drive)
);
CREATE TABLE drives (model_code text REFERENCES models, drive text, PRIMARY KEY (model_code, drive));
CREATE TABLE slots (site text, slot text, PRIMARY KEY (site, slot));
CREATE TABLE slot_history (
    site text, slot text, valid_from date, valid_to date, model_code text NOT NULL, drive text NOT NULL,
    PRIMARY KEY (site, slot, valid_from), FOREIGN KEY (site, slot) REFERENCES slots,
    FOREIGN KEY (model_code, drive) REFERENCES drives, CHECK (valid_to > valid_from)
);
CREATE TABLE scan_batches (
    batch_id text COLLATE "C", received_at timestamptz, effective_on date NOT NULL,
    withdrawn boolean NOT NULL, PRIMARY KEY (batch_id, received_at)
);
CREATE TABLE scan_slots (
    batch_id text COLLATE "C", received_at timestamptz, site text, slot text,
    model_code text NOT NULL REFERENCES models, drive_prefix text NOT NULL,
    smart_5_raw bigint, smart_187_raw bigint, smart_197_raw bigint,
    PRIMARY KEY (batch_id, received_at, site, slot),
    FOREIGN KEY (batch_id, received_at) REFERENCES scan_batches,
    FOREIGN KEY (site, slot) REFERENCES slots
);
-- Synthetic secondary field readings; SMART itself is archived telemetry.
CREATE TABLE scan_evidence (
    batch_id text COLLATE "C", received_at timestamptz, site text, slot text,
    signal_id text, smart_attribute smallint NOT NULL CHECK (smart_attribute IN (5,187,197)),
    observed_raw bigint NOT NULL, mismatch_penalty integer NOT NULL CHECK (mismatch_penalty >= 0),
    PRIMARY KEY (batch_id, received_at, site, slot, signal_id),
    FOREIGN KEY (batch_id, received_at, site, slot) REFERENCES scan_slots
);
-- Sparse synthetic overrides for the alternate calibration of a receipt.
CREATE TABLE scan_reweights (
    batch_id text COLLATE "C", received_at timestamptz, site text, slot text, signal_id text,
    alternate_penalty integer NOT NULL CHECK (alternate_penalty >= 0),
    PRIMARY KEY (batch_id, received_at, site, slot, signal_id),
    FOREIGN KEY (batch_id, received_at, site, slot, signal_id) REFERENCES scan_evidence
);
CREATE TABLE scan_tolerances (
    batch_id text COLLATE "C", received_at timestamptz,
    tolerance integer NOT NULL CHECK (tolerance >= 0),
    PRIMARY KEY (batch_id, received_at), FOREIGN KEY (batch_id, received_at) REFERENCES scan_batches
);
CREATE TABLE tickets (
    ticket_id text PRIMARY KEY, site text NOT NULL, slot text NOT NULL, pod text NOT NULL,
    minutes integer, cost_units integer, loss_units integer, hold smallint, earliest_day integer, latest_day integer
);
CREATE TABLE windows (site text, wave text, day integer, crew_minutes integer, PRIMARY KEY (site, wave));
CREATE TABLE compatibility (requested_sku text, sku text, extra_minutes integer, extra_cost_units integer, PRIMARY KEY (requested_sku,sku));
CREATE TABLE deliveries (site text, wave text, sku text, quantity integer, scenario_id text);
CREATE TABLE scenarios (scenario_id text PRIMARY KEY, weight integer);
CREATE TABLE channels (channel text PRIMARY KEY, fee_units integer);
CREATE TABLE bulletins (channel text, scenario_id text, day integer, signal text, unlock_sku text);
CREATE TABLE policy (config jsonb NOT NULL);

\copy calendar FROM '/app/data/calendar.csv' CSV HEADER
\copy models FROM '/app/data/models.csv' CSV HEADER
\copy smart FROM PROGRAM 'gzip -dc /app/data/smart.csv.gz' CSV HEADER
\copy tickets FROM '/app/data/tickets.csv' CSV HEADER
CREATE TEMP TABLE seed_slots (LIKE slot_history);
\copy seed_slots FROM '/app/data/slot_history.csv' CSV HEADER
INSERT INTO drives SELECT DISTINCT m.model_code, s.drive FROM smart s JOIN models m USING (model);
INSERT INTO slots SELECT site,slot FROM tickets UNION SELECT site,slot FROM seed_slots;
INSERT INTO slot_history SELECT * FROM seed_slots;
\copy scan_batches FROM '/app/data/scan_batches.csv' CSV HEADER
\copy scan_slots FROM '/app/data/scan_slots.csv' CSV HEADER
\copy scan_evidence FROM '/app/data/scan_evidence.csv' CSV HEADER
\copy scan_reweights FROM '/app/data/scan_reweights.csv' CSV HEADER
\copy scan_tolerances FROM '/app/data/scan_tolerances.csv' CSV HEADER
\copy windows FROM '/app/data/windows.csv' CSV HEADER
\copy compatibility FROM '/app/data/compatibility.csv' CSV HEADER
\copy deliveries FROM '/app/data/deliveries.csv' CSV HEADER
\copy scenarios FROM '/app/data/scenarios.csv' CSV HEADER
\copy channels FROM '/app/data/channels.csv' CSV HEADER
\copy bulletins FROM '/app/data/bulletins.csv' CSV HEADER
INSERT INTO policy VALUES (pg_read_file('/app/data/policy.json')::jsonb);
GRANT SELECT ON ALL TABLES IN SCHEMA legacy TO agent;
GRANT REFERENCES ON drives, slots TO agent;
ANALYZE;

-- Only the verifier seeds extra observations. Execute the public API as agent.
CREATE ROLE fixture LOGIN NOINHERIT;
GRANT CONNECT ON DATABASE retirement TO fixture;
GRANT USAGE ON SCHEMA legacy TO fixture;
GRANT SELECT, INSERT ON calendar, models, smart, drives, slots, slot_history,
    scan_batches, scan_slots, scan_evidence, scan_reweights, scan_tolerances TO fixture;
GRANT agent TO fixture WITH INHERIT FALSE;
