"""Replay historical drive episodes and plan a constrained maintenance window."""
import argparse
import csv
import gzip
import json
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date
from fractions import Fraction
from pathlib import Path

from portfolio import solve

SMART = ("smart_5_raw", "smart_187_raw", "smart_197_raw")
EPISODE_FIELDS = ("landmark", "model", "drive", "family", "band", "outcome", "end_day")
TICKET_FIELDS = ("ticket_id", "status", "model", "drive", "family", "band", "cohort",
                 "n_episodes", "n_drives", "failure_ppm", "exit_ppm", "sku")
DISPATCH_FIELDS = ("ticket_id", "wave", "sku", "preventable_ppm", "minutes",
                   "cost_units", "net_value")
POLICY_FIELDS = ("scenario_id", "channel", "ceiling", "net_value", "regret", "tail_units")
PPM = 1_000_000


def csv_rows(directory, name):
    path = directory / name
    read = gzip.open if path.suffix == ".gz" else open
    with read(path, "rt", encoding="utf-8", newline="") as file:
        yield from csv.DictReader(file)


def write_csv(directory, name, fields, rows):
    with (directory / name).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def ordinal(day):
    return date.fromisoformat(day).toordinal()


def read_histories(directory, covered):
    histories = defaultdict(dict)
    for row in csv_rows(directory, "smart.csv.gz"):
        day = ordinal(row["date"])
        if day in covered:
            features = tuple(int(row[field]) if row[field] else None for field in SMART)
            histories[row["model"], row["drive"]][day] = int(row["failure"]), features
    return histories


def smart_band(history, day, lookback):
    current = history[day][1]
    compared = False
    for metric, value in enumerate(current):
        if value is None:
            continue
        for previous_day in range(day - 1, day - lookback - 1, -1):
            if previous_day not in history:
                continue
            previous = history[previous_day][1][metric]
            if previous is not None:
                compared = True
                if value > previous:
                    return "RISING"
                break
    if any(value is not None and value > 0 for value in current):
        return "ALERT"
    return "STABLE" if compared else "UNKNOWN"


def follow_episode(history, landmark, follow_days, exit_misses):
    last_seen, misses = landmark, 0
    for day in follow_days:
        sample = history.get(day)
        if sample is None:
            misses += 1
            if misses == exit_misses:
                return "EXIT", day - landmark
        elif sample[0]:
            return "FAILURE", day - landmark
        else:
            last_seen, misses = day, 0
    return "CENSORED", last_seen - landmark


def build_episodes(histories, catalog, covered, policy):
    for landmark_str in sorted(policy["landmarks"]):
        landmark = ordinal(landmark_str)
        follow_days = covered[bisect_left(covered, landmark + 1):
                              bisect_left(covered, landmark + policy["horizon_days"] + 1)]
        for (model, drive), history in sorted(histories.items()):
            if landmark in history and history[landmark][0] == 0:
                outcome, end_day = follow_episode(history, landmark, follow_days,
                                                   policy["exit_misses"])
                yield dict(landmark=landmark_str, model=model, drive=drive,
                           family=catalog[model]["family"],
                           band=smart_band(history, landmark, policy["lookback_days"]),
                           outcome=outcome, end_day=end_day)


def ppm(probability):
    return int(probability * PPM + Fraction(1, 2))


def incidence(episodes, frequencies, horizon):
    weights = {count: Fraction(1, count) for count in set(frequencies.values())}
    ends = defaultdict(Fraction)
    for row in episodes:
        key = row["model"], row["drive"]
        ends[row["end_day"], row["outcome"]] += weights[frequencies[key]]
    at_risk = len(frequencies) - ends[0, "CENSORED"]
    survival, failure, exit_ = Fraction(1), Fraction(0), Fraction(0)
    failure_curve = [failure]
    for day in range(1, horizon + 1):
        if at_risk:
            f, e = ends[day, "FAILURE"], ends[day, "EXIT"]
            failure += survival * f / at_risk
            exit_ += survival * e / at_risk
            survival *= 1 - (f + e) / at_risk
            at_risk -= f + e + ends[day, "CENSORED"]
        failure_curve.append(failure)
    return failure_curve, exit_


def group_episodes(episodes):
    groups = defaultdict(list)
    groups["FLEET",] = episodes
    for row in episodes:
        groups["FAMILY_BAND", row["family"], row["band"]].append(row)
        groups["BAND", row["band"]].append(row)
    return groups


def estimate(groups, target, family, band, policy):
    for key in (("FAMILY_BAND", family, band), ("BAND", band), ("FLEET",)):
        episodes = [row for row in groups[key] if (row["model"], row["drive"]) != target]
        frequencies = Counter((row["model"], row["drive"]) for row in episodes)
        if key == ("FLEET",) or len(frequencies) >= policy["min_drives"]:
            failure, exit_ = incidence(episodes, frequencies, policy["horizon_days"])
            return key[0], len(episodes), len(frequencies), failure, exit_


def live_slots(directory, cutoff):
    return {(row["site"], row["slot"]): row
            for row in csv_rows(directory, "slot_history.csv")
            if row["valid_from"] <= cutoff and (not row["valid_to"] or cutoff < row["valid_to"])}


