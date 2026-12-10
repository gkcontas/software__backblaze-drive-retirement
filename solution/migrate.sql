BEGIN;

CREATE TABLE IF NOT EXISTS maintenance.baseline_points (
    site text NOT NULL,
    slot text NOT NULL,
    effective_on date NOT NULL,
    model_code text,
    drive text,
    PRIMARY KEY (site, slot, effective_on)
);

INSERT INTO maintenance.baseline_points (site, slot, effective_on, model_code, drive)
SELECT site, slot, valid_from, model_code, drive FROM legacy.slot_history
UNION ALL
SELECT h.site, h.slot, h.valid_to, NULL, NULL
FROM legacy.slot_history h
WHERE h.valid_to IS NOT NULL
  AND NOT EXISTS (SELECT FROM legacy.slot_history n
                  WHERE (n.site, n.slot, n.valid_from) = (h.site, h.slot, h.valid_to))
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS maintenance.slot_events (
    event_id text PRIMARY KEY,
    site text NOT NULL,
    slot text NOT NULL,
    effective_on date NOT NULL,
    learned_at timestamptz NOT NULL CHECK (learned_at > '2013-12-16T08:00:00Z'),
    model_code text,
    drive text,
    UNIQUE (site, slot, effective_on, learned_at),
    FOREIGN KEY (site, slot) REFERENCES legacy.slots,
    FOREIGN KEY (model_code, drive) REFERENCES legacy.drives MATCH FULL
);

CREATE OR REPLACE FUNCTION maintenance.slots_as_of(date, timestamptz)
RETURNS TABLE (site text, slot text, model_code text, drive text)
LANGUAGE sql STABLE STRICT SET search_path = pg_catalog
AS $$
    SELECT p.site, p.slot, p.model_code, p.drive
    FROM (
        SELECT DISTINCT ON (v.site, v.slot) v.site, v.slot, v.model_code, v.drive
        FROM (
            SELECT b.*, '2013-12-16T08:00:00Z'::timestamptz AS learned_at
            FROM maintenance.baseline_points b
            WHERE b.effective_on <= $1 AND '2013-12-16T08:00:00Z'::timestamptz <= $2
            UNION ALL
            SELECT e.site, e.slot, e.effective_on, e.model_code, e.drive, e.learned_at
            FROM maintenance.slot_events e WHERE e.effective_on <= $1 AND e.learned_at <= $2
        ) v
        ORDER BY v.site, v.slot, v.effective_on DESC, v.learned_at DESC
    ) p
    WHERE p.drive IS NOT NULL
$$;

CREATE OR REPLACE FUNCTION maintenance.ingest(jsonb)
RETURNS integer
LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog SET DateStyle = 'ISO, YMD'
AS $$
DECLARE
    fields constant text[] := ARRAY['event_id','site','slot','effective_on','learned_at','model_code','drive'];
    item jsonb;
    field text;
    incoming maintenance.slot_events%ROWTYPE;
    saved maintenance.slot_events%ROWTYPE;
    accepted integer := 0;
BEGIN
    IF jsonb_typeof($1) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'batch must be a JSON array' USING ERRCODE = '22023';
    END IF;
    -- Serialize writers (but not readers), including overlapping retries.
    LOCK TABLE maintenance.slot_events IN SHARE ROW EXCLUSIVE MODE;
    FOR item IN SELECT value FROM jsonb_array_elements($1) LOOP
        IF jsonb_typeof(item) <> 'object' THEN
            RAISE EXCEPTION 'event must be a JSON object' USING ERRCODE = '22023';
        END IF;
        IF NOT (item ?& fields) OR (item - fields) <> '{}'::jsonb THEN
            RAISE EXCEPTION 'unexpected or missing event fields' USING ERRCODE = '22023';
        END IF;
        FOREACH field IN ARRAY fields LOOP
            IF field IN ('model_code', 'drive') AND item->field = 'null'::jsonb THEN
                CONTINUE;
            END IF;
            IF jsonb_typeof(item->field) <> 'string' OR item->>field !~ '[^[:space:]]' THEN
                RAISE EXCEPTION '% must be a nonblank string', field USING ERRCODE = '22023';
            END IF;
        END LOOP;
        IF item->>'effective_on' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
           OR item->>'learned_at' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-5][0-9])$' THEN
            RAISE EXCEPTION 'use ISO effective date and explicit-offset knowledge timestamp' USING ERRCODE = '22023';
        END IF;

        incoming := ROW(item->>'event_id', item->>'site', item->>'slot',
                        (item->>'effective_on')::date, (item->>'learned_at')::timestamptz,
                        item->>'model_code', item->>'drive');
        SELECT * INTO saved FROM maintenance.slot_events e WHERE e.event_id = incoming.event_id;
        IF FOUND THEN
            IF saved IS DISTINCT FROM incoming THEN
                RAISE EXCEPTION 'conflicting reuse of event ID %', incoming.event_id USING ERRCODE = '23505';
            END IF;
        ELSE
            INSERT INTO maintenance.slot_events SELECT incoming.*;
            accepted := accepted + 1;
        END IF;
    END LOOP;
    RETURN accepted;
END
$$;

COMMIT;
