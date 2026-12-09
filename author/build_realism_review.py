#!/usr/bin/env python3
"""Reconcile the Backblaze extract and publish small, complete reviewer views."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from build_inputs import ARCHIVE_SHA256, END, MODELS, PARTIAL, SMART, START

SOURCE_DOC = "https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data#downloadingTheRawTestData"
SOURCE_ZIP = "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_2013.zip"
CASES = {
    "01-target-rising": ("Hitachi HDS5C3030ALA630", "d-636229fc50009983"),
    "02-target-quiet": ("Hitachi HDS5C3030ALA630", "d-3f272e1f1f03dd20"),
    "03-target-failed": ("ST3000DM001", "d-3f45202989454991"),
    "04-target-absent": ("ST4000DM000", "d-0f9120628944378e"),
    "05-ordinary-failure": ("ST3000DM001", "d-1c22f6b82eeba592"),
    "06-ordinary-exit": ("ST3000DM001", "d-189232205a006640"),
    "07-ordinary-censored": ("ST3000DM001", "d-00f48d3120541c78"),
    "08-ordinary-return": ("ST4000DM000", "d-0a7e63bcede80c8d"),
}
WITNESSES = {
    "01-target-rising": ("2013-12-01", "CENSORED", "2013-12-15"),
    "02-target-quiet": ("2013-12-01", "CENSORED", "2013-12-15"),
    "03-target-failed": ("2013-12-01", "CENSORED", "2013-12-15"),
    "04-target-absent": ("2013-12-01", "EXIT", "2013-12-12"),
    "05-ordinary-failure": ("2013-12-01", "FAILURE", "2013-12-11"),
    "06-ordinary-exit": ("2013-12-01", "EXIT", "2013-12-06"),
    "07-ordinary-censored": ("2013-12-01", "CENSORED", "2013-12-15"),
    "08-ordinary-return": ("2013-11-14", "EXIT", "2013-11-17"),
}


def table(path):
    read = gzip.open if path.suffix == ".gz" else open
    with read(path, "rt", encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_table(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(fields)
        writer.writerows(rows)


def read_extract(data):
    days = [date.fromisoformat(START) + timedelta(days=n)
            for n in range((date.fromisoformat(END) - date.fromisoformat(START)).days + 1)]
    calendar = {date.fromisoformat(r["date"]): int(r["covered"])
                for r in table(data / "calendar.csv")}
    assert calendar == {day: int(day.isoformat() not in PARTIAL) for day in days}
    snapshots, histories = defaultdict(dict), defaultdict(dict)
    for row in table(data / "smart.csv.gz"):
        stamp = date.fromisoformat(row["date"])
        device = row["model"], row["drive"]
        payload = row["failure"], *(row[field] for field in SMART)
        assert stamp in calendar and device not in snapshots[stamp], (stamp, device)
        snapshots[stamp][device] = payload
        histories[device][stamp] = payload
    return calendar, snapshots, histories


def reconcile(archive, calendar, snapshots):
    """Check the entire extraction and recover source coordinates for eight drives."""
    case_devices = set(CASES.values())
    model_totals = defaultdict(Counter)
    full_digests = {}
    source_samples = defaultdict(dict)
    with zipfile.ZipFile(archive) as upstream:
        for day, covered in sorted(calendar.items()):
            member = f"2013/{day.isoformat()}.csv"
            matched = set()
            with io.TextIOWrapper(upstream.open(member), encoding="utf-8-sig", newline="") as stream:
                for source_row, row in enumerate(csv.DictReader(stream), start=1):
                    model, serial = row["model"], row["serial_number"]
                    if model not in MODELS or not serial:
                        continue
                    model_totals[model]["upstream_rows_with_serial"] += 1
                    model_totals[model]["upstream_failure_flags"] += int(row["failure"])
                    digest = hashlib.sha256(f"{model}/{serial}".encode("utf-8")).hexdigest()
                    if int(digest[:8], 16) % MODELS[model][3]:
                        continue
                    device = model, "d-" + digest[16:32]
                    retain = covered or int(digest[8:16], 16) % 8 == 0
                    if not retain and device not in case_devices:
                        continue
                    payload = str(int(row["failure"])), *(row[field] for field in SMART)
                    assert full_digests.setdefault(device, digest) == digest, device
                    if device in case_devices:
                        assert day not in source_samples[device], (member, source_row, device)
                        state = "KEPT" if retain else "PARTIAL_FEED_FILTER"
                        source_samples[device][day] = (source_row, state, *payload)
                    if retain:
                        assert device not in matched, (member, source_row, device)
                        assert snapshots[day].get(device) == payload, (member, source_row, device)
                        matched.add(device)
                        model_totals[model]["matched_extract_rows"] += 1
                        model_totals[model]["matched_extract_failure_flags"] += int(payload[0])
            assert matched == snapshots[day].keys(), (member, snapshots[day].keys() - matched)
    return source_samples, model_totals


def targets_at_cutoff(data, cutoff):
    models = {r["model_code"]: r["model"] for r in table(data / "models.csv")}
    placements = {(r["site"], r["slot"]): (models[r["model_code"]], r["drive"])
                  for r in table(data / "slot_history.csv")
                  if r["valid_from"] <= cutoff and (not r["valid_to"] or cutoff < r["valid_to"])}
    targets = defaultdict(list)
    for row in table(data / "tickets.csv"):
        device = placements.get((row["site"], row["slot"]))
        if device is not None:
            targets[device].append(row["ticket_id"])
    return targets


def episode_end(track, landmark, follow_up, exit_misses):
    last_day, misses = landmark, 0
    for day in follow_up:
        sample = track.get(day)
        if sample is None:
            misses += 1
            if misses == exit_misses:
                return "EXIT", day
        elif sample[0] == "1":
            return "FAILURE", day
        else:
            last_day, misses = day, 0
    return "CENSORED", last_day


def write_views(data, evidence, calendar, histories, sources, totals, archive):
    policy = json.loads((data / "policy.json").read_text(encoding="utf-8"))
    targets = targets_at_cutoff(data, policy["cutoff"])
    cutoff = date.fromisoformat(policy["cutoff"])
    covered_days = sorted(day for day, covered in calendar.items() if covered and day <= cutoff)
    outcome_counts = defaultdict(Counter)
    cohort_drives = set()
    labels_by_drive = {device: label for label, device in CASES.items()}
    witnesses = {}
    case_table = []
    for stamp in policy["landmarks"]:
        landmark = date.fromisoformat(stamp)
        follow_up = [day for day in covered_days
                     if 0 < (day - landmark).days <= policy["horizon_days"]]
        for device, track in histories.items():
            if landmark in covered_days and track.get(landmark, (None,))[0] == "0":
                cause, end = episode_end(track, landmark, follow_up, policy["exit_misses"])
                outcome_counts[stamp][cause] += 1
                cohort_drives.add(device)
                label = labels_by_drive.get(device)
                if label is not None and stamp == WITNESSES[label][0]:
                    witnesses[label] = (stamp, cause, end.isoformat())
    assert witnesses == WITNESSES

    for label, device in CASES.items():
        assert device in sources
        track = histories[device]
        assert (device in targets) == ("target" in label)
        assert {day for day, row in sources[device].items() if row[1] == "KEPT"} == track.keys()
        example = sources[device]
        write_table(evidence / f"{label}.csv",
                    ("date", "covered", "source_row", "extract_state", "failure", *SMART),
                    [(day.isoformat(), covered, *example.get(day, ("", "ABSENT", "", "", "", "")))
                     for day, covered in sorted(calendar.items())])
        request = ", ".join(sorted(targets[device])) if device in targets else "Ordinary"
        cutoff_state = {"1": "failure=1", "0": "failure=0", None: "Absent"}[track.get(cutoff, (None,))[0]]
        landmark, endpoint, end = WITNESSES[label]
        case_table.append((label, *device, request, cutoff_state, len(track), landmark, endpoint, end))

    fields = ("upstream_rows_with_serial", "upstream_failure_flags", "matched_extract_rows",
              "matched_extract_failure_flags")
    write_table(evidence / "source_reconciliation.csv", ("model", *fields),
                [(model, *(totals[model][field] for field in fields)) for model in sorted(totals)])
    causes = ("FAILURE", "EXIT", "CENSORED")
    write_table(evidence / "episode_counts.csv", ("landmark", *causes),
                [(stamp, *(count[cause] for cause in causes))
                 for stamp, count in sorted(outcome_counts.items())])
    write_index(data, evidence, calendar, histories, totals, archive, outcome_counts, cohort_drives,
                case_table)


def write_index(data, evidence, calendar, histories, totals, archive, outcomes, cohort_drives, cases):
    rows = sum(value["matched_extract_rows"] for value in totals.values())
    failures = sum(value["matched_extract_failure_flags"] for value in totals.values())
    outcome_counts = sum(outcomes.values(), Counter())
    measurements = Counter()
    for track in histories.values():
        for _, *raw in track.values():
            measurements.update(field for field, value in zip(SMART, raw, strict=True) if value != "")
    view = evidence.name
    slots = list(table(data / "slot_history.csv"))
    successor_dates = {r["valid_from"] for r in slots if not r["valid_to"] and r["valid_from"] != START}
    handoffs = sorted({r["valid_to"] for r in slots} & successor_dates)
    trajectory_lines = [
        f"| [{label}]({view}/{label}.csv) | {model} | `{drive}` | {request} | {cutoff} | {count} |"
        f" {landmark} / {cause} / {end} |"
        for label, model, drive, request, cutoff, count, landmark, cause, end in cases
    ]
    report = [
        "# Task 13280 Realism Review evidence", "",
        f"Each trajectory is a complete calendar view of one drive across the {len(calendar)} supplied dates "
        f"({START} through {END}). These are purposefully contrasting examples. "
        "The benchmark runs from the full compressed input.",
        "",
        "| Full calendar view | Model | Drive ID | Work order at cutoff | Cutoff reading | Extract rows | Example landmark / end / date |",
        "| --- | --- | --- | --- | --- | ---: | --- |",
        *trajectory_lines, "",
        "Start with the two Hitachi targets. The rising drive's raw SMART 5 goes from 41 on December 15 "
        "to 42 on December 16 while SMART 197 stays at 179. The quiet target has zero readings for those "
        "attributes. The failed target has a published failure on December 16 even with zero readings for "
        "SMART 5 and 197 that day. The ordinary failure has a published failure on December 11 after a rise "
        "in raw SMART 197 from 200 on December 6 to 1,432 on December 10.",
        "",
        "For the ordinary exit, the last task sighting is December 2. The upstream file flags a failure "
        "on December 3, an uncovered day whose row was filtered out. The replay confirms exit on December 6 "
        "after the covered absences on December 4, 5 and 6. The absent target, by contrast, has no upstream "
        "failure flag within the supplied dates. The censored case stays healthy through December 15. "
        "The ordinary return is missing for three covered dates after November 14 and then reappears. "
        "Exit and censoring describe what the simulated coverage policy can infer from the task feed.",
        "",
        "## Simulated slot histories", "",
        f"The slot ledger has {len(slots)} rows: {sum(not r['valid_to'] for r in slots)} open incumbent "
        f"assignments and {sum(bool(r['valid_to']) for r in slots)} ended assignments. Handoffs occur on "
        f"{', '.join(handoffs)}. CRANE/S10 is vacant at cutoff, while FEN/S10 still maps to the absent target. "
        "The placements and changes are benchmark constructions, not recorded Backblaze operations; only the "
        "telemetry is sourced from the archive.",
        "",
        f"- Task `slot_history.csv` SHA-256 `{sha256(data / 'slot_history.csv')}`",
        "",
        "## Upstream reconciliation", "",
        f"The row-by-row audit matched all {rows:,} extract rows, including {failures} published failure flags, "
        f"across {len(totals)} models and {len(histories):,} pseudonymized drives. It checked the selected "
        "row set plus the date, model, failure flag and all three raw SMART fields for each retained row. "
        "It also checked that every retained drive ID maps consistently to one full hash across the period.",
        "",
        f"Read the [counts by source model]({view}/source_reconciliation.csv). "
        "The first two counts cover original records with nonempty serials for the six selected models "
        "and observed date range. The final two counts cover the benchmark extract.",
        "",
        "For every nonblank source pointer in a trajectory, open `2013/<date>.csv` inside the source archive. "
        "`source_row` is the one-based data record position after the CSV header. The model and serial in "
        "that record yield the drive ID as `d-` plus hexadecimal characters 16 through 31 "
        "(zero-based) of SHA-256 over UTF-8 `model/serial_number`. Raw serials stay in the source archive.",
        "",
        "`KEPT` means the displayed source failure flag and raw readings match the task row. "
        "`PARTIAL_FEED_FILTER` means the source readings exist and the coverage-day hash filter removed that row "
        "from the extract. `ABSENT` means the upstream day's CSV has no row for that model and serial. "
        "Blank raw readings are preserved. Only `KEPT` rows with `covered=1` enter the replay.",
        "",
        f"- Source archive SHA-256 `{sha256(archive)}`",
        f"- Task `smart.csv.gz` SHA-256 `{sha256(data / 'smart.csv.gz')}`",
        f"- [Backblaze Drive Stats documentation]({SOURCE_DOC})",
        f"- [Backblaze Drive Stats 2013 archive]({SOURCE_ZIP})",
        "",
        "## Evidence used by the risk replay", "",
        f"The six landmarks yield {sum(outcome_counts.values()):,} episodes across {len(cohort_drives):,} distinct "
        f"drives, with {outcome_counts['FAILURE']:,} failures, {outcome_counts['EXIT']:,} confirmed exits and "
        f"{outcome_counts['CENSORED']:,} censored observations. One published failure can end more than one "
        "episode because the landmark windows overlap.",
        "",
        "Nonblank readings in the extract are "
        + ", ".join(f"SMART {field.split('_')[1]} ({measurements[field]:,})" for field in SMART)
        + ". SMART 187 is blank throughout this source extract. SMART 5 and 197 provide the "
          "numeric observations, alongside the published failure flags and the dated sightings.",
        "",
        f"[Episode counts by landmark]({view}/episode_counts.csv)",
        "",
        "Build these views from the task root with "
        "`python3 author/build_realism_review.py /path/to/data_2013.zip environment`. "
        "The reviewer files sit outside the data directory copied into the agent and verifier images.",
        "",
    ]
    (evidence.parent / "REALISM_REVIEW.md").write_text("\n".join(report), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("environment", type=Path)
    args = parser.parse_args()
    if sha256(args.archive) != ARCHIVE_SHA256:
        parser.error("archive SHA-256 does not match the pinned Backblaze release")
    data = args.environment / "data"
    calendar, snapshots, histories = read_extract(data)
    sources, totals = reconcile(args.archive, calendar, snapshots)
    evidence = args.environment / "realism_review"
    evidence.mkdir(exist_ok=True)
    write_views(data, evidence, calendar, histories, sources, totals, args.archive)
    print(f"Verified {sum(len(rows) for rows in snapshots.values()):,} task rows and wrote {len(CASES)} histories")


if __name__ == "__main__":
    main()
