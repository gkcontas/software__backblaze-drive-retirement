"""Black-box scan reconciliation and inventory integration tests."""
import itertools
import json
import random
import shutil
import subprocess
from datetime import datetime

import pytest

from report_regressions import BUNDLED, PLANNER, SLOTS, replay, scratch, table, write_table
from test_outputs import CUTOFF, assert_audit, event, leg, migrate, scan_replay, snapshot, sql


RAW = ("smart_5_raw", "smart_187_raw", "smart_197_raw")
DAY, NEXT = "2014-08-04", "2014-08-05"
T0, T1, T2, T3 = (f"2014-08-{n:02}T12:00:00Z" for n in (6, 7, 8, 9))


def assignment_scores(scans, telemetry, codes, day, evidence, reweights):
    """Small graphs only: try every candidate tuple, independently of SQL."""
    override = {(r['site'], r['slot'], r['signal_id']): int(r['alternate_penalty']) for r in reweights}
    candidates = []
    for s in scans:
        readings = [r for r in evidence if (r['site'], r['slot']) == (s['site'], s['slot'])]
        choices = {}
        for t in telemetry:
            if t['date'] != day or t['model'] != codes[s['model_code']] or not t['drive'].startswith('d-' + s['drive_prefix']):
                continue
            if any(s[k] not in (None, '') and (t[k] in (None, '') or int(s[k]) != int(t[k])) for k in RAW):
                continue
            original = alternate = 0
            for r in readings:
                raw = t[f"smart_{r['smart_attribute']}_raw"]
                if raw in (None, '') or int(raw) != int(r['observed_raw']):
                    base = int(r['mismatch_penalty'])
                    original += base
                    alternate += override.get((r['site'], r['slot'], r['signal_id']), base)
            choices[s['model_code'], t['drive']] = original, alternate
        candidates.append(choices)
    for assignment in itertools.product(*candidates):
        if len(set(assignment)) == len(scans):
            vector = [choices[d] for choices, d in zip(candidates, assignment)]
            yield max(sum(c[0] for c in vector), sum(c[1] for c in vector)), assignment


def graph_result(scans, telemetry, codes, day, evidence=(), tolerance=0, reweights=()):
    full = list(assignment_scores(scans, telemetry, codes, day, evidence, reweights))
    minimum = min((cost for cost, _ in full), default=0)
    admissible = [a for cost, a in full if cost <= minimum + tolerance]
    result = []
    for i, s in enumerate(scans):
        possible = {a[i] for a in admissible}
        identity = next(iter(possible)) if len(possible) == 1 else (None, None)
        status = {0: 'CONTRADICTORY', 1: 'CONFIRMED'}.get(len(possible), 'AMBIGUOUS')
        result.append(dict(batch_id=s['batch_id'], site=s['site'], slot=s['slot'], status=status,
                           model_code=identity[0], drive=identity[1]))
    return result


def oracle(batches, scans, telemetry, codes, day, known, evidence=(), tolerances=(), reweights=()):
    selected = {}
    instant = datetime.fromisoformat
    for b in sorted(batches, key=lambda b: instant(b['received_at'])):
        if instant(b['received_at']) <= instant(known):
            selected[b['batch_id']] = b
    result = []
    for b in selected.values():
        if b['withdrawn'] or b['effective_on'] > day:
            continue
        def same_revision(r):
            return r['batch_id'] == b['batch_id'] and instant(r['received_at']) == instant(b['received_at'])
        revision = [s for s in scans if same_revision(s)]
        readings = [x for x in evidence if same_revision(x)]
        tolerance = next((int(x['tolerance']) for x in tolerances if same_revision(x)), 0)
        overrides = [x for x in reweights if same_revision(x)]
        result.extend(graph_result(revision, telemetry, codes, b['effective_on'], readings, tolerance, overrides))
    return result


@pytest.fixture(scope='module', autouse=True)
def installed():
    migrate()


