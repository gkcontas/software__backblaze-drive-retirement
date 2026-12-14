#!/usr/bin/env python3
"""Require targeted SQL tests to distinguish the oracle from plausible broken migrations."""
import argparse
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path


MUTATIONS = {
    "reject-exact-replay": ("IF saved IS DISTINCT FROM incoming THEN", "IF TRUE THEN",
                            "test_valid_replay_and_two_clocks", "Database query failed"),
    "filter-date-before-choosing-latest": ("WHERE r.learned_at <= $2", "WHERE r.learned_at <= $2 AND r.effective_on <= $1",
                                           "test_valid_replay_and_two_clocks", "check failed"),
    "prefer-receipt-order": ("ORDER BY r.manifest_id, r.learned_at DESC", "ORDER BY r.manifest_id, r.ctid DESC",
                             "test_valid_replay_and_two_clocks", "check failed"),
    "ignore-withdrawals": ("WHERE r.learned_at <= $2", "WHERE r.learned_at <= $2 AND r.legs IS NOT NULL",
                           "test_valid_replay_and_two_clocks", "check failed"),
    "skip-conflicting-item": ("RAISE EXCEPTION 'conflicting reuse of event ID %', incoming.event_id;",
                               "CONTINUE;", "test_invalid_batch_rolls_back_and_recovers[id_collision]", "Invalid batch did not raise a SQL error"),
    "ignore-coordinate-conflict": (",\n    UNIQUE (manifest_id, learned_at)", "",
                                    "test_invalid_batch_rolls_back_and_recovers[coordinate_collision]", "Invalid batch did not raise a SQL error"),
    "ignore-before-reference": ("ARRAY['before', 'after'] LOOP", "ARRAY['after'] LOOP",
                                "test_invalid_batch_rolls_back_and_recovers[bad_before]", "Invalid batch did not raise a SQL error"),
    "reverse-same-day-priority": ('ORDER BY p.key COLLATE "C" LOOP', 'ORDER BY p.key COLLATE "C" DESC LOOP',
                                  "test_retroactive_chain", "check failed"),
    "never-revisit-lower-id": ("pending := pending - candidate.key;",
                               'SELECT jsonb_object_agg(k,v) INTO pending FROM jsonb_each(pending) t(k,v) '
                               'WHERE k COLLATE "C" > candidate.key COLLATE "C";',
                               "test_retroactive_chain", "check failed"),
    "allow-cross-slot-duplicate": ("IF EXISTS (SELECT FROM jsonb_each(proposal) p GROUP BY p.value HAVING count(*) > 1) THEN",
                                   "IF FALSE THEN", "test_retroactive_chain", "check failed"),
    "legacy-does-not-evict": ("WHERE NOT EXISTS (SELECT FROM jsonb_each(day.loads) b WHERE b.value = i.value);", ";",
                              "test_legacy_reclaims_moved_drive_and_clears_end", "check failed"),
}


def docker(*args, check=True):
    return subprocess.run(["docker", *args], check=check, capture_output=True,
                          text=True, timeout=90)


def run(image, user, sql, test, extra=False):
    with tempfile.TemporaryDirectory(prefix="retirement-mutations-") as work:
        folder = Path(work)
        folder.chmod(0o755)
        (folder / "migrate.sql").write_text(sql)
        if extra:
            (folder / "README.txt").write_text("Unexpected file")
        cid = docker("run", "-d", "--rm", "--network", "none", "--mount",
                     f"type=bind,src={work},dst=/app/submission,readonly", image).stdout.strip()
        try:
            cmd = ["exec", "--user", user, cid]
            for _ in range(60):
                if not docker(*cmd, "pg_isready", "-q", check=False).returncode:
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError("Verifier PostgreSQL startup failed")
            return docker(*cmd, "python3", "-I", "-m", "pytest", "-p", "no:cacheprovider",
                          "--assert=plain", "--show-capture=no", "-q",
                          f"/tests/test_outputs.py::{test}", check=False)
        finally:
            docker("rm", "-f", cid, check=False)


def contract_cases(oracle):
    yield "extra-file", oracle, "Submit only a regular migrate.sql file"
    yield "bigint", oracle.replace("RETURNS integer LANGUAGE", "RETURNS bigint LANGUAGE"), \
        "ingest must return one integer"
    for name, cols in (("scan_audit", "batch_id site slot status model_code drive"),
                       ("slots_as_of", "site slot model_code drive")):
        # Reorder expressions too: the wrong declaration still gives correct JSON objects.
        base = oracle.replace(f"FUNCTION maintenance.{name}(", f"FUNCTION maintenance.orig_{name}(")
        for kind in ["order", "name", "varchar", "wrong-row"]:
            if kind == "wrong-row" and name != "scan_audit":
                continue
            names = cols.split()
            fields = names.copy()
            types = ["text"] * len(names)
            reason = f"{name} must return the declared columns in order"
            if kind == "order":
                names[0], names[1] = names[1], names[0]
                fields = names.copy()
            elif kind == "name":
                names[0] = "bad_name"
            elif kind == "varchar":
                types[-1] = "varchar"
                fields[-1] += "::varchar"
                reason = f"{name} must declare every output column as text"
            else:
                fields[3] = "'private_marker'::text"
                reason = "scan_audit returned incorrect rows"
            schema = ", ".join(f"{k} {v}" for k, v in zip(names, types))
            statement = f"""
                CREATE FUNCTION maintenance.{name}(date, timestamptz)
                RETURNS TABLE ({schema}) LANGUAGE sql STABLE AS $probe$
                SELECT {', '.join(fields)} FROM maintenance.orig_{name}($1, $2)
                $probe$;
            """
            yield f"{name}-{kind}", base + statement, reason


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="locally built tests/ image")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    user = tomllib.loads((root / "task.toml").read_text())["verifier"]["user"]
    oracle = (root / "solution/migrate.sql").read_text()
    for name, (old, new, test, reason) in MUTATIONS.items():
        assert oracle.count(old) == 1, name
        proc = run(args.image, user, oracle.replace(old, new), test)
        assert proc.returncode == 1 and "1 failed" in proc.stdout and reason in proc.stdout, name
        print(f"Rejected {name}", flush=True)
    for name, sql, reason in contract_cases(oracle):
        proc = run(args.image, user, sql, "test_dense_weighted_batch", extra=name == "extra-file")
        output = proc.stdout + proc.stderr
        assert proc.returncode == 1 and reason in output, name
        assert "private_marker" not in output and "At index" not in output, name
        print(f"Rejected {name}", flush=True)


if __name__ == "__main__":
    main()
