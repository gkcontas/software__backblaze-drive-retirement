BEGIN;

CREATE TABLE IF NOT EXISTS maintenance.revisions (
    event_id text COLLATE "C" PRIMARY KEY,
    manifest_id text COLLATE "C" NOT NULL,
    effective_on date NOT NULL,
    learned_at timestamptz NOT NULL CHECK (learned_at > '2013-12-16T08:00:00Z'),
    legs jsonb,
    UNIQUE (manifest_id, learned_at)
);

CREATE OR REPLACE FUNCTION maintenance.ingest(jsonb)
RETURNS integer LANGUAGE plpgsql VOLATILE
SET search_path = pg_catalog SET DateStyle = 'ISO, YMD' AS $$
DECLARE
    fields constant text[] := ARRAY['event_id','manifest_id','effective_on','learned_at','legs'];
    leg_fields constant text[] := ARRAY['site','slot','before','after'];
    item jsonb;
    leg jsonb;
    field text;
    pair jsonb;
    key text;
    normalized jsonb;
    incoming maintenance.revisions%ROWTYPE;
    saved maintenance.revisions%ROWTYPE;
    accepted integer := 0;
BEGIN
    IF jsonb_typeof($1) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'batch must be an array';
    END IF;
    LOCK TABLE maintenance.revisions IN SHARE ROW EXCLUSIVE MODE;
    FOR item IN SELECT value FROM jsonb_array_elements($1) LOOP
        IF jsonb_typeof(item) <> 'object' OR NOT (item ?& fields) OR item - fields <> '{}'::jsonb THEN
            RAISE EXCEPTION 'invalid revision keys';
        END IF;
        FOREACH field IN ARRAY fields[1:4] LOOP
            IF jsonb_typeof(item->field) <> 'string' OR item->>field !~ '[^[:space:]]' THEN
                RAISE EXCEPTION 'invalid revision field: %', field;
            END IF;
        END LOOP;
        IF item->>'effective_on' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
           OR item->>'learned_at' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-5][0-9])$' THEN
            RAISE EXCEPTION 'invalid date or timestamp syntax';
        END IF;
        normalized := NULL;
        IF item->'legs' <> 'null'::jsonb THEN
            IF jsonb_typeof(item->'legs') <> 'array' OR item->'legs' = '[]'::jsonb THEN
                RAISE EXCEPTION 'expected nonempty legs array';
            END IF;
            normalized := '{}'::jsonb;
            FOR leg IN SELECT value FROM jsonb_array_elements(item->'legs') LOOP
                IF jsonb_typeof(leg) <> 'object' OR NOT (leg ?& leg_fields) OR leg - leg_fields <> '{}'::jsonb THEN
                    RAISE EXCEPTION 'invalid leg keys';
                END IF;
                IF jsonb_typeof(leg->'site') <> 'string' OR jsonb_typeof(leg->'slot') <> 'string'
                   OR NOT EXISTS (SELECT FROM legacy.slots s WHERE (s.site, s.slot) = (leg->>'site',leg->>'slot')) THEN
                    RAISE EXCEPTION 'unknown leg slot';
                END IF;
                key := jsonb_build_array(leg->>'site', leg->>'slot')::text;
                IF normalized ? key THEN
                    RAISE EXCEPTION 'duplicate leg slot';
                END IF;
                FOREACH field IN ARRAY ARRAY['before', 'after'] LOOP
                    pair := leg->field;
                    IF pair = 'null'::jsonb THEN CONTINUE; END IF;
                    IF jsonb_typeof(pair) <> 'array' THEN RAISE EXCEPTION 'invalid drive pair'; END IF;
                    IF jsonb_array_length(pair) <> 2 OR jsonb_typeof(pair->0) <> 'string' OR jsonb_typeof(pair->1) <> 'string'
                       OR NOT EXISTS (SELECT FROM legacy.drives d WHERE (d.model_code, d.drive) = (pair->>0,pair->>1)) THEN
                        RAISE EXCEPTION 'invalid drive pair';
                    END IF;
                END LOOP;
                normalized := normalized || jsonb_build_object(key, jsonb_build_array(leg->'before', leg->'after'));
            END LOOP;
        END IF;
        incoming := ROW(item->>'event_id', item->>'manifest_id', (item->>'effective_on')::date,
                        (item->>'learned_at')::timestamptz, normalized);
        SELECT * INTO saved FROM maintenance.revisions r WHERE r.event_id = incoming.event_id;
        IF FOUND THEN
            IF saved IS DISTINCT FROM incoming THEN
                RAISE EXCEPTION 'conflicting reuse of event ID %', incoming.event_id;
            END IF;
        ELSE
            INSERT INTO maintenance.revisions SELECT incoming.*;
            accepted := accepted + 1;
        END IF;
    END LOOP;
    RETURN accepted;
