"""Grade only the public SQL API against a fresh PostgreSQL database."""
import json
import random
import secrets
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

import pytest

from report_regressions import BUNDLED, SLOTS, replay, scratch, table, write_table


BASE = "2013-12-16T08:00:00Z"
DECISION = "2013-12-16T12:00:00Z"
LATE = "2013-12-18T12:00:00Z"
CUTOFF = "2013-12-16"
MIGRATION = Path("/app/submission/migrate.sql")


def client(role="agent"):
    return ["/usr/bin/psql", "-U", role, "-XqAt",
            "-v", "ON_ERROR_STOP=1"]


def execute(args=(), variables=None, script=None, *, role="agent", error=False):
    command = client(role)
    for key, val in (variables or {}).items():
        command.extend(("-v", f"{key}={val}"))
    if script is not None:
        command.extend(("-f", "-"))
    # The verifier-wide deadline in task.toml covers migration and ingestion.
    proc = subprocess.run(command + list(args), input=script, capture_output=True,
                          text=True, cwd="/app")
    if error:
        if proc.returncode != 3 or "ERROR:" not in proc.stderr:
            pytest.fail("Invalid batch did not raise a SQL error")
    elif proc.returncode:
        if "statement timeout" in proc.stderr:
            pytest.fail("Snapshot exceeded the 8-second limit")
        pytest.fail("Migration failed" if args else "Database query failed")
    return proc.stdout.strip()


def sql(script, *, variables=None, **kw):
    return execute(variables=variables, script=script, **kw)


def rows(query, **kw):
    return json.loads(sql(f"SELECT coalesce(jsonb_agg(to_jsonb(t)), '[]') FROM ({query}) t;", **kw))


def snapshot(day=CUTOFF, known=DECISION):
    result = rows("SELECT * FROM maintenance.slots_as_of(:'day'::date, :'known'::timestamptz)",
                  variables={"day": day, "known": known})
    mapped = {(r["site"], r["slot"]): (r["model_code"], r["drive"]) for r in result}
    assert len(mapped) == len(result), "query returned duplicate slots"
    return mapped


def scan_replay(site, requests, *, setup="BEGIN READ ONLY;", variables=None, role="agent"):
    """Give each combined snapshot its own timeout, then roll back the caller's fixture."""
    bindings = {**(variables or {}), "site": site}
    statements = [setup, "SET LOCAL statement_timeout = '8s';"]
    for i, request in enumerate(requests):
        day, known = f"day{i}", f"known{i}"
        bindings[day], bindings[known] = request["day"], request["known"]
        statements.append(f"""
            SELECT jsonb_build_object(
                'audit', (SELECT coalesce(jsonb_agg(a), '[]')
                          FROM maintenance.scan_audit(r.day, r.known) a WHERE a.site = :'site'),
                'slots', (SELECT coalesce(jsonb_object_agg_unique(s.slot, jsonb_build_array(s.model_code, s.drive)), '{{}}')
                          FROM maintenance.slots_as_of(r.day, r.known) s WHERE s.site = :'site'))
            FROM (VALUES (:'{day}'::date, :'{known}'::timestamptz)) AS r(day, known);
        """)
    statements.append("ROLLBACK;")
    result = sql("\n".join(statements), variables=bindings, role=role)
    return [json.loads(line) for line in result.splitlines()]


def assert_audit(actual, expected):
    key = lambda r: (r["batch_id"], r["site"], r["slot"])
    if sorted(actual, key=key) != sorted(expected, key=key):
        pytest.fail("scan_audit returned incorrect rows")


def ingest(events, **kw):
    result = sql("SELECT maintenance.ingest(:'batch'::jsonb);",
                 variables={"batch": json.dumps(events)}, **kw)
    if not kw.get("error"):
        return int(result)


def leg(key, before, after):
    return dict(site=key[0], slot=key[1], before=before, after=after)


def event(ident, effective, known, *legs, manifest=None):
    return dict(event_id=ident, manifest_id=manifest or ident, effective_on=effective,
                learned_at=known, legs=list(legs) or None)


