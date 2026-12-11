"""Black-box scan reconciliation and inventory integration tests."""
import itertools
import json
import random
import shutil
from datetime import datetime

import pytest

from report_regressions import BUNDLED, SLOTS, replay, scratch, table, write_table
from test_outputs import CUTOFF, event, leg, migrate, snapshot, sql


RAW = ("smart_5_raw", "smart_187_raw", "smart_197_raw")
DAY, NEXT = "2014-08-04", "2014-08-05"
T0, T1, T2, T3 = (f"2014-08-{n:02}T12:00:00Z" for n in (6, 7, 8, 9))


def graph_result(scans, telemetry, codes, day):
    """Small graphs only: try every candidate tuple, independently of SQL."""
    candidates = [
        [(s['model_code'], t['drive']) for t in telemetry
         if t['date'] == day and t['model'] == codes[s['model_code']]
         and t['drive'].startswith('d-' + s['drive_prefix'])
         and all(s[k] in (None, '') or (t[k] not in (None, '') and int(s[k]) == int(t[k])) for k in RAW)]
        for s in scans
    ]
    full = [assignment for assignment in itertools.product(*candidates)
            if len(set(assignment)) == len(scans)]
    result = []
    for i, s in enumerate(scans):
        possible = {a[i] for a in full}
        identity = next(iter(possible)) if len(possible) == 1 else (None, None)
        status = {0: 'CONTRADICTORY', 1: 'CONFIRMED'}.get(len(possible), 'AMBIGUOUS')
        result.append(dict(batch_id=s['batch_id'], site=s['site'], slot=s['slot'], status=status,
                           model_code=identity[0], drive=identity[1]))
    return result


def oracle(batches, scans, telemetry, codes, day, known):
    selected = {}
    instant = datetime.fromisoformat
    for b in sorted(batches, key=lambda b: instant(b['received_at'])):
        if instant(b['received_at']) <= instant(known):
            selected[b['batch_id']] = b
    result = []
    for b in selected.values():
        if b['withdrawn'] or b['effective_on'] > day:
            continue
        revision = [s for s in scans if s['batch_id'] == b['batch_id']
                    and s['received_at'] == b['received_at']]
        result.extend(graph_result(revision, telemetry, codes, b['effective_on']))
    return result


def assert_audit(actual, expected):
    key = lambda r: (r['batch_id'], r['site'], r['slot'])
    assert sorted(actual, key=key) == sorted(expected, key=key)


@pytest.fixture(scope='module', autouse=True)
def installed():
    migrate()