def public_input():
    batches = [dict(b, withdrawn=b['withdrawn'] == 'true') for b in table(BUNDLED / 'scan_batches.csv')]
    scans = table(BUNDLED / 'scan_slots.csv')
    evidence = table(BUNDLED / 'scan_evidence.csv')
    tolerances = table(BUNDLED / 'scan_tolerances.csv')
    reweights = table(BUNDLED / 'scan_reweights.csv')
    codes = {m['model_code']: m['model'] for m in table(BUNDLED / 'models.csv')}
    scan_models = {codes[s['model_code']] for s in scans}
    telemetry = [t for t in table(BUNDLED / 'smart.csv.gz') if t['date'] == CUTOFF and t['model'] in scan_models]
    return batches, scans, telemetry, codes, evidence, tolerances, reweights


def scanned_history(history, audit):
    # Public visibility windows have at most one active receipt.
    confirmed = {(r['site'], r['slot']): (r['model_code'], r['drive'])
                 for r in audit if r['status'] == 'CONFIRMED'}
    scanned = {(r['site'], r['slot']) for r in audit}
    slots = [tuple(h[k] for k in SLOTS) for h in history
             if (h['site'], h['slot']) not in scanned and (h['model_code'], h['drive']) not in confirmed.values()]
    return slots + [(*key, CUTOFF, '', *pair) for key, pair in confirmed.items()]


def public_replay(scratch, cutoffs, report_revisions, ticket_ids, *, independent_milp=True):
    batches, scans, telemetry, codes, evidence, tolerances, reweights = public_input()
    history = table(BUNDLED / 'slot_history.csv')
    case = scratch / 'fixture'
    shutil.copytree(BUNDLED, case)
    results = scratch / 'candidate'
    tickets = {}
    audits = {}
    for revision, known in cutoffs.items():
        wanted = oracle(batches, scans, telemetry, codes, CUTOFF, known, evidence, tolerances, reweights)
        audit = sql("BEGIN READ ONLY; SELECT coalesce(jsonb_agg(a),'[]') "
                    "FROM maintenance.scan_audit(:'day', :'known') a; COMMIT;",
                    variables={'day': CUTOFF, 'known': known})
        assert_audit(json.loads(audit), wanted)
        audits[revision] = wanted
        slots = scanned_history(history, wanted)
        assert snapshot(CUTOFF, known) == {(site, slot): (code, drive)
                                          for site, slot, start, end, code, drive in slots
                                          if start <= CUTOFF and (not end or CUTOFF < end)}
        if revision not in report_revisions:
            continue
        write_table(case / 'slot_history.csv', SLOTS, slots)
        output = results / revision
        report = ['/opt/retirement/report', known, str(output)]
        if independent_milp:
            replay(case, output, report)
        else:
            # Use the supplied planner on the oracle's inventory to isolate SQL integration.
            expected = scratch / f'expected-{revision}'
            planner = ['/usr/bin/python3', str(PLANNER), str(case), str(expected)]
            for command in (planner, report):
                proc = subprocess.run(command, text=True, capture_output=True, timeout=45)
                assert proc.returncode == 0, "Report command failed"
            for name in ('episodes.csv', 'ticket_risk.csv', 'dispatch.csv', 'policy.csv'):
                assert (output / name).read_bytes() == (expected / name).read_bytes(), f'{revision}: {name}'
        tickets[revision] = {r['ticket_id']: r for r in table(output / 'ticket_risk.csv')
                             if r['ticket_id'] in ticket_ids}
    return tickets, audits