END $$;

-- Find one augmenting path. For a forced-edge test, remove root's old edge
-- and forbid using it again. The old drive and all previously unused drives
-- are valid endpoints (except via the forbidden edge).
CREATE OR REPLACE FUNCTION maintenance.scan_augment(
    edges integer[], offsets integer[], owners integer[], root integer, blocked integer
) RETURNS integer[] LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
DECLARE
    queue integer[] := ARRAY[root];
    head integer := 1;
    via integer[] := array_fill(0, ARRAY[cardinality(offsets)-1]);
    predecessor integer[] := via;
    left_id integer;
    next_left integer;
    right_id integer;
    edge integer;
BEGIN
    IF blocked <> 0 THEN owners[blocked] := 0; END IF;
    via[root] := -1;
    WHILE head <= cardinality(queue) LOOP
        left_id := queue[head];
        head := head + 1;
        FOR edge IN offsets[left_id] .. offsets[left_id+1]-1 LOOP
            right_id := edges[edge];
            IF left_id = root AND right_id = blocked THEN CONTINUE; END IF;
            next_left := owners[right_id];
            IF next_left = 0 THEN
                LOOP
                    owners[right_id] := left_id;
                    right_id := via[left_id];
                    EXIT WHEN right_id = -1;
                    left_id := predecessor[left_id];
                END LOOP;
                RETURN owners;
            ELSIF via[next_left] = 0 THEN
                via[next_left] := right_id;
                predecessor[next_left] := left_id;
                queue := array_append(queue, next_left);
            END IF;
        END LOOP;
    END LOOP;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION maintenance.visible_scans(date,timestamptz)
RETURNS SETOF legacy.scan_batches LANGUAGE sql STABLE STRICT SET search_path = pg_catalog AS $$
    SELECT chosen.* FROM (
        SELECT DISTINCT ON (b.batch_id) b.* FROM legacy.scan_batches b
        WHERE b.received_at <= $2 ORDER BY b.batch_id, b.received_at DESC
    ) chosen WHERE NOT chosen.withdrawn AND chosen.effective_on <= $1;
$$;

CREATE OR REPLACE FUNCTION maintenance.reconcile_scan(text,timestamptz,date)
RETURNS TABLE (site text, slot text, status text, model_code text, drive text)
LANGUAGE plpgsql STABLE STRICT SET search_path = pg_catalog AS $$
DECLARE
    edges integer[];
    offsets integer[];
    drive_names text[];
    owners integer[];
    matches integer[];
    scan record;
    left_id integer;
    right_id integer;
