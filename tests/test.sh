#!/bin/bash
set -u
mkdir -p /logs/verifier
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