def test_public_scan_report(scratch):
    cutoffs = {'before': '2013-12-24T08:59:59.999999Z', 'initial': '2013-12-24T09:00:00Z',
               'amended': '2013-12-25T09:00:00Z', 'withdrawn': '2013-12-26T09:00:00Z'}
    tickets, _ = public_replay(scratch, cutoffs, cutoffs, ('WR-011', 'WR-029'))

    assert tickets['withdrawn'] == tickets['before']
    assert tickets['before']['WR-011']['drive'] == 'd-95a8613b65d59c46'
    assert tickets['initial']['WR-011']['drive'] == tickets['amended']['WR-011']['drive'] == 'd-95844de9bdb47e24'
    assert tickets['before']['WR-029']['drive'] == 'd-0f9120628944378e'
    assert tickets['initial']['WR-029']['status'] == 'UNMAPPED'
    assert tickets['amended']['WR-029']['drive'] == 'd-9546cd4f448fe2ff'


def test_public_weighted_report(scratch):
    cutoffs = {'before': '2013-12-27T08:59:59.999999Z', 'initial': '2013-12-27T09:00:00Z',
               'amended': '2013-12-28T09:00:00Z', 'withdrawn': '2013-12-29T09:00:00Z'}
    tickets, audits = public_replay(scratch, cutoffs, ('initial', 'amended', 'withdrawn'), ('WR-013', 'WR-016'),
                                   independent_milp=False)
    assert not audits['before'] and not audits['withdrawn']
    assert {r['slot']: r['drive'] for r in audits['initial']} == {
        'S05': 'd-0da6a39d7921f4fd', 'S06': 'd-0db166287780aeb9'}
    assert tickets['initial']['WR-013']['drive'] == 'd-0da6a39d7921f4fd'
    assert tickets['initial']['WR-016']['drive'] == 'd-0db166287780aeb9'
    assert all(t['status'] == 'UNMAPPED' for t in tickets['amended'].values())
    assert tickets['withdrawn']['WR-013']['drive'] == 'd-0db166287780aeb9'
    assert tickets['withdrawn']['WR-016']['drive'] == 'd-5ac80c2c861c7f7c'


def test_public_reweighted_replay(scratch):
    cutoffs = {'before': '2013-12-30T08:59:59.999999Z', 'initial': '2013-12-30T09:00:00Z',
               'amended': '2013-12-31T09:00:00Z', 'withdrawn': '2014-01-01T09:00:00Z'}
    _, scans, telemetry, codes, evidence, _, reweights = public_input()
    def initial(rows):
        return [r for r in rows if r['batch_id'] == 'RELAY-DEC16' and r['received_at'] == cutoffs['initial']]
    scores = assignment_scores(initial(scans), telemetry, codes, CUTOFF, initial(evidence), initial(reweights))
    assert sorted(cost for cost, _ in scores) == [8, 9, 13, 16]
    _, audits = public_replay(scratch, cutoffs, (), ())
    assert not audits['before'] and not audits['withdrawn']
    assert {r['status'] for r in audits['initial']} == {'CONFIRMED'}
    assert {r['status'] for r in audits['amended']} == {'AMBIGUOUS'}

    # The scan makes a same-day swap eligible only under the initial revision.
    left, right = ('FEN', 'S07'), ('FEN', 'S08')
    x, y = ('S15G', 'd-b497669e6c11d4eb'), ('S15G', 'd-b4abe5a50e5fc776')
    swap = event('relay:scan-conditioned-swap', CUTOFF, cutoffs['initial'], leg(left, x, y), leg(right, y, x))
    setup = "BEGIN; SELECT maintenance.ingest(:'events'::jsonb) \\g /dev/null"
    actual = scan_replay('FEN', [dict(day=CUTOFF, known=k) for k in cutoffs.values()],
                         setup=setup, variables={'events': json.dumps([swap])})
    history = table(BUNDLED / 'slot_history.csv')
    for (revision, audit), result in zip(audits.items(), actual, strict=True):
        assert_audit(result['audit'], [r for r in audit if r['site'] == 'FEN'])
        expected = {slot: [code, drive] for site, slot, start, end, code, drive in scanned_history(history, audit)
                    if site == 'FEN' and start <= CUTOFF and (not end or CUTOFF < end)}
        if revision == 'initial':
            assert (expected[left[1]], expected[right[1]]) == (list(x), list(y))
            expected[left[1]], expected[right[1]] = list(y), list(x)
        assert result['slots'] == expected
    assert actual[0] == actual[3]