def test_public_scan_report(scratch):
    # Derive the audit and the report's input independently from bundled CSVs.
    batches = [dict(b, withdrawn=b['withdrawn'] == 'true') for b in table(BUNDLED / 'scan_batches.csv')]
    scans = table(BUNDLED / 'scan_slots.csv')
    codes = {m['model_code']: m['model'] for m in table(BUNDLED / 'models.csv')}
    telemetry = [t for t in table(BUNDLED / 'smart.csv.gz') if t['date'] == CUTOFF and t['model'] == codes['S15B']]
    history = table(BUNDLED / 'slot_history.csv')
    case = scratch / 'fixture'
    shutil.copytree(BUNDLED, case)
    results = scratch / 'candidate'
    shutil.chown(results, user='agent', group='agent')
    tickets = {}
    cutoffs = {'before': '2013-12-24T08:59:59.999999Z', 'initial': '2013-12-24T09:00:00Z',
               'amended': '2013-12-25T09:00:00Z', 'withdrawn': '2013-12-26T09:00:00Z'}
    for revision, known in cutoffs.items():
        wanted = oracle(batches, scans, telemetry, codes, CUTOFF, known)
        audit = sql("BEGIN READ ONLY; SELECT coalesce(jsonb_agg(a),'[]') "
                    "FROM maintenance.scan_audit(:'day', :'known') a; COMMIT;",
                    variables={'day': CUTOFF, 'known': known})
        assert_audit(json.loads(audit), wanted)
        confirmed = {(r['site'], r['slot']): (r['model_code'], r['drive'])
                     for r in wanted if r['status'] == 'CONFIRMED'}
        scanned = {(r['site'], r['slot']) for r in wanted}
        slots = [tuple(h[k] for k in SLOTS) for h in history
                 if (h['site'], h['slot']) not in scanned and (h['model_code'], h['drive']) not in confirmed.values()]
        slots += [(*key, CUTOFF, '', *pair) for key, pair in confirmed.items()]
        assert snapshot(CUTOFF, known) == {(site, slot): (code, drive)
                                          for site, slot, start, end, code, drive in slots
                                          if start <= CUTOFF and (not end or CUTOFF < end)}
        write_table(case / 'slot_history.csv', SLOTS, slots)
        output = results / revision
        report = ['/usr/sbin/runuser', '-u', 'agent', '--', '/opt/retirement/report', known, str(output)]
        replay(case, output, report)
        tickets[revision] = {r['ticket_id']: r for r in table(output / 'ticket_risk.csv')
                             if r['ticket_id'] in ('WR-011', 'WR-029')}

    assert tickets['withdrawn'] == tickets['before']
    assert tickets['before']['WR-011']['drive'] == 'd-95a8613b65d59c46'
    assert tickets['initial']['WR-011']['drive'] == tickets['amended']['WR-011']['drive'] == 'd-95844de9bdb47e24'
    assert tickets['before']['WR-029']['drive'] == 'd-0f9120628944378e'
    assert tickets['initial']['WR-029']['status'] == 'UNMAPPED'
    assert tickets['amended']['WR-029']['drive'] == 'd-9546cd4f448fe2ff'


class Feed:
    """Populate alternate relational data via the same public schema, roll it back afterwards."""
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.tag = f'{self.rng.getrandbits(48):012x}'
        self.site = f"QA scanner '{self.tag}'"
        self.code = 'code ' + self.tag
        self.model = 'disk ' + self.tag
        self.data = {n: [] for n in ('calendar', 'models', 'smart', 'drives', 'slots',
                                     'slot_history', 'scan_batches', 'scan_slots')}
        self.data['calendar'] = [dict(date=d, covered=1) for d in (DAY, NEXT)]
        self.codes = {self.code: self.model, self.code+'x': self.model+'x'}
        self.data['models'] = [dict(model_code=c, model=m, family='test', sku='test')
                               for c, m in self.codes.items()]

    def device(self, suffix, raw=(None, None, None), day=DAY, code=None):
        code = code or self.code
        drive = 'd-' + suffix
        key = dict(model_code=code, drive=drive)
        if key not in self.data['drives']:
            self.data['drives'].append(key)
        self.data['smart'].append(dict(date=day, model=self.codes[code], drive=drive,
                                       failure=0, **dict(zip(RAW, raw))))
        return code, drive

    def slot(self, name):
        key = dict(site=self.site, slot=name)
        if key not in self.data['slots']:
            self.data['slots'].append(key)
        return self.site, name

    def receipt(self, name, *observations, known=T0, day=DAY, withdrawn=False):
        rev = dict(batch_id=f'{name} {self.tag}', received_at=known)
        self.data['scan_batches'].append(dict(rev, effective_on=day, withdrawn=withdrawn))
        for slot, prefix, raw in observations:
            self.slot(slot)
            self.data['scan_slots'].append(dict(rev, site=self.site, slot=slot, model_code=self.code,
                                                drive_prefix=prefix, **dict(zip(RAW, raw))))

    def run(self, requests, *, manifests=(), reverse=False):
        variables = {'requests': json.dumps(requests), 'site': self.site, 'events': json.dumps(manifests)}
        statements = ['BEGIN;']
        for name, records in self.data.items():
            records = self.rng.sample(records, len(records))
            variables[name] = json.dumps(records[::-1] if reverse else records)
            fallback = ' ON CONFLICT DO NOTHING' if name == 'calendar' else ''
            statements.append(f"INSERT INTO legacy.{name} SELECT * FROM "
                              f"jsonb_populate_recordset(NULL::legacy.{name}, :'{name}'::jsonb){fallback};")
        statements += ['SET LOCAL ROLE agent;', "SET LOCAL statement_timeout = '8s';",
                       "SELECT maintenance.ingest(:'events'::jsonb) \\g /dev/null",
                       """SELECT jsonb_build_object(
                           'audit', (SELECT coalesce(jsonb_agg(a),'[]') FROM maintenance.scan_audit(r.day,r.known) a
                                     WHERE a.site = :'site'),
                           'slots', (SELECT coalesce(jsonb_object_agg(s.slot, jsonb_build_array(s.model_code,s.drive)),'{}')
                                     FROM maintenance.slots_as_of(r.day,r.known) s WHERE s.site = :'site'))
                         FROM ROWS FROM (jsonb_to_recordset(:'requests'::jsonb)
                                         AS (day date, known timestamptz)) WITH ORDINALITY
                              AS r(day, known, n) ORDER BY r.n;""",
                       'ROLLBACK;']
        return [json.loads(line) for line in sql('\n'.join(statements), variables=variables, role='postgres').splitlines()]

    def expected(self, day, known):
        return oracle(self.data['scan_batches'], self.data['scan_slots'], self.data['smart'], self.codes, day, known)


