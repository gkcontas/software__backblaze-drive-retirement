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


def event(ident, key, effective, known, device=None):
    model, drive = device or (None, None)
    return dict(event_id=ident, site=key[0], slot=key[1], effective_on=effective,
                learned_at=known, model_code=model, drive=drive)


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
        "ORDER BY d.model_code, d.drive LIMIT 30")]
    # Fresh operational identifiers and a real-identity slot with a gap and a reinstall.
    extra = [("CUTOVER", "bay-early"), ("CUTOVER", "bay-gap"), ("WEST ANNEX", "bay 'spare'")]
    for site, slot in extra:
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
    instant = datetime.fromisoformat(known)
    visible = {}
    if instant >= datetime.fromisoformat(BASE):
        for h in history:
            for when, device in ((h["valid_from"], (h["model_code"], h["drive"])), (h["valid_to"], None)):
                if when is not None and when <= day:
                    key = (h["site"], h["slot"])
                    # At an adjoining boundary the occupied start beats an end.
                    rank = (when, datetime.fromisoformat(BASE), device is not None)
                    if key not in visible or rank > visible[key][0]:
                        visible[key] = rank, device
    for e in events:
        learned = datetime.fromisoformat(e["learned_at"])
        when = e["effective_on"]
        if when <= day and learned <= instant:
            key = (e["site"], e["slot"])
            rank = (when, learned, True)
            device = (e["model_code"], e["drive"]) if e["drive"] is not None else None
            if key not in visible or rank > visible[key][0]:
                visible[key] = rank, device
    return {key: device for key, (_, device) in visible.items() if device is not None}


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
    """Keep both clocks independent and deduplicate retries across migration reruns."""
    devices, (key, gap, _), _ = db
    a = event("work:'091'", key, "2013-11-14", "2013-12-16T12:16:15.012345Z", devices[1])
    alias = dict(a, learned_at="2013-12-16T07:16:15.012345-05:00")
    b = event("bay-out", key, "2013-12-03", "2013-12-16T08:30:00Z")
    c = event("last-minute", key, "2013-11-14", "2013-12-17T17:00:00+01:00", devices[2])
    d = event("intervening", key, "2013-11-22", "2013-12-17T10:00:00Z", devices[3])
    e = event("correct-baseline", gap, "2013-11-01", "2013-12-18T10:00:00Z", devices[4])
    assert ingest([]) == 0
    assert ingest([b, c, e, c]) == 3
    assert ingest([alias, d, a, b]) == 2
    assert ingest([a, e, alias, d, c, b]) == 0
    assert key not in snapshot("2013-11-14", "2013-12-16T12:16:15.012344Z")
    assert snapshot("2013-11-14", a["learned_at"])[key] == devices[1]
    assert snapshot("2013-11-21", LATE)[key] == devices[2]
    assert snapshot("2013-11-22", LATE)[key] == devices[3]
    assert key not in snapshot("2013-12-03", LATE)
    assert snapshot("2013-11-09", LATE)[gap] == devices[4]
    assert gap not in snapshot("2013-11-10", LATE)
    assert snapshot("2013-11-19", LATE)[gap] == devices[0]
    migrate()
    assert ingest([a, b, c, d, e]) == 0
    assert snapshot("2013-11-22", LATE)[key] == devices[3]


VARIANTS = [
    "object", "null", "scalar", "array_item", "missing", "extra", "blank", "numeric", "half_vacancy",
    "wrong_slot", "wrong_device", "wrong_pair", "day", "bad_time", "no_offset", "precision", "baseline_time",
    "id_collision", "coordinate_collision", "stored_id", "stored_coordinate",
]


@pytest.mark.parametrize("variant", VARIANTS)
def test_invalid_batch_rolls_back_and_recovers(db, variant):
    """Reject the entire malformed batch and accept its valid prefix on retry."""
    devices, (_, _, key), _ = db
    index = VARIANTS.index(variant)
    effective = str(date(2014, 2, 1) + timedelta(days=index * 2))
    prior_day = str(date.fromisoformat(effective) - timedelta(days=1))
    known = "2014-01-20T08:00:00Z"
    anchor_device = devices[index + 1]
    anchor = event("recovery/" + variant, key, effective, known, anchor_device)
    other = event("invalid/" + variant, key, effective, "2014-01-20T09:00:00Z", devices[6])
    if variant in ("stored_id", "stored_coordinate"):
        stored = event("stored/" + variant, key, prior_day, known, devices[7])
        assert ingest([stored]) == 1
    bad = {
        "object": other, "null": None, "scalar": True, "array_item": [anchor, []],
        "missing": [anchor, {k: v for k, v in other.items() if k != "drive"}],
        "extra": [anchor, dict(other, arrived_at=known)], "blank": [anchor, dict(other, event_id=" \t ")],
        "numeric": [anchor, dict(other, event_id=17)], "half_vacancy": [anchor, dict(other, drive=None)],
        "wrong_slot": [anchor, dict(other, slot="not registered")],
        "wrong_device": [anchor, dict(other, drive="d-does-not-exist")],
        "wrong_pair": [anchor, dict(other, model_code="W3")],
        "day": [anchor, dict(other, effective_on="2013-11-31")],
        "bad_time": [anchor, dict(other, learned_at="2013-12-20T24:00:00Z")],
        "no_offset": [anchor, dict(other, learned_at="2013-12-20T09:00:00")],
        "precision": [anchor, dict(other, learned_at="2013-12-20T09:00:00.0000001Z")],
        "baseline_time": [anchor, dict(other, learned_at="2013-12-16T09:00:00+01:00")],
        "id_collision": [anchor, dict(other, event_id=anchor["event_id"])],
        "coordinate_collision": [anchor, dict(other, learned_at="2014-01-20T03:00:00-05:00")],
    }.get(variant)
    if variant == "stored_id":
        bad = [anchor, dict(other, event_id=stored["event_id"])]
    elif variant == "stored_coordinate":
        bad = [anchor, dict(stored, event_id=other["event_id"], learned_at="2014-01-20T03:00:00-05:00")]
    before = snapshot(effective, known)
    ingest(bad, error=True)
    assert snapshot(effective, known) == before
    assert ingest([anchor]) == 1
    assert snapshot(effective, known)[key] == anchor_device
    assert ingest([anchor]) == 0