def check_signatures():
    """Check declared outputs even when no rows exist or JSON erases types."""
    if sql("""
        SELECT prorettype = 'pg_catalog.int4'::regtype AND NOT proretset
        FROM pg_catalog.pg_proc
        WHERE oid = to_regprocedure('maintenance.ingest(jsonb)') AND prokind = 'f';
    """) != "t":
        pytest.fail("ingest must return one integer")

    for name, names in (
        ("scan_audit", ["batch_id", "site", "slot", "status", "model_code", "drive"]),
        ("slots_as_of", ["site", "slot", "model_code", "drive"]),
    ):
        # TABLE/OUT parameters live in pg_proc. A named composite uses pg_attribute.
        output = rows("""
            WITH RECURSIVE fn AS (
                SELECT p.* FROM pg_catalog.pg_proc p
                WHERE p.oid = to_regprocedure(:'signature') AND p.prokind = 'f' AND p.proretset
            ), result_type AS (
                -- Unwrap domains on the whole row, never on individual columns.
                SELECT typrelid, typbasetype
                FROM pg_catalog.pg_type t JOIN fn ON t.oid = fn.prorettype
                UNION ALL
                SELECT t.typrelid, t.typbasetype
                FROM pg_catalog.pg_type t JOIN result_type r ON t.oid = r.typbasetype
            ), fields AS (
                SELECT col, typ, pos FROM fn
                CROSS JOIN LATERAL unnest(proargnames, proallargtypes, proargmodes)
                    WITH ORDINALITY AS args(col, typ, mode, pos)
                WHERE prorettype = 'record'::regtype AND mode IN ('o', 'b', 't')
                UNION ALL
                SELECT attname::text, atttypid, attnum
                FROM result_type JOIN pg_catalog.pg_attribute ON attrelid = typrelid
                WHERE attnum > 0 AND NOT attisdropped
            )
            SELECT col, typ = 'pg_catalog.text'::regtype AS is_text FROM fields ORDER BY pos
        """, variables={"signature": f"maintenance.{name}(date,timestamptz)"})
        if [field["col"] for field in output] != names:
            pytest.fail(f"{name} must return the declared columns in order")
        if not all(field["is_text"] for field in output):
            pytest.fail(f"{name} must declare every output column as text")


def migrate():
    if (MIGRATION.is_symlink() or not MIGRATION.is_file()
            or set(MIGRATION.parent.iterdir()) != {MIGRATION}):
        pytest.fail("Submit only a regular migrate.sql file")
    # The verifier accepts SQL, without giving psql scripts access to its shell.
    execute(("-c", r"\restrict " + secrets.token_hex(32), "-f", str(MIGRATION)))
    check_signatures()


@pytest.fixture(scope="module")
def db():
    assert sql("SELECT session_user || ':' || current_database();") == "agent:retirement"
    assert sql("SELECT count(*) FROM legacy.smart;") == "230457"
    assert sql("SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls) "
               "FROM pg_roles WHERE rolname = current_user;") == "t"
    assert sql("SELECT has_table_privilege(current_user, 'legacy.slot_history', 'INSERT,UPDATE,DELETE');") == "f"
    devices = [(r["model_code"], r["drive"]) for r in rows(
        "SELECT d.model_code, d.drive FROM legacy.drives d JOIN legacy.models m USING (model_code) "
        "JOIN legacy.smart s USING (model,drive) WHERE s.date = DATE '2013-12-16' AND s.failure = 0 "
        "AND NOT EXISTS (SELECT FROM legacy.slot_history h WHERE (h.model_code,h.drive)=(d.model_code,d.drive)) "
        "ORDER BY d.model_code, d.drive LIMIT 30")]
    # Fresh operational identifiers and a real-identity slot with a gap and a reinstall.
    extra = [("CUTOVER", "bay-early"), ("CUTOVER", "bay-gap"), ("WEST ANNEX", "bay 'spare'"),
             ("WEST ANNEX", "spare transport"), ("WEST", "ANNEX bay 'spare'"), ("CUTOVER", "reserve")]
    auxiliary = [("QA AUX", slot) for slot in ("validation", "rollback", "left", "right", "shared")]
    for site, slot in extra + auxiliary:
        sql("INSERT INTO legacy.slots VALUES (:'site', :'slot');", role="fixture",
            variables={"site": site, "slot": slot})
    sql("INSERT INTO legacy.slot_history VALUES "
        "('CUTOVER','bay-gap','2013-11-01','2013-11-10',:'model',:'drive'), "
        "('CUTOVER','bay-gap','2013-11-19','2014-02-01',:'model',:'drive');",
        role="fixture", variables=dict(zip(("model", "drive"), devices[0])))
    history = rows("SELECT * FROM legacy.slot_history")
    migrate()
    return devices, extra, history


