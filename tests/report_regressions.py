"""Independent regression coverage for the supplied optimizer, not solver code."""
import csv
import gzip
import hashlib
import itertools
import json
import os
import pwd
import random
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from fractions import Fraction
from math import lcm
from pathlib import Path

import numpy as np
import pytest
from scipy.optimize import Bounds, LinearConstraint, milp

BUNDLED = Path("/app/data")
PLANNER = Path("/opt/retirement/planner.py")
DATES = ("date", "covered")
SMART = ("date", "model", "drive", "failure", "smart_5_raw", "smart_187_raw", "smart_197_raw")
MODELS = ("model_code", "model", "family", "sku")
SLOTS = ("site", "slot", "valid_from", "valid_to", "model_code", "drive")
TICKETS = ("ticket_id", "site", "slot", "pod", "minutes", "cost_units", "loss_units",
           "hold", "earliest_day", "latest_day")
WINDOWS = ("site", "wave", "day", "crew_minutes")
DELIVERIES = ("site", "wave", "sku", "quantity", "scenario_id")
SCENARIOS = ("scenario_id", "weight")
BULLETINS = ("channel", "scenario_id", "day", "signal", "unlock_sku")
COMPATIBILITY = ("requested_sku", "sku", "extra_minutes", "extra_cost_units")
EPISODES = ("landmark", "model", "drive", "family", "band", "outcome", "end_day")
AUDIT = ("ticket_id", "status", "model", "drive", "family", "band", "cohort",
         "n_episodes", "n_drives", "failure_ppm", "exit_ppm", "sku")
DISPATCH = ("ticket_id", "wave", "sku", "preventable_ppm", "minutes", "cost_units", "net_value")
SCENARIO_DISPATCH = ("scenario_id", "ticket_id", "wave", "sku",
                     "preventable_ppm", "minutes", "cost_units", "net_value")


