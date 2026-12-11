#!/usr/bin/env python3
"""Require targeted SQL tests to distinguish the oracle from plausible broken migrations."""
import argparse
import subprocess
import tempfile
from pathlib import Path


MUTATIONS = {
    "reject-exact-replay": ("IF saved IS DISTINCT FROM incoming THEN", "IF TRUE THEN",
                            "test_valid_replay_and_two_clocks", "conflicting reuse of event ID"),
    "filter-date-before-choosing-latest": ("WHERE r.learned_at <= $2", "WHERE r.learned_at <= $2 AND r.effective_on <= $1",
                                           "test_valid_replay_and_two_clocks", "AssertionError"),
    "prefer-receipt-order": ("ORDER BY r.manifest_id, r.learned_at DESC", "ORDER BY r.manifest_id, r.ctid DESC",
                             "test_valid_replay_and_two_clocks", "AssertionError"),
    "ignore-withdrawals": ("WHERE r.learned_at <= $2", "WHERE r.learned_at <= $2 AND r.legs IS NOT NULL",
                           "test_valid_replay_and_two_clocks", "AssertionError"),
    "skip-conflicting-item": ("RAISE EXCEPTION 'conflicting reuse of event ID %', incoming.event_id;",
                               "CONTINUE;", "test_invalid_batch_rolls_back_and_recovers[id_collision]", "returncode=0"),
    "ignore-coordinate-conflict": (",\n    UNIQUE (manifest_id, learned_at)", "",
                                    "test_invalid_batch_rolls_back_and_recovers[coordinate_collision]", "returncode=0"),
    "ignore-before-reference": ("ARRAY['before', 'after'] LOOP", "ARRAY['after'] LOOP",
                                "test_invalid_batch_rolls_back_and_recovers[bad_before]", "returncode=0"),
    "reverse-same-day-priority": ('ORDER BY p.key COLLATE "C" LOOP', 'ORDER BY p.key COLLATE "C" DESC LOOP',
                                  "test_retroactive_chain", "AssertionError"),
    "never-revisit-lower-id": ("pending := pending - candidate.key;",
                               'SELECT jsonb_object_agg(k,v) INTO pending FROM jsonb_each(pending) t(k,v) '
                               'WHERE k COLLATE "C" > candidate.key COLLATE "C";',
                               "test_retroactive_chain", "AssertionError"),
    "allow-cross-slot-duplicate": ("IF EXISTS (SELECT FROM jsonb_each(proposal) p GROUP BY p.value HAVING count(*) > 1) THEN",
                                   "IF FALSE THEN", "test_retroactive_chain", "AssertionError"),
    "legacy-does-not-evict": ("WHERE NOT EXISTS (SELECT FROM jsonb_each(day.loads) b WHERE b.value = i.value);", ";",
                              "test_legacy_reclaims_moved_drive_and_clears_end", "AssertionError"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="locally built tests/ image")
    args = parser.parse_args()
    oracle = (Path(__file__).resolve().parents[1] / "solution/migrate.sql").read_text()
    with tempfile.TemporaryDirectory(prefix="retirement-mutations-", dir="/tmp/opencode") as work:
        for name, (old, new, test, expected) in MUTATIONS.items():
            assert oracle.count(old) == 1, name
            migration = Path(work) / "migrate.sql"
            migration.write_text(oracle.replace(old, new))
            proc = subprocess.run([
                "docker", "run", "--rm", "--network", "none", "--mount",
                f"type=bind,src={migration},dst=/app/submission/migrate.sql,readonly", args.image,
                "/opt/retirement/db/service", "python3", "-I", "-m", "pytest", "-q",
                f"/tests/test_outputs.py::{test}",
            ], capture_output=True, text=True, timeout=60)
            output = proc.stdout + proc.stderr
            assert proc.returncode == 1 and "1 failed" in output and expected in output, (name, output)
            print(f"KILLED {name} ({test})")


if __name__ == "__main__":
    main()