def expected(history, events, day, known):
    """Independent imperative replay for manifest-only cutoffs (no visible scans)."""
    instant = datetime.fromisoformat(known)
    if instant < datetime.fromisoformat(BASE):
        return {}
    latest = {}
    for e in sorted(events, key=lambda e: datetime.fromisoformat(e["learned_at"])):
        if datetime.fromisoformat(e["learned_at"]) <= instant:
            latest[e["manifest_id"]] = e
    active = [e for e in latest.values() if e["legs"] is not None]
    days = {v for h in history for v in (h["valid_from"], h["valid_to"]) if v}
    days.update(e["effective_on"] for e in active)
    state = {}
    for stamp in sorted(v for v in days if v <= day):
        assignments, cleared = {}, set()
        for h in history:
            key = h["site"], h["slot"]
            if stamp in (h["valid_from"], h["valid_to"]):
                cleared.add(key)
            if stamp == h["valid_from"]:
                assignments[key] = h["model_code"], h["drive"]
        state = {k: v for k, v in state.items() if k not in cleared and v not in assignments.values()}
        state.update(assignments)
        pending = sorted((e for e in active if e["effective_on"] == stamp),
                         key=lambda e: e["manifest_id"].encode())
        while pending:
            for i, e in enumerate(pending):
                entries = {(l["site"], l["slot"]): l for l in e["legs"]}
                want = {k: tuple(l["before"]) if l["before"] is not None else None for k, l in entries.items()}
                if any(state.get(k) != v for k, v in want.items()):
                    continue
                new = {k: v for k, v in state.items() if k not in entries}
                new.update({k: tuple(l["after"]) for k, l in entries.items() if l["after"] is not None})
                if len(new) == len(set(new.values())):
                    state = new
                    pending.pop(i)
                    break
            else:
                break
    return state


def test_baseline_migration(db):
    """Preserve the legacy interval snapshot, including gaps and exact boundaries."""
    _, _, history = db
    assert snapshot(known="2013-12-16T07:59:59.999999Z") == {}
    boundaries = {"2013-10-23", CUTOFF, "2014-02-01"}
    for h in history:
        for value in (h["valid_from"], h["valid_to"]):
            if value:
                boundaries.update([value, str(date.fromisoformat(value) - timedelta(days=1))])
    for day in sorted(boundaries):
        actual = snapshot(day, BASE)
        assert actual == {(h["site"], h["slot"]): (h["model_code"], h["drive"])
                          for h in history if h["valid_from"] <= day
                          and (h["valid_to"] is None or day < h["valid_to"])}, day
    migrate()
    assert sorted(map(str, rows("SELECT * FROM legacy.slot_history"))) == sorted(map(str, history))


def test_dense_weighted_batch(db):
    """All 128 slots have all 153 candidates before secondary readings."""
    site, code, prefix = "QA weighted dense", "QA-DENSE", "d863f8b9ad01"
    batch, day, known = "QA weighted dense batch", "2014-08-04", "2014-08-06T12:00:00Z"
    setup = """
        BEGIN;
        INSERT INTO legacy.calendar VALUES (:'day', 1) ON CONFLICT DO NOTHING;
        INSERT INTO legacy.models VALUES (:'code', 'QA dense disk', 'test', 'test');
        INSERT INTO legacy.smart (date, model, drive, failure, smart_5_raw, smart_187_raw)
        SELECT :'day'::date, 'QA dense disk', 'd-' || :'prefix' || 'a' || lpad(i::text, 3, '0'),
               0, 0, (i >= 64)::integer
        FROM generate_series(0, 88) AS g(i)
        UNION ALL
        SELECT :'day'::date, 'QA dense disk', 'd-' || :'prefix' || 'b' || lpad(i::text, 3, '0'),
               0, i, 0
        FROM generate_series(1, 64) AS g(i);
        INSERT INTO legacy.drives (model_code, drive)
        SELECT :'code', drive FROM legacy.smart WHERE date = :'day' AND model = 'QA dense disk';
        INSERT INTO legacy.slots (site, slot)
        SELECT :'site', 'flex ' || lpad(i::text, 3, '0') FROM generate_series(0, 63) AS g(i)
        UNION ALL
        SELECT :'site', 'fixed ' || lpad(i::text, 3, '0') FROM generate_series(1, 64) AS g(i);
        INSERT INTO legacy.scan_batches VALUES (:'batch', :'known', :'day', false);
        INSERT INTO legacy.scan_slots (batch_id, received_at, site, slot, model_code, drive_prefix)
        SELECT :'batch', :'known', site, slot, :'code', :'prefix' FROM legacy.slots WHERE site = :'site';
        INSERT INTO legacy.scan_evidence
        SELECT batch_id, received_at, site, slot, reading.signal, reading.attr, reading.raw, reading.penalty
        FROM legacy.scan_slots
        CROSS JOIN LATERAL (VALUES
            ('raw-5', 5, CASE WHEN slot LIKE 'fixed %' THEN split_part(slot, ' ', 2)::integer ELSE 0 END, 100),
            ('raw-187', 187, 0, 2)
        ) AS reading(signal, attr, raw, penalty)
        WHERE batch_id = :'batch' AND received_at = :'known';
        INSERT INTO legacy.scan_tolerances VALUES (:'batch', :'known', 2);
        SET LOCAL ROLE agent;
    """
    actual, = scan_replay(site, [dict(day=day, known=known)], setup=setup, role="fixture",
                          variables=dict(code=code, prefix=prefix, batch=batch, day=day, known=known))

    # A raw-5 mismatch costs 100: each fixed slot must keep its sole match.
    # Flex slots share 64 zero-cost drives and 25 spares at the tolerance of 2.
    fixed = {f"fixed {i:03}": [code, f"d-{prefix}b{i:03}"] for i in range(1, 65)}
    confirmed = [dict(batch_id=batch, site=site, slot=slot, status="CONFIRMED", model_code=model, drive=drive)
                 for slot, (model, drive) in fixed.items()]
    ambiguous = [dict(batch_id=batch, site=site, slot=f"flex {i:03}", status="AMBIGUOUS", model_code=None, drive=None)
                 for i in range(64)]
    assert_audit(actual["audit"], confirmed + ambiguous)
    assert actual["slots"] == fixed


