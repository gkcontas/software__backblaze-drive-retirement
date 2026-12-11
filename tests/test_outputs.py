"""Grade only the public SQL API against a fresh PostgreSQL database."""
import json
import random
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
    return ["/usr/sbin/runuser", "-u", role, "--", "/usr/bin/psql", "-XqAt",
            "-v", "ON_ERROR_STOP=1"]


def execute(args=(), variables=None, script=None, *, role="agent", error=False):
    command = client(role)
    for key, val in (variables or {}).items():
        command.extend(("-v", f"{key}={val}"))
    if script is not None:
        command.extend(("-f", "-"))
    proc = subprocess.run(command + list(args), input=script, capture_output=True,
                          text=True, timeout=20, cwd="/app")
    if error:
        assert proc.returncode == 3 and "ERROR:" in proc.stderr, proc
    else:
        assert proc.returncode == 0, proc.stderr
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


def migrate():
    assert MIGRATION.is_file(), f"missing {MIGRATION}"
    execute(("-f", str(MIGRATION)))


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
        sql("INSERT INTO legacy.slots VALUES (:'site', :'slot');", role="postgres",
            variables={"site": site, "slot": slot})
    sql("INSERT INTO legacy.slot_history VALUES "
        "('CUTOVER','bay-gap','2013-11-01','2013-11-10',:'model',:'drive'), "
        "('CUTOVER','bay-gap','2013-11-19','2014-02-01',:'model',:'drive');",
        role="postgres", variables=dict(zip(("model", "drive"), devices[0])))
    history = rows("SELECT * FROM legacy.slot_history")
    migrate()
    return devices, extra, history


def expected(history, events, day, known):
    """Independent imperative replay using tuple keys and whole-state candidates."""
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
        return replay(case, output, ["/usr/sbin/runuser", "-u", "agent", "--", "/opt/retirement/report",
                                     instant, str(output)])

    # pytest's old regression scratch uses nobody; make this output parent agent-owned.
    shutil.chown(output.parent, user="agent", group="agent")
    _, old, _ = report(DECISION)
    slots = [r for r in table(case / "slot_history.csv") if (r["site"], r["slot"]) != key]
    write_table(case / "slot_history.csv", SLOTS, [tuple(r[k] for k in SLOTS) for r in slots])
    _, revised, _ = report(LATE)
    assert old != revised
    assert next(r[1] for r in revised if r[0] == ticket["ticket_id"]) == "UNMAPPED"