ANY = (None, None, None)


@pytest.mark.parametrize('seed', [13280, 5371])
def test_small_graphs(seed):
    f = Feed(seed)
    # Hall subset of size two without a singleton; the third row is forced.
    g = f.tag + 'a'
    for n, value in enumerate((10, 10, 12)):
        f.device(g + str(n), (value, None, 0))
    f.receipt('hall', ('hall A', g, (10, None, None)), ('hall B', g, (10, None, None)), ('hall C', g, ANY))
    f.receipt('deficient', *((f'def {i}', g, (10, None, None)) for i in range(3)), ('def other', g+'2', ANY))

    # A:{x,y}, B:{y,z}, C:{z,w}: no alternating cycle, but paths to unused w.
    # Candidate lexical order puts x,y,z first in the reference's initial matching.
    g = f.tag + 'b'
    for tail, raw in [('10', ANY), ('11', (None, 2, None)), ('20', (None, 2, 3)), ('30', (None, None, 3))]:
        f.device(g+tail, raw)
    f.receipt('surplus', ('path A', g+'1', ANY), ('path B', g, (None, 2, None)), ('path C', g, (None, None, 3)))

    g = f.tag + 'c'
    f.device(g+'0', (0, 0, 0))
    f.device(g+'1', (None, None, None))
    f.device(g+'2', (0, 0, 0), day=NEXT)
    f.device(g+'3', (0, 0, 0), code=f.code+'x')
    for i in range(len(RAW)):
        f.device(g+str(4+i), tuple(None if j == i else 0 for j in range(len(RAW))))
    f.receipt('zeros', ('zeros', g, (0, 0, 0)))
    f.receipt('future only', ('future only', g+'2', ANY))
    f.receipt('literal prefix', ('literal', g+'_', ANY))

    # Extra random graphs with shared prefixes and mixed raw constraints.
    for i in range(22):
        p = f'{f.tag}{i:02x}-'
        available = [(p+str(n), tuple(f.rng.choice([0, 1, None]) for _ in RAW)) for n in range(6)]
        for suffix, attrs in available:
            f.device(suffix, attrs)
        observations = []
        for n in range(f.rng.randint(1, 5)):
            suffix, attrs = f.rng.choice(available)
            filters = tuple(value if f.rng.random() < .6 else None for value in attrs)
            observations.append((f'random {i}/{n}', f.rng.choice([p, suffix]), filters))
        f.receipt(f'random {i}', *observations)

    for actual, day in zip(f.run([dict(day=d, known=T0) for d in (DAY, NEXT)]), (DAY, NEXT), strict=True):
        assert_audit(actual['audit'], f.expected(day, T0))
        statuses = {a['slot']: a['status'] for a in actual['audit']}
        assert statuses['hall C'] == statuses['zeros'] == 'CONFIRMED'
        assert all(statuses['path '+x] == 'AMBIGUOUS' for x in 'ABC')
        assert statuses['def other'] == statuses['future only'] == 'CONTRADICTORY'