def test_dense_scalar_tray_rotations_at_tolerance_boundaries(db):
    """A one-position shift cannot change a single slot without rotating its tray."""
    site, batch, code = "QA tray bench", "QA tray correction", "QA-TRAY"
    day = "2014-09-20"
    knowns = [f"2014-09-{n}T12:00:00Z" for n in (21, 22, 23, 24)]
    tolerances = (47, 48, 79, 80)
    setup = """
        BEGIN;
        INSERT INTO legacy.calendar VALUES (:'day', 1) ON CONFLICT DO NOTHING;
        INSERT INTO legacy.models VALUES (:'code', 'QA tray disk', 'test', 'test');
        INSERT INTO legacy.smart (date, model, drive, failure, smart_5_raw)
        SELECT :'day'::date, 'QA tray disk', 'd-acafe' || lpad(i::text, 3, '0'), 0, i
        FROM generate_series(0, 152) AS g(i);
        INSERT INTO legacy.drives (model_code, drive)
        SELECT :'code', drive FROM legacy.smart WHERE date = :'day' AND model = 'QA tray disk';
        INSERT INTO legacy.slots (site, slot)
        SELECT :'site', lpad(i::text, 3, '0') FROM generate_series(0, 127) AS g(i);
        INSERT INTO legacy.scan_batches
        SELECT :'batch', ts, :'day', false
        FROM unnest(ARRAY[:'receipt0', :'receipt1', :'receipt2', :'receipt3']::timestamptz[]) AS r(ts);
        INSERT INTO legacy.scan_slots (batch_id, received_at, site, slot, model_code, drive_prefix)
        SELECT b.batch_id, b.received_at, s.site, s.slot, :'code', 'acafe'
        FROM legacy.scan_batches b CROSS JOIN legacy.slots s
        WHERE b.batch_id = :'batch' AND s.site = :'site';
        INSERT INTO legacy.scan_evidence
        SELECT batch_id, received_at, site, slot, signal, 5, observed, penalty
        FROM legacy.scan_slots
        CROSS JOIN LATERAL (VALUES
            ('identity', slot::integer, 10001),
            ('successor', CASE slot::integer WHEN 47 THEN 0 WHEN 127 THEN 48
                          ELSE slot::integer + 1 END, 10000)
        ) AS reading(signal, observed, penalty)
        WHERE batch_id = :'batch';
        INSERT INTO legacy.scan_tolerances VALUES
            (:'batch', :'receipt0', :tol0), (:'batch', :'receipt1', :tol1),
            (:'batch', :'receipt2', :tol2), (:'batch', :'receipt3', :tol3);
        SET LOCAL ROLE agent;
    """
    results = scan_replay(site, [dict(day=day, known=k) for k in knowns],
                          setup=setup, role="fixture",
                          variables=dict(code=code, batch=batch, day=day,
                                         **{f"receipt{i}": k for i, k in enumerate(knowns)},
                                         **{f"tol{i}": t for i, t in enumerate(tolerances)}))

    # Every slot can use every drive. The identity costs 10000 per slot, the
    # successor 10001, and all other choices (including spares) 20001. The
    # all-identity assignment attains the sum of the slot minima, so no other
    # choices besides identity or successor fit even the largest budget (80).
    # Choosing a successor displaces the next slot's identity, forcing a full
    # rotation of that tray at +1 per slot. Thus 128/80/80/0 identities remain
    # forced: precisely the identities in trays too long to rotate.
    trays = (range(0, 48), range(48, 128))
    for actual, tolerance in zip(results, tolerances, strict=True):
        fixed = {f"{i:03}": [code, f"d-acafe{i:03}"]
                 for tray in trays if len(tray) > tolerance for i in tray}
        audit = []
        for i in range(128):
            slot = f"{i:03}"
            model, drive = fixed.get(slot, (None, None))
            audit.append(dict(batch_id=batch, site=site, slot=slot, model_code=model, drive=drive,
                              status="CONFIRMED" if slot in fixed else "AMBIGUOUS"))
        assert_audit(actual["audit"], audit)
        assert actual["slots"] == fixed, tolerance


