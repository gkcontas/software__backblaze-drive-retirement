#!/bin/bash
set -u
mkdir -p /logs/verifier

# Check the same connection and privileges used by the migration.
export PGHOST=/run/retirement PGDATABASE=retirement
wait_for_database() {
    local deadline=$((SECONDS + 30))
    while (( SECONDS < deadline )); do
        if timeout 2s psql -XAtqw -U agent -v ON_ERROR_STOP=1 \
            -c 'SELECT 1 FROM legacy.policy' >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    echo "Verifier setup failed: PostgreSQL unavailable or legacy.policy inaccessible to agent after 30s." >&2
    return 1
}

wait_for_database &&
python3 -I -m pytest -p no:cacheprovider --assert=plain --no-showlocals \
    --show-capture=no --disable-warnings -q -x \
    /tests/test_scans.py /tests/test_outputs.py /tests/report_regressions.py

if [ $? -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
  echo '{"reward": 1.0, "resolved": 1}' > /logs/verifier/reward.json
else
  echo 0 > /logs/verifier/reward.txt
  echo '{"reward": 0.0, "resolved": 0}' > /logs/verifier/reward.json
fi