BEGIN
    WITH numbered AS MATERIALIZED (
        SELECT s.*, row_number() OVER (ORDER BY s.site COLLATE "C", s.slot COLLATE "C") AS id
        FROM legacy.scan_slots s WHERE s.batch_id = $1 AND s.received_at = $2
    ), candidates AS MATERIALIZED (
        SELECT n.id, t.drive,
               dense_rank() OVER (ORDER BY n.model_code COLLATE "C", t.drive COLLATE "C")::integer AS device
        FROM numbered n JOIN legacy.models m ON m.model_code = n.model_code
        JOIN legacy.smart t ON t.date = $3 AND t.model = m.model
        WHERE starts_with(t.drive, 'd-' || n.drive_prefix)
          AND (n.smart_5_raw IS NULL OR t.smart_5_raw = n.smart_5_raw)
          AND (n.smart_187_raw IS NULL OR t.smart_187_raw = n.smart_187_raw)
          AND (n.smart_197_raw IS NULL OR t.smart_197_raw = n.smart_197_raw)
    ), degrees AS (
        SELECT n.id, count(c.device) AS degree FROM numbered n LEFT JOIN candidates c USING (id) GROUP BY n.id
    )
    SELECT ARRAY(SELECT c.device FROM candidates c ORDER BY c.id,c.device),
           ARRAY(SELECT (1 + sum(degree) OVER (ORDER BY id))::integer FROM degrees ORDER BY id),
           ARRAY(SELECT DISTINCT ON (c.device) c.drive FROM candidates c ORDER BY c.device)
    INTO edges, offsets, drive_names;
    offsets := array_prepend(1, offsets);
    owners := array_fill(0, ARRAY[cardinality(drive_names)]);
    matches := array_fill(0, ARRAY[cardinality(offsets)-1]);
    FOR left_id IN 1 .. cardinality(matches) LOOP
        owners := maintenance.scan_augment(edges, offsets, owners, left_id, 0);
        EXIT WHEN owners IS NULL;
    END LOOP;
    IF owners IS NOT NULL THEN
        FOR right_id IN 1 .. cardinality(owners) LOOP
            IF owners[right_id] <> 0 THEN matches[owners[right_id]] := right_id; END IF;
        END LOOP;
    END IF;
    left_id := 0;
    FOR scan IN SELECT s.site, s.slot, s.model_code FROM legacy.scan_slots s
                WHERE s.batch_id = $1 AND s.received_at = $2
                ORDER BY s.site COLLATE "C", s.slot COLLATE "C" LOOP
        left_id := left_id+1;
        right_id := matches[left_id];
        site := scan.site;
        slot := scan.slot;
        model_code := NULL;
        drive := NULL;
        IF owners IS NULL THEN
            status := 'CONTRADICTORY';
        ELSIF maintenance.scan_augment(edges, offsets, owners, left_id, right_id) IS NULL THEN
            status := 'CONFIRMED';
            model_code := scan.model_code;
            drive := drive_names[right_id];
        ELSE
            status := 'AMBIGUOUS';
        END IF;
        RETURN NEXT;
    END LOOP;
END $$;

CREATE OR REPLACE FUNCTION maintenance.scan_audit(date,timestamptz)
RETURNS TABLE (batch_id text, site text, slot text, status text, model_code text, drive text)
LANGUAGE sql STABLE STRICT SET search_path = pg_catalog AS $$
    SELECT b.batch_id, a.* FROM maintenance.visible_scans($1,$2) b
    CROSS JOIN LATERAL maintenance.reconcile_scan(b.batch_id,b.received_at,b.effective_on) a;
$$;

CREATE OR REPLACE FUNCTION maintenance.slots_as_of(date,timestamptz)
RETURNS TABLE (site text, slot text, model_code text, drive text)
LANGUAGE plpgsql STABLE STRICT SET search_path = pg_catalog AS $$
DECLARE
    inventory jsonb := '{}'::jsonb;
    day record;
    pending jsonb;
    candidate record;
    proposal jsonb;
    applied boolean;
    batch record;
    scanned text[];
    confirmed jsonb;