def test_crane_tolerance_changes_manifest_eligibility(db):
    """A public scan enables a move; the corrected tolerance revokes it on replay."""
    _, _, history = db
    site = "CRANE"
    before = "2013-12-27T08:59:59.999999Z"
    receipt, correction, withdrawal = (f"2013-12-{n}T09:00:00Z" for n in (27, 28, 29))
    x, y = ["S15B", "d-0da6a39d7921f4fd"], ["S15B", "d-0db166287780aeb9"]
    # S10 is empty on the effective day. The move needs the scan's S05 identity,
    # not the legacy S05 occupant. The move is rolled back after replay.
    move = event("crane:scan-conditioned-move", CUTOFF, receipt,
                 leg((site, "S05"), x, None), leg((site, "S10"), None, x))
    setup = r"""BEGIN;
        SELECT maintenance.ingest(:'events'::jsonb) \g /dev/null
        SET TRANSACTION READ ONLY;
    """
    knowns = (before, receipt, correction, withdrawal)
    results = scan_replay(site, [dict(day=CUTOFF, known=k) for k in knowns],
                          setup=setup, variables={"events": json.dumps([move])})

    # Derive the unchanged bays from legacy history and the affected bays from
    # the public receipt, independently of both SQL APIs under test.
    baseline = {h["slot"]: [h["model_code"], h["drive"]] for h in history if h["site"] == site
                and h["valid_from"] <= CUTOFF and (h["valid_to"] is None or CUTOFF < h["valid_to"])}
    cleared = {slot: pair for slot, pair in baseline.items() if slot not in {"S05", "S06"}}

    def audit(status, pairs):
        return [dict(batch_id="CRANE-DEC16", site=site, slot=slot, status=status, model_code=model, drive=drive)
                for slot, (model, drive) in zip(("S05", "S06"), pairs, strict=True)]

    wanted = [([], baseline),
              (audit("CONFIRMED", (x, y)), {**cleared, "S06": y, "S10": x}),
              (audit("AMBIGUOUS", ((None, None), (None, None))), cleared),
              ([], baseline)]
    for result, known, (audit_rows, occupied) in zip(results, knowns, wanted, strict=True):
        assert_audit(result["audit"], audit_rows)
        assert result["slots"] == occupied, known


def test_valid_replay_and_two_clocks(db):
    """A correction moves effective day; selection must precede effective filtering."""
    devices, (key, _, other, *_), _ = db
    a = event("work:'091'", "2013-11-14", "2013-12-16T12:16:15.012345Z",
              leg(key, None, devices[1]), leg(other, None, devices[2]))
    alias = dict(a, learned_at="2013-12-16T07:16:15.012345-05:00", legs=a["legs"][::-1])
    amendment = event("rescheduled", "2013-11-22", "2013-12-17T17:00:00+01:00",
                      leg(key, None, devices[3]), manifest=a["manifest_id"])
    withdrawal = event("cancelled", "2014-02-03", LATE, manifest=a["manifest_id"])
    assert ingest([]) == 0
    assert ingest([amendment, withdrawal, amendment]) == 2
    assert ingest([alias, a]) == 1
    assert key not in snapshot("2013-11-14", "2013-12-16T12:16:15.012344Z")
    assert snapshot("2013-11-14", a["learned_at"])[key] == devices[1]
    assert key not in snapshot("2013-11-21", amendment["learned_at"])
    assert snapshot("2013-11-22", amendment["learned_at"])[key] == devices[3]
    assert other not in snapshot("2013-11-22", amendment["learned_at"])
    assert key not in snapshot("2013-11-22", LATE)
    migrate()
    assert ingest([amendment, a, alias, withdrawal]) == 0


