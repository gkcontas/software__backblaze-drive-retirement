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

-- Rectangular shortest-augmenting-path Hungarian algorithm on CSR edges.
-- Returns the optimal device per slot, negated if that edge is avoidable
-- within budget; NULL means a complete assignment is impossible.
CREATE OR REPLACE FUNCTION maintenance.scan_weighted(
    edges integer[], offsets integer[], costs bigint[], m integer, budget integer
) RETURNS integer[] LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
DECLARE
    n integer := cardinality(offsets)-1;
    owner integer[] := array_fill(0, ARRAY[m+1], ARRAY[0]);
    u bigint[] := array_fill(0::bigint, ARRAY[n]);
    v bigint[] := array_fill(0::bigint, ARRAY[m+1], ARRAY[0]);
    slack bigint[];
    seen boolean[];
    parent integer[];
    chosen integer[] := array_fill(0, ARRAY[n]);
    root integer;
    i integer;
    j integer;
    k integer;
    e integer;
    col integer;
    next_col integer;
    delta bigint;
    reduced bigint;
    hub integer := n+1;
    dist bigint[];
    ij integer;
    ik bigint;
    kj bigint;
BEGIN
    IF n > m THEN RETURN NULL; END IF;
    FOR root IN 1 .. n LOOP
        owner[0] := root;
        col := 0;
        slack := array_fill(NULL::bigint, ARRAY[m]);
        seen := array_fill(false, ARRAY[m+1], ARRAY[0]);
        parent := array_fill(0, ARRAY[m]);
        LOOP
            seen[col] := true;
            i := owner[col];
            FOR e IN offsets[i] .. offsets[i+1]-1 LOOP
                j := edges[e];
                IF seen[j] THEN CONTINUE; END IF;
                reduced := costs[e] - u[i] - v[j];
                IF slack[j] IS NULL OR reduced < slack[j] THEN
                    slack[j] := reduced;
                    parent[j] := col;
                END IF;
            END LOOP;
            delta := NULL;
            FOR j IN 1 .. m LOOP
                IF NOT seen[j] AND slack[j] IS NOT NULL AND
                   (delta IS NULL OR slack[j] < delta OR
                    (slack[j] = delta AND owner[j] = 0 AND owner[next_col] <> 0)) THEN
                    delta := slack[j];
                    next_col := j;
                END IF;
            END LOOP;
            IF delta IS NULL THEN RETURN NULL; END IF;
            IF delta <> 0 THEN
                FOR j IN 0 .. m LOOP
                    IF seen[j] THEN
                        u[owner[j]] := u[owner[j]] + delta;
                        IF j <> 0 THEN v[j] := v[j] - delta; END IF;
                    ELSIF slack[j] IS NOT NULL THEN
                        slack[j] := slack[j] - delta;
                    END IF;
                END LOOP;
            END IF;
            col := next_col;
            EXIT WHEN owner[col] = 0;
        END LOOP;
        LOOP
            next_col := parent[col];
            owner[col] := owner[next_col];
            col := next_col;
            EXIT WHEN col = 0;
        END LOOP;
    END LOOP;

    -- Contract the matched edges. i -> j means i takes j's device;
    -- i -> hub means i takes a spare, and hub -> j releases j's device.
    -- Thus a nonempty cycle through i is exactly a displacement that
    -- changes its assignment (including paths ending at a spare). Every
    -- arc has nonnegative reduced cost; these sum to the true cost increase.
    dist := array_fill(NULL::bigint, ARRAY[hub*hub]);
    FOR i IN 1 .. n LOOP
        FOR e IN offsets[i] .. offsets[i+1]-1 LOOP
            col := edges[e];
            j := owner[col];
            IF j = i THEN
                chosen[i] := col;
                IF -v[col] <= budget THEN dist[n*hub+i] := -v[col]; END IF;
            ELSE
                IF j = 0 THEN j := hub; END IF;
                reduced := costs[e] - u[i] - v[col];
                IF reduced <= budget THEN
                    ij := (i-1)*hub+j;
                    dist[ij] := least(dist[ij], reduced);
                END IF;
            END IF;
        END LOOP;
    END LOOP;
    -- Floyd-Warshall with no zero-length diagonal: each diagonal entry
    -- records a nonempty cycle. Paths over budget can be discarded.
    FOR k IN 1 .. hub LOOP
        FOR i IN 1 .. hub LOOP
            ik := dist[(i-1)*hub+k];
            IF ik IS NULL THEN CONTINUE; END IF;
            FOR j IN 1 .. hub LOOP
                kj := dist[(k-1)*hub+j];
                IF kj IS NULL OR ik+kj > budget THEN CONTINUE; END IF;
                ij := (i-1)*hub+j;
                IF dist[ij] IS NULL OR ik+kj < dist[ij] THEN dist[ij] := ik+kj; END IF;
            END LOOP;
        END LOOP;
    END LOOP;
    FOR i IN 1 .. n LOOP
        IF dist[(i-1)*hub+i] IS NOT NULL THEN chosen[i] := -chosen[i]; END IF;
    END LOOP;
    RETURN chosen;