BEGIN
    IF $2 < '2013-12-16T08:00:00Z'::timestamptz THEN RETURN; END IF;
    FOR day IN
        WITH chosen AS (
            SELECT DISTINCT ON (r.manifest_id) r.manifest_id, r.effective_on, r.legs
            FROM maintenance.revisions r WHERE r.learned_at <= $2
            ORDER BY r.manifest_id, r.learned_at DESC
        ), starts AS (
            SELECT h.valid_from AS stamp,
                   jsonb_object_agg(jsonb_build_array(h.site,h.slot)::text, jsonb_build_array(h.model_code,h.drive)) AS loads
            FROM legacy.slot_history h GROUP BY h.valid_from
        ), clears AS (
            SELECT x.stamp, array_agg(jsonb_build_array(x.site,x.slot)::text) AS slots
            FROM (SELECT h.site,h.slot,h.valid_from AS stamp FROM legacy.slot_history h
                  UNION ALL SELECT h.site,h.slot,h.valid_to FROM legacy.slot_history h WHERE h.valid_to IS NOT NULL) x
            GROUP BY x.stamp
        ), scans AS MATERIALIZED (
            SELECT b.effective_on AS stamp,
                   jsonb_agg(jsonb_build_array(b.batch_id,b.received_at) ORDER BY b.batch_id COLLATE "C") AS receipts
            FROM maintenance.visible_scans($1,$2) b GROUP BY b.effective_on
        ), work AS (
            SELECT effective_on AS stamp, jsonb_object_agg(manifest_id,legs) AS manifests
            FROM chosen WHERE legs IS NOT NULL GROUP BY effective_on
        )
        SELECT stamp, loads, clears.slots AS unloads, receipts, manifests
        FROM clears FULL JOIN starts USING (stamp) FULL JOIN scans USING (stamp) FULL JOIN work USING (stamp)
        WHERE stamp <= $1 ORDER BY stamp
    LOOP
        inventory := inventory - coalesce(day.unloads, ARRAY[]::text[]);
        IF day.loads IS NOT NULL THEN
            SELECT coalesce(jsonb_object_agg(i.key,i.value),'{}') INTO inventory
            FROM jsonb_each(inventory) i
            WHERE NOT EXISTS (SELECT FROM jsonb_each(day.loads) b WHERE b.value = i.value);
            inventory := inventory || day.loads;
        END IF;
        FOR batch IN SELECT value FROM jsonb_array_elements(day.receipts) WITH ORDINALITY r(value,n)
                     ORDER BY n LOOP
            SELECT coalesce(array_agg(k.slot_key), ARRAY[]::text[]),
                   coalesce(jsonb_object_agg(k.slot_key,jsonb_build_array(a.model_code,a.drive))
                            FILTER (WHERE a.status = 'CONFIRMED'),'{}')
            INTO scanned, confirmed
            FROM maintenance.reconcile_scan(batch.value->>0,(batch.value->>1)::timestamptz,day.stamp) a
            CROSS JOIN LATERAL (SELECT jsonb_build_array(a.site,a.slot)::text AS slot_key) k;
            SELECT coalesce(jsonb_object_agg(i.key,i.value),'{}') INTO inventory
            FROM jsonb_each(inventory - scanned) i
            WHERE NOT EXISTS (SELECT FROM jsonb_each(confirmed) b WHERE b.value = i.value);
            inventory := inventory || confirmed;
        END LOOP;
        pending := day.manifests;
        LOOP
            applied := false;
            FOR candidate IN SELECT * FROM jsonb_each(pending) p ORDER BY p.key COLLATE "C" LOOP
                IF EXISTS (SELECT FROM jsonb_each(candidate.value) l
                           WHERE coalesce(inventory->l.key,'null'::jsonb) <> l.value->0) THEN
                    CONTINUE;
                END IF;
                -- Build the complete post-state before checking uniqueness.
                SELECT coalesce(jsonb_object_agg(p.key,p.value),'{}') INTO proposal
                FROM (
                    SELECT i.key,i.value FROM jsonb_each(inventory) i WHERE NOT (candidate.value ? i.key)
                    UNION ALL
                    SELECT l.key,l.value->1 FROM jsonb_each(candidate.value) l WHERE l.value->1 <> 'null'::jsonb
                ) p;
                IF EXISTS (SELECT FROM jsonb_each(proposal) p GROUP BY p.value HAVING count(*) > 1) THEN
                    CONTINUE;
                END IF;
                inventory := proposal;
                pending := pending - candidate.key;
                applied := true;
                EXIT;
            END LOOP;
            EXIT WHEN NOT applied;
        END LOOP;
    END LOOP;
    RETURN QUERY SELECT i.key::jsonb->>0, i.key::jsonb->>1, i.value->>0, i.value->>1 FROM jsonb_each(inventory) i;
END $$;

COMMIT;