def build_tickets(directory, histories, codes, cutoff, policy, groups):
    slots = live_slots(directory, policy["cutoff"])
    audit, candidates, risks = [], [], {}
    for ticket in sorted(csv_rows(directory, "tickets.csv"), key=lambda row: row["ticket_id"]):
        ticket_id = ticket["ticket_id"]
        row = {"ticket_id": ticket_id}
        audit.append(row)
        slot = slots.get((ticket["site"], ticket["slot"]))
        if slot is None:
            row["status"] = "UNMAPPED"
            continue
        model = codes[slot["model_code"]]
        drive = slot["drive"]
        row.update(model=model["model"], drive=drive, family=model["family"])
        history = histories.get((model["model"], drive), {})
        current = history.get(cutoff)
        if current is None:
            row["status"] = "INACTIVE"
        elif current[0]:
            row["status"] = "FAILED"
        elif ticket["hold"] == "1":
            row["status"] = "HOLD"
        else:
            band = smart_band(history, cutoff, policy["lookback_days"])
            device = model["model"], drive
            if device not in risks:
                risks[device] = estimate(groups, device, model["family"], band, policy)
            cohort, n_episodes, n_drives, failure, exit_ = risks[device]
            row.update(status="ELIGIBLE", band=band, cohort=cohort, n_episodes=n_episodes,
                       n_drives=n_drives, failure_ppm=ppm(failure[-1]), exit_ppm=ppm(exit_),
                       sku=model["sku"])
            candidates.append((ticket, device, model["sku"], failure))
    return audit, candidates


def plan(directory, candidates, policy):
    windows = {(r["site"], r["wave"]): (int(r["day"]), int(r["crew_minutes"]))
               for r in csv_rows(directory, "windows.csv")}
    capacity = {key: minutes for key, (_, minutes) in windows.items()}
    days = defaultdict(set)
    for (site, _), (day, _) in windows.items():
        days[site].add(day)
    parts = defaultdict(list)
    for r in csv_rows(directory, "compatibility.csv"):
        parts[r["requested_sku"]].append(r)
    contingent = (directory / "scenarios.csv").exists()
    weights = ({r["scenario_id"]: int(r["weight"]) for r in csv_rows(directory, "scenarios.csv")}
               if contingent else {"": 1})
    channels = ({r["channel"]: int(r["fee_units"]) for r in csv_rows(directory, "channels.csv")}
                if contingent else {"": 0})
    messages = defaultdict(list)
    if contingent:
        for r in csv_rows(directory, "bulletins.csv"):
            messages[r["channel"], r["scenario_id"]].append((int(r["day"]), r["signal"], r.get("unlock_sku","")))
    stock = {s: Counter() for s in weights}
    for r in csv_rows(directory, "deliveries.csv"):
        site = r["site"]
        arrival = windows[site, r["wave"]][0]
        for s in weights:
            if r.get("scenario_id", "") in ("", s):
                for day in days[site]:
                    if day >= arrival:
                        stock[s][site, day, r["sku"]] += int(r["quantity"])
    options = []
    for ticket, device, requested, failure in candidates:
        site = ticket["site"]
        for (location, wave), (day, minutes) in windows.items():
            if location != site or not int(ticket["earliest_day"]) <= day <= int(ticket["latest_day"]):
                continue
            if day >= len(failure):
                continue
            prevented = ppm(failure[-1] - failure[day])
            for part in parts[requested]:
                sku = part["sku"]
                cost = int(ticket["cost_units"]) + int(part["extra_cost_units"])
                duration = int(ticket["minutes"]) + int(part["extra_minutes"])
                value = prevented * int(ticket["loss_units"]) - PPM * cost
                if value > 0 and duration <= minutes and cost <= policy["budget_units"]:
                    ident = ticket["ticket_id"]
                    options.append(dict(key=(ident, wave, sku), ticket_id=ident, device=device,
                                        site=site, pod=ticket["pod"], day=day, wave=wave, sku=sku,
                                        minutes=duration, cost_units=cost, preventable_ppm=prevented,
                                        net_value=value))
    picks, audit = solve(options, stock, capacity, policy["budget_units"], weights,
                         policy.get("tail_weight", 1), channels, messages)
    rows = []
    for scenario, option, standing in picks:
        row = {field: option[field] for field in DISPATCH_FIELDS}
        if contingent:
            row.update(scenario_id=scenario, standing=standing)
        rows.append(row)
    header = ("scenario_id", *DISPATCH_FIELDS, "standing") if contingent else DISPATCH_FIELDS
    return header, rows, audit if contingent else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    policy = json.loads((args.input / "policy.json").read_text(encoding="utf-8"))
    cutoff = ordinal(policy["cutoff"])
    covered = {ordinal(row["date"]) for row in csv_rows(args.input, "calendar.csv")
               if row["covered"] == "1" and row["date"] <= policy["cutoff"]}
    histories = read_histories(args.input, covered)
    models = list(csv_rows(args.input, "models.csv"))
    catalog = {row["model"]: row for row in models}
    codes = {row["model_code"]: row for row in models}
    episodes = list(build_episodes(histories, catalog, sorted(covered), policy))
    groups = group_episodes(episodes)
    tickets, candidates = build_tickets(args.input, histories, codes, cutoff, policy, groups)
    header, dispatch, audit = plan(args.input, candidates, policy)
    args.output.mkdir(parents=True, exist_ok=True)
    write_csv(args.output, "episodes.csv", EPISODE_FIELDS, episodes)
    write_csv(args.output, "ticket_risk.csv", TICKET_FIELDS, tickets)
    write_csv(args.output, "dispatch.csv", header, dispatch)
    if audit is not None:
        write_csv(args.output, "policy.csv", POLICY_FIELDS, (dict(zip(POLICY_FIELDS, r)) for r in audit))
    else:
        (args.output / "policy.csv").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