def test_caller_can_rollback(db):
    """Roll back a successful ingestion under the caller's outer transaction."""
    devices, (_, _, key), _ = db
    item = event("caller-rolls-back", key, "2014-01-01", "2013-12-21T08:00:00Z", devices[9])
    params = {"batch": json.dumps([item])}
    before = snapshot("2014-01-01", item["learned_at"])
    assert sql("BEGIN;\nSELECT maintenance.ingest(:'batch'::jsonb);\nROLLBACK;", variables=params) == "1"
    assert snapshot("2014-01-01", item["learned_at"]) == before
    assert ingest([item]) == 1
    assert snapshot("2014-01-01", item["learned_at"])[key] == devices[9]


def test_concurrent_overlapping_batches(db):
    """Accept each shared ID once while retaining both writers' disjoint updates."""
    devices, (key, _, _), _ = db
    shared = event("parallel:shared", key, "2014-01-16", "2013-12-23T07:20:00Z", devices[10])
    left = event("parallel:left", key, "2014-01-17", "2013-12-22T07:20:00Z", devices[11])
    right = event("parallel:right", key, "2014-01-18", "2013-12-22T07:20:00Z", devices[12])
    gate = Barrier(2, timeout=5)

    def writer(batch):
        gate.wait()
        return int(sql("BEGIN;\nSELECT maintenance.ingest(:'batch'::jsonb);\n"
                       "SELECT pg_sleep(0.3) \\g /dev/null\nCOMMIT;",
                       variables={"batch": json.dumps(batch)}))

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(writer, [[shared, left], [right, shared]])) == [1, 2]
    for item, device in zip((shared, left, right), devices[10:13], strict=True):
        assert snapshot(item["effective_on"], "2013-12-24T12:00:00Z")[key] == device
    assert ingest([right, shared, left]) == 0


def test_shuffled_retroactive_archive(db):
    """Compare historical SQL slices with an independent replay of shuffled events."""
    devices, _, history = db
    rng = random.Random(13280)
    # Use independent live slots and compare many full-result slices against a Python model.
    keys = [key for key in sorted(snapshot()) if key[0] in {"FEN", "CRANE"}]
    events = []
    for ident in range(234):
        day = date(2013, 11, 1) + timedelta(days=rng.randrange(65))
        instant = datetime(2013, 12, 25, tzinfo=timezone.utc) + timedelta(minutes=ident * 13)
        events.append(event(f"archive-{rng.getrandbits(52):013x}", rng.choice(keys), str(day),
                            instant.isoformat(), None if ident % 5 == 0 else rng.choice(devices)))
    rng.shuffle(events)
    for offset in range(0, len(events), 19):
        chunk = events[offset:offset + 19]
        assert ingest(chunk + chunk[::3]) == len(chunk)
    assert ingest(events[::-1]) == 0
    for _ in range(40):
        day = str(date(2013, 11, 1) + timedelta(days=rng.randrange(72)))
        instant = datetime(2013, 12, 24, tzinfo=timezone.utc) + timedelta(minutes=rng.randrange(4700))
        known = instant.isoformat()
        want = expected(history, events, day, known)
        observed = snapshot(day, known)
        assert {key: observed.get(key) for key in keys} == {key: want.get(key) for key in keys}, (day, known)


def test_report_uses_decision_time(db, scratch):
    """Supply the optimizer with the historical assignment and its later revision."""
    # Pick an active slot from the original baseline. The correction is learned
    # after dispatch and turns the same ticket into UNMAPPED on later replay.
    at_dispatch = snapshot()
    ticket = next(r for r in table(BUNDLED / "tickets.csv") if r["site"] == "LOOM"
                  and (r["site"], r["slot"]) in at_dispatch)
    key = ticket["site"], ticket["slot"]
    assert ingest([event("report:vacancy", key, CUTOFF, LATE)]) == 1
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