def table(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def history_from(path, covered):
    traces = defaultdict(dict)
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        for stamp, model, drive, failure, *readings in itertools.islice(csv.reader(file), 1, None):
            if (day := date.fromisoformat(stamp)) in covered:
                traces[model, drive][day] = (failure, readings)
    return traces


def band_at(trace, day, lookback):
    before = sorted(d for d in trace if 0 < (day - d).days <= lookback)
    comparisons = []
    for col, reading in enumerate(trace[day][1]):
        if reading:
            earlier = [trace[d][1][col] for d in before if trace[d][1][col]]
            if earlier:
                comparisons.append(int(reading) - int(earlier[-1]))
    if max(comparisons, default=0) > 0:
        return "RISING"
    if any(int(value or 0) > 0 for value in trace[day][1]):
        return "ALERT"
    return "STABLE" if comparisons else "UNKNOWN"


def episode_end(trace, start, follow_up, streak):
    seen = trace.keys() & set(follow_up)
    for i, day in enumerate(follow_up):
        if day in seen and trace[day][0] == "1":
            return "FAILURE", (day - start).days
        if i + 1 >= streak and not seen.intersection(follow_up[i + 1 - streak:i + 1]):
            return "EXIT", (day - start).days
    return "CENSORED", (max(seen, default=start) - start).days


def round_ppm(probability):
    scaled = probability * 1_000_000
    return (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)


def cumulative_incidence(cohort, horizon):
    multiplicities = Counter(row[1:3] for row in cohort)
    units = lcm(*set(multiplicities.values()))
    weighted = [(row[-1], row[-2], units // multiplicities[row[1:3]]) for row in cohort]
    remaining = Fraction(1)
    failure_curve = [Fraction(0)]
    exits = Fraction(0)
    for elapsed in range(1, horizon + 1):
        weight_at_risk = sum(weight for day, _, weight in weighted if day >= elapsed)
        failures_today = sum(weight for day, outcome, weight in weighted
                             if day == elapsed and outcome == "FAILURE")
        exits_today = sum(weight for day, outcome, weight in weighted
                          if day == elapsed and outcome == "EXIT")
        if weight_at_risk == 0:
            failure_curve.append(failure_curve[-1])
            continue
        fraction = remaining / weight_at_risk
        failure_curve.append(failure_curve[-1] + fraction * failures_today)
        exits += fraction * exits_today
        remaining -= fraction * (exits_today + failures_today)
    return failure_curve, exits


def solve_assignments(options, restrictions):
    """Solve independently of the oracle search with binary integer variables."""
    if not options:
        return []
    number = len(options)
    rows, upper = [], []
    for coefficients, limit in restrictions:
        vector = np.zeros(number)
        for position, coefficient in coefficients:
            vector[position] = coefficient
        rows.append(vector)
        upper.append(limit)
    constraints = [LinearConstraint(rows, -np.inf, upper)]
    lower_bounds = np.zeros(number)
    upper_bounds = np.ones(number)

    def solve(objective):
        result = milp(objective, integrality=np.ones(number),
                      bounds=Bounds(lower_bounds, upper_bounds),
                      constraints=constraints, options={"mip_rel_gap": 0.0})
        assert result.success, result.message
        return np.rint(result.x).astype(int)

    for objective in (np.array([-option[-1] for option in options], dtype=float),
                      np.array([option[-2] for option in options], dtype=float)):
        optimum = objective @ solve(objective)
        constraints.append(LinearConstraint(objective, optimum, optimum))

    for first in range(0, number, 16):
        last = min(first + 16, number)
        objective = np.zeros(number)
        objective[first:last] = [-2**power for power in reversed(range(last - first))]
        solution = solve(objective)
        lower_bounds[first:last] = solution[first:last]
        upper_bounds[first:last] = solution[first:last]
    return [option for option, selected in zip(options, lower_bounds, strict=True) if selected]


def contingent_dispatch(inputs, audit, curves, tickets, budget):
    """Solve the extensive form with one binary per visible history and swap."""
    weights = {r["scenario_id"]: int(r["weight"]) for r in table(inputs / "scenarios.csv")}
    ids = sorted(weights)
    channels = {r["channel"]: int(r["fee_units"]) for r in table(inputs / "channels.csv")}
    bulletins = table(inputs / "bulletins.csv")
    tail = json.loads((inputs / "policy.json").read_text())["tail_weight"]
    windows = {(r["site"], r["wave"]): (int(r["day"]), int(r["crew_minutes"]))
               for r in table(inputs / "windows.csv")}
    deliveries = table(inputs / "deliveries.csv")
    parts = table(inputs / "compatibility.csv")
    options = {}
    attributes = {}
    for ident, status, model, drive, *_, requested in audit:
        if status != "ELIGIBLE":
            continue
        job = tickets[ident]
        for (site, wave), (day, capacity) in windows.items():
            if site != job["site"] or not int(job["earliest_day"]) <= day <= int(job["latest_day"]):
                continue
            curve = curves[ident]
            if day >= len(curve):
                continue
            ppm = round_ppm(curve[-1] - curve[day])
            for part in parts:
                if part["requested_sku"] != requested:
                    continue
                sku = part["sku"]
                cost = int(job["cost_units"]) + int(part["extra_cost_units"])
                minutes = int(job["minutes"]) + int(part["extra_minutes"])
                value = ppm * int(job["loss_units"]) - 1_000_000 * cost
                if value > 0 and minutes <= capacity and cost <= budget:
                    k = ident, wave, sku
                    options[k] = (*k, ppm, minutes, cost, value)
                    attributes[k] = (day, site, job["pod"], model, drive)
    def inventory(s, site, day, sku):
        return sum(int(r["quantity"]) for r in deliveries if r["site"] == site and r["sku"] == sku
                   and r.get("scenario_id", "") in ("", s) and windows[site, r["wave"]][0] <= day)

    def program(branches, channel, fee):
        # Empty histories include all dispatchers receiving no bulletin.
        variables, scenario_vars, restrictions = {}, {}, []
        records = [r for r in bulletins if r["channel"] == channel]
        gated = any(r.get("unlock_sku") for r in records)
        for s in branches:
            mapping = {}
            for k, (day, site, pod, model, drive) in attributes.items():
                history = tuple(sorted((int(r["day"]), r["signal"]) for r in bulletins
                                       if r["channel"] == channel and r["scenario_id"] == s
                                       and int(r["day"]) <= day))
                node = s if gated else history
                idx = variables.setdefault((node, k), len(variables))
                mapping[k] = idx
            scenario_vars[s] = mapping
            limits = defaultdict(dict)
            for k, idx in mapping.items():
                day, site, pod, model, drive = attributes[k]
                _, wave, sku, _, minutes, cost, _ = options[k]
                limits[("drive", model, drive), 1][idx] = 1
                limits[("pod", site, wave, pod), 1][idx] = 1
                limits[("crew", site, wave), windows[site, wave][1]][idx] = minutes
                limits[("budget",), budget-fee][idx] = cost
                for (loc, _), (until, _) in windows.items():
                    if site == loc and day <= until:
                        cap = inventory(s, site, until, sku)
                        limits[("stock", site, sku, until), cap][idx] = 1
            restrictions.extend((row, -np.inf, bound) for (_, bound), row in limits.items())
        if gated:
            # Observation bits are linked to the installs actually selected in that world.
            # Different decisions are possible only with a recorded distinguishing signal.
            events = sorted({(int(r["day"]), r["signal"]) for r in records})
            def bit(key):
                return variables.setdefault(key, len(variables))
            seen = {}
            for s in branches:
                for d, token in events:
                    y = seen[s,d,token] = bit(("seen",s,d,token))
                    gates = {r.get("unlock_sku","") for r in records if r["scenario_id"] == s
                             and int(r["day"]) == d and r["signal"] == token}
                    triggers = {i for k,i in scenario_vars[s].items()
                                if k[2] in gates and attributes[k][0] < d}
                    if "" in gates:
                        restrictions.append(({y:1},1,1))
                    else:
                        restrictions.append(({**{i:-1 for i in triggers},y:1},-np.inf,0))
                        restrictions.extend(({i:1,y:-1},-np.inf,0) for i in triggers)
            for first, second in itertools.combinations(branches,2):
                differences = []
                for d,token in events:
                    a, b = seen[first,d,token], seen[second,d,token]
                    v = bit(("different",first,second,d,token))
                    restrictions.extend([({v:1,a:-1,b:-1},-np.inf,0), ({v:1,a:1,b:1},-np.inf,2),
                                         ({v:1,a:1,b:-1},0,np.inf), ({v:1,a:-1,b:1},0,np.inf)])
                    differences.append((d,v))
                for k,(day,*_) in attributes.items():
                    a,b = scenario_vars[first][k], scenario_vars[second][k]
                    relax = {i:-1 for d,i in differences if d <= day}
                    restrictions.extend([({**relax,a:1,b:-1},-np.inf,0),({**relax,b:1,a:-1},-np.inf,0)])
        n = len(variables)
        # z bounds the weighted worst-tail loss. Each vertex fills tail units in one order.
        width = n + 1
        def vector(terms):
            row = np.zeros(width)
            for i, v in terms.items():
                row[i] = v
            return row
        constraints = [LinearConstraint(vector(row), lo, hi) for row, lo, hi in restrictions]
        gains = {s: vector({i: options[k][-1] for k, i in scenario_vars[s].items()}) for s in branches}
        spend = {s: vector({i: options[k][-2] for k, i in scenario_vars[s].items()}) for s in branches}
        z = vector({n: 1})
        ub = np.ones(width)
        ub[n] = np.inf
        bounds = Bounds(np.zeros(width), ub)
        integrality = np.ones(width)
        integrality[n] = 0
        def optimize(obj, extra=(), *, first_tail=False):
            rows = constraints + list(extra)
            # Either HiGHS presolve setting can certify a worse first gated tail (FEN receipt/amendment).
            compare = gated and first_tail
            candidates = []
            if compare:
                matrix = np.vstack([row.A for row in rows])
                lower = np.concatenate([row.lb for row in rows])
                upper = np.concatenate([row.ub for row in rows])
                tail_rows = matrix[:, n] == 1
            for presolve in (True, False):
                res = milp(obj, integrality=integrality, bounds=bounds, constraints=rows,
                           options={"mip_rel_gap": 0., "presolve": presolve})
                if res.success:
                    x = np.rint(res.x)
                    if not compare:
                        return x
                    # Recompute the smallest z for the rounded assignment, then check every original row.
                    x[n] = 0
                    activity = matrix @ x
                    x[n] = max(0, np.max(lower[tail_rows] - activity[tail_rows]))
                    activity[tail_rows] += x[n]
                    if (np.all((0 <= x) & (x <= ub))
                            and np.all((lower <= activity) & (activity <= upper))):
                        candidates.append(x)
            if compare:
                assert candidates, "No feasible rounded assignment for the first gated tail"
                return min(candidates, key=lambda x: x[n])
            raise AssertionError(res.message)
        return scenario_vars, constraints, gains, spend, z, optimize

    ceilings = {}
    for s in ids:
        _, _, gains, _, _, optimize = program([s], None, 0)
        ceilings[s] = int(gains[s] @ optimize(-gains[s]))
    allocations = set()
    for order in itertools.permutations(ids):
        remaining = tail
        units = dict.fromkeys(ids, 0)
        for s in order:
            units[s] = min(remaining, weights[s])
            remaining -= units[s]
        allocations.add(tuple(units[s] for s in ids))

    def tail_metrics(values):
        left = tail
        units = {}
        for s in sorted(ids, key=lambda s: (values[s]-ceilings[s], s)):
            units[s] = min(weights[s], left)
            left -= units[s]
        return units, sum(units[s]*(ceilings[s]-values[s]) for s in ids)

    best = None
    tied = []
    for channel, fee in sorted(channels.items()):
        if fee > budget:
            continue
        mapping, locks, gains, spends, z, optimize = program(ids, channel, fee)
        charge = fee * 1_000_000
        for alloc in allocations:
            coeff = z + sum(q*gains[s] for s,q in zip(ids,alloc))
            base = sum(q*(ceilings[s]+charge) for s,q in zip(ids,alloc))
            locks.append(LinearConstraint(coeff, base, np.inf))
        x = optimize(z, first_tail=True)
        _, damage = tail_metrics({s: int(gains[s] @ x)-charge for s in ids})
        locks.append(LinearConstraint(z, 0, damage))
        total = sum(weights[s]*gains[s] for s in ids)
        gross = int(total @ optimize(-total))
        locks.append(LinearConstraint(total, gross, gross))
        cost = sum(weights[s]*spends[s] for s in ids)
        paid = int(cost @ optimize(cost))
        locks.append(LinearConstraint(cost, paid, paid))
        score = damage, charge*sum(weights.values())-gross, paid+fee*sum(weights.values())
        if best is None or score < best:
            best, tied = score, []
        if score == best:
            tied.append((channel, fee, mapping, gains, optimize, z))

    channel, fee, mapping, gains, optimize, z = tied[0]
    keyvar = sorted(((s,*k), i) for s in ids for k,i in mapping[s].items())
    pins = []
    x = optimize(z)
    # All swaps have positive value: a tied proper superset is impossible within a channel.
    distinct = list(dict.fromkeys(i for _,i in keyvar))
    for start in range(0,len(distinct),12):
        block = distinct[start:start+12]
        obj = np.zeros_like(z)
        for step,i in enumerate(reversed(block)):
            obj[i] = -(1 << step)
        x = optimize(obj, pins)
        opt = int(obj @ x)
        pins.append(LinearConstraint(obj,opt,opt))
    picked = {key for key,i in keyvar if x[i]}
    mandatory = picked.copy()
    # A second policy can remove multiple putatively mandatory rows in one solve.
    for _, _, other, _, opt, template in tied:
        pending = mandatory.copy()
        while pending:
            objective = np.zeros_like(template)
            for s,*k in pending:
                objective[other[s][tuple(k)]] += 1
            alternative = opt(objective)
            absent = {key for key in pending if not alternative[other[key[0]][key[1:]]]}
            if not absent:
                break
            mandatory -= absent
            pending -= absent
    values = {s:int(gains[s] @ x)-1_000_000*fee for s in ids}
    units,_ = tail_metrics(values)
    ledger = [(s,channel,ceilings[s],values[s],ceilings[s]-values[s],units[s]) for s in ids]
    dispatch = {s:[] for s in ids}
    for key in sorted(picked):
        s,*triple = key
        row = dict(zip(DISPATCH,options[tuple(triple)]))
        row["standing"] = "CORE" if key in mandatory else "FLEX"
        dispatch[s].append(row)
    return dispatch, ledger


def best_dispatch(inputs, audit, curves, tickets, budget):
    """Single-stage deterministic dispatch with MILP verification."""
    windows = {(r["site"], r["wave"]): (int(r["day"]), int(r["crew_minutes"]))
               for r in table(inputs / "windows.csv")}
    deliveries = table(inputs / "deliveries.csv")
    compatibility = table(inputs / "compatibility.csv")
    options = []
    identities = {}
    for audit_row in audit:
        ident, status, model, drive, *_, requested = audit_row
        if status != "ELIGIBLE":
            continue
        job = tickets[ident]
        site = job["site"]
        identities[ident] = model, drive
        failure_curve = curves[ident]
        for (job_site, wave), (day, _) in windows.items():
            if job_site != site or not int(job["earliest_day"]) <= day <= int(job["latest_day"]):
                continue
            if day >= len(failure_curve):
                continue
            prevented = round_ppm(failure_curve[-1] - failure_curve[day])
            for part in compatibility:
                if part["requested_sku"] != requested:
                    continue
                spend = int(job["cost_units"]) + int(part["extra_cost_units"])
                minutes = int(job["minutes"]) + int(part["extra_minutes"])
                value = prevented * int(job["loss_units"]) - 1_000_000 * spend
                if value > 0:
                    options.append((ident, wave, part["sku"], prevented, minutes, spend, value))
    options.sort()
    by_drive, by_pod, by_crew = defaultdict(list), defaultdict(list), defaultdict(list)
    by_site_sku = defaultdict(list)
    for idx, (ident, wave, sku, _, minutes, _, _) in enumerate(options):
        site, pod = tickets[ident]["site"], tickets[ident]["pod"]
        by_drive[identities[ident]].append((idx, 1))
        by_pod[site, wave, pod].append((idx, 1))
        by_crew[site, wave].append((idx, minutes))
        by_site_sku[site, sku].append((idx, windows[site, wave][0]))

    restrictions = [(group, 1) for group in (*by_drive.values(), *by_pod.values())]
    restrictions.extend((group, windows[key][1]) for key, group in by_crew.items())
    for (site, sku), choice_days in by_site_sku.items():
        for (window_site, _), (day, _) in windows.items():
            if window_site == site:
                received = sum(int(row["quantity"]) for row in deliveries
                               if row["site"] == site and row["sku"] == sku
                               and windows[site, row["wave"]][0] <= day)
                restrictions.append(([(idx, 1) for idx, when in choice_days if when <= day], received))
    restrictions.append(([(idx, row[-2]) for idx, row in enumerate(options)], budget))
    return solve_assignments(options, restrictions)


def expectations(inputs):
    """Independent oracle: compute episodes, audit, and verify dispatch."""
    policy = json.loads((inputs / "policy.json").read_text())
    cutoff = date.fromisoformat(policy["cutoff"])
    covered = {date.fromisoformat(row["date"]) for row in table(inputs / "calendar.csv")
               if row["covered"] == "1" and row["date"] <= policy["cutoff"]}
    traces = history_from(inputs / "smart.csv.gz", covered)
    catalog = table(inputs / "models.csv")
    models = {m["model"]: m for m in catalog}
    codes = {m["model_code"]: m for m in catalog}
    history = table(inputs / "slot_history.csv")
    tickets = {row["ticket_id"]: row for row in table(inputs / "tickets.csv")}
    horizon, lookback, streak = (policy[key] for key in
                                 ("horizon_days", "lookback_days", "exit_misses"))

    episodes = []
    for stamp in policy["landmarks"]:
        landmark = date.fromisoformat(stamp)
        follow = sorted(day for day in covered if 0 < (day - landmark).days <= horizon)
        for (model, drive), trace in traces.items():
            if landmark in trace and trace[landmark][0] == "0":
                status, elapsed = episode_end(trace, landmark, follow, streak)
                episodes.append((stamp, model, drive, models[model]["family"],
                                  band_at(trace, landmark, lookback), status, elapsed))
    episodes.sort()

    audit = []
    calibrations, curves = {}, {}
    for ident, job in sorted(tickets.items()):
        matches = [rec for rec in history if (rec["site"], rec["slot"]) == (job["site"], job["slot"])
                   and rec["valid_from"] <= policy["cutoff"] < (rec["valid_to"] or "9999-99-99")]
        if not matches:
            audit.append((ident, "UNMAPPED", *("",) * 10))
            continue
        rec, = matches
        catalog_row = codes[rec["model_code"]]
        identity = catalog_row["model"], rec["drive"], catalog_row["family"]
        trace = traces.get(identity[:2], {})
        status = ("INACTIVE" if cutoff not in trace else "FAILED" if trace[cutoff][0] == "1"
                  else "HOLD" if job["hold"] == "1" else "ELIGIBLE")
        if status != "ELIGIBLE":
            audit.append((ident, status, *identity, *("",) * 7))
            continue
        band = band_at(trace, cutoff, lookback)
        family = identity[2]
        key = (identity[:2], family, band)
        if key not in calibrations:
            fleet = [row for row in episodes if row[1:3] != identity[:2]]
            same_band = [row for row in fleet if row[4] == band]
            same_family = [row for row in same_band if row[3] == family]
            for label, cohort in (("FAMILY_BAND", same_family), ("BAND", same_band), ("FLEET", fleet)):
                n_drives = len({row[1:3] for row in cohort})
                if n_drives >= policy["min_drives"] or label == "FLEET":
                    failure, exit_ = cumulative_incidence(cohort, horizon)
                    calibrations[key] = label, len(cohort), n_drives, failure, exit_
                    break
        label, n_episodes, n_drives, failure, exit_ = calibrations[key]
        curves[ident] = failure
        audit.append((ident, status, *identity, band, label, n_episodes, n_drives,
                      round_ppm(failure[-1]), round_ppm(exit_), catalog_row["sku"]))

    has_scenarios = (inputs / "scenarios.csv").is_file()
    if has_scenarios:
        expected_dispatch, ledger = contingent_dispatch(inputs, audit, curves, tickets, policy["budget_units"])
        return episodes, audit, expected_dispatch, ledger
    else:
        expected_dispatch = best_dispatch(inputs, audit, curves, tickets, policy["budget_units"])
        return episodes, audit, expected_dispatch, None


def write_table(path, fields, rows):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(fields)
        writer.writerows(rows)


@pytest.fixture
def scratch():
    with tempfile.TemporaryDirectory(prefix="retirement-verifier-") as directory:
        root = Path(directory)
        root.chmod(0o755)
        result_home = root / "candidate"
        result_home.mkdir()
        nobody = pwd.getpwnam("nobody")
        os.chown(result_home, nobody.pw_uid, nobody.pw_gid)
        yield root


def hashes(directory):
    return {file.name: hashlib.sha256(file.read_bytes()).hexdigest()
            for file in directory.iterdir() if file.is_file()}


def replay(inputs, output, command=None):
    before = hashes(inputs)
    episodes, audit, dispatch, ledger = expectations(inputs)
    has_scenarios = ledger is not None
    proc = subprocess.run(
        command or ["/usr/sbin/runuser", "-u", "nobody", "--", "/usr/bin/python3",
                    str(PLANNER), str(inputs), str(output)],
        cwd=output.parent, text=True, capture_output=True, timeout=45,
    )
    assert proc.returncode == 0, (proc.stderr + proc.stdout)[-3000:]
    assert hashes(inputs) == before, "the input files changed"

    if has_scenarios:
        dispatch_rows = [(sid, *(row[field] for field in DISPATCH), row["standing"])
                         for sid in sorted(dispatch) for row in dispatch[sid]]
    else:
        dispatch_rows = dispatch
    reports = [("episodes.csv", EPISODES, episodes), ("ticket_risk.csv", AUDIT, audit),
               ("dispatch.csv", (*SCENARIO_DISPATCH, "standing") if has_scenarios else DISPATCH, dispatch_rows)]
    if has_scenarios:
        reports.append(("policy.csv", ("scenario_id","channel","ceiling","net_value","regret","tail_units"), ledger))
    else:
        assert not os.path.lexists(output / "policy.csv"), "unexpected policy.csv without scenarios.csv"
    for name, header, rows in reports:
        with (output / name).open(encoding="utf-8", newline="") as file:
            records = csv.reader(file)
            assert next(records, None) == list(header), f"{name} header"
            for index, (actual, wanted) in enumerate(itertools.zip_longest(records, rows), start=2):
                assert wanted is not None and actual == [str(value) for value in wanted], (
                    f"{name} line {index}: got {actual}, expected {wanted}"
                )
    return episodes, audit, dispatch


def test_backblaze_replay(scratch):
    """Match every public replay row against the independent reconstruction."""
    episodes, audit, dispatch = replay(BUNDLED, scratch / "candidate" / "backblaze")
    assert len(episodes) > 10_000
    assert {row[-2] for row in episodes} == {"FAILURE", "EXIT", "CENSORED"}
    assert {row[1] for row in audit} == {"UNMAPPED", "INACTIVE", "FAILED", "HOLD", "ELIGIBLE"}
    assert all(dispatch.values())
    assert {r["standing"] for rows in dispatch.values() for r in rows} == {"CORE","FLEX"}
    assert len({tuple((r["ticket_id"], r["wave"], r["sku"]) for r in rows)
                for rows in dispatch.values()}) == len(dispatch)


def one_window(inputs, crew, stock):
    sites = sorted(crew.keys() | stock.keys())
    write_table(inputs / "windows.csv", WINDOWS,
                [(site, "first", 0, crew.get(site, 0)) for site in sites])
    write_table(inputs / "deliveries.csv", DELIVERIES,
                [(site, "first", sku, qty, "") for site, supply in stock.items()
                 for sku, qty in supply.items()])
    write_table(inputs / "compatibility.csv", COMPATIBILITY,
                [("SATA", "SATA", 0, 0), ("SAS", "SAS", 0, 0)])


def write_case(inputs):
    inputs.mkdir()
    rng = random.Random(21127)
    labels = {name: f"unit-{rng.randrange(10**8):08}" for name in
              ("a", "b", "c", "d", "late", "silent", "x", "A", "B", "C", "D", "E", "F", "G")}
    covered = [(f"2024-01-{d:02}", int(d not in {9, 12, 18})) for d in range(7, 22)
               if d != 19]
    rows = []

    def add(model, name, days, smart=(0, "", 0), fail=0):
        rows.extend((f"2024-01-{d:02}", model, labels[name], fail, *smart) for d in days)

    for name in "abcd":
        add("Atlas", name, (7, 10))
    add("Atlas", "a", [14], fail=1)
    add("Atlas", "b", [12], fail=1)
    add("Atlas", "b", [15], fail=1)
    add("Atlas", "c", [13, 14])
    add("Atlas", "d", [13, 16])
    add("Atlas", "late", [16])
    add("Boreal", "a", [10])
    add("Boreal", "a", [11], fail=1)
    add("Boreal", "x", [7], ("", 5, 0))
    add("Boreal", "x", [8], (1, "", 0))
    add("Boreal", "x", [9], (99, 99, 99))
    add("Boreal", "x", [10, 11, 16], (1, 6, 0))
    add("Boreal", "silent", [10], ("", "", ""))

    for name in "ABCD":
        add("Atlas", name, [17, 20])
    add("Atlas", "A", [21], (99, 99, 99), fail=1)
    add("Boreal", "E", [17, 20])
    add("Boreal", "E", [19], (0, 2, 0))
    add("Boreal", "F", [20])
    add("Atlas", "G", [20], fail=1)

    models = [("xa", "Atlas", "atlas", "SATA"), ("yb", "Boreal", "boreal", "SAS")]
    tickets, slots = [], []

    def ticket(ident, name, site, pod, cost, loss, minutes=10, hold=0, mode="current"):
        slot = ident[-2:]
        model = "yb" if name in ("E", "F") else "xa"
        tickets.append((ident, site, slot, pod, minutes, cost, loss, hold, 0, 6))
        if mode == "current":
            slots.extend(((site, slot, "2024-01-01", "2024-01-20", "xa", labels["b"]),
                          (site, slot, "2024-01-20", "2024-01-21", model, labels[name]),
                          (site, slot, "2024-01-21", "", "xa", labels["c"])))
        elif mode == "expired":
            slots.append((site, slot, "2024-01-01", "2024-01-20", model, labels[name]))

    ticket("JOB-01", "A", "east", "rack", 2, 36)
    ticket("JOB-02", "B", "east", "rack", 1, 32)
    ticket("JOB-03", "C", "east", "rack", 1, 32)
    ticket("JOB-04", "D", "east", "next", 3, 36, minutes=5)
    ticket("ALT-01", "E", "west", "rack", 1, 60)
    ticket("ALT-02", "F", "west", "next", 1, 60)
    ticket("ALT-03", "G", "west", "other", 1, 100, hold=1)
    ticket("ALT-04", "late", "west", "other", 1, 100)
    ticket("ALT-05", "A", "west", "other", 1, 100, hold=1)
    ticket("ALT-06", "D", "west", "other", 1, 100, mode="expired")
    ticket("ALT-07", "D", "west", "other", 1, 100, mode="missing")
    ticket("JOB-08", "B", "north", "rack", 1, 80)

    for name, fields, data in (("calendar.csv", DATES, covered), ("smart.csv.gz", SMART, rows),
                                ("models.csv", MODELS, models), ("slot_history.csv", SLOTS, slots),
                                ("tickets.csv", TICKETS, tickets)):
        rng.shuffle(data)
        write_table(inputs / name, fields, data)
    one_window(inputs, {"east": 10, "west": 10}, {"east": {"SATA": 2}, "west": {"SAS": 1}})
    policy = {
        "cutoff": "2024-01-20", "landmarks": ["2024-01-10"],
        "lookback_days": 3, "horizon_days": 6, "exit_misses": 3, "min_drives": 3,
        "budget_units": 3,
    }
    (inputs / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    return labels, policy


def test_point_in_time_and_policy_replay(scratch):
    """Resolve as-of edge cases and overwrite reports after changing policy and telemetry."""
    case = scratch / "operations cutover"
    output = scratch / "candidate" / "replay"
    labels, policy = write_case(case)
    episodes, audit, dispatch = replay(case, output)
    by_drive = {(model, drive): (band, outcome, elapsed)
                for _, model, drive, _, band, outcome, elapsed in episodes}
    assert by_drive["Atlas", labels["a"]] == ("STABLE", "FAILURE", 4)
    assert by_drive["Atlas", labels["b"]] == ("STABLE", "EXIT", 4)
    assert by_drive["Atlas", labels["c"]] == ("STABLE", "CENSORED", 4)
    assert by_drive["Atlas", labels["d"]] == ("STABLE", "CENSORED", 6)
    assert by_drive["Boreal", labels["a"]] == ("UNKNOWN", "FAILURE", 1)
    assert by_drive["Boreal", labels["x"]] == ("RISING", "EXIT", 5)
    lookup = {row[0]: row for row in audit}
    assert lookup["JOB-02"][6:11] == ("FAMILY_BAND", 4, 4, 250000, 250000)
    assert lookup["ALT-01"][6:11] == ("BAND", 4, 4, 250000, 250000)
    assert lookup["ALT-02"][6] == "FLEET"
    assert [row[0] for row in dispatch] == ["ALT-02", "JOB-02"]

    changed_tickets = table(case / "tickets.csv")
    revised = {"JOB-01": ("10", "2", "52"), "JOB-02": ("5", "1", "32"),
               "JOB-04": ("5", "1", "28")}
    for ticket in changed_tickets:
        if ticket["ticket_id"] in revised:
            ticket["minutes"], ticket["cost_units"], ticket["loss_units"] = revised[ticket["ticket_id"]]
    write_table(case / "tickets.csv", TICKETS,
                [tuple(ticket[column] for column in TICKETS) for ticket in changed_tickets])
    policy["budget_units"] = 2
    one_window(case, {"east": 10}, {"east": {"SATA": 2}})
    (case / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    _, _, revised_plan = replay(case, output)
    assert [row[0] for row in revised_plan] == ["JOB-02", "JOB-04"]

    one_window(case, {"east": 10, "west": 10}, {"east": {"SATA": 1}})
    policy["horizon_days"] = 2
    (case / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    new_episodes, new_audit, new_dispatch = replay(case, output)
    assert any(row[-2:] == ("CENSORED", 0) for row in new_episodes)
    assert not new_dispatch
    assert new_audit != audit

    policy["landmarks"] = ["2024-01-17"]
    policy["horizon_days"] = 1
    no_landmark_rows = [tuple(row[key] for key in SMART)
                        for row in table(case / "smart.csv.gz") if row["date"] != "2024-01-17"]
    write_table(case / "smart.csv.gz", SMART, no_landmark_rows)
    (case / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    no_episodes, empty_audit, empty_dispatch = replay(case, output)
    assert not no_episodes and not empty_dispatch
    assert all(row[6:11] == ("FLEET", 0, 0, 0, 0)
               for row in empty_audit if row[1] == "ELIGIBLE")


def test_fraction_rounding_and_scale(scratch):
    """Round 1/128 to 7,813 ppm and score the selected ticket in millionths."""
    case = scratch / "calibration"
    output = scratch / "candidate" / "ratio"
    write_case(case)
    policy = json.loads((case / "policy.json").read_text())
    policy.update(min_drives=1, horizon_days=1)
    readings = [("2024-01-10", "Atlas", f"history-{n}", 0, "", "", "")
                for n in range(128)]
    readings += [("2024-01-11", "Atlas", f"history-{n}", int(n == 0), "", "", "")
                 for n in range(128)]
    readings += [("2024-01-20", "Atlas", "live", 0, "", "", "")]
    write_table(case / "smart.csv.gz", SMART, readings)
    write_table(case / "slot_history.csv", SLOTS,
                [("east", "S", "2024-01-20", "", "xa", "live")])
    write_table(case / "tickets.csv", TICKETS,
                [("J-1", "east", "S", "rack", 1, 0, 1, 0, 0, 1)])
    (case / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    _, audit, dispatch = replay(case, output)
    assert audit[0][6:11] == ("FAMILY_BAND", 128, 128, 7813, 0)
    assert dispatch == [("J-1", "first", "SATA", 7813, 1, 0, 7813)]


def short_timeline(inputs, landmarks):
    inputs.mkdir()
    write_table(inputs / "calendar.csv", DATES,
                [(f"2024-02-{day:02}", 1) for day in range(1, 13)])
    write_table(inputs / "models.csv", MODELS, [("xa", "Atlas", "atlas", "SATA")])
    policy = {"cutoff": "2024-02-12", "landmarks": landmarks, "lookback_days": 2,
              "horizon_days": 3, "exit_misses": 3, "min_drives": 1, "budget_units": 6}
    (inputs / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    return policy


def test_lookback_boundary(scratch):
    """The final in-window day counts; the previous day cannot supply a comparison."""
    case = scratch / "lookback"
    short_timeline(case, ["2024-02-05"])
    write_table(case / "smart.csv.gz", SMART, [
        (f"2024-02-{day:02}", "Atlas", drive, 0, value, "", "")
        for drive, earlier_landmark, earlier_cutoff in (("inside", 3, 10), ("outside", 2, 9))
        for day, value in ((earlier_landmark, 0), (5, 1), (earlier_cutoff, 0), (12, 1))
    ])
    write_table(case / "slot_history.csv", SLOTS,
                [("east", drive, "2024-02-01", "", "xa", drive) for drive in ("inside", "outside")])
    write_table(case / "tickets.csv", TICKETS,
                [(drive, "east", drive, "P", 1, 0, 1, 0, 0, 3) for drive in ("inside", "outside")])
    one_window(case, {"east": 1}, {"east": {"SATA": 1}})

    episodes, audit, _ = replay(case, scratch / "candidate" / "lookback")
    assert [(row[2], row[4]) for row in episodes] == [("inside", "RISING"), ("outside", "ALERT")]
    assert [(row[0], row[5]) for row in audit] == [("inside", "RISING"), ("outside", "ALERT")]


def test_followup_stops_at_cutoff(scratch):
    """Ignore future failure and healthy rows, and do not count future dates as misses."""
    case = scratch / "cutoff"
    short_timeline(case, ["2024-02-11"])
    write_table(case / "calendar.csv", DATES, [(f"2024-02-{day:02}", 1) for day in range(1, 15)])
    write_table(case / "smart.csv.gz", SMART, [
        (f"2024-02-{day:02}", "Atlas", drive, failed, "", "", "")
        for drive, readings in (("future-failure", [(11, 0), (12, 0), (13, 1)]),
                                ("future-return", [(11, 0), (14, 0)]),
                                ("missing", [(11, 0)]))
        for day, failed in readings
    ])
    write_table(case / "slot_history.csv", SLOTS, [])
    write_table(case / "tickets.csv", TICKETS, [])
    one_window(case, {}, {})

    episodes, audit, dispatch = replay(case, scratch / "candidate" / "cutoff")
    assert [(row[2], *row[-2:]) for row in episodes] == [
        ("future-failure", "CENSORED", 1), ("future-return", "CENSORED", 0), ("missing", "CENSORED", 0),
    ]
    assert not audit and not dispatch


def test_repeat_exclusion_and_late_benefit(scratch):
    """Weight overlapping history by drive and round the residual risk only once."""
    case = scratch / "cohort replay"
    output = scratch / "candidate" / "replay"
    policy = short_timeline(case, ["2024-02-04", "2024-02-02"])
    readings = [
        (f"2024-02-{day:02}", "Atlas", drive, failed, "", "", "")
        for drive, track in (
            ("one", [(2, 0), (3, 0), (4, 1)]),
            ("repeat", [(2, 0), (3, 0), (4, 0)]),
            ("late", [(4, 0), (5, 1)]),
            ("live", [(2, 0), (3, 0), (4, 0), (6, 1), (12, 0)]),
        )
        for day, failed in track
    ]
    write_table(case / "smart.csv.gz", SMART, reversed(readings))
    write_table(case / "slot_history.csv", SLOTS,
                [("east", "S", "2024-02-12", "", "xa", "live")])
    write_table(case / "tickets.csv", TICKETS, [("J", "east", "S", "P", 1, 0, 1, 0, 1, 1)])
    one_window(case, {"east": 3}, {"east": {"SATA": 1}})
    write_table(case / "windows.csv", WINDOWS, [("east", "first", 1, 3)])

    _, audit, dispatch = replay(case, output)
    assert audit[0][6:11] == ("FAMILY_BAND", 4, 3, 666667, 333333)
    assert dispatch == [("J", "first", "SATA", 333333, 1, 0, 333333)]

    write_table(case / "models.csv", MODELS,
                [("xa", "Atlas", "atlas", "SATA"), ("xb", "Beacon", "vault", "SATA")])
    readings += [
        ("2024-02-04", "Beacon", "live", 0, "", "", ""),
        ("2024-02-05", "Beacon", "live", 1, "", "", ""),
    ]
    write_table(case / "smart.csv.gz", SMART, readings)
    policy["min_drives"] = 4
    (case / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    _, audit, dispatch = replay(case, output)
    assert audit[0][6:11] == ("BAND", 5, 4, 750000, 250000)
    assert dispatch[0][3] == 250000


def test_joint_windows_and_inventory(scratch):
    """Choose substitutes, carry regional stock forward, and deduplicate drive quotes."""
    case = scratch / "staged delivery"
    output = scratch / "candidate" / "staged"
    policy = short_timeline(case, ["2024-02-02"])
    reports = [
        (f"2024-02-{day:02}", "Atlas", "history", int(day == 5), "", "", "")
        for day in (2, 3, 4, 5)
    ] + [("2024-02-12", "Atlas", drive, 0, "", "", "") for drive in "ABCEFG"]
    write_table(case / "smart.csv.gz", SMART, reports)
    jobs = [
        ("J-A", "east", "A", "red", 4, 1, 31, 0, 0, 2),
        ("J-B", "east", "B", "red", 6, 1, 19, 0, 0, 0),
        ("J-C", "east", "C", "blue", 5, 1, 25, 0, 1, 1),
        ("J-D", "east", "A", "red", 2, 1, 30, 0, 1, 1),
        ("J-E", "west", "E", "red", 4, 1, 200, 0, 0, 0),
        ("J-F", "west", "F", "red", 4, 1, 19, 0, 2, 2),
        ("J-G", "west", "G", "red", 4, 1, 15, 0, 1, 1),
    ]
    write_table(case / "tickets.csv", TICKETS, reversed(jobs))
    write_table(case / "slot_history.csv", SLOTS,
                [(site, key, "2024-02-12", "", "xa", key)
                 for site, key in sorted({(job[1], job[2]) for job in jobs})])
    write_table(case / "windows.csv", WINDOWS,
                [(site, key, day, crew)
                 for site, slots in (("east", (6, 7, 6)), ("west", (4, 5, 4)))
                 for day, (key, crew) in enumerate(
                     zip(("first", "middle", "last"), slots, strict=True))])
    write_table(case / "deliveries.csv", DELIVERIES,
                [("east", "first", "SATA", 1, ""), ("east", "middle", "FLEX", 1, ""),
                 ("east", "last", "SATA", 1, ""), ("west", "middle", "SATA", 1, "")])
    write_table(case / "compatibility.csv", COMPATIBILITY,
                [("SATA", "FLEX", 2, 2), ("SATA", "SATA", 0, 0)])

    _, _, dispatch = replay(case, output)
    assert [(row[0], row[1], row[2]) for row in dispatch] == [
        ("J-A", "last", "SATA"), ("J-B", "first", "SATA"),
        ("J-C", "middle", "FLEX"), ("J-F", "last", "SATA"),
    ]
    assert sum(row[-1] for row in dispatch) == 88_000_000

    policy["budget_units"] = 5
    (case / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    _, _, dispatch = replay(case, output)
    assert [(row[0], row[1], row[2]) for row in dispatch] == [
        ("J-A", "last", "SATA"), ("J-C", "middle", "SATA"), ("J-F", "last", "SATA"),
    ]


def supply_case(root, loss_a, weights):
    """A single universal spare arrives before dispatch learns which dedicated part is next."""
    policy = short_timeline(root, ["2024-02-02"])
    policy.update(budget_units=5, tail_weight=1)
    write_table(root / "channels.csv", ("channel", "fee_units"), [("STANDARD", 0)])
    write_table(root / "bulletins.csv", BULLETINS,
                [("STANDARD", s, 1, s, "") for s in ("supply-A","supply-B")])
    (root / "policy.json").write_text(json.dumps(policy))
    write_table(root / "models.csv", MODELS, [("x", "Atlas", "fleet", "A"),
                                              ("y", "Boreal", "fleet", "B")])
    write_table(root / "smart.csv.gz", SMART, [
        *(("2024-02-%02d" % day, "Atlas", "history", int(day == 5), "", "", "")
          for day in (2, 3, 4, 5)),
        ("2024-02-12", "Atlas", "left", 0, "", "", ""),
        ("2024-02-12", "Boreal", "right", 0, "", "", "")])
    write_table(root / "slot_history.csv", SLOTS, [
        ("depot", "left", "2024-02-01", "", "x", "left"),
        ("depot", "right", "2024-02-01", "", "y", "right")])
    write_table(root / "tickets.csv", TICKETS, [
        ("LEFT", "depot", "left", "p1", 1, 1, loss_a, 0, 0, 1),
        # Quotes for the same physical drive earn equal net value but differ in spend and ID.
        ("RIGHT-Z", "depot", "right", "p2", 1, 1, 10, 0, 0, 1),
        ("RIGHT-A", "depot", "right", "p2", 1, 2, 11, 0, 0, 1),
        ("RIGHT-Y", "depot", "right", "p2", 1, 1, 10, 0, 0, 1)])
    write_table(root / "windows.csv", WINDOWS, [("depot", "second", 1, 1),
                                               ("depot", "first", 0, 1)])
    write_table(root / "compatibility.csv", COMPATIBILITY, [
        ("A", "A", 0, 0), ("A", "FLEX", 0, 0), ("B", "B", 0, 0), ("B", "FLEX", 0, 0)])
    write_table(root / "scenarios.csv", SCENARIOS, [("supply-B", weights[1]),
                                                   ("supply-A", weights[0])])
    write_table(root / "deliveries.csv", DELIVERIES, [
        ("depot", "second", "B", 1, "supply-B"), ("depot", "first", "FLEX", 1, ""),
        ("depot", "second", "A", 1, "supply-A")])


@pytest.mark.parametrize("loss_a,weights,early,later,better,totals", [
    (13, (9, 1), "LEFT", "RIGHT-Y", "supply-B", (12, 21)),
    (10, (9, 1), "RIGHT-Y", "LEFT", "supply-A", (18, 9)),
    (10, (1, 9), "LEFT", "RIGHT-Y", "supply-B", (9, 18)),
])
def test_shared_spare_and_recourse(scratch, loss_a, weights, early, later, better, totals):
    """Lock the worst branch, then likelihood, spend, and quote ID; reverse likelihoods."""
    inputs = scratch / "supply"
    supply_case(inputs, loss_a, weights)
    _, _, schedules = replay(inputs, scratch / "candidate" / "policy")
    for (sid, rows), total in zip(sorted(schedules.items()), totals, strict=True):
        assert sum(row["net_value"] for row in rows) == total * 1_000_000
        assert {(r["ticket_id"], r["sku"]) for r in rows if r["wave"] == "first"} == {(early, "FLEX")}
        expected_late = {(later, sid[-1])} if sid == better else set()
        assert {(r["ticket_id"], r["sku"]) for r in rows if r["wave"] == "second"} == expected_late


def test_common_crew_and_empty_dispatch(scratch):
    """Two universal spares cannot buy a second crew minute; then no stock remains."""
    inputs = scratch / "capacity"
    supply_case(inputs, 13, (9, 1))
    output = scratch / "candidate" / "replacement"
    write_table(inputs / "deliveries.csv", DELIVERIES, [("depot", "first", "FLEX", 2, "")])
    _, _, schedules = replay(inputs, output)
    for rows in schedules.values():
        assert {r["wave"] for r in rows} == {"first", "second"}
        assert len(rows) == 2
    write_table(inputs / "deliveries.csv", DELIVERIES, [])
    _, _, schedules = replay(inputs, output)
    assert all(not rows for rows in schedules.values())


def test_shared_part_reservation(scratch):
    """The first ticket and shift can agree while its choice of SKU leaks future deliveries."""
    inputs = scratch / "reservation"
    supply_case(inputs, 10, (9, 1))
    write_table(inputs / "models.csv", MODELS,
                [(m, m, "fleet", m) for m in ("service", "A", "B")])
    write_table(inputs / "smart.csv.gz", SMART, [
        *(("2024-02-%02d" % d, "A", "history", int(d == 5), "", "", "") for d in (2, 3, 4, 5)),
        *(("2024-02-12", m, m, 0, "", "", "") for m in ("service", "A", "B"))])
    write_table(inputs / "slot_history.csv", SLOTS, [
        ("depot", m, "2024-02-01", "", m, m) for m in ("service", "A", "B")])
    write_table(inputs / "tickets.csv", TICKETS, [
        ("urgent", "depot", "service", "p0", 1, 1, 25, 0, 0, 0),
        ("left", "depot", "A", "p1", 1, 1, 10, 0, 1, 1),
        ("right", "depot", "B", "p2", 1, 1, 10, 0, 1, 1)])
    write_table(inputs / "compatibility.csv", COMPATIBILITY,
                [(req, sku, 0, 0) for req, sku in [("service", "A"), ("service", "B"),
                                                   ("A", "A"), ("B", "B")]])
    write_table(inputs / "windows.csv", WINDOWS, [("depot", "first", 0, 1), ("depot", "second", 1, 2)])
    write_table(inputs / "deliveries.csv", DELIVERIES, [
        ("depot", "first", "A", 1, ""), ("depot", "first", "B", 1, ""),
        ("depot", "second", "A", 1, "supply-A"), ("depot", "second", "B", 1, "supply-B")])
    _, _, schedules = replay(inputs, scratch / "candidate" / "reserved")
    for rows in schedules.values():
        assert {(row["ticket_id"], row["sku"]) for row in rows if row["wave"] == "first"} == {("urgent", "A")}
    assert {sid: sum(r["net_value"] for r in rows) for sid, rows in schedules.items()} == {
        "supply-A": 42_000_000, "supply-B": 33_000_000}


def test_tail_boundary_and_channel_budget(scratch):
    """A partially consumed tail changes the common reservation. Information has both costs."""
    data = scratch / "tail"
    supply_case(data, 13, (9, 2))
    out = scratch / "candidate" / "tail"
    policy = json.loads((data / "policy.json").read_text())
    policy.update(tail_weight=3, budget_units=4)
    (data / "policy.json").write_text(json.dumps(policy))
    write_table(data / "channels.csv", ("channel","fee_units"), [("TRACK",3),("STANDARD",0)])
    write_table(data / "bulletins.csv", BULLETINS,
                [(c,s,d,s,"") for s in ("supply-A","supply-B") for c,d in [("TRACK",0),("STANDARD",1)]])
    _, _, picks = replay(data, out)
    assert {(r["ticket_id"],r["sku"]) for r in picks["supply-B"] if r["wave"]=="first"} == {("RIGHT-Y","FLEX")}
    ledger = table(out/"policy.csv")
    assert [(r["channel"],int(r["regret"]),int(r["tail_units"])) for r in ledger] == [
        ("STANDARD",0,1), ("STANDARD",12_000_000,2)]
    write_table(data / "channels.csv", ("channel","fee_units"), [("STANDARD",0),("TRACK",1)])
    replay(data, out)
    ledger = table(out/"policy.csv")
    assert [(r["channel"],int(r["ceiling"]),int(r["net_value"]),int(r["tail_units"])) for r in ledger] == [
        ("TRACK",21_000_000,20_000_000,3), ("TRACK",21_000_000,20_000_000,0)]


def test_sunk_information_and_certainty_across_channels(scratch):
    """Two contracts tie on all economic criteria but imply different guaranteed swaps."""
    data = scratch / "contracts"
    supply_case(data, 10, (2,1))
    out = scratch / "candidate" / "contracts"
    worlds = ("A1","A2","B1","B2")
    policy = json.loads((data/"policy.json").read_text())
    policy["tail_weight"] = 6
    (data/"policy.json").write_text(json.dumps(policy))
    write_table(data/"scenarios.csv", SCENARIOS, [(s,2 if s[0]=="A" else 1) for s in reversed(worlds)])
    write_table(data/"deliveries.csv", DELIVERIES,
                [("depot","second",s[0],1,s) for s in worlds]+[("depot","first","FLEX",1,"")])
    rows = []
    for channel, suffix in (("PORT","1"),("YARD","2")):
        for s in worlds:
            rows.extend([(channel,s,-1,s if s.endswith(suffix) else "pending"),
                         (channel,s,0,"loading"),(channel,s,1,s)])
    write_table(data/"bulletins.csv", BULLETINS, [(*row, "") for row in reversed(rows)])
    def run(channels):
        write_table(data/"channels.csv", ("channel","fee_units"), [(c,0) for c in channels])
        _, _, picks = replay(data,out)
        assert {r["channel"] for r in table(out/"policy.csv")} == {"PORT"}
        return {(s,r["ticket_id"],r["wave"]):r["standing"] for s,rs in picks.items() for r in rs}
    unique = run(["PORT"])
    tied = run(["YARD","PORT"])
    assert set(unique) == set(tied)
    assert unique["B1","LEFT","first"] == "CORE"
    assert tied["B1","LEFT","first"] == "FLEX"


@pytest.mark.parametrize("issue_day,first,regrets", [
    (1, "SCAN", (3_000_000, 3_000_000)),
    (0, "RUSH", (9_000_000, 0)),
])
def test_scan_gated_bulletin(scratch, issue_day, first, regrets):
    """Use the low-value swap to earn tomorrow's manifest; a missed issue is gone."""
    data = scratch / "yard scan"
    supply_case(data, 10, (1,1))
    out = scratch / "candidate" / "scan"
    policy = json.loads((data / "policy.json").read_text())
    policy.update(tail_weight=1, budget_units=8)
    (data / "policy.json").write_text(json.dumps(policy))
    def extend(file, fields, additions):
        prior = [tuple(row[f] for f in fields) for row in table(data/file)]
        write_table(data/file, fields, prior + additions)
    extend("models.csv", MODELS, [("t","Scanner","fleet","TAG"),("r","Rapid","fleet","RUSH")])
    extend("slot_history.csv", SLOTS, [("depot","scan","2024-02-01","","t","reader"),
                                       ("depot","rush","2024-02-01","","r","quick")])
    extend("smart.csv.gz", SMART, [("2024-02-12","Scanner","reader",0,"","",""),
                                   ("2024-02-12","Rapid","quick",0,"","","")])
    picks = [("LEFT","depot","left","p1",1,1,10,0,1,2),
             ("RIGHT","depot","right","p2",1,1,10,0,1,2),
             ("SCAN","depot","scan","p3",1,1,2,0,0,0),
             ("RUSH","depot","rush","p3",1,1,5,0,0,0)]
    write_table(data/"tickets.csv", TICKETS, picks)
    write_table(data/"windows.csv", WINDOWS, [("depot","first",1,1),("depot","scan",0,1),("depot","second",2,1)])
    extend("deliveries.csv", DELIVERIES, [("depot","scan","TAG",1,""),("depot","scan","RUSH",1,"")])
    extend("compatibility.csv", COMPATIBILITY, [("TAG","TAG",0,0),("RUSH","RUSH",0,0)])
    write_table(data/"bulletins.csv", BULLETINS,
                [("STANDARD",s,d,s,sku) for s in ("supply-A","supply-B")
                 for d,sku in [(issue_day,"TAG"),(2,"")]])
    _,_,schedules = replay(data,out)
    for rows in schedules.values():
        assert [r["ticket_id"] for r in rows if r["wave"]=="scan"] == [first]
    ledger = table(out/"policy.csv")
    assert [int(r["ceiling"]) for r in ledger] == [22_000_000]*2
    assert tuple(int(r["regret"]) for r in ledger) == regrets