def test_retroactive_chain(db):
    """Cross-site three-cycle, same-day rescan, and changed downstream eligibility."""
    devices, (a, _, b, c, d, e), history = db
    x, y, z, w, v = devices[1:6]
    t0, t1, t2, t3 = (f"2013-12-{n}T13:00:00Z" for n in (19, 20, 21, 22))
    start = "2013-12-10"
    day = "2013-12-11"
    load = event("chain-init", start, t0, leg(a,None,x), leg(b,None,y), leg(c,None,z))
    cycle = event("cycle-v1", day, t0, leg(a,x,z), leg(b,y,x), leg(c,z,y), manifest="Z-cycle")
    # A sorts before Z but needs the cycle; 0 can match before but would duplicate x.
    move = event("chain-move", day, t0, leg(b,x,None), leg(d,None,x), manifest="A-move")
    steal = event("chain-steal", day, t0, leg(e,None,x), leg(c,z,w), manifest="0-steal")
    race = event("chain-race", day, t0, leg(b,x,None), leg(e,None,x), manifest="a-race")
    follow = event("chain-follow", "2013-12-12", t0, leg(d,x,None), leg(e,None,x), leg(a,z,v))
    expired = event("chain-expired", day, t0, leg(a,v,w))
    changed = event("cycle-v2", day, t1, leg(a,x,y), leg(b,y,z), leg(c,z,x), manifest="Z-cycle")
    cancel = event("cycle-v3", day, t2, manifest="Z-cycle")
    restored = event("cycle-v4", day, t3, *cycle["legs"], manifest="Z-cycle")
    archive = [load, cycle, move, steal, race, follow, expired, changed, cancel, restored]
    assert ingest(archive[::-1]) == len(archive)
    for when in (start, day, follow["effective_on"], CUTOFF):
        for known in (t0, t1, t2, t3):
            assert snapshot(when, known) == expected(history, archive, when, known), (when, known)
    assert [snapshot(CUTOFF, t).get(e) for t in (t0,t1,t2,t3)] == [x,None,None,x]


def test_legacy_reclaims_moved_drive_and_clears_end(db):
    """Legacy unload clears corrected occupancy and a later start reclaims the moved drive."""
    devices, (a, gap, b, *_), history = db
    x, y = devices[:2]
    t = "2013-12-23T19:00:00Z"
    events = [event("boundary-move", "2013-11-09", t, leg(gap,x,y), leg(a,None,x)),
              event("boundary-reclaim", "2013-11-19", t, leg(gap,x,None), leg(b,None,x))]
    assert ingest(events) == 2
    for day in ("2013-11-09", "2013-11-10", "2013-11-19"):
        assert snapshot(day, t) == expected(history, events, day, t)
    assert snapshot("2013-11-19", t).get(b) == x


VARIANTS = [
    "object", "null", "scalar", "array_item", "missing", "extra", "blank", "numeric", "bad_pair",
    "wrong_slot", "wrong_device", "wrong_pair", "day", "bad_time", "no_offset", "precision", "baseline_time",
    "id_collision", "coordinate_collision", "stored_id", "stored_coordinate",
    "empty_legs", "duplicate_slot", "bad_leg_keys", "bad_before", "numeric_slot", "blank_manifest",
]


