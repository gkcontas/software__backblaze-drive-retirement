#!/usr/bin/env python3
"""Regenerate the offline fixture from Backblaze data_2013.zip."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import random
import zipfile
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ARCHIVE_SHA256 = "7f5a53e79b16e695b4b034955806bb3bb194534b169f6eca460dfd3dc48096fe"
MODELS = {
    "ST3000DM001": ("S3", "desktop-3t", "bay-a", 4),
    "ST4000DM000": ("S4", "desktop-4t", "bay-b", 4),
    "ST31500541AS": ("S15G", "desktop-legacy", "bay-a", 3),
    "ST31500341AS": ("S15B", "desktop-legacy", "bay-a", 2),
    "Hitachi HDS5C3030ALA630": ("H3", "desktop-3t", "bay-b", 4),
    "WDC WD30EZRX": ("W3", "desktop-3t", "bay-b", 2),
}
START, END = "2013-10-24", "2013-12-17"
CUTOFF = "2013-12-16"
LOOKBACK = (date.fromisoformat(CUTOFF) - timedelta(days=7)).isoformat()
PARTIAL = {"2013-11-06", "2013-11-21", "2013-12-03"}
SMART = ("smart_5_raw", "smart_187_raw", "smart_197_raw")


def save_csv(dest, name, header, rows):
    with (dest / name).open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def snapshots(archive, dest):
    history = defaultdict(dict)
    days = []
    with zipfile.ZipFile(archive) as z:
        with (dest / "smart.csv.gz").open("wb") as compressed:
            with gzip.GzipFile(fileobj=compressed, mode="wb", mtime=0, filename="") as gz:
                with io.TextIOWrapper(gz, encoding="utf-8", newline="") as out:
                    writer = csv.writer(out, lineterminator="\n")
                    writer.writerow(("date", "model", "drive", "failure", *SMART))
                    for day in sorted(n[5:-4] for n in z.namelist()
                                      if n.startswith("2013/2013-") and n.endswith(".csv")):
                        if not START <= day <= END:
                            continue
                        days.append((day, int(day not in PARTIAL)))
                        with io.TextIOWrapper(z.open(f"2013/{day}.csv"), encoding="utf-8-sig") as f:
                            for row in csv.DictReader(f):
                                model = row["model"]
                                if model not in MODELS or not row["serial_number"]:
                                    continue
                                digest = hashlib.sha256(
                                    f"{model}/{row['serial_number']}".encode()).hexdigest()
                                if int(digest[:8], 16) % MODELS[model][3]:
                                    continue
                                if day in PARTIAL and int(digest[8:16], 16) % 8:
                                    continue
                                drive = "d-" + digest[16:32]
                                payload = (int(row["failure"]), *(row[field] for field in SMART))
                                writer.writerow((day, model, drive, *payload))
                                if day not in PARTIAL:
                                    history[(model, drive)][day] = payload
    assert len(days) == (date.fromisoformat(END) - date.fromisoformat(START)).days + 1
    save_csv(dest, "calendar.csv", ("date", "covered"), days)
    return history


def ticket_pools(history):
    pools = defaultdict(list)
    for key, track in sorted(history.items()):
        if CUTOFF not in track:
            if any(LOOKBACK <= day < CUTOFF for day in track):
                pools["inactive"].append(key)
            continue
        fail, *current = track[CUTOFF]
        if fail:
            pools["failed"].append(key)
            continue
        earlier = [track[d][1:] for d in sorted(track, reverse=True) if LOOKBACK <= d < CUTOFF]
        comparisons = [
            (int(n), next((int(row[i]) for row in earlier if row[i] != ""), None))
            for i, n in enumerate(current) if n != ""
        ]
        if any(previous is not None and n > previous for n, previous in comparisons):
            pools["rising"].append(key)
        elif any(n > 0 for n, _ in comparisons):
            pools["alert"].append(key)
        elif any(previous is not None for _, previous in comparisons):
            pools["stable"].append(key)
        else:
            pools["unknown"].append(key)
    return pools


def operational_tables(dest, history):
    pools = ticket_pools(history)
    rng = random.Random(130813)
    for pool in pools.values():
        rng.shuffle(pool)
    tickets, aliases = [], []
    crew_tradeoff = {
        "WR-009": (60, 15, 2945),
        "WR-015": (24, 5, 40000),
        "WR-018": (29, 28, 2577),
    }
    # Simulated handoffs, intentionally spread out before the planning date.
    handoffs = {4: "2013-11-08", 9: "2013-11-20", 15: "2013-12-05", 25: "2013-12-10"}
    predecessor_tracks = sorted((max(track), key) for key, track in history.items()
                                if START in track and "2013-11-04" <= max(track) < CUTOFF)
    unavailable_predecessors = {pools["inactive"][-1]}

    def add(site, pod, key, *, hold=0, vacated=None, settings=None):
        number = len(tickets) + 1
        ticket, slot = f"WR-{number:03}", f"S{(number - 1) // 3 + 1:02}"
        minutes, cost, loss = settings or (
            rng.randrange(17, 55), rng.randrange(5, 35), rng.randrange(350, 3100))
        minutes, cost, loss = crew_tradeoff.get(ticket, (minutes, cost, loss))
        earliest, latest = {
            4: (0, 4), 9: (0, 4), 12: (4, 9), 13: (0, 4),
            18: (0, 0), 25: (4, 9), 27: (4, 9),
        }.get(number, (0, 9))
        tickets.append((ticket, site, slot, pod, minutes, cost, loss, hold, earliest, latest))

        def place(device, start, end=""):
            model, drive = device
            aliases.append((site, slot, start, end, MODELS[model][0], drive))

        if vacated or number in handoffs:
            boundary = vacated or handoffs[number]
            # Choose an already-observed predecessor with a final sighting close to
            # the handoff. Do not reuse the separately selected inactive target.
            _, older = next((last, device) for last, device in reversed(predecessor_tracks)
                            if last < boundary and device not in unavailable_predecessors)
            unavailable_predecessors.add(older)
            place(older, START, boundary)
        if key is None:
            return
        first = min(history[key])
        installed = handoffs.get(number, first)
        assert first <= installed < CUTOFF
        place(key, installed)

    repeated = None
    for pod_number in range(9):
        pod = f"P{pod_number % 3 + 1}"
        for site in ("CRANE", "FEN", "LOOM"):
            band = ("rising", "alert", "stable")[(pod_number + len(site)) % 3]
            if pod_number == 7 and site == "FEN":
                product = MODELS[repeated[0]][1:3]
                index = next(i for i, item in enumerate(pools[band])
                             if MODELS[item[0]][1:3] == product)
                key = pools[band].pop(index)
                settings = (23, 7, 20000)
            else:
                key = pools[band].pop()
                settings = None
                if pod_number == 4 and site == "FEN":
                    repeated = key
                    settings = (23, 7, 20000)
            add(site, pod, key, settings=settings)

    add("CRANE", "P1", None, vacated="2013-12-13")
    add("FEN", "P2", pools["inactive"].pop())
    add("LOOM", "P3", pools["failed"].pop(), hold=1)
    add("CRANE", "P1", pools["stable"].pop(), hold=1)
    add("FEN", "P2", None)
    alternate = tickets[13]
    tickets.append(("WR-033", *alternate[1:4], 16, 8, alternate[6], 0, 4, 9))
    rng.shuffle(tickets)
    original = next(t for t in tickets if t[0] == "WR-018")
    tickets.append(("WR-034", *original[1:]))
    rng.shuffle(aliases)
    save_csv(dest, "tickets.csv",
             ("ticket_id", "site", "slot", "pod", "minutes", "cost_units", "loss_units",
              "hold", "earliest_day", "latest_day"),
             tickets)
    save_csv(dest, "slot_history.csv",
             ("site", "slot", "valid_from", "valid_to", "model_code", "drive"), aliases)
    save_csv(dest, "models.csv", ("model_code", "model", "family", "sku"),
             [(code, model, family, sku) for model, (code, family, sku, _) in MODELS.items()])

    windows = [
        ("CRANE", "early", 0, 46), ("CRANE", "middle", 4, 62), ("CRANE", "late", 9, 38),
        ("FEN", "early", 0, 38), ("FEN", "middle", 4, 45), ("FEN", "late", 9, 30),
        ("LOOM", "early", 0, 60), ("LOOM", "middle", 4, 37), ("LOOM", "late", 9, 42),
    ]

    # Shared pre-reveal deliveries (scenario_id empty) - early wave
    shared_deliveries = [
        ("CRANE", "early", "bay-b", 1, ""),
        ("FEN", "early", "bay-a", 1, ""),
        ("LOOM", "early", "bay-a", 1, ""),
        ("LOOM", "early", "bay-flex", 1, ""),
    ]

    # Scenario-dependent deliveries for middle and late waves
    # The carrier diverts the late FEN spare to CRANE.
    diverted = [
        ("CRANE", "middle", "bay-a", 1, "DIVERTED"),
        ("CRANE", "late", "bay-a", 1, "DIVERTED"),
        ("FEN", "middle", "bay-b", 1, "DIVERTED"),
        ("FEN", "middle", "bay-flex", 1, "DIVERTED"),
        ("CRANE", "late", "bay-b", 1, "DIVERTED"),
        ("LOOM", "middle", "bay-b", 1, "DIVERTED"),
        ("LOOM", "late", "bay-a", 1, "DIVERTED"),
    ]

    on_time = [
        ("CRANE", "middle", "bay-a", 1, "ON_TIME"),
        ("CRANE", "late", "bay-a", 1, "ON_TIME"),
        ("FEN", "middle", "bay-b", 1, "ON_TIME"),
        ("FEN", "late", "bay-b", 1, "ON_TIME"),
        ("LOOM", "middle", "bay-b", 1, "ON_TIME"),
        ("LOOM", "late", "bay-a", 1, "ON_TIME"),
    ]

    delayed = [
        ("FEN", "middle", "bay-flex", 1, "DELAYED"),
        ("LOOM", "middle", "bay-b", 1, "DELAYED"),
    ]

    all_deliveries = shared_deliveries + diverted + on_time + delayed
    rng.shuffle(all_deliveries)
    save_csv(dest, "deliveries.csv",
             ("site", "wave", "sku", "quantity", "scenario_id"), all_deliveries)

    save_csv(dest, "scenarios.csv", ("scenario_id", "weight"),
             [("DIVERTED", 1), ("ON_TIME", 4), ("DELAYED", 2)])

    save_csv(dest, "channels.csv", ("channel", "fee_units"),
             [("TRACK", 2), ("BASIC", 0), ("PRIORITY", 18)])
    # The dispatcher sees carrier bulletins before work, never the branch label.
    bulletins = []
    for name in ("DIVERTED", "ON_TIME", "DELAYED"):
        for channel, day, signal in [
                ("BASIC", 4, "received"), ("BASIC", 9, "gate-open"),
                ("TRACK", 3, "held" if name == "DELAYED" else "cleared"),
                ("TRACK", 4, "processing"), ("TRACK", 9, name),
                ("PRIORITY", 0, name)]:
            unlock = "bay-flex" if (channel, day) == ("TRACK", 3) else ""
            bulletins.append((channel, name, day, signal, unlock))
    rng.shuffle(bulletins)
    save_csv(dest, "bulletins.csv", ("channel", "scenario_id", "day", "signal", "unlock_sku"), bulletins)

    compatibility = [
        ("bay-a", "bay-a", 0, 0), ("bay-b", "bay-b", 0, 0),
        ("bay-a", "bay-flex", 6, 4), ("bay-b", "bay-flex", 3, 7),
    ]
    rng.shuffle(windows)
    rng.shuffle(compatibility)
    save_csv(dest, "windows.csv", ("site", "wave", "day", "crew_minutes"), windows)
    save_csv(dest, "compatibility.csv",
             ("requested_sku", "sku", "extra_minutes", "extra_cost_units"), compatibility)
    policy = {
        "cutoff": CUTOFF,
        "landmarks": ["2013-10-31", "2013-11-07", "2013-11-14", "2013-11-20",
                      "2013-11-28", "2013-12-01"],
        "horizon_days": 14,
        "lookback_days": 7,
        "exit_misses": 3,
        "min_drives": 68,
        "budget_units": 64,
        "tail_weight": 6,
    }
    (dest / "policy.json").write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    with args.archive.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != ARCHIVE_SHA256:
        parser.error("archive SHA-256 does not match the pinned Backblaze release")
    args.destination.mkdir(parents=True, exist_ok=True)
    history = snapshots(args.archive, args.destination)
    print({name: len(pool) for name, pool in ticket_pools(history).items()})
    operational_tables(args.destination, history)


if __name__ == "__main__":
    main()
