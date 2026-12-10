#!/usr/bin/env python3
"""Require targeted SQL tests to distinguish the oracle from plausible broken migrations."""
import argparse
import subprocess
import tempfile
from pathlib import Path


MUTATIONS = {
    "reject-exact-replay": ("IF saved IS DISTINCT FROM incoming THEN", "IF TRUE THEN",
                            "test_valid_replay_and_two_clocks", "conflicting reuse of event ID"),
    "prefer-knowledge-over-effective": ("v.effective_on DESC, v.learned_at DESC",
                                        "v.learned_at DESC, v.effective_on DESC",
                                        "test_valid_replay_and_two_clocks", "AssertionError"),
    "skip-conflicting-item": ("RAISE EXCEPTION 'conflicting reuse of event ID %', incoming.event_id USING ERRCODE = '23505';",
                              "CONTINUE;", "test_invalid_batch_rolls_back_and_recovers[id_collision]", "returncode=0"),
    "ignore-coordinate-conflict": ("    UNIQUE (site, slot, effective_on, learned_at),\n", "",
                                   "test_invalid_batch_rolls_back_and_recovers[coordinate_collision]", "returncode=0"),
    "drop-reference-validation": ("REFERENCES legacy.drives MATCH FULL", "REFERENCES legacy.drives MATCH SIMPLE",
                                  "test_invalid_batch_rolls_back_and_recovers[half_vacancy]", "returncode=0"),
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