@pytest.mark.parametrize("variant", VARIANTS)
def test_invalid_batch_rolls_back_and_recovers(db, variant):
    """Reject the entire malformed batch and accept its valid prefix on retry."""
    devices, _, _ = db
    key = ("QA AUX", "validation")
    index = VARIANTS.index(variant)
    effective = str(date(2014, 2, 1) + timedelta(days=index * 2))
    prior_day = str(date.fromisoformat(effective) - timedelta(days=1))
    known = "2014-01-20T08:00:00Z"
    anchor = event("recovery/" + variant, effective, known, leg(key, None, None))
    other = event("invalid/" + variant, effective, "2014-01-20T09:00:00Z", leg(key, None, devices[6]))
    def with_leg(**changes):
        return [anchor, dict(other, legs=[dict(other["legs"][0], **changes)])]

    if variant in ("stored_id", "stored_coordinate"):
        stored = event("stored/" + variant, prior_day, known)
        assert ingest([stored]) == 1
    bad = {
        "object": other, "null": None, "scalar": True, "array_item": [anchor, []],
        "missing": [anchor, {k: v for k, v in other.items() if k != "legs"}],
        "extra": [anchor, dict(other, arrived_at=known)], "blank": [anchor, dict(other, event_id=" \t ")],
        "numeric": [anchor, dict(other, event_id=17)], "bad_pair": with_leg(after=[devices[6][0], None]),
        "wrong_slot": with_leg(slot="not registered"),
        "wrong_device": with_leg(after=[devices[6][0], "d-does-not-exist"]),
        "wrong_pair": with_leg(after=["W3" if devices[6][0] != "W3" else "B3", devices[6][1]]),
        "day": [anchor, dict(other, effective_on="2013-11-31")],
        "bad_time": [anchor, dict(other, learned_at="2013-12-20T24:00:00Z")],
        "no_offset": [anchor, dict(other, learned_at="2013-12-20T09:00:00")],
        "precision": [anchor, dict(other, learned_at="2013-12-20T09:00:00.0000001Z")],
        "baseline_time": [anchor, dict(other, learned_at="2013-12-16T09:00:00+01:00")],
        "id_collision": [anchor, dict(other, event_id=anchor["event_id"])],
        "coordinate_collision": [anchor, dict(other, manifest_id=anchor["manifest_id"],
                                              learned_at="2014-01-20T03:00:00-05:00")],
        "empty_legs": [anchor, dict(other, legs=[])],
        "duplicate_slot": [anchor, dict(other, legs=other["legs"] * 2)],
        "bad_leg_keys": with_leg(note="move"), "bad_before": with_leg(before=["unknown", "drive"]),
        "numeric_slot": with_leg(slot=17), "blank_manifest": [anchor, dict(other, manifest_id="\n\t ")],
    }.get(variant)
    if variant == "stored_id":
        bad = [anchor, dict(other, event_id=stored["event_id"])]
    elif variant == "stored_coordinate":
        bad = [anchor, dict(stored, event_id=other["event_id"], learned_at="2014-01-20T03:00:00-05:00")]
    before = snapshot(effective, known)
    ingest(bad, error=True)
    assert snapshot(effective, known) == before
    assert ingest([anchor]) == 1
    assert snapshot(effective, known) == before
    assert ingest([anchor]) == 0


def test_caller_can_rollback(db):
    """Roll back a successful ingestion under the caller's outer transaction."""
    devices, _, _ = db
    key = ("QA AUX", "rollback")
    item = event("caller-rolls-back", "2014-01-01", "2013-12-21T08:00:00Z", leg(key, None, devices[9]))
    params = {"batch": json.dumps([item])}
    before = snapshot("2014-01-01", item["learned_at"])
    assert sql("BEGIN;\nSELECT maintenance.ingest(:'batch'::jsonb);\nROLLBACK;", variables=params) == "1"
    assert snapshot("2014-01-01", item["learned_at"]) == before
    assert ingest([item]) == 1
    assert snapshot("2014-01-01", item["learned_at"])[key] == devices[9]


def test_concurrent_overlapping_batches(db):
    """Accept each shared ID once while retaining both writers' disjoint updates."""
    devices, _, _ = db
    a, b, c = [("QA AUX", x) for x in ("shared", "left", "right")]
    t = "2013-12-23T07:20:00Z"
    shared = event("parallel:shared", "2014-01-16", t, leg(a,None,devices[10]), leg(b,None,devices[11]))
    alias = dict(shared, learned_at="2013-12-23T01:20:00-06:00", legs=shared["legs"][::-1])
    left = event("parallel:left", "2014-01-17", t, leg(a,devices[10],devices[11]), leg(b,devices[11],devices[10]))
    right = event("parallel:right", "2014-01-18", t, leg(b,devices[10],None), leg(c,None,devices[10]))
    gate = Barrier(2, timeout=5)

    def writer(batch):
        gate.wait()
        return int(sql("BEGIN;\nSELECT maintenance.ingest(:'batch'::jsonb);\n"
                       "SELECT pg_sleep(0.3) \\g /dev/null\nCOMMIT;",
                       variables={"batch": json.dumps(batch)}))

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(writer, [[shared, left], [right, alias]])) == [1, 2]
    after = snapshot(right["effective_on"], t)
    assert (after.get(a), after.get(b), after.get(c)) == (devices[11], None, devices[10])
    assert ingest([right, shared, left]) == 0