class Feed:
    """Populate alternate relational data via the same public schema, roll it back afterwards."""
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.tag = f'{self.rng.getrandbits(48):012x}'
        self.site = f"QA scanner '{self.tag}'"
        self.code = 'code ' + self.tag
        self.model = 'disk ' + self.tag
        self.data = {n: [] for n in ('calendar', 'models', 'smart', 'drives', 'slots',
                                     'slot_history', 'scan_batches', 'scan_slots', 'scan_evidence', 'scan_tolerances',
                                     'scan_reweights')}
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

    def receipt(self, name, *observations, known=T0, day=DAY, withdrawn=False, tolerance=None):
        rev = dict(batch_id=f'{name} {self.tag}', received_at=known)
        self.data['scan_batches'].append(dict(rev, effective_on=day, withdrawn=withdrawn))
        if tolerance is not None:
            self.data['scan_tolerances'].append(dict(rev, tolerance=tolerance))
        for slot, prefix, raw in observations:
            self.slot(slot)
            self.data['scan_slots'].append(dict(rev, site=self.site, slot=slot, model_code=self.code,
                                                drive_prefix=prefix, **dict(zip(RAW, raw))))
        return rev

    def evidence(self, rev, slot, *readings):
        for i, (attribute, raw, penalty, *alternate) in enumerate(readings):
            key = dict(rev, site=self.site, slot=slot, signal_id=f'source-{i}')
            self.data['scan_evidence'].append(dict(key, smart_attribute=attribute, observed_raw=raw,
                                                    mismatch_penalty=penalty))
            if alternate:
                self.data['scan_reweights'].append(dict(key, alternate_penalty=alternate[0]))

    def run(self, requests, *, manifests=(), reverse=False):
        variables = {'events': json.dumps(manifests)}
        statements = ['BEGIN;']
        for name, records in self.data.items():
            records = self.rng.sample(records, len(records))
            variables[name] = json.dumps(records[::-1] if reverse else records)
            fallback = ' ON CONFLICT DO NOTHING' if name == 'calendar' else ''
            statements.append(f"INSERT INTO legacy.{name} SELECT * FROM "
                              f"jsonb_populate_recordset(NULL::legacy.{name}, :'{name}'::jsonb){fallback};")
        statements += ['SET LOCAL ROLE agent;', "SELECT maintenance.ingest(:'events'::jsonb) \\g /dev/null"]
        return scan_replay(self.site, requests, setup='\n'.join(statements), variables=variables, role='fixture')

    def expected(self, day, known):
        return oracle(self.data['scan_batches'], self.data['scan_slots'], self.data['smart'], self.codes,
                      day, known, self.data['scan_evidence'], self.data['scan_tolerances'], self.data['scan_reweights'])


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


