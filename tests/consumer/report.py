"""Export one database snapshot to the supplied risk/dispatch planner."""
import argparse
import gzip
import subprocess
import sys
import tempfile
from pathlib import Path


TABLES = ("calendar", "models", "tickets", "windows", "compatibility",
          "deliveries", "scenarios", "channels", "bulletins")
HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("as_known_at")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="retirement-report-") as directory:
        path = Path(directory)
        commands = ["BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;",
                    "SET LOCAL DateStyle = 'ISO, YMD';"]
        for table in TABLES:
            commands.append(f"\\copy legacy.{table} TO '{table}.csv' CSV HEADER")
        commands.extend([
            "\\copy legacy.smart TO 'smart.csv' CSV HEADER",
            "\\pset format unaligned",
            "\\pset tuples_only on",
            "SELECT config FROM legacy.policy \\g policy.json",
            # SQL-level COPY allows safe psql parameter quoting, unlike \copy.
            "COPY (SELECT s.site, s.slot, p.config->>'cutoff' AS valid_from, "
            "NULL::text AS valid_to, s.model_code, s.drive FROM legacy.policy p "
            "CROSS JOIN LATERAL maintenance.slots_as_of((p.config->>'cutoff')::date, "
            ":'as_known_at'::timestamptz) s) TO STDOUT CSV HEADER \\g slot_history.csv",
            "COMMIT;",
        ])
        subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-v",
                        f"as_known_at={args.as_known_at}"], input="\n".join(commands) + "\n",
                       text=True, cwd=path, check=True)
        with gzip.open(path / "smart.csv.gz", "wb") as f:
            f.write((path / "smart.csv").read_bytes())
        subprocess.run([sys.executable, str(HERE / "planner.py"), str(path), str(args.output)], check=True)


if __name__ == "__main__":
    main()