def test_shuffled_retroactive_archive(db):
    """Compare full historical slices for generated, interacting revision histories."""
    devices, keys, history = db
    rng = random.Random(13280)
    keys = [keys[i] for i in (0, 2, 3, 4, 5)]
    events = []
    origin = datetime(2013, 12, 16, 8, tzinfo=timezone.utc)
    for scene in range(10):
        start = date(2014, 3, 1) + timedelta(days=4 * scene)
        day, next_day = str(start + timedelta(days=1)), str(start + timedelta(days=2))
        t0 = (origin + timedelta(seconds=120 * scene + 1)).isoformat()
        t1 = (origin + timedelta(seconds=120 * scene + 61)).isoformat()
        a,b,c,d,e = rng.sample(keys, len(keys))
        x,y,z = rng.sample(devices[14:], 3)
        prefix = f"arc-{rng.getrandbits(52):013x}"
        root = event(prefix+"-seed", str(start), t0, leg(a,None,x), leg(b,None,y), leg(c,None,z))
        cycle = event(prefix+"-z", day, t0, leg(a,x,y), leg(b,y,z), leg(c,z,x))
        progress = event(prefix+"-a", day, t0, leg(c,x,None), leg(d,None,x))
        finish = event(prefix+"-next", next_day, t0, leg(d,x,None), leg(e,None,x))
        change = event(prefix+"-rev", day, t1, manifest=cycle["manifest_id"])
        if scene % 2:
            change["legs"] = [leg(a,x,z), leg(b,y,x), leg(c,z,y)]
        cleanup = event(prefix+"-unload", str(start + timedelta(days=3)), t0,
                        *(leg(k,v,None) for k,v in ((a,y),(b,z),(e,x))))
        alt = expected(history, [root, change], next_day, t1)
        correct_cleanup = event(prefix+"-cleanup-rev", cleanup["effective_on"], t1,
                                *(leg(k,alt[k],None) for k in keys if k in alt), manifest=cleanup["manifest_id"])
        events.extend([root, cycle, progress, finish, change, cleanup, correct_cleanup])
    rng.shuffle(events)
    for offset in range(0, len(events), 19):
        chunk = events[offset:offset + 19]
        assert ingest(chunk + chunk[::3]) == len(chunk)
    assert ingest(events[::-1]) == 0
    for scene in range(10):
        for offset in (1, 2, 3):
            day = str(date(2014, 3, 1) + timedelta(days=4 * scene + offset))
            for seconds in (1, 60, 61):
                known = (origin + timedelta(seconds=120 * scene + seconds)).isoformat()
                assert snapshot(day, known) == expected(history, events, day, known), (day, known)


def test_report_uses_decision_time(db, scratch):
    """Supply the optimizer with the historical assignment and its later revision."""
    # Pick an active slot from the original baseline. The correction is learned
    # after dispatch and turns the same ticket into UNMAPPED on later replay.
    at_dispatch = snapshot()
    ticket = next(r for r in table(BUNDLED / "tickets.csv") if r["site"] == "LOOM"
                  and (r["site"], r["slot"]) in at_dispatch)
    key = ticket["site"], ticket["slot"]
    spare = ("QA AUX", "rollback")
    move = event("report:relocate", CUTOFF, LATE, leg(key, at_dispatch[key], None),
                 leg(spare, None, at_dispatch[key]))
    assert ingest([move]) == 1
    case = scratch / "fixture"
    shutil.copytree(BUNDLED, case)
    output = scratch / "candidate" / "sql-report"

    def report(instant):
        return replay(case, output, ["/opt/retirement/report", instant, str(output)])

    _, old, _ = report(DECISION)
    slots = [r for r in table(case / "slot_history.csv") if (r["site"], r["slot"]) != key]
    write_table(case / "slot_history.csv", SLOTS, [tuple(r[k] for k in SLOTS) for r in slots])
    _, revised, _ = report(LATE)
    assert old != revised
    assert next(r[1] for r in revised if r[0] == ticket["ticket_id"]) == "UNMAPPED"