def test_revision_replay_and_manifest_cascade():
    f = Feed(18)
    x = f.device(f.tag+'00')
    y = f.device(f.tag+'11')
    z = f.device(f.tag+'22', day=NEXT)
    for name, pair in [('old', x), ('other', y)]:
        site, slot = f.slot(name)
        f.data['slot_history'].append(dict(site=site, slot=slot, valid_from=DAY, valid_to=None,
                                           model_code=pair[0], drive=pair[1]))
    f.slot('moved')
    for batch in ('A', 'a'):
        # Equal receipt instants across distinct batches. 'a' clears 'A' at
        # target and claims y; its confirmed y also evicts the legacy location.
        pair = x if batch == 'A' else y
        f.receipt(batch, ('target', pair[1][2:], ANY))
    f.receipt('a', ('target', z[1][2:], ANY), known=T1, day=NEXT)
    f.receipt('a', known=T2, withdrawn=True, day='2015-01-01')
    f.receipt('a', ('other', 'absent', ANY), known=T3)
    f.receipt('b', ('extra', x[1][2:], ANY), known=T3)  # reclaim A's confirmed x
    move = event('scan dependent', NEXT, T0, leg((f.site, 'target'), y, None), leg((f.site, 'moved'), None, y))
    same_day = event('same day after scans', DAY, T3,
                     leg((f.site, 'extra'), x, None), leg((f.site, 'moved'), None, x))
    queries = [
        (DAY, '2014-08-06T11:59:59.999999Z', {'old': x, 'other': y}),
        (DAY, T0, {'target': y}),
        (NEXT, T0, {'moved': y}),
        (DAY, T1, {'target': x, 'other': y}),
        (NEXT, T1, {'target': z, 'other': y}),
        (NEXT, T2, {'target': x, 'other': y}),
        (NEXT, T3, {'moved': x}),
    ]
    requests = [dict(day=day, known=k) for day, k, _ in queries]
    before = f.rng.getstate()
    for reverse in (False, True):
        f.rng.setstate(before)
        for result, (day, k, slots) in zip(f.run(requests, manifests=[move, same_day], reverse=reverse), queries, strict=True):
            assert_audit(result['audit'], f.expected(day, k))
            assert result['slots'] == {s: list(v) for s, v in slots.items()}, (day, k)


def test_dense_batches():
    f = Feed(300)
    for i in range(153):
        f.device(f'{f.tag}a{i:03}')
    for i in range(46):
        f.device(f'{f.tag}b{i:03}')
    fixed = f.device(f'{f.tag}c0')
    f.receipt('many', *((f'valid {i}', f.tag+'a', ANY) for i in range(128)), ('fixed', f.tag+'c', ANY))
    f.receipt('short', *((f'short {i}', f.tag+'b', ANY) for i in range(47)))
    actual, = f.run([dict(day=DAY, known=T0)])
    expected = [dict(batch_id=s['batch_id'], site=s['site'], slot=s['slot'],
                     status={'valid': 'AMBIGUOUS', 'short': 'CONTRADICTORY', 'fixed': 'CONFIRMED'}[s['slot'].split()[0]],
                     model_code=fixed[0] if s['slot'] == 'fixed' else None,
                     drive=fixed[1] if s['slot'] == 'fixed' else None) for s in f.data['scan_slots']]
    assert_audit(actual['audit'], expected)
    assert actual['slots'] == {'fixed': list(fixed)}