def test_weighted_adversarial():
    f = Feed(941)
    g = f.tag + 'g'
    x = f.device(g+'0', (0, 0, None))
    y = f.device(g+'1', (1, 1, None))
    for name, high, budget in [('greedy', 8, 0), ('below', 8, 4), ('boundary', 8, 5), ('tie', 3, 0)]:
        a, b = name+' A', name+' B'
        rev = f.receipt(name, (a, g, ANY), (b, g, ANY), tolerance=budget)
        f.evidence(rev, a, (5, 0, 3))
        f.evidence(rev, b, (187, 0, high))
    # A cost-greedy first pick (x) loses. B values x more; the best total
    # is 3, and the swapped assignment costs 8 (also an exact-tie variant).
    g = f.tag + 'r'
    rx = f.device(g+'10', (0, 1, 0))
    f.device(g+'11', (1, 0, 0))
    rz = f.device(g+'20', (1, 1, 1))
    for name, budget in [('rect-below', 1), ('rect-boundary', 2)]:
        a, b = name+' A', name+' B'
        rev = f.receipt(name, (a, g+'1', ANY), (b, g, (None, 1, None)), tolerance=budget)
        f.evidence(rev, a, (5, 0, 5))
        f.evidence(rev, b, (197, 0, 3))
    # Optimal A=x,B=z costs 3. Moving A to spare y alone costs 8;
    # simultaneously moving B onto A's freed x costs 5, only 2 above optimum.

    g = f.tag + 'd'
    zero = f.device(g+'0', (0, None, 0))
    seven = f.device(g+'1', (7, None, 0))
    f.device(g+'2', (None, None, None))
    f.device(g+'3', (7, None, 0), day=NEXT)
    f.device(g+'4', (7, None, 0), code=f.code+'x')
    rev = f.receipt('signals', ('duplicate', g, ANY), ('null', g, ANY), ('hard', g, (None, None, 0)))
    f.evidence(rev, 'duplicate', (5, 7, 4), (5, 7, 4), (5, 0, 7))
    f.evidence(rev, 'null', (5, 0, 3))
    f.evidence(rev, 'hard', (5, 7, 1))
    # Also isolate the instrument comparisons in their own batches:
    # independent duplicate readings flip the winner, and missing is not 0.
    rev = f.receipt('duplicate-only', ('duplicate only', g, ANY))
    f.evidence(rev, 'duplicate only', (5, 7, 4), (5, 7, 4), (5, 0, 7), (5, 0, 0))
    rev = f.receipt('null-only', ('null only', g, ANY))
    f.evidence(rev, 'null only', (5, 0, 3))
    rev = f.receipt('deficient', ('short A', g+'0', ANY), ('short B', g+'0', ANY), ('short C', g, ANY))
    f.evidence(rev, 'short A', (5, 0, 3))

    big = 2_000_000_000
    g = f.tag + 'g'
    rev = f.receipt('big', ('big A', g, ANY), ('big B', g, ANY), tolerance=7)
    f.evidence(rev, 'big A', (197, 0, big), (197, 0, big), (5, 1, big))
    f.evidence(rev, 'big B', (197, 0, big), (5, 0, 8))

    actual, = f.run([dict(day=DAY, known=T0)])
    assert_audit(actual['audit'], f.expected(DAY, T0))
    rows = {r['slot']: r for r in actual['audit']}
    for name, pair in {'greedy A': y, 'greedy B': x, 'below A': y, 'below B': x, 'rect-below A': rx,
                       'rect-below B': rz, 'duplicate only': seven, 'null only': zero, 'big A': y, 'big B': x}.items():
        assert (rows[name]['status'], rows[name]['model_code'], rows[name]['drive']) == ('CONFIRMED', *pair)
    for name in ('boundary', 'rect-boundary', 'tie'):
        assert all(rows[name+' '+s]['status'] == 'AMBIGUOUS' for s in 'AB')
    assert all(rows['short '+s]['status'] == 'CONTRADICTORY' for s in 'ABC')


@pytest.mark.parametrize('seed,reweighted', [(109, False), (8737, False), (52389, False),
                                            (109, True), (8737, True)])