END $$;

-- Internal helper. A flattened frontier is sorted by strictly increasing
-- original cost and strictly decreasing alternate cost.
CREATE OR REPLACE FUNCTION maintenance.scan_frontier(bigint[],bigint[])
RETURNS bigint[] LANGUAGE sql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
    WITH sums AS (
        SELECT $1[i]+$2[j] AS a, min($1[i+1]+$2[j+1]) AS b
        FROM generate_series(1,cardinality($1),2) i
        CROSS JOIN generate_series(1,cardinality($2),2) j
        GROUP BY 1
    ), ordered AS (
        SELECT a,b,min(b) OVER (ORDER BY a ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prior
        FROM sums
    )
    SELECT ARRAY(SELECT val FROM ordered CROSS JOIN LATERAL (VALUES (1,a),(2,b)) p(k,val)
                 WHERE prior IS NULL OR b < prior ORDER BY a,k);
$$;

CREATE OR REPLACE FUNCTION maintenance.scan_robust(
    edges integer[], offsets integer[], costs bigint[], alternatives bigint[], m integer, budget integer
) RETURNS integer[] LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
DECLARE
    n integer := cardinality(offsets)-1;
    parents integer[] := ARRAY(SELECT generate_series(1,n));
    first_owner integer[] := array_fill(0, ARRAY[m]);
    matches integer[] := array_fill(0, ARRAY[n]);
    component integer;
    groups integer := 0;
    i integer;
    j integer;
    e integer;
    r integer;
    s integer;
    idx integer;
    members integer[];
    -- Keep identity witnesses separate from the pruned cost-only frontiers.
    outcomes jsonb[];
    member_lists jsonb[];
    local_costs bigint[] := '{}';
    local_starts integer[] := ARRAY[1];
    prefixes bigint[] := ARRAY[0::bigint,0::bigint];
    prefix_starts integer[] := ARRAY[1,3];
    prefix bigint[] := prefixes;
    suffix bigint[] := prefixes;
    local_frontier bigint[];
    vectors bigint[];
    assignments jsonb;
    witness record;
    total_limit bigint;
    remaining_a bigint;
    remaining_b bigint;
    lo integer;
    hi integer;
    mid integer;
    allowed boolean;
BEGIN
    IF n > m THEN RETURN NULL; END IF;
    -- Union rows sharing a candidate. Distinct components share no devices.
    FOR i IN 1 .. n LOOP
        IF offsets[i] = offsets[i+1] THEN RETURN NULL; END IF;
        FOR e IN offsets[i] .. offsets[i+1]-1 LOOP
            j := edges[e];
            s := first_owner[j];
            IF s = 0 THEN first_owner[j] := i; CONTINUE; END IF;
            r := i;
            WHILE parents[r] <> r LOOP r := parents[r]; END LOOP;
            WHILE parents[s] <> s LOOP s := parents[s]; END LOOP;
            parents[greatest(r,s)] := least(r,s);
        END LOOP;
    END LOOP;
    FOR i IN 1 .. n LOOP
        -- Parent links are strictly decreasing, so earlier rows are compressed.
        parents[i] := parents[parents[i]];
    END LOOP;

    FOR component IN SELECT DISTINCT p FROM unnest(parents) p ORDER BY p LOOP
        members := ARRAY(SELECT k FROM generate_series(1,n) k WHERE parents[k] = component);
        WITH RECURSIVE partial(depth,a,b,picks) AS (
            SELECT 0,0::bigint,0::bigint,ARRAY[]::integer[]
            UNION ALL
            SELECT q.depth+1,q.a+costs[k],q.b+alternatives[k],q.picks || edges[k]
            FROM partial q
            CROSS JOIN LATERAL generate_series(offsets[members[q.depth+1]],offsets[members[q.depth+1]+1]-1) k
            WHERE NOT (edges[k] = ANY(q.picks))
        ), complete AS MATERIALIZED (
            SELECT a,b,picks FROM partial WHERE depth = cardinality(members)
        )
        SELECT (SELECT jsonb_agg(to_jsonb(q)) FROM complete q),
               ARRAY(SELECT val FROM (SELECT DISTINCT a,b FROM complete) q
                     CROSS JOIN LATERAL (VALUES (1,a),(2,b)) v(w,val) ORDER BY a,b,w)
        INTO assignments, vectors;
        IF assignments IS NULL THEN RETURN NULL; END IF;
        groups := groups+1;
        outcomes[groups] := assignments;
        member_lists[groups] := to_jsonb(members);
        local_frontier := maintenance.scan_frontier(ARRAY[0::bigint,0::bigint],vectors);
        local_costs := local_costs || local_frontier;
        local_starts := local_starts || (cardinality(local_costs)+1);
        prefix := maintenance.scan_frontier(prefix,local_frontier);
        prefixes := prefixes || prefix;
        prefix_starts := prefix_starts || (cardinality(prefixes)+1);
    END LOOP;

    SELECT min(greatest(prefix[k],prefix[k+1]))+budget INTO total_limit
    FROM generate_series(1,cardinality(prefix),2) k;
    FOR component IN REVERSE groups .. 1 LOOP
        prefix := prefixes[prefix_starts[component]:prefix_starts[component+1]-1];
        members := ARRAY(SELECT value::integer FROM jsonb_array_elements_text(member_lists[component])
                         WITH ORDINALITY AS t(value,ord) ORDER BY ord);
        FOR witness IN SELECT * FROM jsonb_to_recordset(outcomes[component]) AS q(a bigint,b bigint,picks integer[]) LOOP
            IF greatest(witness.a,witness.b) > total_limit THEN CONTINUE; END IF;
            allowed := false;
            FOR idx IN 1 .. cardinality(prefix) BY 2 LOOP
                remaining_a := total_limit-witness.a-prefix[idx];
                remaining_b := total_limit-witness.b-prefix[idx+1];
                IF remaining_a < 0 THEN EXIT; END IF;
                IF remaining_b < 0 THEN CONTINUE; END IF;
                -- Of suffixes affordable in a, the rightmost has lowest b.
                lo := 0;
                hi := cardinality(suffix)/2+1;
                WHILE lo+1 < hi LOOP
                    mid := lo+(hi-lo)/2;
                    IF suffix[2*mid-1] <= remaining_a THEN lo := mid; ELSE hi := mid; END IF;
                END LOOP;
                IF lo > 0 AND suffix[2*lo] <= remaining_b THEN allowed := true; EXIT; END IF;
            END LOOP;
            IF NOT allowed THEN CONTINUE; END IF;
            FOR idx IN 1 .. cardinality(members) LOOP
                i := members[idx];
                IF matches[i] = 0 THEN matches[i] := witness.picks[idx];
                ELSIF matches[i] <> witness.picks[idx] THEN matches[i] := -1;
                END IF;
            END LOOP;
        END LOOP;
        suffix := maintenance.scan_frontier(suffix,local_costs[local_starts[component]:local_starts[component+1]-1]);
    END LOOP;
    RETURN matches;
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
    costs bigint[];
    alternatives bigint[];
    budget integer;
    weighted boolean;
    recalibrated boolean;
    scan record;
    left_id integer;
    right_id integer;
BEGIN
    SELECT EXISTS (SELECT FROM legacy.scan_evidence x
                   WHERE x.batch_id = $1 AND x.received_at = $2 AND x.mismatch_penalty > 0)
    INTO weighted;
    SELECT EXISTS (SELECT FROM legacy.scan_reweights x WHERE x.batch_id = $1 AND x.received_at = $2)
    INTO recalibrated;
    weighted := weighted OR recalibrated;
    WITH numbered AS MATERIALIZED (
        SELECT s.*, row_number() OVER (ORDER BY s.site COLLATE "C", s.slot COLLATE "C") AS id
        FROM legacy.scan_slots s WHERE s.batch_id = $1 AND s.received_at = $2
    ), candidates AS MATERIALIZED (
        SELECT n.id, t.drive,
               dense_rank() OVER (ORDER BY n.model_code COLLATE "C", t.drive COLLATE "C")::integer AS device,
               CASE WHEN weighted THEN coalesce((
                   SELECT sum(x.mismatch_penalty) FROM legacy.scan_evidence x
                   WHERE x.batch_id = n.batch_id AND x.received_at = n.received_at
                     AND x.site = n.site AND x.slot = n.slot
                     AND x.observed_raw IS DISTINCT FROM (CASE x.smart_attribute
                         WHEN 5 THEN t.smart_5_raw WHEN 187 THEN t.smart_187_raw WHEN 197 THEN t.smart_197_raw END)
                ), 0) END AS cost,
                CASE WHEN recalibrated THEN coalesce((
                    SELECT sum(coalesce(w.alternate_penalty,x.mismatch_penalty))
                    FROM legacy.scan_evidence x LEFT JOIN legacy.scan_reweights w
                    USING (batch_id, received_at, site, slot, signal_id)
                    WHERE x.batch_id = n.batch_id AND x.received_at = n.received_at
                      AND x.site = n.site AND x.slot = n.slot
                      AND x.observed_raw IS DISTINCT FROM (CASE x.smart_attribute
                          WHEN 5 THEN t.smart_5_raw WHEN 187 THEN t.smart_187_raw WHEN 197 THEN t.smart_197_raw END)
                ), 0) END AS alternate_cost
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
           ARRAY(SELECT DISTINCT ON (c.device) c.drive FROM candidates c ORDER BY c.device),
           CASE WHEN weighted THEN ARRAY(SELECT c.cost FROM candidates c ORDER BY c.id,c.device) END,
           CASE WHEN recalibrated THEN ARRAY(SELECT c.alternate_cost FROM candidates c ORDER BY c.id,c.device) END
    INTO edges, offsets, drive_names, costs, alternatives;
    offsets := array_prepend(1, offsets);
    IF weighted THEN
        SELECT x.tolerance INTO budget FROM legacy.scan_tolerances x
        WHERE x.batch_id = $1 AND x.received_at = $2;
        IF recalibrated AND costs IS DISTINCT FROM alternatives THEN
            matches := maintenance.scan_robust(edges, offsets, costs, alternatives, cardinality(drive_names), coalesce(budget,0));
        ELSE
            matches := maintenance.scan_weighted(edges, offsets, costs, cardinality(drive_names), coalesce(budget,0));
        END IF;
    ELSE
        owners := array_fill(0, ARRAY[cardinality(drive_names)]);
        matches := array_fill(0, ARRAY[cardinality(offsets)-1]);
        FOR left_id IN 1 .. cardinality(matches) LOOP
            owners := maintenance.scan_augment(edges, offsets, owners, left_id, 0);
            EXIT WHEN owners IS NULL;
        END LOOP;
        IF owners IS NULL THEN
            matches := NULL;
        ELSE
            FOR right_id IN 1 .. cardinality(owners) LOOP
                IF owners[right_id] <> 0 THEN matches[owners[right_id]] := right_id; END IF;
            END LOOP;
        END IF;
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
        IF matches IS NULL THEN
            status := 'CONTRADICTORY';
        ELSIF (CASE WHEN weighted THEN right_id > 0
                    ELSE maintenance.scan_augment(edges, offsets, owners, left_id, right_id) IS NULL END) THEN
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