def test_varied_weighted_graphs(seed, reweighted):
    f = Feed(seed)
    for group in range(35):
        p = f'{f.tag}{group:02x}-'
        devices = [(p+str(i//3)+str(i), tuple(f.rng.choice([None, 0, 1, 8]) for _ in RAW))
                   for i in range(f.rng.randint(3, 6))]
        for name, attrs in devices:
            f.device(name, attrs)
        observations = []
        for i in range(f.rng.randint(1, 5)):
            name, attrs = f.rng.choice(devices)
            filters = tuple(v if f.rng.random() < .2 else None for v in attrs)
            observations.append((f'varied {group}/{i}', f.rng.choice([p, p, name[:-1]]), filters))
        rev = f.receipt(f'varied {group}', *observations, tolerance=f.rng.choice([None, 0, 1, 3, 6, 15]))
        for name, _, _ in observations:
            readings = [(f.rng.choice([5, 187, 197]), f.rng.choice([0, 1, 8]), f.rng.randrange(9))
                        for _ in range(f.rng.randrange(1, 6))]
            if reweighted:
                readings = [r + (f.rng.randrange(9),) if i == 0 or f.rng.choice([True, False]) else r
                            for i, r in enumerate(readings)]
            f.evidence(rev, name, *readings)
    actual, = f.run([dict(day=DAY, known=T0)], reverse=bool(seed % 2))
    expected = f.expected(DAY, T0)
    assert {r['status'] for r in expected} == {'CONFIRMED', 'AMBIGUOUS', 'CONTRADICTORY'}
    assert_audit(actual['audit'], expected)
    assert actual['slots'] == {r['slot']: [r['model_code'], r['drive']] for r in expected if r['status'] == 'CONFIRMED'}


def test_weighted_revision_scope():
    f = Feed(7218)
    x = f.device(f.tag+'0', (0, 0, 0))
    y = f.device(f.tag+'1', (1, 1, 1))
    slot = 'target'
    f.data['slot_history'].append(dict(site=f.site, slot=f.slot(slot)[1], valid_from=DAY, valid_to=None,
                                       model_code=x[0], drive=x[1]))
    r0 = f.receipt('changing', (slot, f.tag, ANY), tolerance=3)
    f.evidence(r0, slot, (5, 0, 3))
    r1 = f.receipt('changing', (slot, f.tag, ANY), known=T1)
    f.evidence(dict(r1, received_at='2014-08-07T09:00:00-03:00'), slot, (197, 1, 2))
    f.receipt('changing', known=T2, withdrawn=True)
    # Reuse the same slot and hard graph without readings. Neither older
    # evidence nor older tolerance may carry forward to any revision.
    f.receipt('changing', (slot, f.tag, ANY), known=T3, tolerance=99)
    f.slot('moved')
    move = event('weighted dependent', NEXT, T0, leg((f.site, slot), y, None), leg((f.site, 'moved'), None, y))
    knowns = (T0, T1, T2, T3)
    got = f.run([dict(day=NEXT, known=k) for k in knowns], manifests=[move], reverse=True)
    for result, known, occupancy in zip(got, knowns, ({}, {'moved': list(y)}, {slot: list(x)}, {}), strict=True):
        assert_audit(result['audit'], f.expected(NEXT, known))
        assert result['slots'] == occupancy


def test_reweighted_compromise_and_scope():
    f = Feed(808)
    g = f.tag + 'c'
    x = f.device(g+'0', (0, 0, None))
    f.device(g+'1', (1, 1, None))
    z = f.device(g+'2', (0, 1, None))
    f.device(g+'3', ANY)
    # Spare z is strictly best under minimax, despite neither scalar optimum choosing it.
    # Each independent raw-5 duplicate is needed: together they cost four.
    readings = ((5, 0, 2, 0), (5, 0, 2, 0), (187, 0, 4, 0),
                (5, 1, 0, 4), (187, 1, 0, 4), (197, 0, 2_000_000_000), (197, 0, 2_000_000_000))
    rev = f.receipt('compromise', ('target', g, ANY))
    f.evidence(dict(rev, received_at='2014-08-06T07:00:00-05:00'), 'target', *readings)
    rev = f.receipt('compromise', ('target', g, ANY), known=T1)
    f.evidence(rev, 'target', *(r[:3] for r in readings))
    rev = f.receipt('compromise', ('target', g, ANY), known=T2, tolerance=4)
    f.evidence(rev, 'target', *readings)
    for got, known, slots in zip(f.run([dict(day=DAY, known=k) for k in (T0, T1, T2)], reverse=True),
                                 (T0, T1, T2), ({'target': list(z)}, {'target': list(x)}, {}), strict=True):
        assert_audit(got['audit'], f.expected(DAY, known))
        assert got['slots'] == slots


@pytest.mark.parametrize('tolerance,slack', [(1, 0), (0, 10)])
def test_reweighted_dominated_witness(tolerance, slack):
    f = Feed(807 + slack)
    g = f.tag + 'p'
    f.device(g+'0', (0, None, None))
    f.device(g+'1', (1, None, None))
    fixed = f.device(f.tag+'q', ANY)
    rev = f.receipt('dominated', ('choice A', g, ANY), ('choice B', g, ANY), ('fixed', f.tag+'q', ANY),
                    tolerance=tolerance)
    f.evidence(rev, 'choice A', (5, 0, 1, 0))  # (1,0) is dominated by (0,0)
    f.evidence(rev, 'fixed', (5, 0, 0, slack))  # absent raw mismatches; can hide the increase even at zero tolerance
    got, = f.run([dict(day=DAY, known=T0)])
    expected = f.expected(DAY, T0)
    assert {r['status'] for r in expected if r['slot'].startswith('choice')} == {'AMBIGUOUS'}
    assert_audit(got['audit'], expected)
    assert got['slots'] == {'fixed': list(fixed)}


def pair_dp_cost(vectors, forced=None):
    """Keep all distinct subtotal pairs (no Pareto pruning), fixing a choice if requested.

    With bounded integer input this set is polynomial in the number of pairs.
    """
    totals = {(0, 0)}
    for i, choices in enumerate(vectors):
        if forced is not None and forced[0] == i:
            choices = (choices[forced[1]],)
        totals = {(a + x, b + y) for a, b in totals for x, y in choices}
    return min(max(a, b) for a, b in totals)


def test_reweighted_scale_32_pairs():
    f = Feed(9032)
    vectors = (((0, 2), (2, 0)),) * 30 + (((0, 7), (16, 0)), ((0, 0), (1, 1)))
    pairs = []
    observations = []
    for i in range(len(vectors)):
        p = f'{f.tag}p{i:02}-'
        pairs.append(tuple(f.device(p+str(v), (v, None, None)) for v in (0, 1)))
        observations.extend((f'pair {i:02} {s}', p, ANY) for s in 'AB')
    requests = [dict(day=DAY, known=k) for k in (T0, T1)]
    for tolerance, q in enumerate(requests):
        rev = f.receipt('scale', *observations, known=q['known'], tolerance=tolerance)
        for i, ((_, alt), (base, _)) in enumerate(vectors[:-1]):
            f.evidence(rev, f'pair {i:02} A', (5, 0, base, 0), (5, 1, 0, alt))
        f.evidence(rev, 'pair 31 A', (5, 0, 1))

    minimum = pair_dp_cost(vectors)
    assert minimum == 34
    for tolerance, (q, result) in enumerate(zip(requests, f.run(requests), strict=True)):
        wanted, occupancy = [], {}
        for i, pair in enumerate(pairs):
            choices = [j for j in (0, 1) if pair_dp_cost(vectors, (i, j)) <= minimum + tolerance]
            for s, letter in enumerate('AB'):
                slot = f'pair {i:02} {letter}'
                code, drive = (None, None)
                if len(choices) == 1:
                    code, drive = pair[s ^ choices[0]]
                    occupancy[slot] = [code, drive]
                wanted.append(dict(batch_id=f'scale {f.tag}', site=f.site, slot=slot, model_code=code, drive=drive,
                                   status='CONFIRMED' if code else 'AMBIGUOUS'))
        assert len(occupancy) == (4, 2)[tolerance], q
        assert_audit(result['audit'], wanted)
        assert result['slots'] == occupancy
